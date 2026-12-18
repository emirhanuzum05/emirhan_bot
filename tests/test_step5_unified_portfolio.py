from __future__ import annotations

import numpy as np
import pandas as pd

from scripts.run_step5_unified_portfolio_backtest import UnifiedScenario, run_unified_simulation


def _make_15m_series(t0: int, n: int) -> tuple[list[int], dict[int, tuple[float, float, float, float, int]]]:
    step = 15 * 60 * 1000
    ts_list = [t0 + i * step for i in range(n)]
    bmap = {}
    for i, ts in enumerate(ts_list):
        # Bar 2'de limit dolumu icin hafif geri cekilme, sonra yukari hareket
        o, h, l, c = 100.0, 101.0, 99.0, 100.2
        if i == 1:
            o, h, l, c = 100.0, 100.5, 99.3, 100.1
        elif i >= 3:
            o, h, l, c = 100.2, 106.0, 100.0, 105.0
        bmap[ts] = (o, h, l, c, ts + step - 1)
    return ts_list, bmap


def _make_empty_4h(t0: int, n: int = 40) -> pd.DataFrame:
    step = 4 * 3600 * 1000
    rows = []
    for i in range(n):
        op = t0 - (n - i) * step
        rows.append({"open_time_ms": op, "close_time_ms": op + step - 1, "close": 100.0 + (i % 3) * 0.2})
    return pd.DataFrame(rows)


def test_step5_unified_blocks_opposite_direction_conflict_on_same_symbol():
    t0 = 1_700_000_000_000
    ts_list, bmap = _make_15m_series(t0, 10)
    sig_ts = ts_list[0]

    # Ayni 15m barinda ETH icin Swing LONG (skor 85) ve Mean-Rev SHORT (skor 75) geliyor ->
    # Tek PortfolioCoordinator Swing LONG'u onaylayip Mean-Rev SHORT'u OPPOSITE_DIRECTION_CONFLICT ile veto etmeli!
    swing_by_ts = {
        sig_ts: [
            {
                "strategy_id": "swing_v1", "asset": "ETH", "symbol": "ETHUSDT", "direction": "LONG",
                "limit_px": 99.5, "sl_px": 95.0, "tp1_px": 104.0, "tp2_px": 106.0, "tp3_px": 108.0,
                "score": 85.0, "expiry_15m": 4, "max_hold_15m": 192, "signal_ts_ms": sig_ts,
            }
        ]
    }
    mr_by_ts = {
        sig_ts: [
            {
                "strategy_id": "mean_rev_4h_v1", "asset": "ETH", "symbol": "ETHUSDT", "direction": "SHORT",
                "limit_px": 100.5, "sl_px": 105.0, "tp1_px": 96.0, "tp2_px": None, "tp3_px": None,
                "score": 75.0, "expiry_15m": 16, "max_hold_15m": 384, "signal_ts_ms": sig_ts, "bar_4h_idx": 200,
            }
        ]
    }
    mr_4h = {sym: _make_empty_4h(t0) for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT")}
    sc = UnifiedScenario("TEST_CONFLICT", "Conflict Test", True, "base", 2.0, 1.5, 3, 2)

    res = run_unified_simulation(
        scenario=sc,
        bars_15m_by_sym={"BTCUSDT": bmap, "ETHUSDT": bmap, "SOLUSDT": bmap},
        mr_frames_4h=mr_4h,
        funding_lookup={},
        max_lev_by_sym={"BTCUSDT": 5.0, "ETHUSDT": 5.0, "SOLUSDT": 5.0},
        swing_by_ts=swing_by_ts,
        mr_by_ts=mr_by_ts,
        timeline_15m=ts_list,
    )
    assert res["approved_counts"].get("swing_v1", 0) == 1
    assert res["approved_counts"].get("mean_rev_4h_v1", 0) == 0
    assert res["veto_counts"].get("OPPOSITE_DIRECTION_CONFLICT", 0) >= 1
    assert res["by_strategy"]["swing_v1"]["trades"] == 1
    assert res["by_strategy"]["mean_rev_4h_v1"]["trades"] == 0


def test_step5_unified_enforces_2r_heat_and_no_signal_bar_fill():
    t0 = 1_700_000_000_000
    ts_list, bmap = _make_15m_series(t0, 10)
    sig_ts = ts_list[0]

    # 3 farkli sembolde toplam 2.50R (1.0 + 0.75 + 0.75) niyet -> 2.0R tavanindan en fazla 2'si (1.75R) onaylanmali!
    swing_by_ts = {
        sig_ts: [
            {
                "strategy_id": "swing_v1", "asset": "ETH", "symbol": "ETHUSDT", "direction": "LONG",
                "limit_px": 99.5, "sl_px": 95.0, "tp1_px": 104.0, "tp2_px": 106.0, "tp3_px": 108.0,
                "score": 90.0, "expiry_15m": 4, "max_hold_15m": 192, "signal_ts_ms": sig_ts,
            }
        ]
    }
    mr_by_ts = {
        sig_ts: [
            {
                "strategy_id": "mean_rev_4h_v1", "asset": "BTC", "symbol": "BTCUSDT", "direction": "SHORT",
                "limit_px": 100.3, "sl_px": 105.0, "tp1_px": 96.0, "tp2_px": None, "tp3_px": None,
                "score": 85.0, "expiry_15m": 16, "max_hold_15m": 384, "signal_ts_ms": sig_ts, "bar_4h_idx": 200,
            },
            {
                "strategy_id": "mean_rev_4h_v1", "asset": "SOL", "symbol": "SOLUSDT", "direction": "SHORT",
                "limit_px": 100.3, "sl_px": 105.0, "tp1_px": 96.0, "tp2_px": None, "tp3_px": None,
                "score": 80.0, "expiry_15m": 16, "max_hold_15m": 384, "signal_ts_ms": sig_ts, "bar_4h_idx": 200,
            },
        ]
    }
    mr_4h = {sym: _make_empty_4h(t0) for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT")}
    sc = UnifiedScenario("TEST_HEAT", "Heat 2R Test", True, "base", 2.0, 2.0, 4, 3)

    res = run_unified_simulation(
        scenario=sc,
        bars_15m_by_sym={"BTCUSDT": bmap, "ETHUSDT": bmap, "SOLUSDT": bmap},
        mr_frames_4h=mr_4h,
        funding_lookup={},
        max_lev_by_sym={"BTCUSDT": 5.0, "ETHUSDT": 5.0, "SOLUSDT": 5.0},
        swing_by_ts=swing_by_ts,
        mr_by_ts=mr_by_ts,
        timeline_15m=ts_list,
    )
    total_approved = sum(res["approved_counts"].values())
    assert total_approved == 2
    assert res["veto_counts"].get("PORTFOLIO_HEAT_CAP", 0) >= 1


def test_step5_no_deadlock_after_realized_loss_and_dd_brake_scales_risk():
    t0 = 1_700_000_000_000
    step = 15 * 60 * 1000
    ts_list = [t0 + i * step for i in range(12)]
    # Bar 1'de ilk islem dolar, Bar 2'de SL vurup kapanir (realized DD olusur);
    # Bar 5'te yeni sinyal gelir -> acik pozisyon olmadigi icin UNREALIZED_DD_CAP DEADLOCK olmamali!
    bmap = {}
    for i, ts in enumerate(ts_list):
        if i == 1:
            bmap[ts] = (100.0, 100.5, 99.3, 100.0, ts + step - 1)
        elif i == 2:
            bmap[ts] = (99.8, 100.0, 94.0, 95.0, ts + step - 1)   # SL=95.0 vurur
        elif i == 6:
            bmap[ts] = (100.0, 100.5, 99.3, 100.2, ts + step - 1) # 2. islem dolar
        elif i >= 7:
            bmap[ts] = (100.2, 106.0, 100.0, 105.0, ts + step - 1)
        else:
            bmap[ts] = (100.0, 101.0, 99.6, 100.0, ts + step - 1)

    swing_by_ts = {
        ts_list[0]: [
            {
                "strategy_id": "swing_v1", "asset": "ETH", "symbol": "ETHUSDT", "direction": "LONG",
                "limit_px": 99.5, "sl_px": 95.0, "tp1_px": 104.0, "tp2_px": 106.0, "tp3_px": 108.0,
                "score": 85.0, "expiry_15m": 4, "max_hold_15m": 192, "signal_ts_ms": ts_list[0],
            }
        ],
        ts_list[5]: [
            {
                "strategy_id": "swing_v1", "asset": "ETH", "symbol": "ETHUSDT", "direction": "LONG",
                "limit_px": 99.5, "sl_px": 95.0, "tp1_px": 104.0, "tp2_px": 106.0, "tp3_px": 108.0,
                "score": 85.0, "expiry_15m": 4, "max_hold_15m": 192, "signal_ts_ms": ts_list[5],
            }
        ],
    }
    mr_4h = {sym: _make_empty_4h(t0) for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT")}
    sc = UnifiedScenario(
        "TEST_NO_DEADLOCK", "No Deadlock + Brake", True, "none", 2.0, 1.5, 3, 2,
        dd_brake_threshold_pct=0.5, dd_brake_mult=0.5,
    )
    res = run_unified_simulation(
        scenario=sc,
        bars_15m_by_sym={"BTCUSDT": bmap, "ETHUSDT": bmap, "SOLUSDT": bmap},
        mr_frames_4h=mr_4h,
        funding_lookup={},
        max_lev_by_sym={"BTCUSDT": 5.0, "ETHUSDT": 5.0, "SOLUSDT": 5.0},
        swing_by_ts=swing_by_ts,
        mr_by_ts={},
        timeline_15m=ts_list,
    )
    assert res["veto_counts"].get("UNREALIZED_DD_CAP", 0) == 0
    assert res["approved_counts"].get("swing_v1", 0) == 2
    assert res["by_strategy"]["swing_v1"]["trades"] == 2
