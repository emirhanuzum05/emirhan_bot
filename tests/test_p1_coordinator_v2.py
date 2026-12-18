from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.core.config import load_config
from src.risk.portfolio_coordinator import (
    CoordinatorConfig,
    OpenPositionSnapshot,
    PortfolioCoordinator,
    PortfolioRiskState,
    RollingCorrelationTracker,
)
from src.strategy.base import StrategyIntent


def _intent(
    symbol: str = "BTCUSDT",
    asset: str = "BTC",
    direction: str = "LONG",
    score: float = 75.0,
    risk_r: float = 0.75,
    strategy_id: str = "mean_rev_4h_v1",
    expected_net_edge_r: float | None = None,
    edge_uncertainty_r: float = 0.0,
    edge_sample_size: int = 0,
    estimated_cost_r: float = 0.0,
) -> StrategyIntent:
    entry = 100.0
    sl = 95.0 if direction == "LONG" else 105.0
    tp = 105.0 if direction == "LONG" else 95.0
    return StrategyIntent(
        strategy_id=strategy_id,
        variant_id="v1",
        asset=asset,
        symbol=symbol,
        timeframe="4h",
        direction=direction,  # type: ignore[arg-type]
        entry_price=entry,
        stop_loss=sl,
        tp1=tp,
        score=score,
        risk_r=risk_r,
        expected_net_edge_r=expected_net_edge_r,
        edge_uncertainty_r=edge_uncertainty_r,
        edge_sample_size=edge_sample_size,
        estimated_cost_r=estimated_cost_r,
    )


def test_coordinator_loads_exact_yaml_risk_settings():
    cfg = load_config(config_dir=Path("config"), env_file=None)
    cc = CoordinatorConfig.from_risk_settings(cfg.settings.risk)
    assert cc.config_source == "settings.yaml:risk"
    assert cc.max_open_positions == cfg.settings.risk.max_open_positions == 3
    assert cc.max_same_direction_crypto == cfg.settings.risk.max_same_direction_correlated == 1
    assert cc.max_portfolio_heat_r == 2.0
    assert cc.daily_loss_limit_r == pytest.approx(-3.0)
    assert cc.config_warnings == ()


def test_coordinator_strict_mode_fails_on_missing_risk_config():
    with pytest.raises(ValueError):
        CoordinatorConfig.from_risk_settings(None, strict=True)
    soft = CoordinatorConfig.from_risk_settings(None, strict=False)
    assert len(soft.config_warnings) >= 1


def test_pending_orders_reserve_heat_and_block_over_2r():
    coord = PortfolioCoordinator(
        CoordinatorConfig(
            max_portfolio_heat_r=2.0,
            max_open_positions=3,
            max_same_direction_crypto=3,
            default_strategy_budget_r=2.5,
        )
    )
    state = PortfolioRiskState(
        open_positions=(
            OpenPositionSnapshot("BTC", "BTCUSDT", "crypto", "LONG", "mean_rev_4h_v1", risk_r=0.75),
        ),
        pending_orders=(
            OpenPositionSnapshot("ETH", "ETHUSDT", "crypto", "LONG", "mean_rev_4h_v1", risk_r=0.75, is_pending=True),
        ),
    )
    snap = coord.compute_heat_snapshot(state)
    assert snap.open_position_heat_r == pytest.approx(0.75)
    assert snap.pending_order_heat_r == pytest.approx(0.75)
    assert snap.total_heat_r == pytest.approx(1.50)

    # 1.50R + 0.75R = 2.25R > 2.0R -> veto edilmeli
    dec = coord.coordinate([_intent("SOLUSDT", "SOL", "LONG", risk_r=0.75)], state)[0]
    assert not dec.approved
    assert any("PORTFOLIO_HEAT_CAP" in r for r in dec.rejection_reasons)


def test_rolling_correlation_tracker_caches_daily_and_blocks_high_corr_pair():
    rng = np.random.default_rng(11)
    base_ret = rng.normal(0.0, 0.01, size=400)
    btc = pd.Series(50000.0 * np.exp(np.cumsum(base_ret)))
    eth = pd.Series(3000.0 * np.exp(np.cumsum(base_ret * 0.95 + rng.normal(0.0, 0.002, size=400))))
    gold = pd.Series(2500.0 * np.exp(np.cumsum(rng.normal(0.0, 0.005, size=400))))

    tracker = RollingCorrelationTracker(lookback_bars_4h=360, refresh_interval_ms=24 * 3600 * 1000)
    t0 = 1_700_000_000_000
    m1 = tracker.get_matrix({"BTCUSDT": btc, "ETHUSDT": eth, "XAUUSDT": gold}, as_of_ms=t0)
    assert m1[("BTCUSDT", "ETHUSDT")] > 0.85
    assert abs(m1[("BTCUSDT", "XAUUSDT")]) < 0.30

    # 15 dakika sonra yeniden hesaplamaz (cache hit)
    m2 = tracker.get_matrix({"BTCUSDT": gold, "ETHUSDT": btc}, as_of_ms=t0 + 15 * 60 * 1000)
    assert m2 == m1
    assert tracker.last_computed_ms == t0

    # Yuksek korelasyon nedeniyle ETH LONG reddedilirken, dusuk korelasyonlu GOLD LONG onaylanmali
    coord = PortfolioCoordinator(
        CoordinatorConfig(
            max_portfolio_heat_r=2.0,
            max_open_positions=3,
            max_same_direction_crypto=1,
            correlation_threshold=0.70,
        )
    )
    state = PortfolioRiskState(
        open_positions=(OpenPositionSnapshot("BTC", "BTCUSDT", "crypto", "LONG", "swing_v1", risk_r=0.75),),
        correlation_matrix=m1,
    )
    decs = coord.coordinate(
        [_intent("ETHUSDT", "ETH", "LONG", score=90.0), _intent("XAUUSDT", "GOLD", "LONG", score=80.0)],
        state,
        asset_class_by_symbol={"ETHUSDT": "crypto", "XAUUSDT": "commodity"},
    )
    by_sym = {d.intent.symbol: d for d in decs}
    assert not by_sym["ETHUSDT"].approved
    assert any("CRYPTO_CORRELATION_CAP" in r for r in by_sym["ETHUSDT"].rejection_reasons)
    assert by_sym["XAUUSDT"].approved


def test_expected_net_edge_ranking_shrinks_low_sample_size():
    coord = PortfolioCoordinator(
        CoordinatorConfig(
            max_portfolio_heat_r=1.0,
            max_open_positions=1,
            use_edge_ranking=True,
            min_edge_sample_size=20,
            edge_uncertainty_penalty=1.0,
        )
    )
    # A: yuksek gorunen edge ama n=2 (yetersiz orneklem -> shrinkage 0.10 -> 0.08 - 0.15 = -0.07)
    # B: orta edge ama n=40 (tam guven -> 0.25 - 0.05 - 0.02 = +0.18) -> B kazanmali!
    a = _intent("BTCUSDT", "BTC", "LONG", score=95.0, risk_r=0.75, expected_net_edge_r=0.80, edge_uncertainty_r=0.15, edge_sample_size=2)
    b = _intent("ETHUSDT", "ETH", "LONG", score=70.0, risk_r=0.75, expected_net_edge_r=0.25, edge_uncertainty_r=0.05, edge_sample_size=40, estimated_cost_r=0.02)

    decs = coord.coordinate([a, b], PortfolioRiskState())
    assert decs[0].intent.symbol == "ETHUSDT" and decs[0].approved
    assert decs[1].intent.symbol == "BTCUSDT" and not decs[1].approved


def test_unrealized_drawdown_cap_vetoes_new_entries():
    coord = PortfolioCoordinator(CoordinatorConfig(max_unrealized_drawdown_pct=8.0))
    state = PortfolioRiskState(unrealized_drawdown_pct=-8.5)
    dec = coord.coordinate([_intent()], state)[0]
    assert not dec.approved
    assert any("UNREALIZED_DD_CAP" in r for r in dec.rejection_reasons)
