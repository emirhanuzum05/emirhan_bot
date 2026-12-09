from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from src.observability import NearMissRecord, ObservabilityStore, ShadowTrade
from src.observability.shadow_ledger import ShadowLedger, build_shadow_from_near_miss


def _make_bars(start_dt: datetime, specs: list[tuple[float, float, float, float]]) -> pd.DataFrame:
    rows = []
    for idx, (o, h, l, c) in enumerate(specs):
        t_open = start_dt + timedelta(minutes=15 * idx)
        t_close = t_open + timedelta(minutes=15) - timedelta(milliseconds=1)
        rows.append(
            {
                "open_time_ms": int(t_open.timestamp() * 1000),
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": 100.0,
                "close_time_ms": int(t_close.timestamp() * 1000),
            }
        )
    return pd.DataFrame(rows)


def test_build_shadow_from_near_miss_crypto_and_commodity():
    t0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    nm_btc = NearMissRecord(
        candle_ts_utc=t0,
        symbol="BTCUSDT",
        timeframe="15m",
        strategy_id="swing_v1",
        direction="LONG",
        passed_gates=7,
        total_gates=9,
        near_miss_score=0.78,
        blocking_gate="score_threshold",
        close_price=100.0,
        atr=2.0,
    )
    sh = build_shadow_from_near_miss(nm_btc, sl_atr_mult=2.0, tp_atr_mult=3.0, regime_label="TRENDING_UP")
    assert sh is not None
    assert sh.sl_price == 96.0
    assert sh.tp_price == 106.0
    assert sh.cost_bps == 12.0
    assert sh.cost_to_atr == pytest.approx(0.06, rel=1e-4)

    nm_gold = NearMissRecord(
        candle_ts_utc=t0,
        symbol="XAUUSDT",
        timeframe="15m",
        strategy_id="swing_v1",
        direction="SHORT",
        passed_gates=6,
        total_gates=9,
        near_miss_score=0.65,
        blocking_gate="regime_1h_trend",
        close_price=2600.0,
        atr=10.0,
    )
    sh_g = build_shadow_from_near_miss(nm_gold, sl_atr_mult=2.0, tp_atr_mult=3.0)
    assert sh_g is not None
    assert sh_g.sl_price == 2620.0
    assert sh_g.tp_price == 2570.0
    assert sh_g.cost_bps == 20.0


def test_triple_barrier_tp_sl_and_time_exits(tmp_path):
    store = ObservabilityStore(db_path=tmp_path / "obs.db")
    ledger = ShadowLedger(store)
    t0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)

    # 1) LONG -> TP vurur (entry=100, sl=98 -> risk=2, tp=104 -> gross=+2.0R)
    ledger.register(
        ShadowTrade(
            candle_ts_utc=t0,
            symbol="BTCUSDT",
            timeframe="15m",
            strategy_id="swing_v1",
            variant_id="champion",
            source_type="signal",
            direction="LONG",
            entry_price=100.0,
            sl_price=98.0,
            tp_price=104.0,
            max_bars=4,
            atr_at_entry=1.0,
            cost_bps=20.0,  # 0.20 / 2.0 = 0.10R maliyet
            regime_label="TRENDING_UP",
        )
    )
    # 2) SHORT -> 3 bar sonra TIME cikisi (entry=100, sl=102, tp=94)
    ledger.register(
        ShadowTrade(
            candle_ts_utc=t0,
            symbol="ETHUSDT",
            timeframe="15m",
            strategy_id="swing_v1",
            variant_id="challenger_a",
            source_type="challenger",
            direction="SHORT",
            entry_price=100.0,
            sl_price=102.0,
            tp_price=94.0,
            max_bars=2,
            atr_at_entry=1.0,
            cost_bps=0.0,
            regime_label="RANGING",
        )
    )

    # Bar 0 (sinyal bari t0) asla tetiklememeli (high=999 / low=1 olsa bile!)
    btc_bars = _make_bars(
        t0,
        [
            (100.0, 999.0, 1.0, 100.0),  # t0 (sinyal mumu -> YOK SAYILMALI)
            (100.0, 101.5, 99.0, 101.0),  # t+1 -> acik
            (101.0, 104.5, 100.5, 103.8),  # t+2 -> TP=104 vurur
        ],
    )
    eth_bars = _make_bars(
        t0,
        [
            (100.0, 100.0, 100.0, 100.0),  # t0
            (100.0, 101.0, 99.0, 99.5),  # t+1
            (99.5, 100.5, 98.5, 99.0),  # t+2 -> max_bars=2 -> close=99.0 (+0.5R)
        ],
    )

    settled = ledger.settle_open_trades({"BTCUSDT": btc_bars, "ETHUSDT": eth_bars}, timeframe="15m")
    assert len(settled) == 2

    by_sym = {s.symbol: s for s in settled}
    assert by_sym["BTCUSDT"].status == "CLOSED_TP"
    assert by_sym["BTCUSDT"].gross_r == pytest.approx(2.0)
    assert by_sym["BTCUSDT"].net_r == pytest.approx(1.9)
    assert by_sym["BTCUSDT"].bars_held == 2

    assert by_sym["ETHUSDT"].status == "CLOSED_TIME"
    assert by_sym["ETHUSDT"].exit_price == pytest.approx(99.0)
    assert by_sym["ETHUSDT"].net_r == pytest.approx(0.5)
    assert ledger.get_open_trades() == []
    store.close()


def test_same_bar_tie_prefers_sl_and_gap_sl_fills_at_open(tmp_path):
    store = ObservabilityStore(db_path=tmp_path / "obs.db")
    ledger = ShadowLedger(store)
    t0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)

    # Ayni barda hem SL hem TP degisi -> SL kazanmali
    ledger.register(
        ShadowTrade(
            candle_ts_utc=t0,
            symbol="BTCUSDT",
            timeframe="15m",
            strategy_id="s1",
            source_type="signal",
            direction="LONG",
            entry_price=100.0,
            sl_price=98.0,
            tp_price=104.0,
            max_bars=5,
            atr_at_entry=1.0,
            cost_bps=0.0,
        )
    )
    # Gap-through SL -> open=96.0 -> -2.0R
    ledger.register(
        ShadowTrade(
            candle_ts_utc=t0,
            symbol="SOLUSDT",
            timeframe="15m",
            strategy_id="s1",
            source_type="signal",
            direction="LONG",
            entry_price=100.0,
            sl_price=98.0,
            tp_price=104.0,
            max_bars=5,
            atr_at_entry=1.0,
            cost_bps=0.0,
        )
    )

    btc_bars = _make_bars(t0, [(100.0, 100.0, 100.0, 100.0), (100.0, 106.0, 97.0, 105.0)])
    sol_bars = _make_bars(t0, [(100.0, 100.0, 100.0, 100.0), (96.0, 97.5, 95.5, 97.0)])

    settled = {s.symbol: s for s in ledger.settle_open_trades({"BTCUSDT": btc_bars, "SOLUSDT": sol_bars})}
    assert settled["BTCUSDT"].status == "CLOSED_SL"
    assert settled["BTCUSDT"].net_r == pytest.approx(-1.0)
    assert settled["SOLUSDT"].status == "CLOSED_SL"
    assert settled["SOLUSDT"].exit_price == pytest.approx(96.0)
    assert settled["SOLUSDT"].net_r == pytest.approx(-2.0)
    store.close()


def test_filter_attribution_and_regime_strategy_matrix(tmp_path):
    store = ObservabilityStore(db_path=tmp_path / "obs.db")
    ledger = ShadowLedger(store)
    t0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)

    # 5 adet 'regime_1h_trend' tarafindan engellenmis near-miss -> hepsi SL'ye gidiyor (KORUYUCU_FILTRE)
    # 5 adet 'score_threshold' tarafindan engellenmis near-miss -> hepsi TP'ye gidiyor (ASIRI_SIKI_INCELE)
    for k in range(5):
        tk = t0 + timedelta(hours=k)
        nm_bad = NearMissRecord(
            candle_ts_utc=tk,
            symbol="BTCUSDT",
            timeframe="15m",
            strategy_id="swing_v1",
            direction="LONG",
            passed_gates=4,
            total_gates=9,
            near_miss_score=0.55,
            blocking_gate="regime_1h_trend",
            close_price=100.0,
            atr=1.0,
        )
        store.record_near_miss(nm_bad)
        sh_bad = build_shadow_from_near_miss(nm_bad, sl_atr_mult=2.0, tp_atr_mult=3.0, regime_label="RANGING", cost_bps=0.0)
        assert sh_bad is not None
        ledger.register(sh_bad)

        nm_good = NearMissRecord(
            candle_ts_utc=tk,
            symbol="ETHUSDT",
            timeframe="15m",
            strategy_id="swing_v1",
            direction="LONG",
            passed_gates=7,
            total_gates=9,
            near_miss_score=0.82,
            blocking_gate="score_threshold",
            close_price=100.0,
            atr=1.0,
        )
        store.record_near_miss(nm_good)
        sh_good = build_shadow_from_near_miss(nm_good, sl_atr_mult=2.0, tp_atr_mult=3.0, regime_label="TRENDING_UP", cost_bps=0.0)
        assert sh_good is not None
        ledger.register(sh_good)

    # BTC her saatte dusuyor (SL=98 vurur), ETH her saatte yukseliyor (TP=103 vurur)
    btc_specs = [(100.0, 100.2, 97.5, 98.0)] * 30
    eth_specs = [(100.0, 103.5, 99.8, 103.0)] * 30
    btc_df = _make_bars(t0, btc_specs)
    eth_df = _make_bars(t0, eth_specs)

    settled = ledger.settle_open_trades({"BTCUSDT": btc_df, "ETHUSDT": eth_df})
    assert len(settled) == 10

    attrib = {r["blocking_gate"]: r for r in ledger.get_filter_attribution(min_samples=5)}
    assert attrib["regime_1h_trend"]["filter_verdict"] == "KORUYUCU_FILTRE"
    assert attrib["regime_1h_trend"]["avg_net_r"] == pytest.approx(-1.0)
    assert attrib["score_threshold"]["filter_verdict"] == "ASIRI_SIKI_INCELE"
    assert attrib["score_threshold"]["avg_net_r"] == pytest.approx(1.5)

    matrix = {(r["strategy_id"], r["regime_label"]): r for r in ledger.get_regime_strategy_matrix()}
    assert matrix[("swing_v1", "RANGING")]["avg_net_r"] == pytest.approx(-1.0)
    assert matrix[("swing_v1", "TRENDING_UP")]["avg_net_r"] == pytest.approx(1.5)

    perf = ledger.get_performance_summary()
    assert len(perf) == 1
    assert perf[0]["n_closed"] == 10
    assert perf[0]["profit_factor"] == pytest.approx(1.5)
    store.close()
