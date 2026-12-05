"""Faz A doğrulama laboratuvarı, nötr emtia funding ve Walk-Forward OOS aktarım testleri."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from src.backtest.costs import CostModelConfig
from src.backtest.engine import BacktestConfig, BacktestEngine, BacktestResult, CompletedTrade, EquityPoint
from src.backtest.validation import (
    compute_buy_and_hold_benchmark,
    compute_extended_metrics,
    run_chronological_tvt_split,
    run_monte_carlo_simulation,
)
from src.backtest.walk_forward import run_walk_forward_validation
from src.core.config import load_config
from src.core.time_utils import utc_to_ms
from src.strategy.models import SignalDirection

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_trade(
    asset: str,
    direction: SignalDirection,
    gross: float,
    fee: float,
    slip: float,
    risk: float = 10.0,
    exit_reason: str = "TP3_FULL",
    regime_1h: str = "TREND_UP",
) -> CompletedTrade:
    t0 = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    net = gross - fee - slip
    return CompletedTrade(
        asset=asset,
        symbol=f"{asset}USDT",
        direction=direction,
        entry_time_utc=t0,
        exit_time_utc=t0 + timedelta(hours=6),
        ideal_entry_price=100.0,
        entry_price=100.0,
        avg_exit_price=102.0 if net > 0 else 99.0,
        initial_stop_loss=98.0 if direction == SignalDirection.LONG else 102.0,
        quantity=5.0,
        notional_usd=500.0,
        leverage=2,
        planned_risk_usd=risk,
        gross_pnl_usd=gross,
        commission_usd=fee,
        slippage_usd=slip,
        funding_usd=0.0,
        net_pnl_usd=net,
        r_multiple=net / risk,
        exit_reason=exit_reason,
        tp1_hit=net > 0,
        tp2_hit=net > 0,
        tp3_hit=exit_reason == "TP3_FULL",
        bars_held=24,
        signal_score=78.0,
        mtf_alignment_level="FULL_ALIGN",
        entry_regime_1h=regime_1h,
    )


def test_commodity_default_funding_is_neutral_zero() -> None:
    """Emtialarda yapay SHORT avantajı olmaması için varsayılan funding 0.0 olmalıdır."""
    costs = CostModelConfig()
    assert costs.default_commodity_funding_8h == 0.0
    assert costs.default_crypto_funding_8h == pytest.approx(0.0001)


def test_walk_forward_preserves_limit_and_tp2_lock_in_oos_config() -> None:
    """Walk-Forward OOS katmanı entry_order_type, limit_expiry ve move_sl_to_tp1_after_tp2 alanlarını korumalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    n = 160
    open_ms = [utc_to_ms(start + timedelta(minutes=15 * i)) for i in range(n)]
    df = pd.DataFrame(
        {
            "open_time_ms": open_ms,
            "close_time_ms": [m + 15 * 60 * 1000 - 1 for m in open_ms],
            "open": np.full(n, 100.0),
            "high": np.full(n, 101.0),
            "low": np.full(n, 99.0),
            "close": np.full(n, 100.0),
            "volume": np.full(n, 1000.0),
        }
    )

    seen_cfgs: list[BacktestConfig] = []
    empty_res = BacktestResult([], [], 1000.0, 1000.0, start, start, 0, 0, 0, 0, {}, [])

    def _spy_run(self: BacktestEngine, *args: object, **kwargs: object) -> BacktestResult:
        seen_cfgs.append(self.cfg)
        return empty_res

    custom_bt_cfg = BacktestConfig(
        initial_equity_usd=1000.0,
        entry_order_type="limit",
        limit_expiry_bars_15m=6,
        move_sl_to_tp1_after_tp2=True,
        warmup_bars_15m=5,
    )

    with patch.object(BacktestEngine, "run", _spy_run):
        run_walk_forward_validation(
            assets_frames={"BTC": {"1d": df, "4h": df, "1h": df, "15m": df}},
            asset_profiles={"BTC": cfg.assets.assets["BTC"]},
            strategy_cfg=cfg.strategy,
            risk_cfg=cfg.settings.risk,
            safety_cfg=cfg.settings.safety,
            backtest_cfg=custom_bt_cfg,
            n_folds=2,
            candidate_min_scores=[70.0],
        )

    assert len(seen_cfgs) >= 4
    assert all(c.entry_order_type == "limit" for c in seen_cfgs)
    assert all(c.limit_expiry_bars_15m == 6 for c in seen_cfgs)
    assert all(c.move_sl_to_tp1_after_tp2 is True for c in seen_cfgs)


def test_extended_metrics_computes_recovery_factor_and_fee_to_gross() -> None:
    """Recovery Factor, Fee/Gross oranı ve yön/varlık kırılımları elle hesaplanan değerle tutarlı olmalıdır."""
    t1 = _make_trade("BTC", SignalDirection.LONG, gross=50.0, fee=4.0, slip=2.0)   # net +44
    t2 = _make_trade("ETH", SignalDirection.SHORT, gross=-20.0, fee=3.0, slip=1.0, exit_reason="STOP_LOSS", regime_1h="TREND_DOWN")  # net -24
    t3 = _make_trade("GOLD", SignalDirection.SHORT, gross=40.0, fee=3.0, slip=1.0, regime_1h="TREND_DOWN")  # net +36
    # Toplam brüt = 70, toplam fee = 10, toplam slip = 4, net = +56

    t0 = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    curve = [
        EquityPoint(t0, 1044.0, 1044.0, 0.0, 0, 0.0),
        EquityPoint(t0 + timedelta(days=1), 1020.0, 1020.0, 0.0, 0, (24.0 / 1044.0) * 100.0),
        EquityPoint(t0 + timedelta(days=2), 1056.0, 1056.0, 0.0, 0, 0.0),
    ]
    res = BacktestResult([t1, t2, t3], curve, 1000.0, 1056.0, t0, t0 + timedelta(days=2), 3, 3, 0, 0, {}, [])

    m = compute_extended_metrics(res)
    assert m.net_profit_usd == pytest.approx(56.0)
    assert m.max_drawdown_usd == pytest.approx(24.0)
    assert m.recovery_factor == pytest.approx(56.0 / 24.0)
    assert m.fee_to_gross_pct == pytest.approx((10.0 / 70.0) * 100.0)
    assert m.cost_to_gross_pct == pytest.approx((14.0 / 70.0) * 100.0)
    assert m.by_direction["LONG"].net_pnl_usd == pytest.approx(44.0)
    assert m.by_direction["SHORT"].net_pnl_usd == pytest.approx(12.0)
    assert set(m.by_asset.keys()) == {"BTC", "ETH", "GOLD"}


def test_monte_carlo_is_deterministic_and_reports_valid_bounds() -> None:
    """Monte Carlo aynı seed ile birebir aynı sonucu vermeli ve olasılıklar [0, 100] aralığında olmalıdır."""
    trades = [
        _make_trade("BTC", SignalDirection.SHORT, gross=30.0, fee=2.0, slip=1.0)
        if i % 2 == 0
        else _make_trade("BTC", SignalDirection.SHORT, gross=-12.0, fee=2.0, slip=1.0)
        for i in range(20)
    ]
    mc1 = run_monte_carlo_simulation(trades, initial_equity_usd=1000.0, n_simulations=300, seed=123)
    mc2 = run_monte_carlo_simulation(trades, initial_equity_usd=1000.0, n_simulations=300, seed=123)

    assert mc1 == mc2
    assert mc1.prob_profitable_pct > 70.0
    assert mc1.shuffle_dd_median_pct <= mc1.shuffle_dd_p95_pct <= mc1.shuffle_dd_p99_pct
    assert mc1.bootstrap_return_p05_pct <= mc1.bootstrap_return_median_pct <= mc1.bootstrap_return_p95_pct


def test_chronological_tvt_split_is_strictly_ordered_without_overlap() -> None:
    """Train < Validation < Test pencereleri kronolojik sırada ve örtüşmesiz olmalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    n = 120
    open_ms = [utc_to_ms(start + timedelta(minutes=15 * i)) for i in range(n)]
    df = pd.DataFrame(
        {
            "open_time_ms": open_ms,
            "close_time_ms": [m + 15 * 60 * 1000 - 1 for m in open_ms],
            "open": np.full(n, 100.0),
            "high": np.full(n, 101.0),
            "low": np.full(n, 99.0),
            "close": np.full(n, 100.0),
            "volume": np.full(n, 1000.0),
        }
    )

    bt_cfg = BacktestConfig(warmup_bars_15m=10)
    empty_res = BacktestResult([], [], 1000.0, 1000.0, start, start, 0, 0, 0, 0, {}, [])

    with patch.object(BacktestEngine, "run", return_value=empty_res):
        segs = run_chronological_tvt_split(
            assets_frames={"BTC": {"1d": df, "4h": df, "1h": df, "15m": df}},
            asset_profiles={"BTC": cfg.assets.assets["BTC"]},
            strategy_cfg=cfg.strategy,
            risk_cfg=cfg.settings.risk,
            safety_cfg=cfg.settings.safety,
            backtest_cfg=bt_cfg,
        )

    assert len(segs) == 3
    assert segs[0].end_utc < segs[1].start_utc
    assert segs[1].end_utc < segs[2].start_utc


def test_buy_and_hold_benchmark_computes_return_and_regime_distribution() -> None:
    """Buy-and-Hold getirisi, max DD ve rejim yüzdeleri doğru hesaplanmalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    closes = [100.0, 100.0, 120.0, 90.0, 110.0]  # warmup=1 sonrası: 100 -> 110 (+10%), DD: 120->90 (%25)
    open_ms = [utc_to_ms(start + timedelta(minutes=15 * i)) for i in range(len(closes))]
    df = pd.DataFrame(
        {
            "open_time_ms": open_ms,
            "close_time_ms": [m + 15 * 60 * 1000 - 1 for m in open_ms],
            "close": closes,
            "regime": ["RANGING", "TREND_UP", "TREND_UP", "TREND_DOWN", "RANGING"],
        }
    )

    bms = compute_buy_and_hold_benchmark(
        assets_frames={"BTC": {"15m": df, "1h": df, "4h": df, "1d": df}},
        asset_profiles={"BTC": cfg.assets.assets["BTC"]},
        warmup_bars_15m=1,
    )
    assert len(bms) == 1
    assert bms[0].buy_hold_return_pct == pytest.approx(10.0)
    assert bms[0].buy_hold_max_dd_pct == pytest.approx(25.0)
    assert sum(bms[0].regime_1h_pct.values()) == pytest.approx(100.0)

def test_parse_asset_overrides_updates_target_profiles_without_side_effects() -> None:
    """parse_asset_overrides CLI girdisini doğru tiplere çevirip hedef profilleri yan etkisiz güncellemeli."""
    from scripts.run_validation_lab import parse_asset_overrides

    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    gold_prof = cfg.assets.assets["GOLD"]
    orig_min_stop = gold_prof.min_stop_pct_override
    orig_sl_mult = gold_prof.sl_atr_mult_override
    profiles = {"GOLD": gold_prof}

    raw = ["GOLD:min_stop_pct_override=1.45,sl_atr_mult_override=2.40,min_score_override=null,symbol_verified=true"]
    updated = parse_asset_overrides(raw, profiles)

    assert updated["GOLD"] is not gold_prof
    assert updated["GOLD"].min_stop_pct_override == pytest.approx(1.45)
    assert updated["GOLD"].sl_atr_mult_override == pytest.approx(2.40)
    assert updated["GOLD"].min_score_override is None
    assert updated["GOLD"].symbol_verified is True
    # Orijinal nesne değişmemiş olmalı
    assert gold_prof.min_stop_pct_override == orig_min_stop
    assert gold_prof.sl_atr_mult_override == orig_sl_mult
