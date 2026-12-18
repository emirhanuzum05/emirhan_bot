from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from src.data.data_hub import DataHub
from src.observability.schemas import Direction, RegimeLabel

EntryOrderType = Literal["LIMIT", "MARKET"]


@dataclass(frozen=True)
class StrategyIntent:
    """Stratejinin yalnizca al/sat niyetini tasir; boyutlandirma ve onay Portfoy/Risk katmanina aittir."""

    strategy_id: str
    variant_id: str
    asset: str
    symbol: str
    timeframe: str
    direction: Direction
    entry_price: float
    stop_loss: float
    tp1: float
    score: float
    risk_r: float = 1.0
    order_type: EntryOrderType = "LIMIT"
    regime_label: RegimeLabel = "UNKNOWN"
    candle_open_ms: int = 0
    tp2: float | None = None
    tp3: float | None = None
    max_hold_bars: int = 48
    reasons: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)
    expected_net_edge_r: float | None = None
    edge_uncertainty_r: float = 0.0
    edge_sample_size: int = 0
    estimated_cost_r: float = 0.0

    def __post_init__(self) -> None:
        if self.entry_price <= 0 or self.stop_loss <= 0 or self.tp1 <= 0:
            raise ValueError("entry_price, stop_loss ve tp1 sifirdan buyuk olmalidir.")
        if self.risk_r <= 0 or self.risk_r > 5.0:
            raise ValueError("risk_r (0, 5.0] araliginda olmalidir.")
        if self.direction == "LONG" and not (self.stop_loss < self.entry_price < self.tp1):
            raise ValueError("LONG niyetinde stop_loss < entry_price < tp1 olmalidir.")
        if self.direction == "SHORT" and not (self.tp1 < self.entry_price < self.stop_loss):
            raise ValueError("SHORT niyetinde tp1 < entry_price < stop_loss olmalidir.")

    @property
    def rr_tp1(self) -> float:
        risk = abs(self.entry_price - self.stop_loss)
        return round(abs(self.tp1 - self.entry_price) / risk, 4) if risk > 0 else 0.0


@dataclass(frozen=True)
class StrategyContext:
    """Stratejinin bir varlik icin tek bir kapanis aninda gordugu salt-okunur baglam."""

    asset: str
    symbol: str
    asset_class: str
    as_of_ms: int
    now_utc: datetime
    regime_label: RegimeLabel = "UNKNOWN"
    squeeze_active: bool = False
    external_vetoes: tuple[str, ...] = ()


class BaseStrategy(ABC):
    """Tum ticaret stratejilerinin (Swing, Mean-Reversion, Breakout) uygulayacagi ortak eklenti arayuzu."""

    strategy_id: str = "base"
    variant_id: str = "v1"
    allowed_regimes: tuple[RegimeLabel, ...] = ("TRENDING_UP", "TRENDING_DOWN", "RANGING")
    required_timeframes: tuple[str, ...] = ("15m", "1h")

    def supports_regime(self, regime: RegimeLabel) -> bool:
        return regime in self.allowed_regimes

    @abstractmethod
    def evaluate(self, hub: DataHub, ctx: StrategyContext) -> StrategyIntent | None:
        """Kapanmis veriler uzerinden niyet uretir; uygun kurulum yoksa None dondurur."""


class StrategyRegistry:
    """Birden fazla strateji eklentisini tek dongude guvenli ve deterministik sekilde yurutur."""

    def __init__(self) -> None:
        self._strategies: dict[str, BaseStrategy] = {}

    def register(self, strategy: BaseStrategy) -> None:
        key = f"{strategy.strategy_id}:{strategy.variant_id}"
        if key in self._strategies:
            raise ValueError(f"Strateji zaten kayitli: {key}")
        self._strategies[key] = strategy

    def unregister(self, strategy_id: str, variant_id: str = "v1") -> bool:
        key = f"{strategy_id}:{variant_id}"
        return self._strategies.pop(key, None) is not None

    def list_strategies(self) -> list[BaseStrategy]:
        return list(self._strategies.values())

    def evaluate_all(self, hub: DataHub, ctx: StrategyContext) -> list[StrategyIntent]:
        """Rejime uyan tum stratejileri calistirir ve niyetleri deterministik (yuksek skor once) siralar."""
        intents: list[StrategyIntent] = []
        for strat in self._strategies.values():
            if not strat.supports_regime(ctx.regime_label):
                continue
            intent = strat.evaluate(hub, ctx)
            if intent is not None:
                intents.append(intent)
        intents.sort(key=lambda x: (-x.score, x.strategy_id, x.symbol))
        return intents
