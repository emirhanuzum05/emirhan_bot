from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from src.observability import (
    DecisionJournalEntry,
    GateEvent,
    NearMissRecord,
    ObservabilityStore,
    RegimeSnapshot,
    ShadowTrade,
    compute_config_hash,
)


@pytest.fixture
def store(tmp_path):
    s = ObservabilityStore(db_path=tmp_path / "obs_test.db")
    yield s
    s.close()


def test_sqlite_pragmas_flash_safe(store: ObservabilityStore):
    pragmas = store.get_pragmas()
    assert str(pragmas["journal_mode"]).lower() == "wal"
    assert pragmas["synchronous"] == 1  # NORMAL
    assert pragmas["busy_timeout"] == 5000


def test_config_hash_deterministic_regardless_of_key_order():
    h1 = compute_config_hash({"b": 2, "a": {"y": 1, "x": 0}})
    h2 = compute_config_hash({"a": {"x": 0, "y": 1}, "b": 2})
    h3 = compute_config_hash({"a": {"x": 9, "y": 1}, "b": 2})
    assert h1 == h2
    assert h1 != h3
    assert len(h1) == 16


def test_schema_validation_blocks_corrupt_records():
    now = datetime.now(timezone.utc)
    # passed_gates > total_gates reddedilmeli
    with pytest.raises(ValidationError):
        NearMissRecord(
            candle_ts_utc=now,
            symbol="BTCUSDT",
            timeframe="15m",
            strategy_id="swing_v1",
            direction="LONG",
            passed_gates=6,
            total_gates=5,
            near_miss_score=0.8,
            blocking_gate="adx",
            close_price=95000.0,
            atr=400.0,
        )

    # LONG işlemde sl >= entry reddedilmeli
    with pytest.raises(ValidationError):
        ShadowTrade(
            candle_ts_utc=now,
            symbol="BTCUSDT",
            timeframe="15m",
            strategy_id="swing_v1",
            source_type="signal",
            direction="LONG",
            entry_price=100.0,
            sl_price=105.0,
            tp_price=110.0,
            max_bars=16,
            atr_at_entry=2.0,
            cost_bps=10.0,
        )


def test_idempotent_writes_prevent_duplicate_rows_on_restart(store: ObservabilityStore):
    candle_ts = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    event = GateEvent(
        candle_ts_utc=candle_ts,
        symbol="BTCUSDT",
        timeframe="15m",
        strategy_id="swing_v1",
        gate_name="trend_4h",
        passed=True,
        metric_value=1.5,
        threshold_value=1.0,
        git_sha="abc1234",
        config_hash="deadbeef",
    )

    assert store.record_gates([event]) == 1
    assert store.record_gates([event]) == 0  # Aynı mum tekrar yazılırsa yok sayılır
    assert store.table_counts()["gate_log"] == 1


def test_batch_transaction_is_atomic_on_failure(store: ObservabilityStore):
    candle_ts = datetime(2026, 12, 9, 12, 15, tzinfo=timezone.utc)
    event = GateEvent(
        candle_ts_utc=candle_ts,
        symbol="ETHUSDT",
        timeframe="15m",
        strategy_id="swing_v1",
        gate_name="vol_filter",
        passed=False,
    )

    with pytest.raises(RuntimeError):
        with store.batch():
            store.record_gates([event])
            raise RuntimeError("simule cokme")

    assert store.table_counts()["gate_log"] == 0


def test_all_five_tables_roundtrip_and_funnel_summary(store: ObservabilityStore):
    t0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    with store.batch():
        store.record_gates(
            [
                GateEvent(candle_ts_utc=t0, symbol="BTCUSDT", timeframe="15m", strategy_id="swing_v1", gate_name="trend", passed=True),
                GateEvent(candle_ts_utc=t0, symbol="BTCUSDT", timeframe="15m", strategy_id="swing_v1", gate_name="trigger", passed=False),
            ]
        )
        store.record_near_miss(
            NearMissRecord(
                candle_ts_utc=t0,
                symbol="BTCUSDT",
                timeframe="15m",
                strategy_id="swing_v1",
                direction="LONG",
                passed_gates=4,
                total_gates=5,
                near_miss_score=0.8,
                blocking_gate="trigger",
                close_price=98000.0,
                atr=350.0,
            )
        )
        store.record_shadow_trade(
            ShadowTrade(
                candle_ts_utc=t0,
                symbol="BTCUSDT",
                timeframe="15m",
                strategy_id="swing_v1",
                source_type="near_miss",
                direction="LONG",
                entry_price=98000.0,
                sl_price=97300.0,
                tp_price=99400.0,
                max_bars=16,
                atr_at_entry=350.0,
                cost_bps=10.0,
                regime_label="TRENDING_UP",
            )
        )
        store.record_regime(
            RegimeSnapshot(
                candle_ts_utc=t0,
                symbol="BTCUSDT",
                timeframe="15m",
                regime_label="TRENDING_UP",
                prev_regime_label="RANGING",
                bars_in_regime=4,
                adx_or_er=29.5,
                vol_pct=55.0,
                bb_width_pct=62.0,
                htf_slope=0.012,
            )
        )
        store.record_decision(
            DecisionJournalEntry(
                candle_ts_utc=t0,
                symbol="BTCUSDT",
                timeframe="15m",
                strategy_id="swing_v1",
                action="NO_TRADE",
                regime_label="TRENDING_UP",
                reason="trigger kapisi gecilmedi",
            )
        )

    assert store.table_counts() == {
        "gate_log": 2,
        "near_miss": 1,
        "shadow_trades": 1,
        "regime_log": 1,
        "decision_journal": 1,
    }
    funnel = store.get_gate_funnel_summary(since_utc=t0 - timedelta(hours=1), strategy_id="swing_v1")
    assert funnel[0]["gate_name"] == "trigger"
    assert funnel[0]["pass_rate_pct"] == 0.0


def test_pruning_removes_old_gates_but_preserves_journal(store: ObservabilityStore):
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    old_ts = now - timedelta(days=45)

    store.record_gates([GateEvent(candle_ts_utc=old_ts, symbol="SOLUSDT", timeframe="15m", strategy_id="swing_v1", gate_name="g1", passed=False)])
    store.record_gates([GateEvent(candle_ts_utc=now, symbol="SOLUSDT", timeframe="15m", strategy_id="swing_v1", gate_name="g1", passed=True)])
    store.record_decision(DecisionJournalEntry(candle_ts_utc=old_ts, symbol="SOLUSDT", timeframe="15m", strategy_id="swing_v1", action="NO_TRADE"))

    deleted = store.prune_old_records(gate_days=30, now_utc=now)
    assert deleted["gate_log"] == 1
    assert store.table_counts()["gate_log"] == 1
    assert store.table_counts()["decision_journal"] == 1  # Kalıcı


def test_concurrent_reader_does_not_lock_under_wal(store: ObservabilityStore):
    now = datetime.now(timezone.utc)
    store.record_gates([GateEvent(candle_ts_utc=now, symbol="BTCUSDT", timeframe="15m", strategy_id="s1", gate_name="g", passed=True)])
    reader = sqlite3.connect(str(store.db_path), timeout=5.0)
    try:
        cnt = reader.execute("SELECT COUNT(*) FROM gate_log").fetchone()[0]
        assert cnt == 1
    finally:
        reader.close()