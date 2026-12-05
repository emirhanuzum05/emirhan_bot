"""Piyasa rejimi sınıflandırma (TREND_UP/DOWN, RANGING, HIGH_VOLATILITY) testleri."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from src.core.config import IndicatorParams, RegimeParams
from src.core.time_utils import utc_to_ms
from src.indicators.pipeline import compute_ohlcv_indicators
from src.strategy.regime import (
    REGIME_OUTPUT_COLUMNS,
    MarketRegime,
    classify_market_regime,
)


def _default_indicator_params() -> IndicatorParams:
    return IndicatorParams(
        ema_periods=[20, 50, 200],
        adx_period=14,
        supertrend_period=10,
        supertrend_multiplier=3.0,
        rsi_period=14,
        macd_fast=12,
        macd_slow=26,
        macd_signal=9,
        stoch_rsi_period=14,
        atr_period=14,
        bollinger_period=20,
        bollinger_std=2.0,
        volume_ma_period=20,
    )


def _build_ohlcv(
    closes: np.ndarray,
    range_pct: np.ndarray | float = 0.008,
) -> pd.DataFrame:
    """Verilen kapanış serisi ve mum genişliği yüzdesiyle geçerli OHLCV üretir."""
    n = len(closes)
    start = datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc)
    if isinstance(range_pct, (int, float)):
        r_arr = np.full(n, float(range_pct), dtype=float)
    else:
        r_arr = np.asarray(range_pct, dtype=float)

    opens = np.concatenate([[closes[0]], closes[:-1]])
    highs = np.maximum(opens, closes) * (1.0 + r_arr)
    lows = np.minimum(opens, closes) * (1.0 - r_arr)
    volumes = np.full(n, 500.0, dtype=float)

    times = [start + timedelta(hours=i) for i in range(n)]
    open_ms = [utc_to_ms(dt) for dt in times]
    close_ms = [ms + 3600 * 1000 - 1 for ms in open_ms]

    return pd.DataFrame(
        {
            "open_time_ms": open_ms,
            "open_time": times,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": volumes,
            "close_time_ms": close_ms,
        }
    )


def test_regime_detects_strong_uptrend() -> None:
    """İstikrarlı geometrik yükselişte rejim TREND_UP olmalıdır."""
    closes = 100.0 * (1.008 ** np.arange(140))
    df = compute_ohlcv_indicators(_build_ohlcv(closes, range_pct=0.005), _default_indicator_params())

    res = classify_market_regime(df, params=RegimeParams())

    assert res["regime"].iloc[-1] == MarketRegime.TREND_UP.value
    assert float(res["regime_strength"].iloc[-1]) > 70.0


def test_regime_detects_strong_downtrend() -> None:
    """İstikrarlı geometrik düşüşte (sabit yüzde volatiliteyle) rejim TREND_DOWN olmalıdır."""
    closes = 200.0 * (0.992 ** np.arange(140))
    df = compute_ohlcv_indicators(_build_ohlcv(closes, range_pct=0.005), _default_indicator_params())

    res = classify_market_regime(df, params=RegimeParams())

    assert res["regime"].iloc[-1] == MarketRegime.TREND_DOWN.value
    assert float(res["regime_strength"].iloc[-1]) > 70.0


def test_regime_detects_ranging_market() -> None:
    """Dar bantta salınan yatay piyasada rejim RANGING olmalıdır."""
    idx = np.arange(140)
    closes = 100.0 + 1.5 * np.sin(idx * 0.9)
    df = compute_ohlcv_indicators(_build_ohlcv(closes, range_pct=0.004), _default_indicator_params())

    res = classify_market_regime(df, params=RegimeParams())

    assert res["regime"].iloc[-1] == MarketRegime.RANGING.value


def test_regime_detects_high_volatility_spike() -> None:
    """Sakin piyasa sonrası gelen ani sert volatilite şoku HIGH_VOLATILITY olarak işaretlenmelidir."""
    n = 110
    closes = np.full(n, 100.0, dtype=float)
    ranges = np.full(n, 0.003, dtype=float)

    # Son 5 mumda volatiliteyi 15 katına çıkaran ani şok
    closes[-5:] = [106.0, 94.0, 108.0, 92.0, 107.0]
    ranges[-5:] = 0.05

    df = compute_ohlcv_indicators(_build_ohlcv(closes, range_pct=ranges), _default_indicator_params())
    res = classify_market_regime(df, params=RegimeParams())

    assert res["regime"].iloc[-1] == MarketRegime.HIGH_VOLATILITY.value
    assert float(res["atr_vol_ratio"].iloc[-1]) >= 2.0


def test_regime_detects_volatility_squeeze() -> None:
    """Geniş dalgalanma sonrası belirgin daralma geldiğinde is_squeeze=True olmalıdır."""
    idx = np.arange(130)
    wide = 100.0 + 6.0 * np.sin(idx[:95] * 0.6)
    tight = 100.0 + 0.15 * np.sin(idx[95:] * 0.6)
    closes = np.concatenate([wide, tight])

    ranges = np.concatenate([np.full(95, 0.015), np.full(35, 0.001)])
    df = compute_ohlcv_indicators(_build_ohlcv(closes, range_pct=ranges), _default_indicator_params())
    res = classify_market_regime(df, params=RegimeParams())

    assert bool(res["is_squeeze"].iloc[-1]) is True


def test_regime_has_zero_lookahead_bias() -> None:
    """KRİTİK TEST: Gelecek mumlardaki aşırı şok geçmiş rejim sınıflandırmasını değiştirmemelidir."""
    rng = np.random.default_rng(77)
    closes = 100.0 * np.exp(np.cumsum(rng.normal(0.0005, 0.012, size=180)))
    raw_df = _build_ohlcv(closes, range_pct=0.008)

    shocked_raw = raw_df.copy()
    shocked_raw.loc[140:, ["open", "high", "low", "close"]] *= 4.0

    ind_params = _default_indicator_params()
    reg_params = RegimeParams()

    cut_res = classify_market_regime(
        compute_ohlcv_indicators(raw_df.iloc[:140], ind_params), params=reg_params
    )
    shocked_res = classify_market_regime(
        compute_ohlcv_indicators(shocked_raw, ind_params), params=reg_params
    )

    row_cut = cut_res.iloc[139]
    row_shocked = shocked_res.iloc[139]

    assert row_cut["regime"] == row_shocked["regime"]
    assert bool(row_cut["is_squeeze"]) == bool(row_shocked["is_squeeze"])
    for col in ["regime_strength", "atr_vol_ratio", "bb_vol_ratio"]:
        assert np.isclose(float(row_cut[col]), float(row_shocked[col]), equal_nan=True)


def test_regime_handles_empty_and_warmup_data() -> None:
    """Boş veya indikatör ısınma aşamasındaki seride çökmeden UNKNOWN döndürmelidir."""
    empty_cols = [
        "close", "ema_20", "ema_50", "adx", "plus_di",
        "minus_di", "supertrend_direction", "atr_pct", "bb_bandwidth_pct",
    ]
    empty_res = classify_market_regime(pd.DataFrame(columns=empty_cols))
    assert empty_res.empty
    for col in REGIME_OUTPUT_COLUMNS:
        assert col in empty_res.columns

    short_closes = np.linspace(100.0, 105.0, 15)
    short_ind = compute_ohlcv_indicators(_build_ohlcv(short_closes), _default_indicator_params())
    short_res = classify_market_regime(short_ind)
    assert (short_res["regime"] == MarketRegime.UNKNOWN.value).all()