from __future__ import annotations

from src.risk.portfolio_coordinator import (
    CoordinatorConfig,
    OpenPositionSnapshot,
    PortfolioCoordinator,
    PortfolioRiskState,
)
from src.strategy.base import StrategyIntent


def _intent(
    *,
    strategy_id: str = "swing_v1",
    asset: str = "BTC",
    symbol: str = "BTCUSDT",
    direction: str = "LONG",
    score: float = 80.0,
    risk_r: float = 1.0,
    asset_class: str = "crypto",
) -> StrategyIntent:
    sl = 98.0 if direction == "LONG" else 102.0
    tp = 104.0 if direction == "LONG" else 96.0
    return StrategyIntent(
        strategy_id=strategy_id,
        variant_id="v1",
        asset=asset,
        symbol=symbol,
        timeframe="15m",
        direction=direction,  # type: ignore[arg-type]
        entry_price=100.0,
        stop_loss=sl,
        tp1=tp,
        score=score,
        risk_r=risk_r,
        metadata={"asset_class": asset_class},
    )


def test_coordinator_enforces_heat_cap_with_highest_score_priority():
    coord = PortfolioCoordinator(CoordinatorConfig(max_portfolio_heat_r=2.0, default_strategy_budget_r=2.0))
    state = PortfolioRiskState(
        open_positions=(
            OpenPositionSnapshot("GOLD", "XAUUSDT", "commodity", "LONG", "swing_v1", risk_r=1.0),
        )
    )
    # Kalan heat 1.0R -> yuksek skorlu ETH (88) onaylanmali, BTC (75) heat limitine takilmali
    decisions = coord.coordinate(
        [
            _intent(asset="BTC", symbol="BTCUSDT", score=75.0, risk_r=1.0),
            _intent(asset="ETH", symbol="ETHUSDT", score=88.0, risk_r=1.0),
        ],
        state,
    )
    by_sym = {d.intent.symbol: d for d in decisions}
    assert by_sym["ETHUSDT"].approved is True
    assert by_sym["BTCUSDT"].approved is False
    assert any("PORTFOLIO_HEAT_CAP" in r for r in by_sym["BTCUSDT"].rejection_reasons)


def test_coordinator_blocks_same_asset_opposite_direction_conflict():
    coord = PortfolioCoordinator()
    state = PortfolioRiskState()
    # Ayni turda BTC icin LONG (85) ve SHORT (78) geldi -> yuksek skorlu LONG gecer, SHORT cakismadan reddedilir
    decisions = coord.coordinate(
        [
            _intent(strategy_id="swing_v1", asset="BTC", symbol="BTCUSDT", direction="LONG", score=85.0),
            _intent(strategy_id="mean_rev_v1", asset="BTC", symbol="BTCUSDT", direction="SHORT", score=78.0),
        ],
        state,
    )
    assert decisions[0].approved is True
    assert decisions[0].intent.direction == "LONG"
    assert decisions[1].approved is False
    assert any("OPPOSITE_DIRECTION_CONFLICT" in r for r in decisions[1].rejection_reasons)


def test_coordinator_enforces_crypto_correlation_cap():
    coord = PortfolioCoordinator(
        CoordinatorConfig(max_portfolio_heat_r=4.0, max_open_positions=4, max_same_direction_crypto=2, default_strategy_budget_r=4.0)
    )
    decisions = coord.coordinate(
        [
            _intent(asset="BTC", symbol="BTCUSDT", direction="LONG", score=90.0),
            _intent(asset="ETH", symbol="ETHUSDT", direction="LONG", score=85.0),
            _intent(asset="SOL", symbol="SOLUSDT", direction="LONG", score=80.0),
            _intent(asset="GOLD", symbol="XAUUSDT", direction="LONG", score=75.0, asset_class="commodity"),
        ],
        PortfolioRiskState(),
    )
    by_sym = {d.intent.symbol: d for d in decisions}
    assert by_sym["BTCUSDT"].approved is True
    assert by_sym["ETHUSDT"].approved is True
    assert by_sym["SOLUSDT"].approved is False
    assert any("CRYPTO_CORRELATION_CAP" in r for r in by_sym["SOLUSDT"].rejection_reasons)
    # Emtia (GOLD) kripto korelasyon limitinden etkilenmemeli
    assert by_sym["XAUUSDT"].approved is True


def test_coordinator_circuit_breakers_kill_switch_daily_loss_and_streaks():
    coord = PortfolioCoordinator(
        CoordinatorConfig(
            max_consecutive_losses_strategy=3,
            max_consecutive_losses_portfolio=5,
            daily_loss_limit_r=-3.0,
        )
    )

    # 1) Strateji seri kayip sigortasi: swing_v1 durur, mean_rev_v1 devam edebilir
    st_strat = PortfolioRiskState(strategy_consecutive_losses={"swing_v1": 3, "mean_rev_v1": 0})
    d1 = coord.coordinate(
        [
            _intent(strategy_id="swing_v1", asset="BTC", symbol="BTCUSDT", score=90.0),
            _intent(strategy_id="mean_rev_v1", asset="ETH", symbol="ETHUSDT", score=80.0),
        ],
        st_strat,
    )
    by_id = {d.intent.strategy_id: d for d in d1}
    assert by_id["swing_v1"].approved is False
    assert any("STRATEGY_LOSS_STREAK" in r for r in by_id["swing_v1"].rejection_reasons)
    assert by_id["mean_rev_v1"].approved is True

    # 2) Gunluk zarar + portfoy seri kaybi + kill switch
    st_hard = PortfolioRiskState(
        daily_realized_r=-3.2,
        portfolio_consecutive_losses=5,
        kill_switch_active=True,
    )
    d2 = coord.coordinate([_intent(strategy_id="mean_rev_v1")], st_hard)
    assert d2[0].approved is False
    joined = " ".join(d2[0].rejection_reasons)
    assert "KILL_SWITCH_ACTIVE" in joined
    assert "DAILY_LOSS_LIMIT" in joined
    assert "PORTFOLIO_LOSS_STREAK" in joined


def test_coordinator_enforces_per_strategy_r_budget():
    coord = PortfolioCoordinator(
        CoordinatorConfig(
            max_portfolio_heat_r=4.0,
            strategy_budgets_r={"mean_rev_v1": 1.0},
        )
    )
    decisions = coord.coordinate(
        [
            _intent(strategy_id="mean_rev_v1", asset="BTC", symbol="BTCUSDT", score=88.0, risk_r=1.0),
            _intent(strategy_id="mean_rev_v1", asset="ETH", symbol="ETHUSDT", score=84.0, risk_r=1.0),
        ],
        PortfolioRiskState(),
    )
    assert decisions[0].approved is True
    assert decisions[1].approved is False
    assert any("STRATEGY_BUDGET_R" in r for r in decisions[1].rejection_reasons)
