"""İndikatörler arasında ortak kullanılan temel yumuşatma (smoothing) fonksiyonları.

Neden kendi EMA ve Wilder RMA fonksiyonlarımızı yazdık?
- TradingView ve TA-Lib, ilk periyot değerini o pencerenin basit ortalamasıyla (SMA)
  başlatır ve öncesini NaN bırakır.
- Pandas'ın standart ewm(adjust=False) metodu ise 0. indeksten tek veriyle başlar ve
  ilk mumlarda referans değerlerden sapar.
- Bu modül sayesinde tüm indikatörler (EMA, RSI, ATR, ADX) referans değerlerle
  birebir örtüşür ve geçmişe dönük tutarlılık (determinizm) korunur.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def validate_period(period: int, name: str = "period", min_value: int = 1) -> None:
    """Periyot parametresinin geçerli bir tam sayı olduğunu doğrular."""
    if not isinstance(period, int) or period < min_value:
        raise ValueError(f"{name} en az {min_value} olan bir tam sayı olmalıdır (gelen: {period}).")


def _find_seed_index(values: np.ndarray, period: int) -> int | None:
    """Ardışık 'period' adet sonlu (NaN/inf olmayan) değerin tamamlandığı ilk indeksi bulur."""
    n = len(values)
    if n < period:
        return None

    valid_run = 0
    for i in range(n):
        if np.isfinite(values[i]):
            valid_run += 1
            if valid_run == period:
                return i
        else:
            valid_run = 0
    return None


def ema_sma_seeded(series: pd.Series, period: int) -> pd.Series:
    """İlk değerini SMA ile başlatan standart Üssel Hareketli Ortalama (EMA).

    Formül:
        alpha = 2 / (period + 1)
        EMA_t = alpha * x_t + (1 - alpha) * EMA_{t-1}
    """
    validate_period(period, name="period", min_value=1)

    values = series.to_numpy(dtype=float)
    result = np.full(len(values), np.nan, dtype=float)

    seed_idx = _find_seed_index(values, period)
    if seed_idx is None:
        return pd.Series(result, index=series.index, dtype=float)

    result[seed_idx] = float(np.mean(values[seed_idx - period + 1 : seed_idx + 1]))
    alpha = 2.0 / (period + 1.0)
    one_minus_alpha = 1.0 - alpha

    for i in range(seed_idx + 1, len(values)):
        if np.isfinite(values[i]) and np.isfinite(result[i - 1]):
            result[i] = alpha * values[i] + one_minus_alpha * result[i - 1]
        else:
            result[i] = np.nan

    return pd.Series(result, index=series.index, dtype=float)


def wilders_rma(series: pd.Series, period: int) -> pd.Series:
    """Wilder'ın Yumuşatılmış Hareketli Ortalaması (RMA / SMMA).

    RSI, ATR ve ADX hesaplamalarının temelidir.

    Formül:
        RMA_seed = ilk 'period' değerin SMA'sı
        RMA_t    = (RMA_{t-1} * (period - 1) + x_t) / period
    """
    validate_period(period, name="period", min_value=1)

    values = series.to_numpy(dtype=float)
    result = np.full(len(values), np.nan, dtype=float)

    seed_idx = _find_seed_index(values, period)
    if seed_idx is None:
        return pd.Series(result, index=series.index, dtype=float)

    result[seed_idx] = float(np.mean(values[seed_idx - period + 1 : seed_idx + 1]))

    for i in range(seed_idx + 1, len(values)):
        if np.isfinite(values[i]) and np.isfinite(result[i - 1]):
            result[i] = (result[i - 1] * (period - 1) + values[i]) / period
        else:
            result[i] = np.nan

    return pd.Series(result, index=series.index, dtype=float)