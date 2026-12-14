from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.data.session_calendar import (
    evaluate_session_and_freshness,
    is_brent_rollover_window,
    resolve_session_profile,
)


def test_profile_resolution():
    assert resolve_session_profile("BTCUSDT", "crypto") == "CRYPTO_24_7"
    assert resolve_session_profile("XAUUSDT", "commodity") == "CME_METALS"
    assert resolve_session_profile("BZUSDT", "commodity") == "ICE_BRENT"


def test_crypto_open_on_weekend_and_alerts_when_stale():
    # 2026-12-12 Cumartesi 14:00 UTC
    sat = datetime(2026, 12, 12, 14, 0, tzinfo=timezone.utc)

    fresh = evaluate_session_and_freshness(
        symbol="BTCUSDT",
        asset_class="crypto",
        now_utc=sat,
        last_closed_candle_end_utc=sat - timedelta(minutes=10),
    )
    assert fresh.session_state == "OPEN"
    assert fresh.freshness == "FRESH"
    assert fresh.allow_new_entries is True
    assert fresh.should_alert_stale is False

    stale = evaluate_session_and_freshness(
        symbol="BTCUSDT",
        asset_class="crypto",
        now_utc=sat,
        last_closed_candle_end_utc=sat - timedelta(minutes=50),
    )
    assert stale.freshness == "STALE_DATA_ALERT"
    assert stale.should_alert_stale is True
    assert stale.allow_new_entries is False


def test_gold_weekend_closed_suppresses_stale_alert_but_weekday_stale_alerts():
    # Cumartesi 14:00 UTC -> CME kapalı, 18 saatlik gecikme alarm üretmemeli
    sat = datetime(2026, 12, 12, 14, 0, tzinfo=timezone.utc)
    wknd = evaluate_session_and_freshness(
        symbol="XAUUSDT",
        asset_class="commodity",
        now_utc=sat,
        last_closed_candle_end_utc=sat - timedelta(hours=18),
    )
    assert wknd.session_state == "CLOSED_WEEKEND"
    assert wknd.freshness == "MARKET_CLOSED_EXPECTED"
    assert wknd.should_alert_stale is False
    assert wknd.allow_new_entries is False

    # Çarşamba 14:00 UTC -> CME açık, 60 dk gecikme GERÇEK bayat veri alarmı üretmeli
    wed = datetime(2026, 12, 9, 14, 0, tzinfo=timezone.utc)
    stale = evaluate_session_and_freshness(
        symbol="XAUUSDT",
        asset_class="commodity",
        now_utc=wed,
        last_closed_candle_end_utc=wed - timedelta(minutes=60),
    )
    assert stale.session_state == "OPEN"
    assert stale.freshness == "STALE_DATA_ALERT"
    assert stale.should_alert_stale is True
    assert stale.allow_new_entries is False


def test_gold_maintenance_and_post_weekend_guard():
    # Salı 21:30 UTC -> günlük CME bakım arası
    tue_maint = datetime(2026, 12, 8, 21, 30, tzinfo=timezone.utc)
    maint = evaluate_session_and_freshness(
        symbol="XAUUSDT",
        asset_class="commodity",
        now_utc=tue_maint,
        last_closed_candle_end_utc=tue_maint - timedelta(minutes=45),
    )
    assert maint.session_state == "CLOSED_MAINTENANCE"
    assert maint.should_alert_stale is False
    assert maint.allow_new_entries is False

    # Pazar 22:15 UTC -> açılış sonrası 60 dk koruma penceresi
    sun_open = datetime(2026, 12, 13, 22, 15, tzinfo=timezone.utc)
    guard = evaluate_session_and_freshness(
        symbol="XAUUSDT",
        asset_class="commodity",
        now_utc=sun_open,
        last_closed_candle_end_utc=sun_open - timedelta(minutes=5),
    )
    assert guard.session_state == "OPEN_POST_WEEKEND_GUARD"
    assert guard.freshness == "FRESH"
    assert guard.allow_new_entries is False


def test_brent_rollover_window_and_gap_block():
    # Aralık 2026 son iki iş günü: 30 ve 31 Aralık (Çarşamba-Perşembe)
    assert is_brent_rollover_window(datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)) is True
    assert is_brent_rollover_window(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)) is True
    assert is_brent_rollover_window(datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)) is False

    # Açılış gap tespiti (2.5% ve >2x ATR) -> yeni giriş engellenir
    mon = datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc)
    gapped = evaluate_session_and_freshness(
        symbol="BZUSDT",
        asset_class="commodity",
        now_utc=mon,
        last_closed_candle_end_utc=mon - timedelta(minutes=5),
        prev_close=72.0,
        curr_open=73.8,
        atr=0.6,
    )
    assert gapped.weekend_gap_detected is True
    assert gapped.allow_new_entries is False
    assert gapped.gap_atr_mult == 3.0