"""Trend indikatörleri: EMA, ADX (+DI / -DI) ve Supertrend."""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.indicators._math import ema_sma_seeded, validate_period, wilders_rma
from src.indicators.volatility import calculate_atr, calculate_true_range


def calculate_ema(close: pd.Series, period: int) -> pd.Series:
    """Kapanış serisi için SMA başlangıçlı EMA hesaplar."""
    return ema_sma_seeded(close, period=period)


def calculate_adx(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.DataFrame:
    """Wilder'ın Ortalama Yön Endeksini (ADX) ve yön çizgilerini (+DI, -DI) hesaplar.

    Yorumlama notu:
        - ADX < 20: zayıf trend / yatay piyasa
        - ADX >= 25: belirgin trend (+DI > -DI yükseliş, -DI > +DI düşüş)
    """
    validate_period(period, name="period", min_value=2)

    up_move = high.diff()
    down_move = -low.diff()

    plus_dm_vals = np.where(
        (up_move > down_move) & (up_move > 0.0),
        up_move.fillna(0.0),
        0.0,
    )
    minus_dm_vals = np.where(
        (down_move > up_move) & (down_move > 0.0),
        down_move.fillna(0.0),
        0.0,
    )

    plus_dm = pd.Series(plus_dm_vals, index=high.index, dtype=float)
    minus_dm = pd.Series(minus_dm_vals, index=high.index, dtype=float)

    tr = calculate_true_range(high=high, low=low, close=close)

    atr_smooth = wilders_rma(tr, period=period)
    plus_dm_smooth = wilders_rma(plus_dm, period=period)
    minus_dm_smooth = wilders_rma(minus_dm, period=period)

    atr_arr = atr_smooth.to_numpy(dtype=float)
    p_arr = plus_dm_smooth.to_numpy(dtype=float)
    m_arr = minus_dm_smooth.to_numpy(dtype=float)

    plus_di_arr = np.full(len(high), np.nan, dtype=float)
    minus_di_arr = np.full(len(high), np.nan, dtype=float)
    dx_arr = np.full(len(high), np.nan, dtype=float)

    valid_atr = np.isfinite(atr_arr)
    nonzero_atr = valid_atr & (atr_arr > 0.0)
    zero_atr = valid_atr & (atr_arr == 0.0)

    plus_di_arr[nonzero_atr] = 100.0 * (p_arr[nonzero_atr] / atr_arr[nonzero_atr])
    minus_di_arr[nonzero_atr] = 100.0 * (m_arr[nonzero_atr] / atr_arr[nonzero_atr])
    # Tamamen yatay piyasada (ATR=0) bölme hatası yerine 0.0 atanır
    plus_di_arr[zero_atr] = 0.0
    minus_di_arr[zero_atr] = 0.0

    di_sum = plus_di_arr + minus_di_arr
    valid_di = np.isfinite(di_sum)
    nonzero_sum = valid_di & (di_sum > 0.0)
    zero_sum = valid_di & (di_sum == 0.0)

    dx_arr[nonzero_sum] = (
        100.0
        * np.abs(plus_di_arr[nonzero_sum] - minus_di_arr[nonzero_sum])
        / di_sum[nonzero_sum]
    )
    dx_arr[zero_sum] = 0.0

    dx_series = pd.Series(dx_arr, index=high.index, dtype=float)
    adx_series = wilders_rma(dx_series, period=period)

    return pd.DataFrame(
        {
            "adx": adx_series,
            "plus_di": pd.Series(plus_di_arr, index=high.index, dtype=float),
            "minus_di": pd.Series(minus_di_arr, index=high.index, dtype=float),
        },
        index=high.index,
    )


def calculate_supertrend(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 10,
    multiplier: float = 3.0,
) -> pd.DataFrame:
    """ATR tabanlı Supertrend indikatörünü hesaplar.

    Dönen sütunlar:
        - supertrend: Aktif takip çizgisi (yükselişte alt bant, düşüşte üst bant)
        - supertrend_direction: +1 (yükseliş / bullish), -1 (düşüş / bearish)
        - supertrend_upper: Güncellenen üst bant
        - supertrend_lower: Güncellenen alt bant
    """
    validate_period(period, name="period", min_value=2)
    if multiplier <= 0.0:
        raise ValueError("multiplier pozitif olmalıdır.")

    n = len(close)
    atr = calculate_atr(high=high, low=low, close=close, period=period).to_numpy(dtype=float)
    hl2 = ((high + low) / 2.0).to_numpy(dtype=float)
    close_arr = close.to_numpy(dtype=float)

    basic_upper = hl2 + (multiplier * atr)
    basic_lower = hl2 - (multiplier * atr)

    final_upper = np.full(n, np.nan, dtype=float)
    final_lower = np.full(n, np.nan, dtype=float)
    direction = np.full(n, np.nan, dtype=float)
    supertrend = np.full(n, np.nan, dtype=float)

    valid_indices = np.flatnonzero(np.isfinite(atr))
    if len(valid_indices) == 0:
        return pd.DataFrame(
            {
                "supertrend": supertrend,
                "supertrend_direction": direction,
                "supertrend_upper": final_upper,
                "supertrend_lower": final_lower,
            },
            index=close.index,
        )

    first_idx = int(valid_indices[0])
    final_upper[first_idx] = basic_upper[first_idx]
    final_lower[first_idx] = basic_lower[first_idx]

    # Başlangıç yönü: kapanış mum ortasının üstündeyse yükseliş (+1), altındaysa düşüş (-1)
    if close_arr[first_idx] >= hl2[first_idx]:
        direction[first_idx] = 1.0
        supertrend[first_idx] = final_lower[first_idx]
    else:
        direction[first_idx] = -1.0
        supertrend[first_idx] = final_upper[first_idx]

    for i in range(first_idx + 1, n):
        if not np.isfinite(atr[i]):
            continue

        # Üst bant yalnızca aşağı çekilir (veya önceki kapanış üst bandı kırdıysa sıfırlanır)
        if basic_upper[i] < final_upper[i - 1] or close_arr[i - 1] > final_upper[i - 1]:
            final_upper[i] = basic_upper[i]
        else:
            final_upper[i] = final_upper[i - 1]

        # Alt bant yalnızca yukarı çekilir (veya önceki kapanış alt bandı kırdıysa sıfırlanır)
        if basic_lower[i] > final_lower[i - 1] or close_arr[i - 1] < final_lower[i - 1]:
            final_lower[i] = basic_lower[i]
        else:
            final_lower[i] = final_lower[i - 1]

        # Yön geçiş kuralları
        prev_dir = direction[i - 1]
        if prev_dir == 1.0:
            if close_arr[i] < final_lower[i]:
                direction[i] = -1.0
            else:
                direction[i] = 1.0
        else:
            if close_arr[i] > final_upper[i]:
                direction[i] = 1.0
            else:
                direction[i] = -1.0

        supertrend[i] = final_lower[i] if direction[i] == 1.0 else final_upper[i]

    return pd.DataFrame(
        {
            "supertrend": supertrend,
            "supertrend_direction": direction,
            "supertrend_upper": final_upper,
            "supertrend_lower": final_lower,
        },
        index=close.index,
    )