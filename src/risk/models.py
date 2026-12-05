# """Risk yönetimi veri modelleri (portföy durumu, açık pozisyonlar, pozisyon planı ve karar)."""

# from __future__ import annotations

# from dataclasses import dataclass, field
# from datetime import datetime
# from typing import Literal

# from src.strategy.models import SignalDirection, TradeSignal


# @dataclass(frozen=True)
# class SymbolTradingRules:
#     """Borsa kontrat hassasiyet ve minimum emir kuralları (Faz 1 exchangeInfo uyumlu)."""

#     step_size: float = 0.0
#     min_qty: float = 0.0
#     min_notional: float = 0.0


# @dataclass(frozen=True)
# class OpenPosition:
#     """Portföyde halihazırda açık bulunan tek bir pozisyonun özeti."""

#     asset: str
#     symbol: str
#     direction: SignalDirection
#     entry_price: float
#     stop_loss: float
#     quantity: float
#     notional_usd: float
#     margin_usd: float
#     leverage: int
#     risk_usd: float
#     opened_at_utc: datetime | None = None


# @dataclass(frozen=True)
# class PortfolioState:
#     """Risk kontrollerinin yapılacağı anlık hesap ve günlük performans fotoğrafı."""

#     equity_usd: float
#     free_margin_usd: float
#     daily_realized_pnl_usd: float = 0.0
#     daily_unrealized_pnl_usd: float = 0.0
#     open_positions: list[OpenPosition] = field(default_factory=list)

#     @property
#     def total_daily_pnl_usd(self) -> float:
#         """Günlük toplam (gerçekleşen + açık) kâr/zarar tutarı ($)."""
#         return self.daily_realized_pnl_usd + self.daily_unrealized_pnl_usd

#     @property
#     def total_daily_pnl_pct(self) -> float:
#         """Günlük toplam kâr/zararın gün başı sermayesine göre yüzdesi.

#         Not: Gün başı sermayesi = mevcut equity - günlük gerçekleşen PnL.
#         Böylece zarar büyüdükçe payda küçülüp yüzdeyi çarpıtmaz.
#         """
#         day_start_equity = self.equity_usd - self.daily_realized_pnl_usd
#         base = day_start_equity if day_start_equity > 0.0 else self.equity_usd
#         if base <= 0.0:
#             return 0.0
#         return (self.total_daily_pnl_usd / base) * 100.0


# @dataclass(frozen=True)
# class ScheduledMacroEvent:
#     """Haber kilidi (news lock) için planlı yüksek etkili makroekonomik olay."""

#     event_type: str  # Ör: 'FOMC', 'CPI', 'NFP', 'EIA_CRUDE', 'OPEC'
#     title: str
#     event_time_utc: datetime
#     impact: Literal["HIGH", "MEDIUM", "LOW"] = "HIGH"
#     affected_assets: tuple[str, ...] = ()


# @dataclass(frozen=True)
# class PositionPlan:
#     """Onaylanan bir işlem için kesinleştirilmiş boyut, kaldıraç ve likidasyon planı."""

#     quantity: float
#     notional_usd: float
#     margin_usd: float
#     planned_risk_usd: float
#     actual_risk_usd: float
#     actual_risk_pct: float
#     leverage: int
#     effective_account_leverage: float
#     stop_distance_pct: float
#     est_liquidation_price: float
#     liq_distance_pct: float
#     stop_to_liq_buffer_pct: float
#     was_capped_by_leverage: bool = False


# @dataclass(frozen=True)
# class RiskDecision:
#     """Risk Yöneticisi'nin bir sinyal hakkındaki nihai onay/ret kararı."""

#     approved: bool
#     signal: TradeSignal
#     position_plan: PositionPlan | None = None
#     rejection_reasons: list[str] = field(default_factory=list)
#     warnings: list[str] = field(default_factory=list)












"""Risk yönetimi veri modelleri (portföy durumu, açık pozisyonlar, pozisyon planı ve karar)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from src.strategy.models import SignalDirection, TradeSignal


@dataclass(frozen=True)
class SymbolTradingRules:
    """Borsa kontrat hassasiyet ve minimum emir kuralları (Faz 1 exchangeInfo uyumlu)."""

    step_size: float = 0.0
    min_qty: float = 0.0
    min_notional: float = 0.0
    tick_size: float = 0.0


@dataclass(frozen=True)
class OpenPosition:
    """Portföyde halihazırda açık bulunan tek bir pozisyonun özeti."""

    asset: str
    symbol: str
    direction: SignalDirection
    entry_price: float
    stop_loss: float
    quantity: float
    notional_usd: float
    margin_usd: float
    leverage: int
    risk_usd: float
    opened_at_utc: datetime | None = None


@dataclass(frozen=True)
class PortfolioState:
    """Risk kontrollerinin yapılacağı anlık hesap ve günlük performans fotoğrafı."""

    equity_usd: float
    free_margin_usd: float
    daily_realized_pnl_usd: float = 0.0
    daily_unrealized_pnl_usd: float = 0.0
    open_positions: list[OpenPosition] = field(default_factory=list)

    @property
    def total_daily_pnl_usd(self) -> float:
        """Günlük toplam (gerçekleşen + açık) kâr/zarar tutarı ($)."""
        return self.daily_realized_pnl_usd + self.daily_unrealized_pnl_usd

    @property
    def total_daily_pnl_pct(self) -> float:
        """Günlük toplam kâr/zararın gün başı sermayesine göre yüzdesi."""
        day_start_equity = self.equity_usd - self.daily_realized_pnl_usd
        base = day_start_equity if day_start_equity > 0.0 else self.equity_usd
        if base <= 0.0:
            return 0.0
        return (self.total_daily_pnl_usd / base) * 100.0


@dataclass(frozen=True)
class ScheduledMacroEvent:
    """Haber kilidi (news lock) için planlı yüksek etkili makroekonomik olay."""

    event_type: str
    title: str
    event_time_utc: datetime
    impact: Literal["HIGH", "MEDIUM", "LOW"] = "HIGH"
    affected_assets: tuple[str, ...] = ()


@dataclass(frozen=True)
class PositionPlan:
    """Onaylanan bir işlem için kesinleştirilmiş boyut, kaldıraç ve likidasyon planı."""

    quantity: float
    notional_usd: float
    margin_usd: float
    planned_risk_usd: float
    actual_risk_usd: float
    actual_risk_pct: float
    leverage: int
    effective_account_leverage: float
    stop_distance_pct: float
    est_liquidation_price: float
    liq_distance_pct: float
    stop_to_liq_buffer_pct: float
    was_capped_by_leverage: bool = False


@dataclass(frozen=True)
class RiskDecision:
    """Risk Yöneticisi'nin bir sinyal hakkındaki nihai onay/ret kararı."""

    approved: bool
    signal: TradeSignal
    position_plan: PositionPlan | None = None
    rejection_reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)