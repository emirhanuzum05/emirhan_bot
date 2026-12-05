"""UTC zaman dönüşümleri ve kapanmış mum (look-ahead koruması) testleri."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.core.time_utils import (
    ensure_utc,
    format_for_display,
    get_last_closed_candle_open,
    is_candle_closed,
    ms_to_utc,
    utc_to_ms,
)


def test_ensure_utc_rejects_naive_datetime() -> None:
    """Zaman dilimi olmayan (naive) datetime kesinlikle reddedilmelidir."""
    naive_dt = datetime(2026, 12, 1, 12, 0, 0)
    with pytest.raises(ValueError):
        ensure_utc(naive_dt)


def test_ensure_utc_converts_offset_timezone() -> None:
    """UTC+3 zamanı doğru şekilde UTC'ye çevirmelidir."""
    trt_tz = timezone(timedelta(hours=3))
    local_dt = datetime(2026, 12, 1, 15, 0, 0, tzinfo=trt_tz)

    converted = ensure_utc(local_dt)

    assert converted == datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)


def test_ms_roundtrip() -> None:
    """Milisaniye <-> UTC datetime dönüşümü kayıpsız olmalıdır."""
    original = datetime(2026, 12, 1, 12, 30, 0, tzinfo=timezone.utc)
    ms = utc_to_ms(original)
    restored = ms_to_utc(ms)

    assert restored == original


def test_format_for_display_istanbul() -> None:
    """UTC zamanı Türkiye saatine (+03) doğru çevirip formatlamalıdır."""
    dt_utc = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    formatted = format_for_display(dt_utc, tz_name="Europe/Istanbul")

    assert formatted.startswith("2026-12-01 15:00:00")


def test_last_closed_candle_respects_buffer() -> None:
    """Kapanış tampon süresi dolmadan yeni kapanan mumu 'kapanmış' saymamalıdır."""
    # 12:00-12:15 mumu 12:15:00'da biter; 3 saniye tampon ile 12:15:03'te kesinleşir
    at_12_15_02 = datetime(2026, 12, 1, 12, 15, 2, tzinfo=timezone.utc)
    at_12_15_03 = datetime(2026, 12, 1, 12, 15, 3, tzinfo=timezone.utc)

    before_buffer = get_last_closed_candle_open("15m", now_utc=at_12_15_02, buffer_seconds=3)
    after_buffer = get_last_closed_candle_open("15m", now_utc=at_12_15_03, buffer_seconds=3)

    assert before_buffer == datetime(2026, 12, 1, 11, 45, 0, tzinfo=timezone.utc)
    assert after_buffer == datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)


def test_is_candle_closed_boundary() -> None:
    """Mum kapanış sınırındaki tek saniyelik farkı doğru ayırt etmelidir."""
    candle_open = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)

    assert is_candle_closed(
        candle_open,
        "15m",
        now_utc=datetime(2026, 12, 1, 12, 14, 59, tzinfo=timezone.utc),
        buffer_seconds=0,
    ) is False

    assert is_candle_closed(
        candle_open,
        "15m",
        now_utc=datetime(2026, 12, 1, 12, 15, 0, tzinfo=timezone.utc),
        buffer_seconds=0,
    ) is True

    assert is_candle_closed(
        candle_open,
        "15m",
        now_utc=datetime(2026, 12, 1, 12, 15, 2, tzinfo=timezone.utc),
        buffer_seconds=3,
    ) is False


def test_invalid_timeframe_raises_value_error() -> None:
    """Desteklenmeyen zaman dilimi verildiğinde ValueError fırlatmalıdır."""
    with pytest.raises(ValueError):
        get_last_closed_candle_open("3m")