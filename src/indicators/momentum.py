"""Momentum indikatörleri: RSI, MACD ve Stochastic RSI."""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.indicators._math import ema_sma_seeded, validate_period, wilders_rma


def calculate_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder (1978) referans formülüne uygun Göreli Güç Endeksi (RSI) hesaplar.

    Kenar durumları:
        - Ortalama kayıp = 0 ve ortalama kazanç > 0 -> RSI = 100.0
        - Ortalama kazanç = 0 ve ortalama kayıp > 0 -> RSI = 0.0
        - İkisi de 0 (tamamen yatay fiyat) -> RSI = 50.0
    """
    validate_period(period, name="period", min_value=2)

    delta = close.diff()
    # İlk indeksin (delta[0]) NaN olarak kalması Wilder başlangıcı için önemlidir
    gain = delta.where(delta > 0.0, 0.0).where(delta.notna(), np.nan)
    loss = (-delta).where(delta < 0.0, 0.0).where(delta.notna(), np.nan)

    avg_gain = wilders_rma(gain, period=period).to_numpy(dtype=float)
    avg_loss = wilders_rma(loss, period=period).to_numpy(dtype=float)

    rsi = np.full(len(close), np.nan, dtype=float)
    valid = np.isfinite(avg_gain) & np.isfinite(avg_loss)

    both_zero = valid & (avg_gain == 0.0) & (avg_loss == 0.0)
    only_gain = valid & (avg_loss == 0.0) & (avg_gain > 0.0)
    only_loss = valid & (avg_gain == 0.0) & (avg_loss > 0.0)
    normal = valid & (avg_gain > 0.0) & (avg_loss > 0.0)

    rsi[both_zero] = 50.0
    rsi[only_gain] = 100.0
    rsi[only_loss] = 0.0

    rs = avg_gain[normal] / avg_loss[normal]
    rsi[normal] = 100.0 - (100.0 / (1.0 + rs))

    return pd.Series(rsi, index=close.index, dtype=float)


def calculate_macd(
    close: pd.Series,
    fast_period: int = 12,
    slow_period: int = 26,
    signal_period: int = 9,
) -> pd.DataFrame:
    """MACD çizgisi, sinyal çizgisi ve histogramını hesaplar."""
    validate_period(fast_period, name="fast_period", min_value=2)
    validate_period(slow_period, name="slow_period", min_value=3)
    validate_period(signal_period, name="signal_period", min_value=2)

    if fast_period >= slow_period:
        raise ValueError("fast_period değeri slow_period değerinden küçük olmalıdır.")

    fast_ema = ema_sma_seeded(close, period=fast_period)
    slow_ema = ema_sma_seeded(close, period=slow_period)

    macd_line = fast_ema - slow_ema
    signal_line = ema_sma_seeded(macd_line, period=signal_period)
    histogram = macd_line - signal_line

    return pd.DataFrame(
        {
            "macd": macd_line,
            "macd_signal": signal_line,
            "macd_hist": histogram,
        },
        index=close.index,
    )


def calculate_stoch_rsi(
    close: pd.Series,
    rsi_period: int = 14,
    stoch_period: int = 14,
    k_smooth: int = 3,
    d_smooth: int = 3,
) -> pd.DataFrame:
    """0-100 ölçeğinde Stochastic RSI (%K ve %D) hesaplar.

    RSI'ın son 'stoch_period' içindeki en düşük ve en yüksek değerine göre
    konumunu ölçer ve SMA ile yumuşatır.
    """
    validate_period(rsi_period, name="rsi_period", min_value=2)
    validate_period(stoch_period, name="stoch_period", min_value=2)
    validate_period(k_smooth, name="k_smooth", min_value=1)
    validate_period(d_smooth, name="d_smooth", min_value=1)

    rsi = calculate_rsi(close, period=rsi_period)
    rsi_low = rsi.rolling(window=stoch_period, min_periods=stoch_period).min()
    rsi_high = rsi.rolling(window=stoch_period, min_periods=stoch_period).max()

    denom = (rsi_high - rsi_low).to_numpy(dtype=float)
    num = (rsi - rsi_low).to_numpy(dtype=float)

    raw_stoch = np.full(len(close), np.nan, dtype=float)
    valid = np.isfinite(denom) & np.isfinite(num)
    nonzero = valid & (denom > 0.0)
    flat = valid & (denom == 0.0)

    raw_stoch[nonzero] = (num[nonzero] / denom[nonzero]) * 100.0
    # RSI pencere boyunca tamamen sabitse nötr 50.0 atanır (sıfıra bölme önlenir)
    raw_stoch[flat] = 50.0

    raw_series = pd.Series(raw_stoch, index=close.index, dtype=float)
    stoch_k = raw_series.rolling(window=k_smooth, min_periods=k_smooth).mean()
    stoch_d = stoch_k.rolling(window=d_smooth, min_periods=d_smooth).mean()

    return pd.DataFrame(
        {
            "stoch_rsi_k": stoch_k,
            "stoch_rsi_d": stoch_d,
        },
        index=close.index,
    )