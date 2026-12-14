from __future__ import annotations

from dataclasses import dataclass, field

from src.observability.schemas import Direction
from src.strategy.base import StrategyIntent


@dataclass(frozen=True)
class CoordinatorConfig:
    max_portfolio_heat_r: float = 3.0
    max_open_positions: int = 4
    max_positions_per_asset: int = 1
    max_same_direction_crypto: int = 2
    default_strategy_budget_r: float = 2.0
    strategy_budgets_r: dict[str, float] = field(default_factory=dict)
    max_consecutive_losses_strategy: int = 3
    max_consecutive_losses_portfolio: int = 5
    daily_loss_limit_r: float = -3.0


@dataclass(frozen=True)
class OpenPositionSnapshot:
    asset: str
    symbol: str
    asset_class: str
    direction: Direction
    strategy_id: str
    risk_r: float = 1.0


@dataclass(frozen=True)
class PortfolioRiskState:
    open_positions: tuple[OpenPositionSnapshot, ...] = ()
    daily_realized_r: float = 0.0
    portfolio_consecutive_losses: int = 0
    strategy_consecutive_losses: dict[str, int] = field(default_factory=dict)
    kill_switch_active: bool = False


@dataclass(frozen=True)
class CoordinationDecision:
    approved: bool
    intent: StrategyIntent
    allocated_risk_r: float
    rejection_reasons: tuple[str, ...] = ()


class PortfolioCoordinator:
    """Coklu strateji niyetlerini (StrategyIntent) tek merkezden risk, korelasyon ve heat limitleriyle suzer."""

    def __init__(self, cfg: CoordinatorConfig | None = None) -> None:
        self.cfg = cfg or CoordinatorConfig()

    def _strategy_budget(self, strategy_id: str) -> float:
        return float(self.cfg.strategy_budgets_r.get(strategy_id, self.cfg.default_strategy_budget_r))

    def coordinate(
        self,
        intents: list[StrategyIntent],
        state: PortfolioRiskState,
        asset_class_by_symbol: dict[str, str] | None = None,
    ) -> list[CoordinationDecision]:
        """Aday niyetleri yuksek skor onceligiyle siralar ve artimli (projected) portfoy durumuna gore onaylar."""
        ordered = sorted(intents, key=lambda x: (-x.score, x.strategy_id, x.symbol))
        projected: list[OpenPositionSnapshot] = list(state.open_positions)
        cls_map = {k.upper(): v for k, v in (asset_class_by_symbol or {}).items()}
        decisions: list[CoordinationDecision] = []

        for intent in ordered:
            reasons: list[str] = []
            sym = intent.symbol.upper()
            asset_cls = cls_map.get(sym, str(intent.metadata.get("asset_class", "crypto")))

            # 1. Global kill switch ve gunluk zarar sigortasi
            if state.kill_switch_active:
                reasons.append("KILL_SWITCH_ACTIVE")
            if state.daily_realized_r <= self.cfg.daily_loss_limit_r:
                reasons.append(
                    f"DAILY_LOSS_LIMIT ({state.daily_realized_r:.2f}R <= {self.cfg.daily_loss_limit_r:.2f}R)"
                )

            # 2. Seri kayip sigortalari (portfoy + strateji)
            if state.portfolio_consecutive_losses >= self.cfg.max_consecutive_losses_portfolio:
                reasons.append(
                    f"PORTFOLIO_LOSS_STREAK ({state.portfolio_consecutive_losses} >= {self.cfg.max_consecutive_losses_portfolio})"
                )
            strat_streak = int(state.strategy_consecutive_losses.get(intent.strategy_id, 0))
            if strat_streak >= self.cfg.max_consecutive_losses_strategy:
                reasons.append(
                    f"STRATEGY_LOSS_STREAK ({intent.strategy_id}: {strat_streak} >= {self.cfg.max_consecutive_losses_strategy})"
                )

            # 3. Toplam acik pozisyon limiti
            if len(projected) >= self.cfg.max_open_positions:
                reasons.append(f"MAX_OPEN_POSITIONS ({len(projected)} >= {self.cfg.max_open_positions})")

            # 4. Ayni varlik cakisma / yigilma engeli
            same_sym = [p for p in projected if p.symbol.upper() == sym]
            if any(p.direction != intent.direction for p in same_sym):
                reasons.append(f"OPPOSITE_DIRECTION_CONFLICT ({sym})")
            if len(same_sym) >= self.cfg.max_positions_per_asset:
                reasons.append(f"MAX_PER_ASSET ({sym}: {len(same_sym)} >= {self.cfg.max_positions_per_asset})")

            # 5. Kripto ayni yon korelasyon tavani
            if asset_cls == "crypto":
                same_dir_crypto = [
                    p for p in projected if p.asset_class == "crypto" and p.direction == intent.direction
                ]
                if len(same_dir_crypto) >= self.cfg.max_same_direction_crypto:
                    reasons.append(
                        f"CRYPTO_CORRELATION_CAP ({intent.direction}: {len(same_dir_crypto)} >= {self.cfg.max_same_direction_crypto})"
                    )

            # 6. Strateji R butcesi ve toplam portfoy heat tavani
            strat_heat = sum(p.risk_r for p in projected if p.strategy_id == intent.strategy_id)
            strat_cap = self._strategy_budget(intent.strategy_id)
            if strat_heat + intent.risk_r > strat_cap + 1e-9:
                reasons.append(f"STRATEGY_BUDGET_R ({strat_heat + intent.risk_r:.2f}R > {strat_cap:.2f}R)")

            total_heat = sum(p.risk_r for p in projected)
            if total_heat + intent.risk_r > self.cfg.max_portfolio_heat_r + 1e-9:
                reasons.append(
                    f"PORTFOLIO_HEAT_CAP ({total_heat + intent.risk_r:.2f}R > {self.cfg.max_portfolio_heat_r:.2f}R)"
                )

            if reasons:
                decisions.append(
                    CoordinationDecision(
                        approved=False,
                        intent=intent,
                        allocated_risk_r=0.0,
                        rejection_reasons=tuple(reasons),
                    )
                )
            else:
                projected.append(
                    OpenPositionSnapshot(
                        asset=intent.asset,
                        symbol=sym,
                        asset_class=asset_cls,
                        direction=intent.direction,
                        strategy_id=intent.strategy_id,
                        risk_r=intent.risk_r,
                    )
                )
                decisions.append(
                    CoordinationDecision(
                        approved=True,
                        intent=intent,
                        allocated_risk_r=intent.risk_r,
                    )
                )

        return decisions
