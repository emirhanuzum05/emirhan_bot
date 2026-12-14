from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd

from src.data.session_calendar import evaluate_session_and_freshness
from src.observability import ObservabilityStore, RunFingerprint
from src.observability.funnel import extract_cycle_observation, record_cycle_observation
from src.observability.pulse import (
    AlertMessage,
    TieredAlertDispatcher,
    build_daily_pulse_html,
    collect_pulse_metrics,
    evaluate_poisson_signal_rate,
    format_immediate_alert_html,
)
from src.observability.security import TelegramAccessGuard
from src.strategy.models import SignalDirection


def _fake_signal(
    *,
    direction: SignalDirection = SignalDirection.NO_TRADE,
    score: float = 62.0,
    vetoes: list[str] | None = None,
    regime_1h: str = "RANGING",
    regime_15m: str = "RANGING",
    entry_price: float | None = None,
) -> SimpleNamespace:
    t0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    return SimpleNamespace(
        asset="BTC",
        symbol="BTCUSDT",
        asset_class="crypto",
        direction=direction,
        score=score,
        mtf_alignment=SimpleNamespace(
            setup_1h_regime=regime_1h,
            entry_15m_regime=regime_15m,
            allowed_direction=direction,
        ),
        entry_price=entry_price,
        veto_reasons=vetoes or [],
        candle_time_utc=t0,
        is_actionable=direction in (SignalDirection.LONG, SignalDirection.SHORT),
    )


def _sample_rows() -> tuple[pd.Series, pd.Series, pd.Series]:
    r15 = pd.Series({"open_time_ms": 1796817600000, "close": 92000.0, "atr": 320.0, "ema_50": 91500.0, "regime": "RANGING"})
    r1h = pd.Series({"adx": 18.5, "ema_20": 92200.0, "ema_50": 91000.0, "regime": "RANGING"})
    r4h = pd.Series({"adx": 24.0, "ema_20": 92500.0, "ema_50": 90000.0, "regime": "TREND_UP"})
    return r15, r1h, r4h


def test_funnel_blocks_ranging_regime_and_records_near_miss(tmp_path):
    store = ObservabilityStore(db_path=tmp_path / "obs.db")
    try:
        r15, r1h, r4h = _sample_rows()
        sig = _fake_signal(
            direction=SignalDirection.NO_TRADE,
            score=65.0,
            vetoes=["1h kurulum rejimi trendde değil (RANGING) -> yatay piyasada giriş engellendi."],
            regime_1h="RANGING",
        )
        fp = RunFingerprint(git_sha="abc123", config_hash="cfg999")
        obs = extract_cycle_observation(
            sig=sig,
            row_15m=r15,
            row_1h=r1h,
            row_4h=r4h,
            fingerprint=fp,
        )

        assert obs.decision.action == "BLOCKED_REGIME"
        assert obs.near_miss is not None
        assert obs.near_miss.blocking_gate == "regime_1h_trend"
        assert obs.near_miss.direction == "LONG"

        written = record_cycle_observation(store, obs)
        assert written["gates"] == 9
        assert written["near_miss"] == 1
        assert written["regime"] == 1
        assert written["decision"] == 1

        written_again = record_cycle_observation(store, obs)
        assert written_again == {"gates": 0, "near_miss": 0, "regime": 0, "decision": 0}
    finally:
        store.close()


def test_funnel_session_closed_sets_blocked_session():
    r15, r1h, r4h = _sample_rows()
    sat = datetime(2026, 12, 12, 14, 0, tzinfo=timezone.utc)
    sess = evaluate_session_and_freshness(
        symbol="XAUUSDT",
        asset_class="commodity",
        now_utc=sat,
        last_closed_candle_end_utc=sat - timedelta(hours=10),
    )
    sig = _fake_signal(direction=SignalDirection.NO_TRADE, score=0.0, vetoes=[])
    obs = extract_cycle_observation(sig=sig, row_15m=r15, row_1h=r1h, row_4h=r4h, session_assessment=sess)
    assert obs.decision.action == "BLOCKED_SESSION"
    assert obs.gates[0].gate_name == "session_open"
    assert obs.gates[0].passed is False


def test_funnel_actionable_long_passes_all_gates():
    r15, r1h, r4h = _sample_rows()
    r1h["regime"] = "TREND_UP"
    sig = _fake_signal(
        direction=SignalDirection.LONG,
        score=84.5,
        regime_1h="TREND_UP",
        regime_15m="TREND_UP",
        entry_price=92000.0,
    )
    obs = extract_cycle_observation(sig=sig, row_15m=r15, row_1h=r1h, row_4h=r4h)
    assert all(g.passed for g in obs.gates)
    assert obs.near_miss is None
    assert obs.decision.action == "OPEN_LONG"
    assert obs.decision.fill_price == 92000.0


def test_poisson_signal_rate_thresholds():
    p_28h = evaluate_poisson_signal_rate(hours_since_last_signal=28.0, expected_monthly_signals=7.5)
    assert p_28h.severity == "INFO"
    assert 0.70 <= p_28h.p_zero_silence <= 0.80

    p_14d = evaluate_poisson_signal_rate(hours_since_last_signal=14 * 24.0, expected_monthly_signals=7.5)
    assert p_14d.severity == "WARN"

    p_22d = evaluate_poisson_signal_rate(hours_since_last_signal=22 * 24.0, expected_monthly_signals=7.5)
    assert p_22d.severity == "CRIT"

    p_burst = evaluate_poisson_signal_rate(hours_since_last_signal=1.0, expected_monthly_signals=7.5, signals_last_24h=4)
    assert p_burst.severity == "WARN"


def test_tiered_alert_dispatcher_and_pulse_html(tmp_path):
    now = datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc)
    disp = TieredAlertDispatcher(cooldown_minutes=60)

    info_msg = AlertMessage(key="daily_ok", severity="INFO", title="Bilgi", body="Normal akış", created_at_utc=now)
    assert disp.submit(info_msg) is False
    assert len(disp.drain_daily_infos()) == 1

    warn_msg = AlertMessage(key="stale_btc", severity="WARN", title="Bayat Veri", body="BTC 45 dk eski", created_at_utc=now)
    assert disp.submit(warn_msg) is True
    assert disp.submit(warn_msg) is False
    assert "\u26a0\ufe0f" in format_immediate_alert_html(warn_msg)

    db_path = tmp_path / "obs.db"
    store = ObservabilityStore(db_path=db_path)
    try:
        r15, r1h, r4h = _sample_rows()
        sig = _fake_signal(
            direction=SignalDirection.NO_TRADE,
            score=66.0,
            vetoes=["1h kurulum rejimi trendde değil (RANGING)"],
            regime_1h="RANGING",
        )
        obs = extract_cycle_observation(sig=sig, row_15m=r15, row_1h=r1h, row_4h=r4h)
        record_cycle_observation(store, obs)
    finally:
        store.close()

    metrics = collect_pulse_metrics(db_path=db_path, now_utc=now, lookback_hours=24)
    p_chk = evaluate_poisson_signal_rate(hours_since_last_signal=28.0)
    card = build_daily_pulse_html(
        now_utc=now,
        metrics=metrics,
        poisson_check=p_chk,
        golden_passed=True,
        golden_note="(BTC LONG 84.87)",
        git_sha="657b6c9",
        config_hash="deadbeef12345678",
        ram_mb=132.0,
    )
    assert "GÜNLÜK NABIZ KARTI" in card
    assert "Alt\u0131n \u00d6rnek: \u2705 PASS" in card
    assert "regime_1h_trend" in card
    assert "BTCUSDT" in card


def test_telegram_access_guard_fail_closed_and_mutation_cooldown():
    now = datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc)

    empty_guard = TelegramAccessGuard(allowed_chat_ids="")
    assert empty_guard.authorize_command("8103842990", "/durum", now_utc=now).allowed is False

    guard = TelegramAccessGuard(allowed_chat_ids="8103842990", mutation_cooldown_seconds=10)
    unauth = guard.authorize_command("999999999", "/kill", now_utc=now)
    assert unauth.allowed is False
    assert guard.unauthorized_attempts == 1

    ro = guard.authorize_command("8103842990", "/tara@emirhan_dev_bot", now_utc=now)
    assert ro.allowed is True
    assert ro.kind == "READ_ONLY"
    assert ro.command == "/tara"

    m1 = guard.authorize_command("8103842990", "/kill", now_utc=now)
    assert m1.allowed is True
    assert m1.kind == "MUTATING"

    m2 = guard.authorize_command("8103842990", "/kill", now_utc=now + timedelta(seconds=3))
    assert m2.allowed is False

    m3 = guard.authorize_command("8103842990", "/kill", now_utc=now + timedelta(seconds=12))
    assert m3.allowed is True
