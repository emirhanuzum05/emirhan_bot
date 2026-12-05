"""Piyasa rejimi tespiti modülü (TREND_UP, TREND_DOWN, RANGING, HIGH_VOLATILITY).

Neden göreceli volatilite (medyan oranı) kullanıyoruz?
Altının normal saatlik ATR yüzdesi ~%0.5 iken BTC ve SOL'da ~%1.0-%2.0 olabilir.
Sabit bir eşik yerine her varlığın kendi kayan medyanına göre kıyaslama yapmak,
5 varlığın tamamında tutarlı bir rejim tespiti sağlar.
"""

from __future__ import annotations

from enum import Enum

import numpy as np
import pandas as pd

from src.core.config import RegimeParams

REQUIRED_REGIME_COLUMNS = {
    "close",
    "ema_20",
    "ema_50",
    "adx",
    "plus_di",
    "minus_di",
    "supertrend_direction",
    "atr_pct",
    "bb_bandwidth_pct",
}

REGIME_OUTPUT_COLUMNS = [
    "regime",
    "regime_strength",
    "atr_vol_ratio",
    "bb_vol_ratio",
    "is_squeeze",
]


class MarketRegime(str, Enum):
    """Piyasanın belirli bir mum anındaki ana davranış rejimi."""

    TREND_UP = "TREND_UP"
    TREND_DOWN = "TREND_DOWN"
    RANGING = "RANGING"
    HIGH_VOLATILITY = "HIGH_VOLATILITY"
    UNKNOWN = "UNKNOWN"


def _safe_ratio(values: np.ndarray, baseline: np.ndarray) -> np.ndarray:
    """Değer / taban oranını sıfıra bölme korumasıyla hesaplar."""
    ratio = np.full(len(values), np.nan, dtype=float)
    valid = np.isfinite(values) & np.isfinite(baseline) & (baseline > 0.0)
    ratio[valid] = values[valid] / baseline[valid]
    return ratio


def classify_market_regime(
    df: pd.DataFrame,
    params: RegimeParams | None = None,
) -> pd.DataFrame:
    """İndikatörleri hesaplanmış DataFrame üzerine piyasa rejimi sütunlarını ekler.

    Üretilen sütunlar:
        - regime: TREND_UP / TREND_DOWN / RANGING / HIGH_VOLATILITY / UNKNOWN
        - regime_strength: 0-100 arası rejim güven/şiddet skoru
        - atr_vol_ratio: Mevcut ATR%'nin kayan medyanına oranı
        - bb_vol_ratio: Mevcut Bollinger bant genişliğinin kayan medyanına oranı
        - is_squeeze: Bollinger daralması (kırılım öncesi sıkışma) bayrağı

    Girdi DataFrame'ini değiştirmez ve kesinlikle geleceğe bakmaz (zero look-ahead).
    """
    cfg = params or RegimeParams()
    missing = REQUIRED_REGIME_COLUMNS - set(df.columns)
    if missing:
        raise ValueError(
            "classify_market_regime için eksik indikatör sütun(lar)ı var "
            f"(önce compute_ohlcv_indicators çalıştırın): {', '.join(sorted(missing))}"
        )

    out = df.copy()
    if out.empty:
        out["regime"] = pd.Series(dtype="object")
        out["regime_strength"] = pd.Series(dtype=float)
        out["atr_vol_ratio"] = pd.Series(dtype=float)
        out["bb_vol_ratio"] = pd.Series(dtype=float)
        out["is_squeeze"] = pd.Series(dtype=bool)
        return out

    n = len(out)

    # Kayan medyan taban çizgileri (yalnızca geçmişe bakar)
    atr_median = (
        out["atr_pct"]
        .rolling(window=cfg.vol_lookback_bars, min_periods=cfg.vol_min_periods)
        .median()
        .to_numpy(dtype=float)
    )
    bb_median = (
        out["bb_bandwidth_pct"]
        .rolling(window=cfg.vol_lookback_bars, min_periods=cfg.vol_min_periods)
        .median()
        .to_numpy(dtype=float)
    )

    atr_pct_arr = out["atr_pct"].to_numpy(dtype=float)
    bb_bw_arr = out["bb_bandwidth_pct"].to_numpy(dtype=float)

    atr_vol_ratio = _safe_ratio(atr_pct_arr, atr_median)
    bb_vol_ratio = _safe_ratio(bb_bw_arr, bb_median)

    close_arr = out["close"].to_numpy(dtype=float)
    ema20_arr = out["ema_20"].to_numpy(dtype=float)
    ema50_arr = out["ema_50"].to_numpy(dtype=float)
    ema200_arr = (
        out["ema_200"].to_numpy(dtype=float)
        if "ema_200" in out.columns
        else np.full(n, np.nan, dtype=float)
    )
    adx_arr = out["adx"].to_numpy(dtype=float)
    plus_di_arr = out["plus_di"].to_numpy(dtype=float)
    minus_di_arr = out["minus_di"].to_numpy(dtype=float)
    st_dir_arr = out["supertrend_direction"].to_numpy(dtype=float)

    regimes: list[str] = [MarketRegime.UNKNOWN.value] * n
    strengths = np.full(n, np.nan, dtype=float)
    is_squeeze = np.zeros(n, dtype=bool)

    for i in range(n):
        core_ready = (
            np.isfinite(close_arr[i])
            and np.isfinite(ema20_arr[i])
            and np.isfinite(ema50_arr[i])
            and np.isfinite(adx_arr[i])
            and np.isfinite(plus_di_arr[i])
            and np.isfinite(minus_di_arr[i])
            and np.isfinite(st_dir_arr[i])
            and np.isfinite(atr_pct_arr[i])
        )
        if not core_ready:
            continue

        a_ratio = atr_vol_ratio[i]
        b_ratio = bb_vol_ratio[i]

        if np.isfinite(b_ratio) and b_ratio <= cfg.squeeze_bb_ratio:
            is_squeeze[i] = True

        # 1. Aşırı volatilite şoku kontrolü (diğer rejimlerden önceliklidir)
        high_vol_by_atr = np.isfinite(a_ratio) and a_ratio >= cfg.high_vol_atr_ratio
        high_vol_by_combo = (
            np.isfinite(a_ratio)
            and np.isfinite(b_ratio)
            and a_ratio >= 1.6
            and b_ratio >= cfg.high_vol_bb_ratio
        )
        if high_vol_by_atr or high_vol_by_combo:
            regimes[i] = MarketRegime.HIGH_VOLATILITY.value
            peak_ratio = max(
                a_ratio if np.isfinite(a_ratio) else 0.0,
                b_ratio if np.isfinite(b_ratio) else 0.0,
            )
            # 2.0x -> ~67 puan, 3.0x+ -> 100 puan
            strengths[i] = float(np.clip((peak_ratio / 3.0) * 100.0, 50.0, 100.0))
            continue

        # 2. Yön uzlaşısı oylaması (4 temel trend sinyali)
        bull_votes = (
            int(ema20_arr[i] > ema50_arr[i])
            + int(close_arr[i] > ema50_arr[i])
            + int(st_dir_arr[i] == 1.0)
            + int(plus_di_arr[i] > minus_di_arr[i])
        )
        bear_votes = (
            int(ema20_arr[i] < ema50_arr[i])
            + int(close_arr[i] < ema50_arr[i])
            + int(st_dir_arr[i] == -1.0)
            + int(minus_di_arr[i] > plus_di_arr[i])
        )

        # 3. Trend vs Yatay (Ranging) ayrımı
        if adx_arr[i] >= cfg.adx_trend_threshold and bull_votes >= 3 and plus_di_arr[i] > minus_di_arr[i]:
            regimes[i] = MarketRegime.TREND_UP.value
            adx_score = min(adx_arr[i] / 45.0, 1.0) * 60.0
            vote_score = (bull_votes / 4.0) * 30.0
            macro_bonus = 10.0 if (np.isfinite(ema200_arr[i]) and close_arr[i] > ema200_arr[i]) else 0.0
            strengths[i] = float(np.clip(adx_score + vote_score + macro_bonus, 0.0, 100.0))

        elif adx_arr[i] >= cfg.adx_trend_threshold and bear_votes >= 3 and minus_di_arr[i] > plus_di_arr[i]:
            regimes[i] = MarketRegime.TREND_DOWN.value
            adx_score = min(adx_arr[i] / 45.0, 1.0) * 60.0
            vote_score = (bear_votes / 4.0) * 30.0
            macro_bonus = 10.0 if (np.isfinite(ema200_arr[i]) and close_arr[i] < ema200_arr[i]) else 0.0
            strengths[i] = float(np.clip(adx_score + vote_score + macro_bonus, 0.0, 100.0))

        else:
            regimes[i] = MarketRegime.RANGING.value
            # ADX ne kadar düşükse yatay piyasa o kadar belirgindir
            range_clarity = max(0.0, 1.0 - (adx_arr[i] / (cfg.adx_trend_threshold * 1.5)))
            squeeze_bonus = 15.0 if is_squeeze[i] else 0.0
            strengths[i] = float(np.clip(range_clarity * 85.0 + squeeze_bonus, 10.0, 100.0))

    out["regime"] = regimes
    out["regime_strength"] = strengths
    out["atr_vol_ratio"] = atr_vol_ratio
    out["bb_vol_ratio"] = bb_vol_ratio
    out["is_squeeze"] = is_squeeze

    return out