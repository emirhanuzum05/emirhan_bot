from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from src.observability.schemas import RegimeLabel


@dataclass(frozen=True)
class HysteresisConfig:
    er_period: int = 20
    atr_period: int = 14
    bb_period: int = 20
    bb_std: float = 2.0
    percentile_window: int = 120
    min_percentile_periods: int = 30
    trend_enter_adx: float = 25.0
    trend_exit_adx: float = 18.0
    trend_enter_er: float = 0.35
    trend_exit_er: float = 0.22
    shock_enter_vol_pct: float = 92.0
    shock_exit_vol_pct: float = 75.0
    squeeze_bb_pct: float = 20.0
    confirm_bars: int = 2


@dataclass(frozen=True)
class RegimeState:
    regime_label: RegimeLabel
    prev_regime_label: RegimeLabel
    bars_in_regime: int
    adx_or_er: float | None
    vol_pct: float | None
    bb_width_pct: float | None
    htf_slope: float | None
    squeeze_active: bool


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _causal_percentile_rank(series: pd.Series, window: int, min_periods: int) -> pd.Series:
    """Her bar t icin yalnizca [t-window+1 .. t] penceresindeki yuzdelik sirasini (0..100) hesaplar."""
    arr = series.to_numpy(dtype=float)
    n = len(arr)
    out = np.full(n, np.nan, dtype=float)
    for i in range(n):
        v = arr[i]
        if not np.isfinite(v):
            continue
        start = max(0, i - window + 1)
        win = arr[start : i + 1]
        valid = win[np.isfinite(win)]
        if len(valid) < min_periods:
            continue
        out[i] = float((valid <= v).mean() * 100.0)
    return pd.Series(out, index=series.index, dtype=float)


def compute_causal_regime_features(
    df: pd.DataFrame,
    cfg: HysteresisConfig | None = None,
) -> pd.DataFrame:
    """OHLCV DataFrame uzerine sifir look-ahead rejim ozelliklerini ekler."""
    c = cfg or HysteresisConfig()
    out = df.copy()
    close = out["close"].astype(float)
    high = out["high"].astype(float)
    low = out["low"].astype(float)

    # 1. Kaufman Efficiency Ratio (ER)
    net_move = (close - close.shift(c.er_period)).abs()
    path = close.diff().abs().rolling(c.er_period, min_periods=c.er_period).sum()
    out["regime_er"] = np.where(path > 0, net_move / path, 0.0)

    # 2. ATR & Volatilite yuzdeligi (ATR / Close)
    if "atr" in out.columns and out["atr"].notna().any():
        atr = out["atr"].astype(float)
    else:
        prev_c = close.shift(1)
        tr = pd.concat(
            [(high - low).abs(), (high - prev_c).abs(), (low - prev_c).abs()],
            axis=1,
        ).max(axis=1)
        atr = tr.ewm(alpha=1.0 / c.atr_period, adjust=False, min_periods=c.atr_period).mean()
        out["atr"] = atr

    atr_pct = np.where(close > 0, (atr / close) * 100.0, np.nan)
    out["regime_vol_pct"] = _causal_percentile_rank(
        pd.Series(atr_pct, index=out.index),
        window=c.percentile_window,
        min_periods=c.min_percentile_periods,
    )

    # 3. Bollinger Band genislik yuzdeligi + Squeeze
    bb_mid = close.rolling(c.bb_period, min_periods=c.bb_period).mean()
    bb_sd = close.rolling(c.bb_period, min_periods=c.bb_period).std(ddof=0)
    bb_width = np.where(bb_mid > 0, (2.0 * c.bb_std * bb_sd) / bb_mid, np.nan)
    out["regime_bb_width_pct"] = _causal_percentile_rank(
        pd.Series(bb_width, index=out.index),
        window=c.percentile_window,
        min_periods=c.min_percentile_periods,
    )
    out["regime_squeeze"] = out["regime_bb_width_pct"].le(c.squeeze_bb_pct).fillna(False)

    # 4. EMA20/EMA50 egimi (yoksa nedensel hesapla)
    ema20 = out["ema_20"].astype(float) if "ema_20" in out.columns else close.ewm(span=20, adjust=False).mean()
    ema50 = out["ema_50"].astype(float) if "ema_50" in out.columns else close.ewm(span=50, adjust=False).mean()
    out["regime_slope"] = np.where(ema50 > 0, (ema20 - ema50) / ema50, 0.0)

    return out


class HysteresisRegimeClassifier:
    """Testere (whipsaw) onleyici histerezisli rejim durum makinesi."""

    def __init__(self, cfg: HysteresisConfig | None = None) -> None:
        self.cfg = cfg or HysteresisConfig()
        self.current_regime: RegimeLabel = "UNKNOWN"
        self.prev_regime: RegimeLabel = "UNKNOWN"
        self.bars_in_regime: int = 0
        self._pending_regime: RegimeLabel | None = None
        self._pending_count: int = 0

    def _raw_candidate(
        self,
        *,
        adx: float | None,
        er: float | None,
        vol_pct: float | None,
        slope: float | None,
    ) -> RegimeLabel:
        c = self.cfg

        # 1. Yuksek volatilite soku (giris hizli, cikis histerezisli)
        if vol_pct is not None:
            if vol_pct >= c.shock_enter_vol_pct:
                return "HIGH_VOL_SHOCK"
            if self.current_regime == "HIGH_VOL_SHOCK" and vol_pct > c.shock_exit_vol_pct:
                return "HIGH_VOL_SHOCK"

        if slope is None or (adx is None and er is None):
            return "UNKNOWN"

        dir_label: RegimeLabel = "TRENDING_UP" if slope >= 0 else "TRENDING_DOWN"
        enter_trend = (adx is not None and adx >= c.trend_enter_adx) or (er is not None and er >= c.trend_enter_er)
        exit_trend = (adx is None or adx < c.trend_exit_adx) and (er is None or er < c.trend_exit_er)

        if self.current_regime in ("TRENDING_UP", "TRENDING_DOWN"):
            if not exit_trend and dir_label == self.current_regime:
                return self.current_regime
            if enter_trend and dir_label != self.current_regime:
                return dir_label
            if exit_trend:
                return "RANGING"
            return self.current_regime

        if enter_trend:
            return dir_label
        return "RANGING"

    def step(
        self,
        *,
        adx: float | None,
        er: float | None,
        vol_pct: float | None,
        bb_width_pct: float | None,
        slope: float | None,
        htf_slope: float | None = None,
    ) -> RegimeState:
        cand = self._raw_candidate(adx=adx, er=er, vol_pct=vol_pct, slope=slope)

        if self.current_regime == "UNKNOWN":
            self.current_regime = cand
            self.bars_in_regime = 1
            self._pending_regime = None
            self._pending_count = 0
        elif cand == self.current_regime:
            self.bars_in_regime += 1
            self._pending_regime = None
            self._pending_count = 0
        elif cand == "HIGH_VOL_SHOCK":
            # Sok korumasi aninda devreye girer (onay beklemez)
            self.prev_regime = self.current_regime
            self.current_regime = "HIGH_VOL_SHOCK"
            self.bars_in_regime = 1
            self._pending_regime = None
            self._pending_count = 0
        else:
            if self._pending_regime == cand:
                self._pending_count += 1
            else:
                self._pending_regime = cand
                self._pending_count = 1

            if self._pending_count >= self.cfg.confirm_bars:
                self.prev_regime = self.current_regime
                self.current_regime = cand
                self.bars_in_regime = 1
                self._pending_regime = None
                self._pending_count = 0
            else:
                self.bars_in_regime += 1

        squeeze_active = bb_width_pct is not None and bb_width_pct <= self.cfg.squeeze_bb_pct
        metric_main = adx if adx is not None else er

        return RegimeState(
            regime_label=self.current_regime,
            prev_regime_label=self.prev_regime,
            bars_in_regime=self.bars_in_regime,
            adx_or_er=round(metric_main, 4) if metric_main is not None else None,
            vol_pct=round(vol_pct, 2) if vol_pct is not None else None,
            bb_width_pct=round(bb_width_pct, 2) if bb_width_pct is not None else None,
            htf_slope=round(htf_slope if htf_slope is not None else (slope or 0.0), 6),
            squeeze_active=squeeze_active,
        )


def classify_regime_series(
    df: pd.DataFrame,
    cfg: HysteresisConfig | None = None,
    htf_slope: float | None = None,
) -> pd.DataFrame:
    """Tum DataFrame uzerinden nedensel histerezis rejim serisi uretir."""
    feat = compute_causal_regime_features(df, cfg=cfg)
    clf = HysteresisRegimeClassifier(cfg=cfg)

    labels: list[str] = []
    prev_labels: list[str] = []
    bars_in: list[int] = []
    squeezes: list[bool] = []

    has_adx = "adx" in feat.columns
    for idx in range(len(feat)):
        row = feat.iloc[idx]
        st = clf.step(
            adx=_safe_float(row["adx"]) if has_adx else None,
            er=_safe_float(row["regime_er"]),
            vol_pct=_safe_float(row["regime_vol_pct"]),
            bb_width_pct=_safe_float(row["regime_bb_width_pct"]),
            slope=_safe_float(row["regime_slope"]),
            htf_slope=htf_slope,
        )
        labels.append(st.regime_label)
        prev_labels.append(st.prev_regime_label)
        bars_in.append(st.bars_in_regime)
        squeezes.append(st.squeeze_active)

    feat["hyst_regime"] = labels
    feat["hyst_prev_regime"] = prev_labels
    feat["hyst_bars_in_regime"] = bars_in
    feat["hyst_squeeze_active"] = squeezes
    return feat


def classify_latest_regime(
    df: pd.DataFrame,
    cfg: HysteresisConfig | None = None,
    htf_slope: float | None = None,
    tail_bars: int = 240,
) -> RegimeState:
    """Canli dongude son tail_bars mum uzerinden guncel histerezis rejimini dondurur (A24 dostu)."""
    if df.empty:
        return RegimeState("UNKNOWN", "UNKNOWN", 0, None, None, None, htf_slope, False)
    sub = df.tail(tail_bars).copy()
    res = classify_regime_series(sub, cfg=cfg, htf_slope=htf_slope)
    last = res.iloc[-1]
    adx_val = _safe_float(last["adx"]) if "adx" in res.columns else None
    er_val = _safe_float(last["regime_er"])
    return RegimeState(
        regime_label=str(last["hyst_regime"]),  # type: ignore[arg-type]
        prev_regime_label=str(last["hyst_prev_regime"]),  # type: ignore[arg-type]
        bars_in_regime=int(last["hyst_bars_in_regime"]),
        adx_or_er=round(adx_val if adx_val is not None else (er_val or 0.0), 4),
        vol_pct=_safe_float(last["regime_vol_pct"]),
        bb_width_pct=_safe_float(last["regime_bb_width_pct"]),
        htf_slope=round(htf_slope if htf_slope is not None else (_safe_float(last["regime_slope"]) or 0.0), 6),
        squeeze_active=bool(last["hyst_squeeze_active"]),
    )
