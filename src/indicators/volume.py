"""Hacim indikatörleri: Günlük UTC VWAP, OBV ve göreli hacim (Relative Volume)."""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.indicators._math import validate_period


def calculate_vwap(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    volume: pd.Series,
    open_time: pd.Series,
    anchor: str | None = "D",
) -> pd.Series:
    """Hacim Ağırlıklı Ortalama Fiyat (VWAP) hesaplar.

    Args:
        high: Yüksek fiyat serisi.
        low: Düşük fiyat serisi.
        close: Kapanış fiyat serisi.
        volume: Hacim serisi.
        open_time: UTC zaman damgası serisi.
        anchor: Sıfırlama periyodu ('D' = her UTC gün başı 00:00'da sıfırlar,
                None = seri başından itibaren kümülatif).

    Returns:
        Look-ahead bias içermeyen VWAP serisi.
    """
    typical_price = (high.astype(float) + low.astype(float) + close.astype(float)) / 3.0
    vol = volume.astype(float)
    tp_vol = typical_price * vol

    if anchor is None:
        cum_tp_vol = tp_vol.cumsum()
        cum_vol = vol.cumsum()
    else:
        utc_times = pd.to_datetime(open_time, utc=True)
        group_key = utc_times.dt.floor(anchor)
        cum_tp_vol = tp_vol.groupby(group_key).cumsum()
        cum_vol = vol.groupby(group_key).cumsum()

    cum_vol_arr = cum_vol.to_numpy(dtype=float)
    cum_tp_vol_arr = cum_tp_vol.to_numpy(dtype=float)

    with np.errstate(divide="ignore", invalid="ignore"):
        vwap_arr = np.where(cum_vol_arr > 0.0, cum_tp_vol_arr / cum_vol_arr, np.nan)

    return pd.Series(vwap_arr, index=close.index, dtype=float)


def calculate_obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    """Denge Hacmi (On-Balance Volume - OBV) hesaplar.

    Kapanış yükselirse hacim eklenir, düşerse çıkarılır, eşitse değişmez.
    Başlangıç değeri 0.0 alınır (TradingView standardı).
    """
    if close.empty:
        return pd.Series(dtype=float, index=close.index)

    price_diff = close.astype(float).diff()
    direction = np.sign(price_diff.fillna(0.0).to_numpy(dtype=float))
    signed_vol = direction * volume.astype(float).to_numpy(dtype=float)
    signed_vol[0] = 0.0

    obv = np.cumsum(signed_vol)
    return pd.Series(obv, index=close.index, dtype=float)


def calculate_relative_volume(volume: pd.Series, period: int = 20) -> pd.Series:
    """Göreli hacim (mevcut hacim / son N mum ortalama hacmi) hesaplar.

    1.0 = ortalama hacim, >1.5 = ortalamanın belirgin üzerinde hacim artışı.
    """
    validate_period(period, name="period", min_value=2)

    vol = volume.astype(float)
    vol_ma = vol.rolling(window=period, min_periods=period).mean()

    vol_arr = vol.to_numpy(dtype=float)
    ma_arr = vol_ma.to_numpy(dtype=float)

    with np.errstate(divide="ignore", invalid="ignore"):
        rel_vol = np.where(ma_arr > 0.0, vol_arr / ma_arr, np.nan)

    return pd.Series(rel_vol, index=volume.index, dtype=float)