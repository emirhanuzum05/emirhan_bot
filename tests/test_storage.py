"""SQLite piyasa verisi önbelleği ve artımlı güncelleme testleri."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from src.core.time_utils import ms_to_utc, utc_to_ms
from src.data.storage import MarketDataStorage


def _build_sample_ohlcv(start_dt: datetime, count: int) -> pd.DataFrame:
    """Testler için sentetik 15 dakikalık mum DataFrame'i üretir."""
    rows = []
    base_ms = utc_to_ms(start_dt)
    step_ms = 15 * 60 * 1000
    for i in range(count):
        open_ms = base_ms + i * step_ms
        rows.append(
            {
                "open_time_ms": open_ms,
                "open_time": ms_to_utc(open_ms),
                "open": 100.0 + i,
                "high": 102.0 + i,
                "low": 99.0 + i,
                "close": 101.0 + i,
                "volume": 500.0,
                "close_time_ms": open_ms + step_ms - 1,
            }
        )
    return pd.DataFrame(rows)


def test_ohlcv_upsert_is_idempotent_and_sorted(tmp_path: Path) -> None:
    """Çakışan mumlar tekrar yazıldığında kopya (duplicate) oluşmadığını doğrular."""
    storage = MarketDataStorage(db_path=tmp_path / "test_market.db")
    start = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)

    first_batch = _build_sample_ohlcv(start, count=4)
    # 2 mum çakışıyor, 2 yeni mum ekleniyor
    second_batch = _build_sample_ohlcv(
        datetime(2026, 12, 1, 10, 30, 0, tzinfo=timezone.utc), count=4
    )

    storage.upsert_ohlcv("BTCUSDT", "15m", first_batch)
    storage.upsert_ohlcv("BTCUSDT", "15m", second_batch)

    loaded = storage.load_ohlcv("BTCUSDT", "15m")

    assert len(loaded) == 6
    assert loaded["open_time_ms"].is_monotonic_increasing
    assert storage.get_latest_open_time_ms("BTCUSDT", "15m") == int(
        loaded["open_time_ms"].iloc[-1]
    )


def test_derivatives_merge_preserves_existing_columns(tmp_path: Path) -> None:
    """OI ve Long/Short ayrı ayrı yazıldığında aynı zaman damgasında birleştiğini doğrular."""
    storage = MarketDataStorage(db_path=tmp_path / "test_deriv.db")
    ts_ms = utc_to_ms(datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc))

    oi_df = pd.DataFrame(
        [
            {
                "timestamp_ms": ts_ms,
                "open_interest": 12345.0,
                "open_interest_value": 987654321.0,
            }
        ]
    )
    ls_df = pd.DataFrame(
        [
            {
                "timestamp_ms": ts_ms,
                "long_short_ratio": 1.45,
                "long_account": 0.59,
                "short_account": 0.41,
            }
        ]
    )

    storage.upsert_derivatives_metrics("BTCUSDT", "1h", oi_df)
    storage.upsert_derivatives_metrics("BTCUSDT", "1h", ls_df)

    merged = storage.load_derivatives_metrics("BTCUSDT", "1h")
    assert len(merged) == 1
    assert float(merged["open_interest"].iloc[0]) == 12345.0
    assert float(merged["long_short_ratio"].iloc[0]) == 1.45