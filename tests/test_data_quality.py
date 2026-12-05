"""OHLCV veri kalitesi denetim testleri."""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from src.core.time_utils import ms_to_utc, utc_to_ms
from src.data.data_quality import analyze_ohlcv_quality


def _make_df(timestamps_ms: list[int], closes: list[float] | None = None) -> pd.DataFrame:
    """Verilen zaman damgaları ve kapanışlarla geçerli OHLCV DataFrame'i oluşturur."""
    rows = []
    for idx, ts in enumerate(timestamps_ms):
        c = 100.0 if closes is None else closes[idx]
        rows.append(
            {
                "open_time_ms": ts,
                "open_time": ms_to_utc(ts),
                "open": c,
                "high": c + 1.0,
                "low": c - 1.0,
                "close": c,
                "volume": 100.0,
                "close_time_ms": ts + 899_999,
            }
        )
    return pd.DataFrame(rows)


def test_clean_series_passes_quality_check() -> None:
    """Ardışık ve geçerli mumlar için is_clean=True dönmelidir."""
    base = utc_to_ms(datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc))
    step = 15 * 60 * 1000
    df = _make_df([base + i * step for i in range(5)])

    report = analyze_ohlcv_quality(df, "BTCUSDT", "15m", gap_tolerance_minutes=15)

    assert report.is_clean is True
    assert report.duplicate_count == 0
    assert report.invalid_ohlc_count == 0
    assert len(report.gaps) == 0


def test_gap_tolerance_distinguishes_crypto_and_commodity() -> None:
    """48 saatlik hafta sonu boşluğu kriptoda hata, emtiada (3000 dk tolerans) normal sayılmalıdır."""
    friday = utc_to_ms(datetime(2026, 12, 4, 21, 0, 0, tzinfo=timezone.utc))
    sunday_reopen = utc_to_ms(datetime(2026, 12, 6, 21, 0, 0, tzinfo=timezone.utc))
    df = _make_df([friday, sunday_reopen])

    crypto_report = analyze_ohlcv_quality(df, "BTCUSDT", "15m", gap_tolerance_minutes=15)
    commodity_report = analyze_ohlcv_quality(
        df, "XAUUSDT", "15m", gap_tolerance_minutes=3000
    )

    assert crypto_report.is_clean is False
    assert len(crypto_report.gaps) == 1
    assert commodity_report.is_clean is True
    assert len(commodity_report.gaps) == 0


def test_detects_duplicates_invalid_ohlc_and_outliers() -> None:
    """Tekrar eden zaman damgası, bozuk OHLC (high < low) ve %50 sıçramayı yakalamalıdır."""
    base = utc_to_ms(datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc))
    step = 60 * 60 * 1000
    df = _make_df([base, base, base + step], closes=[100.0, 100.0, 150.0])
    # 0. satırın high değerini low değerinden küçük yaparak bozuk mum üret
    df.loc[0, "high"] = 90.0

    report = analyze_ohlcv_quality(
        df,
        "ETHUSDT",
        "1h",
        gap_tolerance_minutes=15,
        outlier_pct_threshold=25.0,
    )

    assert report.is_clean is False
    assert report.duplicate_count == 1
    assert report.invalid_ohlc_count == 1
    assert len(report.outliers) == 1
    assert report.outliers[0].pct_change == 50.0