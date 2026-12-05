"""Kripto türev indikatörleri: Funding Rate z-skoru, OI değişimi ve Long/Short oranı.

Kritik ilkeler:
1. Emtia varlıkları (Altın, Brent) veya türev geçmişi olmayan eski tarihlerde
   sistem çökmez; ilgili sütunlar temiz biçimde NaN döner (graceful degradation).
2. OHLCV mumlarıyla hizalama yapılırken yalnızca mum kapanışından ÖNCEKİ
   (direction='backward') türev verileri eşleştirilir -> SIFIR look-ahead bias.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.indicators._math import validate_period

DERIVATIVE_FEATURE_COLUMNS = [
    "funding_rate",
    "funding_zscore",
    "open_interest",
    "oi_change_pct",
    "long_short_ratio",
    "ls_ratio_zscore",
]


def calculate_funding_zscore(
    funding_rate: pd.Series,
    window: int = 30,
) -> pd.Series:
    """Funding rate serisinin kayan pencere (rolling) z-skorunu hesaplar.

    Yüksek pozitif z-skor (> +2): long tarafı aşırı kalabalık (squeeze riski).
    Derin negatif z-skor (< -2): short tarafı aşırı kalabalık.
    """
    validate_period(window, name="window", min_value=3)

    rates = funding_rate.astype(float)
    rolling_mean = rates.rolling(window=window, min_periods=window).mean()
    rolling_std = rates.rolling(window=window, min_periods=window).std(ddof=0)

    mean_arr = rolling_mean.to_numpy(dtype=float)
    std_arr = rolling_std.to_numpy(dtype=float)
    val_arr = rates.to_numpy(dtype=float)

    z = np.full(len(rates), np.nan, dtype=float)
    valid = np.isfinite(mean_arr) & np.isfinite(std_arr) & np.isfinite(val_arr)
    nonzero_std = valid & (std_arr > 0.0)
    zero_std = valid & (std_arr == 0.0)

    z[nonzero_std] = (val_arr[nonzero_std] - mean_arr[nonzero_std]) / std_arr[nonzero_std]
    z[zero_std] = 0.0

    return pd.Series(z, index=funding_rate.index, dtype=float)


def calculate_oi_change_pct(
    open_interest: pd.Series,
    periods: int = 24,
) -> pd.Series:
    """Açık pozisyonun (Open Interest) son N periyottaki yüzdesel değişimini hesaplar."""
    validate_period(periods, name="periods", min_value=1)

    oi = open_interest.astype(float)
    prev_oi = oi.shift(periods)

    oi_arr = oi.to_numpy(dtype=float)
    prev_arr = prev_oi.to_numpy(dtype=float)

    with np.errstate(divide="ignore", invalid="ignore"):
        pct = np.where(prev_arr > 0.0, ((oi_arr - prev_arr) / prev_arr) * 100.0, np.nan)

    return pd.Series(pct, index=open_interest.index, dtype=float)


def calculate_long_short_features(
    long_short_ratio: pd.Series,
    window: int = 24,
) -> pd.DataFrame:
    """Long/Short oranının hareketli ortalamasını ve z-skorunu üretir."""
    validate_period(window, name="window", min_value=3)

    ratio = long_short_ratio.astype(float)
    ratio_ma = ratio.rolling(window=window, min_periods=window).mean()
    ratio_std = ratio.rolling(window=window, min_periods=window).std(ddof=0)

    val_arr = ratio.to_numpy(dtype=float)
    ma_arr = ratio_ma.to_numpy(dtype=float)
    std_arr = ratio_std.to_numpy(dtype=float)

    z = np.full(len(ratio), np.nan, dtype=float)
    valid = np.isfinite(val_arr) & np.isfinite(ma_arr) & np.isfinite(std_arr)
    nonzero_std = valid & (std_arr > 0.0)
    zero_std = valid & (std_arr == 0.0)

    z[nonzero_std] = (val_arr[nonzero_std] - ma_arr[nonzero_std]) / std_arr[nonzero_std]
    z[zero_std] = 0.0

    return pd.DataFrame(
        {
            "long_short_ratio": ratio,
            "ls_ratio_ma": ratio_ma,
            "ls_ratio_zscore": pd.Series(z, index=long_short_ratio.index, dtype=float),
        },
        index=long_short_ratio.index,
    )


def align_derivatives_to_ohlcv(
    ohlcv_df: pd.DataFrame,
    funding_df: pd.DataFrame | None = None,
    derivatives_df: pd.DataFrame | None = None,
    funding_zscore_window: int = 30,
    oi_change_periods: int = 24,
    ls_zscore_window: int = 24,
    max_funding_age_hours: int = 12,
    max_deriv_age_hours: int = 4,
) -> pd.DataFrame:
    """Funding, Open Interest ve Long/Short verilerini OHLCV mumlarına geleceğe bakmadan hizalar.

    Her mum için karar anı mumun kapanış zamanıdır (close_time_ms). Bu nedenle
    yalnızca timestamp <= close_time_ms koşulunu sağlayan ve bayatlamamış
    (tolerance içindeki) en son türev verisi eşleştirilir.

    Returns:
        OHLCV ile aynı satır sırasına sahip türev özellikleri DataFrame'i.
    """
    result = pd.DataFrame(index=ohlcv_df.index)
    for col in DERIVATIVE_FEATURE_COLUMNS:
        result[col] = np.nan

    if ohlcv_df.empty:
        return result

    if "close_time_ms" not in ohlcv_df.columns:
        raise ValueError("ohlcv_df içinde 'close_time_ms' sütunu bulunmalıdır.")

    base_keys = pd.DataFrame(
        {
            "_orig_idx": ohlcv_df.index,
            "close_time_ms": ohlcv_df["close_time_ms"].astype("int64"),
        }
    ).sort_values("close_time_ms")

    # 1. Funding Rate eşleştirme
    if funding_df is not None and not funding_df.empty:
        f_work = (
            funding_df[["funding_time_ms", "funding_rate"]]
            .dropna(subset=["funding_time_ms", "funding_rate"])
            .drop_duplicates(subset=["funding_time_ms"])
            .sort_values("funding_time_ms")
            .copy()
        )
        if not f_work.empty:
            f_work["funding_time_ms"] = f_work["funding_time_ms"].astype("int64")
            f_work["funding_zscore"] = calculate_funding_zscore(
                f_work["funding_rate"], window=funding_zscore_window
            )
            merged_f = pd.merge_asof(
                base_keys,
                f_work,
                left_on="close_time_ms",
                right_on="funding_time_ms",
                direction="backward",
                tolerance=max_funding_age_hours * 3600 * 1000,
            ).set_index("_orig_idx")

            result["funding_rate"] = merged_f.loc[ohlcv_df.index, "funding_rate"]
            result["funding_zscore"] = merged_f.loc[ohlcv_df.index, "funding_zscore"]

    # 2. Open Interest ve Long/Short oranı eşleştirme
    if derivatives_df is not None and not derivatives_df.empty:
        d_work = (
            derivatives_df.dropna(subset=["timestamp_ms"])
            .drop_duplicates(subset=["timestamp_ms"])
            .sort_values("timestamp_ms")
            .copy()
        )
        if not d_work.empty:
            d_work["timestamp_ms"] = d_work["timestamp_ms"].astype("int64")

            if "open_interest" in d_work.columns:
                d_work["oi_change_pct"] = calculate_oi_change_pct(
                    d_work["open_interest"], periods=oi_change_periods
                )
            else:
                d_work["open_interest"] = np.nan
                d_work["oi_change_pct"] = np.nan

            if "long_short_ratio" in d_work.columns:
                ls_feats = calculate_long_short_features(
                    d_work["long_short_ratio"], window=ls_zscore_window
                )
                d_work["ls_ratio_zscore"] = ls_feats["ls_ratio_zscore"]
            else:
                d_work["long_short_ratio"] = np.nan
                d_work["ls_ratio_zscore"] = np.nan

            keep_cols = [
                "timestamp_ms",
                "open_interest",
                "oi_change_pct",
                "long_short_ratio",
                "ls_ratio_zscore",
            ]
            merged_d = pd.merge_asof(
                base_keys,
                d_work[keep_cols],
                left_on="close_time_ms",
                right_on="timestamp_ms",
                direction="backward",
                tolerance=max_deriv_age_hours * 3600 * 1000,
            ).set_index("_orig_idx")

            for col in [
                "open_interest",
                "oi_change_pct",
                "long_short_ratio",
                "ls_ratio_zscore",
            ]:
                result[col] = merged_d.loc[ohlcv_df.index, col]

    return result