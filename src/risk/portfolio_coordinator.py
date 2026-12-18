from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from src.observability.schemas import Direction
from src.strategy.base import StrategyIntent

logger = logging.getLogger(__name__)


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
    # --- Coordinator 2.0 genisletmeleri (kapali / geriye uyumlu varsayilanlar) ---
    max_correlated_group_heat_r: float | None = None
    correlation_threshold: float = 0.70
    max_unrealized_drawdown_pct: float | None = None
    use_edge_ranking: bool = False
    min_edge_sample_size: int = 20
    edge_uncertainty_penalty: float = 1.0
    config_source: str = "default"
    config_warnings: tuple[str, ...] = ()

    @classmethod
    def from_risk_settings(
        cls,
        risk_cfg: Any,
        *,
        max_portfolio_heat_r: float = 2.0,
        default_strategy_budget_r: float = 2.0,
        max_correlated_group_heat_r: float | None = 1.5,
        correlation_threshold: float = 0.70,
        max_unrealized_drawdown_pct: float | None = 10.0,
        use_edge_ranking: bool = False,
        max_same_direction_crypto_override: int | None = None,
        strict: bool = False,
    ) -> "CoordinatorConfig":
        """settings.yaml -> risk ayarlarindan tutarli CoordinatorConfig uretir; uyumsuzluklari acikca raporlar."""
        warnings_list: list[str] = []

        def _get(attr: str, fallback: Any) -> Any:
            if risk_cfg is None:
                warnings_list.append(f"risk_cfg=None -> '{attr}' icin varsayilan ({fallback}) kullanildi")
                return fallback
            if isinstance(risk_cfg, dict):
                if attr not in risk_cfg or risk_cfg[attr] is None:
                    warnings_list.append(f"risk_cfg['{attr}'] eksik -> varsayilan ({fallback}) kullanildi")
                    return fallback
                return risk_cfg[attr]
            if not hasattr(risk_cfg, attr) or getattr(risk_cfg, attr) is None:
                warnings_list.append(f"risk_cfg.{attr} eksik -> varsayilan ({fallback}) kullanildi")
                return fallback
            return getattr(risk_cfg, attr)

        if strict and risk_cfg is None:
            raise ValueError("CoordinatorConfig.from_risk_settings: risk_cfg None olamaz (strict=True).")

        max_open = int(_get("max_open_positions", 3))
        max_corr_same_dir = int(_get("max_same_direction_correlated", 1))
        risk_per_trade_pct = float(_get("risk_per_trade_pct", 1.0))
        daily_max_loss_pct = float(_get("daily_max_loss_pct", 3.0))

        if risk_per_trade_pct <= 0.0:
            msg = f"Gecersiz risk_per_trade_pct={risk_per_trade_pct}; daily_loss_limit_r=-3.0R alindi."
            if strict:
                raise ValueError(msg)
            warnings_list.append(msg)
            daily_loss_r = -3.0
        else:
            # Birim guvenligi: gunluk % zarar tavanini 1R (%risk_per_trade_pct) birimine cevir
            daily_loss_r = -abs(daily_max_loss_pct / risk_per_trade_pct)

        if max_portfolio_heat_r > 3.0:
            msg = f"max_portfolio_heat_r ({max_portfolio_heat_r:.2f}R) 3.0R tavanini asiyor."
            if strict:
                raise ValueError(msg)
            warnings_list.append(msg)

        if strict and warnings_list:
            raise ValueError("Coordinator YAML tutarlilik hatasi: " + "; ".join(warnings_list))

        for w in warnings_list:
            logger.warning("[CoordinatorConfig] %s", w)

        return cls(
            max_portfolio_heat_r=float(max_portfolio_heat_r),
            max_open_positions=max_open,
            max_positions_per_asset=1,
            max_same_direction_crypto=(
                int(max_same_direction_crypto_override)
                if max_same_direction_crypto_override is not None
                else max_corr_same_dir
            ),
            default_strategy_budget_r=float(default_strategy_budget_r),
            daily_loss_limit_r=float(daily_loss_r),
            max_correlated_group_heat_r=max_correlated_group_heat_r,
            correlation_threshold=float(correlation_threshold),
            max_unrealized_drawdown_pct=max_unrealized_drawdown_pct,
            use_edge_ranking=bool(use_edge_ranking),
            config_source="settings.yaml:risk",
            config_warnings=tuple(warnings_list),
        )


@dataclass(frozen=True)
class OpenPositionSnapshot:
    asset: str
    symbol: str
    asset_class: str
    direction: Direction
    strategy_id: str
    risk_r: float = 1.0
    is_pending: bool = False


@dataclass(frozen=True)
class PortfolioRiskState:
    open_positions: tuple[OpenPositionSnapshot, ...] = ()
    pending_orders: tuple[OpenPositionSnapshot, ...] = ()
    daily_realized_r: float = 0.0
    unrealized_drawdown_pct: float = 0.0
    portfolio_consecutive_losses: int = 0
    strategy_consecutive_losses: dict[str, int] = field(default_factory=dict)
    kill_switch_active: bool = False
    correlation_matrix: dict[tuple[str, str], float] = field(default_factory=dict)


@dataclass(frozen=True)
class PortfolioHeatSnapshot:
    open_position_heat_r: float
    pending_order_heat_r: float
    total_heat_r: float
    strategy_heat_r: dict[str, float]
    correlated_group_heat_r: dict[str, float]
    daily_realized_r: float
    unrealized_drawdown_pct: float


@dataclass(frozen=True)
class CoordinationDecision:
    approved: bool
    intent: StrategyIntent
    allocated_risk_r: float
    rejection_reasons: tuple[str, ...] = ()
    ranking_score: float = 0.0


class RollingCorrelationTracker:
    """BTC/ETH/SOL icin son N gunluk (varsayilan 60g = 360 x 4h) getirilerden gunluk cache'li korelasyon matrisi."""

    def __init__(self, lookback_bars_4h: int = 360, refresh_interval_ms: int = 24 * 3600 * 1000) -> None:
        self.lookback_bars_4h = int(lookback_bars_4h)
        self.refresh_interval_ms = int(refresh_interval_ms)
        self._last_computed_ms: int | None = None
        self._cached_matrix: dict[tuple[str, str], float] = {}

    @property
    def last_computed_ms(self) -> int | None:
        return self._last_computed_ms

    def get_matrix(
        self,
        closes_by_symbol: dict[str, pd.Series],
        as_of_ms: int,
        force_refresh: bool = False,
    ) -> dict[tuple[str, str], float]:
        """Cache gecerliyse mevcut matrisi dondurur; degilse yalnizca as_of_ms oncesi getirilerle yeniden hesaplar."""
        if (
            not force_refresh
            and self._last_computed_ms is not None
            and (as_of_ms - self._last_computed_ms) < self.refresh_interval_ms
            and self._cached_matrix
        ):
            return dict(self._cached_matrix)

        rets: dict[str, pd.Series] = {}
        for sym, ser in closes_by_symbol.items():
            if ser is None or len(ser) < 20:
                continue
            s = ser.tail(self.lookback_bars_4h + 1).astype(float)
            r = np.log(s / s.shift(1)).dropna()
            if len(r) >= 15:
                rets[sym.upper()] = r

        mat: dict[tuple[str, str], float] = {}
        if len(rets) >= 2:
            df = pd.DataFrame(rets).dropna(how="any")
            if len(df) >= 15:
                corr = df.corr()
                for s1 in corr.columns:
                    for s2 in corr.columns:
                        val = corr.loc[s1, s2]
                        if pd.notna(val) and np.isfinite(val):
                            mat[(str(s1).upper(), str(s2).upper())] = round(float(val), 4)

        self._cached_matrix = mat
        self._last_computed_ms = int(as_of_ms)
        return dict(mat)


class PortfolioCoordinator:
    """Coklu strateji niyetlerini (StrategyIntent) tek merkezden risk, korelasyon ve heat limitleriyle suzer."""

    def __init__(self, cfg: CoordinatorConfig | None = None) -> None:
        self.cfg = cfg or CoordinatorConfig()

    @classmethod
    def from_risk_settings(cls, risk_cfg: Any, **kwargs: Any) -> "PortfolioCoordinator":
        return cls(CoordinatorConfig.from_risk_settings(risk_cfg, **kwargs))

    def _strategy_budget(self, strategy_id: str) -> float:
        return float(self.cfg.strategy_budgets_r.get(strategy_id, self.cfg.default_strategy_budget_r))

    def _pair_correlation(
        self,
        sym_a: str,
        sym_b: str,
        corr_matrix: dict[tuple[str, str], float],
    ) -> float | None:
        a, b = sym_a.upper(), sym_b.upper()
        if a == b:
            return 1.0
        if (a, b) in corr_matrix:
            return float(corr_matrix[(a, b)])
        if (b, a) in corr_matrix:
            return float(corr_matrix[(b, a)])
        return None

    def _is_correlated(
        self,
        sym_a: str,
        cls_a: str,
        sym_b: str,
        cls_b: str,
        corr_matrix: dict[tuple[str, str], float],
    ) -> bool:
        pair_c = self._pair_correlation(sym_a, sym_b, corr_matrix)
        if pair_c is not None:
            return pair_c >= self.cfg.correlation_threshold
        return cls_a == "crypto" and cls_b == "crypto"

    def _effective_ranking_value(self, intent: StrategyIntent) -> float:
        """Expected net edge + belirsizlik + orneklem daraltmasi (shrinkage) ile oncelik skoru."""
        if not self.cfg.use_edge_ranking or intent.expected_net_edge_r is None:
            return float(intent.score)
        n = max(0, int(intent.edge_sample_size))
        shrink = min(1.0, n / float(max(1, self.cfg.min_edge_sample_size)))
        raw_edge = float(intent.expected_net_edge_r)
        unc = max(0.0, float(intent.edge_uncertainty_r))
        cost = max(0.0, float(intent.estimated_cost_r))
        # Yetersiz orneklemde edge sifira yaklastirilir; belirsizlik ve maliyet ceza olarak dusulur
        conservative_edge = (raw_edge * shrink) - (self.cfg.edge_uncertainty_penalty * unc) - cost
        return round(conservative_edge, 6)

    def compute_heat_snapshot(self, state: PortfolioRiskState) -> PortfolioHeatSnapshot:
        """Acik pozisyon, bekleyen emir, strateji ve korelasyon grubu heat ozetini hesaplar."""
        open_heat = sum(p.risk_r for p in state.open_positions)
        pending_heat = sum(p.risk_r for p in state.pending_orders)
        all_active = list(state.open_positions) + list(state.pending_orders)

        strat_heat: dict[str, float] = {}
        group_heat: dict[str, float] = {}
        for p in all_active:
            strat_heat[p.strategy_id] = strat_heat.get(p.strategy_id, 0.0) + p.risk_r
            gkey = f"{p.asset_class}:{p.direction}"
            group_heat[gkey] = group_heat.get(gkey, 0.0) + p.risk_r

        return PortfolioHeatSnapshot(
            open_position_heat_r=round(open_heat, 4),
            pending_order_heat_r=round(pending_heat, 4),
            total_heat_r=round(open_heat + pending_heat, 4),
            strategy_heat_r={k: round(v, 4) for k, v in strat_heat.items()},
            correlated_group_heat_r={k: round(v, 4) for k, v in group_heat.items()},
            daily_realized_r=round(float(state.daily_realized_r), 4),
            unrealized_drawdown_pct=round(float(state.unrealized_drawdown_pct), 4),
        )

    def coordinate(
        self,
        intents: list[StrategyIntent],
        state: PortfolioRiskState,
        asset_class_by_symbol: dict[str, str] | None = None,
    ) -> list[CoordinationDecision]:
        """Aday niyetleri onceliklendirir ve artimli (projected) portfoy durumuna gore onaylar/reddeder."""
        ordered = sorted(
            intents,
            key=lambda x: (-self._effective_ranking_value(x), -x.score, x.strategy_id, x.symbol),
        )
        projected: list[OpenPositionSnapshot] = list(state.open_positions) + list(state.pending_orders)
        cls_map = {k.upper(): v for k, v in (asset_class_by_symbol or {}).items()}
        corr_matrix = state.correlation_matrix or {}
        decisions: list[CoordinationDecision] = []

        for intent in ordered:
            reasons: list[str] = []
            sym = intent.symbol.upper()
            asset_cls = cls_map.get(sym, str(intent.metadata.get("asset_class", "crypto")))
            rank_val = self._effective_ranking_value(intent)

            # 1. Global kill switch, gunluk zarar ve unrealized drawdown sigortalari
            if state.kill_switch_active:
                reasons.append("KILL_SWITCH_ACTIVE")
            if state.daily_realized_r <= self.cfg.daily_loss_limit_r:
                reasons.append(
                    f"DAILY_LOSS_LIMIT ({state.daily_realized_r:.2f}R <= {self.cfg.daily_loss_limit_r:.2f}R)"
                )
            if (
                self.cfg.max_unrealized_drawdown_pct is not None
                and abs(state.unrealized_drawdown_pct) >= self.cfg.max_unrealized_drawdown_pct
            ):
                reasons.append(
                    f"UNREALIZED_DD_CAP ({abs(state.unrealized_drawdown_pct):.2f}% >= {self.cfg.max_unrealized_drawdown_pct:.2f}%)"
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

            # 3. Toplam acik + bekleyen pozisyon limiti
            if len(projected) >= self.cfg.max_open_positions:
                reasons.append(f"MAX_OPEN_POSITIONS ({len(projected)} >= {self.cfg.max_open_positions})")

            # 4. Ayni varlik cakisma / yigilma engeli
            same_sym = [p for p in projected if p.symbol.upper() == sym]
            if any(p.direction != intent.direction for p in same_sym):
                reasons.append(f"OPPOSITE_DIRECTION_CONFLICT ({sym})")
            if len(same_sym) >= self.cfg.max_positions_per_asset:
                reasons.append(f"MAX_PER_ASSET ({sym}: {len(same_sym)} >= {self.cfg.max_positions_per_asset})")

            # 5. Gercek rolling korelasyon / kripto ayni yon korelasyon tavani + grup heat
            corr_same_dir = [
                p
                for p in projected
                if p.direction == intent.direction
                and self._is_correlated(sym, asset_cls, p.symbol, p.asset_class, corr_matrix)
            ]
            if asset_cls == "crypto" or corr_matrix:
                if len(corr_same_dir) >= self.cfg.max_same_direction_crypto:
                    reasons.append(
                        f"CRYPTO_CORRELATION_CAP ({intent.direction}: {len(corr_same_dir)} >= {self.cfg.max_same_direction_crypto})"
                    )
                if self.cfg.max_correlated_group_heat_r is not None:
                    corr_heat = sum(p.risk_r for p in corr_same_dir)
                    if corr_heat + intent.risk_r > self.cfg.max_correlated_group_heat_r + 1e-9:
                        reasons.append(
                            f"CORRELATED_GROUP_HEAT_CAP ({corr_heat + intent.risk_r:.2f}R > {self.cfg.max_correlated_group_heat_r:.2f}R)"
                        )

            # 6. Strateji R butcesi ve toplam portfoy heat tavani (acik + bekleyen emirler dahil)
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
                        ranking_score=rank_val,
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
                        ranking_score=rank_val,
                    )
                )

        return decisions
