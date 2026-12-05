"""OHLCV piyasa verisinin kalitesini denetleyen saf analiz modülü.

Kontrol edilen sorunlar:
1. Tekrar eden (duplicate) zaman damgaları
2. Eksik / NaN / sonsuz (inf) fiyat ve hacim değerleri
3. Mantıksız mum geometrisi (high < low, negatif fiyat/hacim vb.)
4. Varlık profiline göre beklenmeyen zaman damgası boşlukları (gap)
5. Tek mumda olağandışı fiyat sıçramaları (aykırı değer uyarısı)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

import numpy as np
import pandas as pd

from src.core.time_utils import get_timeframe_seconds, ms_to_utc


@dataclass(frozen=True)
class GapInfo:
    """Beklenen toleransı aşan tek bir zaman damgası boşluğu."""

    prev_open_utc: datetime
    next_open_utc: datetime
    gap_minutes: float


@dataclass(frozen=True)
class OutlierInfo:
    """Tek mumda eşiği aşan sert fiyat değişimi (inceleme uyarısı)."""

    open_time_utc: datetime
    pct_change: float
    prev_close: float
    close: float


@dataclass(frozen=True)
class DataQualityReport:
    """Tek bir sembol + zaman dilimi için veri kalitesi özet raporu."""

    symbol: str
    timeframe: str
    row_count: int
    start_utc: datetime | None
    end_utc: datetime | None
    duplicate_count: int = 0
    missing_value_count: int = 0
    invalid_ohlc_count: int = 0
    gaps: list[GapInfo] = field(default_factory=list)
    outliers: list[OutlierInfo] = field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        """Kritik veri hatası (eksik, tekrar, bozuk OHLC, beklenmeyen boşluk) yoksa True."""
        return (
            self.row_count > 0
            and self.duplicate_count == 0
            and self.missing_value_count == 0
            and self.invalid_ohlc_count == 0
            and len(self.gaps) == 0
        )

    def summary(self) -> str:
        """Tek satırlık okunaklı Türkçe özet döndürür."""
        status = "TEMİZ" if self.is_clean else "SORUNLU"
        if self.row_count == 0:
            return f"[{status}] {self.symbol} {self.timeframe} | Veri YOK (0 mum)"

        start_str = self.start_utc.strftime("%Y-%m-%d %H:%M") if self.start_utc else "-"
        end_str = self.end_utc.strftime("%Y-%m-%d %H:%M") if self.end_utc else "-"
        return (
            f"[{status}] {self.symbol} {self.timeframe} | "
            f"{self.row_count} mum ({start_str} -> {end_str} UTC) | "
            f"tekrar:{self.duplicate_count}, eksik:{self.missing_value_count}, "
            f"bozuk_ohlc:{self.invalid_ohlc_count}, boşluk:{len(self.gaps)}, "
            f"aykırı_uyarı:{len(self.outliers)}"
        )


def analyze_ohlcv_quality(
    df: pd.DataFrame,
    symbol: str,
    timeframe: str,
    gap_tolerance_minutes: int,
    outlier_pct_threshold: float = 25.0,
) -> DataQualityReport:
    """Verilen OHLCV DataFrame'ini tüm kalite kriterlerine göre denetler.

    Args:
        df: OHLCV DataFrame'i (open_time_ms, open, high, low, close, volume).
        symbol: Sembol adı (raporlama için).
        timeframe: Mum periyodu ('15m', '1h', '4h', '1d').
        gap_tolerance_minutes: İzin verilen maksimum ardışık mum aralığı (dk).
        outlier_pct_threshold: Tek mum kapanış değişimi uyarı eşiği (%).

    Returns:
        DataQualityReport nesnesi.
    """
    expected_step_ms = get_timeframe_seconds(timeframe) * 1000
    max_allowed_diff_ms = max(expected_step_ms, gap_tolerance_minutes * 60 * 1000)

    if df.empty:
        return DataQualityReport(
            symbol=symbol,
            timeframe=timeframe,
            row_count=0,
            start_utc=None,
            end_utc=None,
        )

    numeric_cols = ["open", "high", "low", "close", "volume"]
    working = df.copy()

    # 1. Tekrar eden zaman damgaları
    duplicate_count = int(working["open_time_ms"].duplicated().sum())

    # 2. Eksik / NaN / sonsuz (inf) değerler
    numeric_values = working[numeric_cols].to_numpy(dtype=float)
    missing_value_count = int((~np.isfinite(numeric_values)).sum())

    # 3. Mantıksız OHLC kuralları
    max_oc = np.maximum(working["open"], working["close"])
    min_oc = np.minimum(working["open"], working["close"])
    invalid_mask = (
        (working["open"] <= 0)
        | (working["high"] <= 0)
        | (working["low"] <= 0)
        | (working["close"] <= 0)
        | (working["volume"] < 0)
        | (working["high"] < working["low"])
        | (working["high"] < max_oc)
        | (working["low"] > min_oc)
    )
    invalid_ohlc_count = int(invalid_mask.sum())

    # Zaman sırasına koyup boşluk ve aykırı değer analizi yap
    sorted_df = working.drop_duplicates(subset=["open_time_ms"]).sort_values(
        "open_time_ms"
    )
    timestamps = sorted_df["open_time_ms"].to_numpy(dtype=np.int64)
    closes = sorted_df["close"].to_numpy(dtype=float)

    # 4. Zaman damgası boşlukları (gap)
    gaps: list[GapInfo] = []
    if len(timestamps) > 1:
        diffs = np.diff(timestamps)
        gap_indices = np.where(diffs > max_allowed_diff_ms)[0]
        for idx in gap_indices:
            prev_ms = int(timestamps[idx])
            next_ms = int(timestamps[idx + 1])
            gaps.append(
                GapInfo(
                    prev_open_utc=ms_to_utc(prev_ms),
                    next_open_utc=ms_to_utc(next_ms),
                    gap_minutes=(next_ms - prev_ms) / 60000.0,
                )
            )

    # 5. Tek mumda sert fiyat sıçraması (aykırı değer uyarısı — veriyi silmez, bildirir)
    outliers: list[OutlierInfo] = []
    if len(closes) > 1:
        for i in range(1, len(closes)):
            prev_c = closes[i - 1]
            curr_c = closes[i]
            if prev_c > 0 and np.isfinite(prev_c) and np.isfinite(curr_c):
                pct_change = abs((curr_c - prev_c) / prev_c) * 100.0
                if pct_change >= outlier_pct_threshold:
                    outliers.append(
                        OutlierInfo(
                            open_time_utc=ms_to_utc(int(timestamps[i])),
                            pct_change=pct_change,
                            prev_close=prev_c,
                            close=curr_c,
                        )
                    )

    return DataQualityReport(
        symbol=symbol,
        timeframe=timeframe,
        row_count=len(working),
        start_utc=ms_to_utc(int(timestamps[0])),
        end_utc=ms_to_utc(int(timestamps[-1])),
        duplicate_count=duplicate_count,
        missing_value_count=missing_value_count,
        invalid_ohlc_count=invalid_ohlc_count,
        gaps=gaps,
        outliers=outliers,
    )