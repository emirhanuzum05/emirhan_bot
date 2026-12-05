"""Volatilite indikatörleri: True Range, ATR, ATR yüzdesi ve Bollinger Bands."""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.indicators._math import validate_period, wilders_rma


def calculate_true_range(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
) -> pd.Series:
    """Gerçek Aralık (True Range) serisini hesaplar.

    İlk mumda önceki kapanış olmadığı için TR_0 = high_0 - low_0 alınır.
    """
    prev_close = close.shift(1)
    hl = high - low
    hc = (high - prev_close).abs()
    lc = (low - prev_close).abs()

    tr = pd.concat([hl, hc, lc], axis=1).max(axis=1, skipna=True)
    return tr.astype(float)


def calculate_atr(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """Wilder RMA tabanlı Ortalama Gerçek Aralık (ATR) hesaplar."""
    validate_period(period, name="period", min_value=1)
    tr = calculate_true_range(high=high, low=low, close=close)
    return wilders_rma(tr, period=period)


def calculate_atr_pct(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """ATR değerini kapanış fiyatına oranlayarak yüzde (%) cinsinden volatilite üretir.

    Farklı fiyat seviyelerindeki varlıkları (ör. BTC 60.000$ vs Brent 90$)
    aynı ölçekte karşılaştırmak için kullanılır.
    """
    atr = calculate_atr(high=high, low=low, close=close, period=period)
    close_vals = close.to_numpy(dtype=float)
    atr_vals = atr.to_numpy(dtype=float)

    with np.errstate(divide="ignore", invalid="ignore"):
        pct = np.where(close_vals > 0.0, (atr_vals / close_vals) * 100.0, np.nan)

    return pd.Series(pct, index=close.index, dtype=float)


def calculate_bollinger_bands(
    close: pd.Series,
    period: int = 20,
    std_multiplier: float = 2.0,
) -> pd.DataFrame:
    """Bollinger Bantlarını hesaplar (TradingView/TA-Lib uyumlu ddof=0 standart sapma).

    Dönen sütunlar:
        - bb_middle: Orta bant (SMA)
        - bb_upper: Üst bant
        - bb_lower: Alt bant
        - bb_bandwidth_pct: Bant genişliği ((üst - alt) / orta * 100)
        - bb_percent_b: Fiyatın bant içindeki konumu (0=alt, 1=üst)
    """
    validate_period(period, name="period", min_value=2)
    if std_multiplier <= 0.0:
        raise ValueError("std_multiplier pozitif olmalıdır.")

    middle = close.rolling(window=period, min_periods=period).mean()
    # TradingView ve TA-Lib popülasyon standart sapması (ddof=0) kullanır
    std = close.rolling(window=period, min_periods=period).std(ddof=0)

    upper = middle + (std_multiplier * std)
    lower = middle - (std_multiplier * std)

    band_width = upper - lower
    with np.errstate(divide="ignore", invalid="ignore"):
        bandwidth_pct = np.where(
            middle.to_numpy(dtype=float) > 0.0,
            (band_width.to_numpy(dtype=float) / middle.to_numpy(dtype=float)) * 100.0,
            np.nan,
        )
        percent_b = np.where(
            band_width.to_numpy(dtype=float) > 0.0,
            (close.to_numpy(dtype=float) - lower.to_numpy(dtype=float))
            / band_width.to_numpy(dtype=float),
            np.nan,
        )

    return pd.DataFrame(
        {
            "bb_middle": middle.astype(float),
            "bb_upper": upper.astype(float),
            "bb_lower": lower.astype(float),
            "bb_bandwidth_pct": pd.Series(bandwidth_pct, index=close.index, dtype=float),
            "bb_percent_b": pd.Series(percent_b, index=close.index, dtype=float),
        },
        index=close.index,
    )