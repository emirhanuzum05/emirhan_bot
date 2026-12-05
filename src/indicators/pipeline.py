"""Tüm OHLCV indikatörlerini strategy.yaml parametreleriyle tek seferde hesaplayan boru hattı.

Girdi DataFrame'ini asla yerinde değiştirmez (mutate etmez); kopya üzerinde çalışıp
yeni bir DataFrame döndürür.
"""

from __future__ import annotations

import pandas as pd

from src.core.config import IndicatorParams
from src.indicators.derivatives import align_derivatives_to_ohlcv
from src.indicators.momentum import (
    calculate_macd,
    calculate_rsi,
    calculate_stoch_rsi,
)
from src.indicators.trend import (
    calculate_adx,
    calculate_ema,
    calculate_supertrend,
)
from src.indicators.volatility import (
    calculate_atr,
    calculate_atr_pct,
    calculate_bollinger_bands,
)
from src.indicators.volume import (
    calculate_obv,
    calculate_relative_volume,
    calculate_vwap,
)

REQUIRED_OHLCV_COLUMNS = {"open_time", "open", "high", "low", "close", "volume"}


def compute_ohlcv_indicators(
    df: pd.DataFrame,
    params: IndicatorParams,
    funding_df: pd.DataFrame | None = None,
    derivatives_df: pd.DataFrame | None = None,
    include_derivatives: bool = False,
) -> pd.DataFrame:
    """OHLCV verisi üzerine trend, momentum, volatilite, hacim ve (varsa) türev indikatörlerini ekler.

    Args:
        df: Kapanmış OHLCV mumlarını içeren DataFrame.
        params: config/strategy.yaml'dan gelen doğrulanmış indikatör parametreleri.
        funding_df: Opsiyonel funding rate geçmişi (kripto için).
        derivatives_df: Opsiyonel OI ve Long/Short geçmişi (kripto için).
        include_derivatives: True ise türev sütunları da sonuç tablosuna hizalanır.

    Returns:
        Orijinal sütunlar + tüm indikatör sütunlarını içeren yeni DataFrame.
    """
    missing = REQUIRED_OHLCV_COLUMNS - set(df.columns)
    if missing:
        raise ValueError(
            f"OHLCV DataFrame'inde eksik sütun(lar) var: {', '.join(sorted(missing))}"
        )

    out = df.copy()
    if out.empty:
        return out

    high = out["high"]
    low = out["low"]
    close = out["close"]
    volume = out["volume"]

    # 1. Trend indikatörleri
    for period in params.ema_periods:
        out[f"ema_{period}"] = calculate_ema(close, period=period)

    adx_df = calculate_adx(high=high, low=low, close=close, period=params.adx_period)
    out = pd.concat([out, adx_df], axis=1)

    st_df = calculate_supertrend(
        high=high,
        low=low,
        close=close,
        period=params.supertrend_period,
        multiplier=params.supertrend_multiplier,
    )
    out = pd.concat([out, st_df], axis=1)

    # 2. Momentum indikatörleri
    out["rsi"] = calculate_rsi(close, period=params.rsi_period)

    macd_df = calculate_macd(
        close,
        fast_period=params.macd_fast,
        slow_period=params.macd_slow,
        signal_period=params.macd_signal,
    )
    out = pd.concat([out, macd_df], axis=1)

    stoch_df = calculate_stoch_rsi(
        close,
        rsi_period=params.rsi_period,
        stoch_period=params.stoch_rsi_period,
    )
    out = pd.concat([out, stoch_df], axis=1)

    # 3. Volatilite indikatörleri
    out["atr"] = calculate_atr(high=high, low=low, close=close, period=params.atr_period)
    out["atr_pct"] = calculate_atr_pct(
        high=high, low=low, close=close, period=params.atr_period
    )

    bb_df = calculate_bollinger_bands(
        close,
        period=params.bollinger_period,
        std_multiplier=params.bollinger_std,
    )
    out = pd.concat([out, bb_df], axis=1)

    # 4. Hacim indikatörleri
    out["vwap"] = calculate_vwap(
        high=high,
        low=low,
        close=close,
        volume=volume,
        open_time=out["open_time"],
        anchor="D",
    )
    out["obv"] = calculate_obv(close=close, volume=volume)
    out["rel_volume"] = calculate_relative_volume(
        volume=volume, period=params.volume_ma_period
    )

    # 5. Kripto türev indikatörleri (opsiyonel; emtiada güvenli şekilde NaN üretir)
    if include_derivatives:
        deriv_features = align_derivatives_to_ohlcv(
            ohlcv_df=out,
            funding_df=funding_df,
            derivatives_df=derivatives_df,
        )
        out = pd.concat([out, deriv_features], axis=1)

    return out