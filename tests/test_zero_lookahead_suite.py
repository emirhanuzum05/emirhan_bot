from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from src.backtest.costs import CostModelConfig
from src.backtest.engine import BacktestConfig, BacktestEngine
from src.backtest.walk_forward import run_walk_forward_validation
from src.core.config import load_config
from src.core.time_utils import utc_to_ms
from src.data.data_hub import DataHub
from src.strategy.base import StrategyContext
from src.strategy.funding_oi_crowding_4h import FundingOICrowding4hStrategy, FundingOICrowdingConfig
from src.strategy.mean_reversion_4h import CryptoMeanReversion4hStrategy
from src.strategy.mtf import get_latest_closed_row_pos
from src.strategy.signal_engine import SignalEngine


def _make_ohlcv_4h(n: int = 200, seed: int = 7, dip_idx: int | None = 160) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    t0 = 1_700_000_000_000
    step = 4 * 3600 * 1000
    # RANGING yatay seri + dip_idx barinda rejimi bozmayan Z <= -2.5 dip
    closes = 100.0 + rng.normal(0.0, 0.25, size=n)
    if dip_idx is not None and 0 <= dip_idx < n:
        closes[dip_idx] = 99.15
    rows = []
    for i in range(n):
        op = t0 + i * step
        c = float(closes[i])
        rows.append(
            {
                "open_time_ms": op,
                "close_time_ms": op + step - 1,
                "open": c,
                "high": c + 0.6,
                "low": c - 0.6,
                "close": c,
                "volume": 1000.0,
            }
        )
    return pd.DataFrame(rows)


def _eval_mr_at(df: pd.DataFrame, bar_idx: int):
    hub = DataHub()
    hub.put_ohlcv("BTCUSDT", "4h", df)
    as_of_ms = int(df.iloc[bar_idx]["close_time_ms"])
    ctx = StrategyContext("BTC", "BTCUSDT", "crypto", as_of_ms, datetime.now(timezone.utc), "RANGING")
    return CryptoMeanReversion4hStrategy().evaluate(hub, ctx)


def _get_real_or_synthetic_signal_slice() -> tuple[pd.DataFrame, int]:
    """Gercek SQLite 4h verisinden (varsa) kesin sinyal ureten bir bar + 30 gelecek barlik pencere dondurur."""
    from src.data.storage import MarketDataStorage

    db_p = Path("data/market_data.db")
    if db_p.exists():
        raw = MarketDataStorage(db_path=db_p).load_ohlcv("BTCUSDT", "4h").sort_values("open_time_ms").reset_index(drop=True)
        if len(raw) >= 260:
            # Son 400 bar icinde gercek bir mean_rev_4h_v1 sinyali bul (arkasinda en az 30 gelecek bar olsun)
            strat = CryptoMeanReversion4hStrategy()
            hub = DataHub()
            hub.put_ohlcv("BTCUSDT", "4h", raw)
            for idx in range(len(raw) - 35, max(150, len(raw) - 500), -1):
                as_of = int(raw.iloc[idx]["close_time_ms"])
                ctx = StrategyContext("BTC", "BTCUSDT", "crypto", as_of, datetime.now(timezone.utc), "RANGING")
                if strat.evaluate(hub, ctx) is not None:
                    start = max(0, idx - 220)
                    sl = raw.iloc[start : idx + 31].reset_index(drop=True)
                    return sl, idx - start
    # Yedek sentetik seri
    return _make_ohlcv_4h(200), 160


def test_1_truncating_future_bars_does_not_change_past_signals():
    """Madde 1: Gelecek mumlari veri setinden cikardiginda gecmis sinyaller degismemeli."""
    df_full, sig_idx = _get_real_or_synthetic_signal_slice()
    df_trunc = df_full.iloc[: sig_idx + 1].copy()
    s_full = _eval_mr_at(df_full, sig_idx)
    s_trunc = _eval_mr_at(df_trunc, sig_idx)
    assert s_full is not None and s_trunc is not None
    assert s_full.direction == s_trunc.direction
    assert s_full.entry_price == s_trunc.entry_price
    assert s_full.stop_loss == s_trunc.stop_loss
    assert s_full.tp1 == s_trunc.tp1
    assert s_full.score == s_trunc.score


def test_2_mutating_future_ohlcv_randomly_does_not_change_past_signals():
    """Madde 2: Gelecek mumlarin OHLCV degerlerini rastgele degistirmek gecmis sinyalleri degistirmemeli."""
    df_full, sig_idx = _get_real_or_synthetic_signal_slice()
    df_mut = df_full.copy()
    n_future = len(df_mut) - (sig_idx + 1)
    assert n_future >= 10
    rng = np.random.default_rng(999)
    df_mut.loc[sig_idx + 1 :, ["open", "high", "low", "close"]] = rng.uniform(500.0, 900.0, size=(n_future, 4))
    df_mut.loc[sig_idx + 1 :, "volume"] = 9_999_999.0

    s_full = _eval_mr_at(df_full, sig_idx)
    s_mut = _eval_mr_at(df_mut, sig_idx)
    assert s_full is not None and s_mut is not None
    assert s_full == s_mut


def test_3_unclosed_bar_with_close_time_gt_as_of_ms_is_never_used():
    """Madde 3: close_time_ms > as_of_ms olan mum hicbir strateji tarafindan kullanilmamali."""
    df = _make_ohlcv_4h(170)
    hub = DataHub()
    hub.put_ohlcv("BTCUSDT", "4h", df)
    # 160. barin kapanisindan 1 ms once -> 160. bar HENUZ KAPANMAMIS
    as_of_before_close = int(df.iloc[160]["close_time_ms"]) - 1
    closed = hub.get_closed("BTCUSDT", "4h", as_of_ms=as_of_before_close)
    assert len(closed) == 160
    assert int(closed["close_time_ms"].max()) <= as_of_before_close

    # 160. barin dip sinyali henuz kapanmadigi icin uretilmemeli
    ctx = StrategyContext("BTC", "BTCUSDT", "crypto", as_of_before_close, datetime.now(timezone.utc), "RANGING")
    assert CryptoMeanReversion4hStrategy().evaluate(hub, ctx) is None


def test_4_funding_and_oi_respect_strict_accessible_timestamp():
    """Madde 4: Funding ve OI verileri yalnizca erisilebilir timestamp (<= as_of_ms) uzerinden okunmali."""
    t0 = 1_700_000_000_000
    step_4h = 4 * 3600 * 1000
    df_4h = _make_ohlcv_4h(60, dip_idx=None)
    as_of_ms = int(df_4h.iloc[50]["close_time_ms"])

    # Gelecekte (as_of_ms + 1 saat) asiri funding ve OI sicramasi ekle
    step_8h = 8 * 3600 * 1000
    f_past = pd.DataFrame(
        {
            "funding_time_ms": [as_of_ms - (100 - i) * step_8h for i in range(100)],
            "funding_rate": np.zeros(100),
        }
    )
    f_future = pd.DataFrame({"funding_time_ms": [as_of_ms + 3600_000], "funding_rate": [0.05]})
    oi_past = pd.DataFrame(
        {
            "timestamp_ms": [as_of_ms - (30 - i) * 3600_000 for i in range(31)],
            "open_interest": np.full(31, 1000.0),
        }
    )
    oi_future = pd.DataFrame({"timestamp_ms": [as_of_ms + 3600_000], "open_interest": [5000.0]})

    hub = DataHub()
    hub.put_ohlcv("BTCUSDT", "4h", df_4h)
    hub.put_funding("BTCUSDT", pd.concat([f_past, f_future], ignore_index=True))
    hub.put_derivatives("BTCUSDT", "1h", pd.concat([oi_past, oi_future], ignore_index=True))

    f_seen = hub.get_funding("BTCUSDT", as_of_ms=as_of_ms)
    oi_seen = hub.get_derivatives("BTCUSDT", period="1h", as_of_ms=as_of_ms)
    assert f_seen is not None and int(f_seen["funding_time_ms"].max()) <= as_of_ms
    assert oi_seen is not None and int(oi_seen["timestamp_ms"].max()) <= as_of_ms

    # Gelecekteki funding/OI sicramasi as_of_ms aninda sinyal tetikleyememeli
    strat = FundingOICrowding4hStrategy(FundingOICrowdingConfig(enabled=True, mode="SHADOW"))
    ctx = StrategyContext("BTC", "BTCUSDT", "crypto", as_of_ms, datetime.now(timezone.utc), "UNKNOWN")
    assert strat.evaluate(hub, ctx) is None


def test_5_incomplete_1d_bar_never_leaks_into_4h_decision():
    """Madde 5: Tamamlanmamis 1d mum 4h kararlarina sizmamali."""
    day1_open = utc_to_ms(datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc))
    day1_close = utc_to_ms(datetime(2026, 11, 2, 0, 0, tzinfo=timezone.utc)) - 1
    day2_close = utc_to_ms(datetime(2026, 11, 3, 0, 0, tzinfo=timezone.utc)) - 1
    close_1d = np.array([day1_close, day2_close], dtype=np.int64)

    # 2 Kasim saat 12:00 UTC 4h mumu kapanisinda 2 Kasim'in 1d mumu HENUZ KAPANMAMISTIR -> 1 Kasim (idx=0) donmeli
    bar_4h_midday_close = utc_to_ms(datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc)) - 1
    assert get_latest_closed_row_pos(close_1d, bar_4h_midday_close) == 0

    # 2 Kasim saat 23:59:59.999 UTC'de 2 Kasim 1d mumu artik kapanmistir -> idx=1 donmeli
    assert get_latest_closed_row_pos(close_1d, day2_close) == 1
    # 1 Kasim gun ortasinda henuz hic kapanmis 1d mum yoktur -> None
    assert get_latest_closed_row_pos(close_1d, day1_open + 4 * 3600 * 1000) is None


def test_6_and_7_no_retroactive_fill_in_signal_bar_and_tp_sl_independent_of_entry():
    """Madde 6 & 7: Emir sinyal mumunda geriye donuk dolmamali; TP/SL gelecek bilgisi giris kararini degistirmemeli."""
    from tests.test_p0_cost_execution import _build_signal, _make_bars

    cfg = load_config(config_dir=Path("config"), env_file=None)
    start = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    # Sinyal bari idx=12 (low=90 -> limit 99.5'in cok altinda ama sinyal barinda DOLAMAZ!).
    # Sonraki bar idx=13'te limit 99.5'e inip doluyor; idx=14'te iki farkli gelecek (TP vs SL) test ediliyor.
    base_bars = [(100.0, 101.0, 99.6, 100.0)] * 12 + [(100.0, 101.0, 90.0, 100.0), (100.0, 100.5, 99.3, 100.2)]
    bars_tp_future = base_bars + [(100.2, 120.0, 100.0, 118.0)]
    bars_sl_future = base_bars + [(100.2, 100.3, 90.0, 91.0)]

    def _run_with(bars_15m):
        df_15m = _make_bars(start, bars_15m, 15)
        prior = start - timedelta(days=2)
        frames = {
            "15m": df_15m,
            "1h": _make_bars(prior, [(100.0, 102.0, 98.0, 100.5)], 60),
            "4h": _make_bars(prior, [(100.0, 102.0, 98.0, 100.5)], 240),
            "1d": _make_bars(prior, [(100.0, 102.0, 98.0, 100.5)], 1440),
        }
        sig_ms = int(df_15m.iloc[12]["open_time_ms"])
        sig_dt = datetime.fromtimestamp(sig_ms / 1000.0, tz=timezone.utc)
        fired = {"ok": False}

        def _fake(self, asset, profile, row_1d, row_4h, row_1h, row_15m, prev_15m=None, last_signal_time_by_dir=None):
            if int(row_15m["open_time_ms"]) == sig_ms and not fired["ok"]:
                fired["ok"] = True
                return _build_signal(True, sig_dt)
            return _build_signal(False, sig_dt)

        bt_cfg = BacktestConfig(
            entry_order_type="limit",
            limit_expiry_bars_15m=1,
            require_limit_trade_through=True,
            limit_trade_through_bps=1.0,
            allow_limit_gap_taker_fill=False,
            warmup_bars_15m=10,
            costs=CostModelConfig(slippage_bps=3.0),
        )
        eng = BacktestEngine(cfg.strategy, cfg.settings.risk, cfg.settings.safety, bt_cfg)
        with patch.object(SignalEngine, "evaluate_snapshot", _fake):
            return eng.run({"ETH": frames}, {"ETH": cfg.assets.assets["ETH"]}), sig_dt

    res_tp, sig_dt = _run_with(bars_tp_future)
    res_sl, _ = _run_with(bars_sl_future)
    assert len(res_tp.trades) == 1 and len(res_sl.trades) == 1
    # Madde 6: Giris zamani kesinlikle sinyal barindan SONRA (t+1) olmali
    assert res_tp.trades[0].entry_time_utc > sig_dt
    # Madde 7: Gelecekteki TP veya SL sonucu giris fiyati ve zamanini degistirmemeli
    assert res_tp.trades[0].entry_time_utc == res_sl.trades[0].entry_time_utc
    assert res_tp.trades[0].entry_price == res_sl.trades[0].entry_price == 99.5


def test_8_and_9_walk_forward_embargo_blocks_leakage_and_forbids_oos_optimization():
    """Madde 8 & 9: Walk-forward sinirinda embargo pozisyon sizintisini engellemeli; OOS'ta optimizasyon yapilmamali."""
    from tests.test_p0_cost_execution import _build_signal, _make_bars

    cfg = load_config(config_dir=Path("config"), env_file=None)
    start = datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc)
    # 600 adet 15m bar (~6.25 gun)
    bars_15m = [(100.0, 101.0, 99.0, 100.0)] * 600
    df_15m = _make_bars(start, bars_15m, 15)
    prior = start - timedelta(days=5)
    frames = {
        "15m": df_15m,
        "1h": _make_bars(prior, [(100.0, 102.0, 98.0, 100.5)], 60),
        "4h": _make_bars(prior, [(100.0, 102.0, 98.0, 100.5)], 240),
        "1d": _make_bars(prior, [(100.0, 102.0, 98.0, 100.5)], 1440),
    }

    run_calls: list[tuple[int | None, int | None, float]] = []
    orig_run = BacktestEngine.run

    def _spy_run(self, *args, **kwargs):
        run_calls.append(
            (kwargs.get("start_time_ms"), kwargs.get("end_time_ms"), float(self.strategy_cfg.thresholds.min_signal_score))
        )
        return orig_run(self, *args, **kwargs)

    def _no_sig(self, asset, profile, row_1d, row_4h, row_1h, row_15m, prev_15m=None, last_signal_time_by_dir=None):
        return _build_signal(False, start)

    bt_cfg = BacktestConfig(warmup_bars_15m=10, costs=CostModelConfig(slippage_bps=3.0))
    embargo_bars = 16  # 4 saatlik embargo ornegi
    with patch.object(BacktestEngine, "run", _spy_run), patch.object(SignalEngine, "evaluate_snapshot", _no_sig):
        wf = run_walk_forward_validation(
            assets_frames={"ETH": frames},
            asset_profiles={"ETH": cfg.assets.assets["ETH"]},
            strategy_cfg=cfg.strategy,
            risk_cfg=cfg.settings.risk,
            safety_cfg=cfg.settings.safety,
            backtest_cfg=bt_cfg,
            n_folds=2,
            candidate_min_scores=[60.0, 65.0, 70.0],
            embargo_bars_15m=embargo_bars,
        )

    assert len(wf.folds) == 2
    for fold in wf.folds:
        # Madde 8: OOS baslangici IS bitisinden en az embargo_bars * 15 dk sonra baslamali
        gap_minutes = (fold.oos_start_utc - fold.is_end_utc).total_seconds() / 60.0
        assert gap_minutes >= embargo_bars * 15

    # Madde 9: Her OOS penceresi yalnizca TEK bir sabit parametreyle (1 kez) calistirilmis olmali (optimizasyon yok)
    for fold in wf.folds:
        oos_s_ms = utc_to_ms(fold.oos_start_utc)
        oos_e_ms = utc_to_ms(fold.oos_end_utc)
        oos_calls = [c for c in run_calls if c[0] == oos_s_ms and c[1] == oos_e_ms]
        assert len(oos_calls) == 1
        assert oos_calls[0][2] == fold.selected_min_score
