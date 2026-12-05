"""Risk bazlı kaldıraç türetme ve izole likidasyon güvenlik kontrolü modülü.

Temel ilke:
    Kaldıraç baştan sabit atanmaz; risk bazlı pozisyon büyüklüğünün (notional)
    tek işlem için ayrılan maksimum teminata bölünmesiyle ortaya çıkan SONUÇTUR.
    Üst sınır (BTC/ETH/Altın 5x, SOL/Brent 3x) aşılıyorsa kaldıraç artırılmaz,
    bunun yerine pozisyon büyüklüğü güvenli sınıra çekilir.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from src.strategy.models import SignalDirection


@dataclass(frozen=True)
class LeverageAllocation:
    """Hesaplanan kaldıraç, teminat ve (varsa) üst sınır kısıtlama bilgisi."""

    leverage: int
    final_notional_usd: float
    margin_usd: float
    effective_account_leverage: float
    was_capped_by_leverage: bool


@dataclass(frozen=True)
class LiquidationCheck:
    """İzole marjin likidasyon fiyatı ve stop-loss güvenlik mesafesi sonucu."""

    is_safe: bool
    est_liquidation_price: float
    liq_distance_pct: float
    stop_to_liq_buffer_pct: float
    reason: str = ""


def derive_leverage_from_sizing(
    raw_notional_usd: float,
    equity_usd: float,
    max_leverage_cap: int,
    max_margin_per_trade_pct: float = 33.0,
) -> LeverageAllocation:
    """Pozisyon büyüklüğünden gerekli kaldıracı türetir ve üst sınırla korur.

    Örnek:
        Equity = $1000, max_margin_per_trade_pct = %33 ($330), max_leverage_cap = 5x.
        - raw_notional = $660 -> 660 / 330 = 2.0 -> 2x kaldıraç, $330 teminat.
        - raw_notional = $2000 -> 5x ile en fazla $1650 açılabilir -> pozisyon $1650'ye
          kısılır, kaldıraç 5x olur, gerçek risk %1'in altına iner.
    """
    if equity_usd <= 0.0:
        raise ValueError("equity_usd pozitif olmalıdır.")
    if raw_notional_usd <= 0.0:
        raise ValueError("raw_notional_usd pozitif olmalıdır.")
    if max_leverage_cap < 1:
        raise ValueError("max_leverage_cap en az 1 olmalıdır.")
    if not (0.0 < max_margin_per_trade_pct <= 100.0):
        raise ValueError("max_margin_per_trade_pct (0, 100] aralığında olmalıdır.")

    max_margin_usd = equity_usd * (max_margin_per_trade_pct / 100.0)
    max_notional_usd = max_margin_usd * max_leverage_cap

    if raw_notional_usd <= max_notional_usd:
        final_notional = raw_notional_usd
        was_capped = False
        needed_leverage = max(1, math.ceil(final_notional / max_margin_usd))
        leverage = min(needed_leverage, max_leverage_cap)
    else:
        final_notional = max_notional_usd
        was_capped = True
        leverage = max_leverage_cap

    margin_usd = final_notional / leverage
    effective_account_leverage = final_notional / equity_usd

    return LeverageAllocation(
        leverage=leverage,
        final_notional_usd=final_notional,
        margin_usd=margin_usd,
        effective_account_leverage=effective_account_leverage,
        was_capped_by_leverage=was_capped,
    )


def estimate_isolated_liquidation_price(
    entry_price: float,
    leverage: int,
    direction: SignalDirection,
    maintenance_margin_rate: float = 0.005,
) -> float:
    """İzole marjin için muhafazakâr tahmini likidasyon fiyatını hesaplar.

    Formül (Binance USD-M Futures 1. kademe yaklaşımı):
        - LONG : entry * (1 - 1/leverage + mmr)
        - SHORT: entry * (1 + 1/leverage - mmr)
    """
    if entry_price <= 0.0:
        raise ValueError("entry_price pozitif olmalıdır.")
    if leverage < 1:
        raise ValueError("leverage en az 1 olmalıdır.")
    if not (0.0 <= maintenance_margin_rate < 0.5):
        raise ValueError("maintenance_margin_rate [0, 0.5) aralığında olmalıdır.")

    inv_lev = 1.0 / float(leverage)
    if direction == SignalDirection.LONG:
        factor = max(0.0, 1.0 - inv_lev + maintenance_margin_rate)
        return entry_price * factor
    if direction == SignalDirection.SHORT:
        factor = 1.0 + inv_lev - maintenance_margin_rate
        return entry_price * factor

    raise ValueError(f"Likidasyon hesabı yalnızca LONG/SHORT için geçerlidir (gelen: {direction}).")


def check_liquidation_safety(
    entry_price: float,
    stop_loss: float,
    leverage: int,
    direction: SignalDirection,
    maintenance_margin_rate: float = 0.005,
    liquidation_safety_multiplier: float = 2.0,
    min_liquidation_buffer_pct: float = 2.0,
) -> LiquidationCheck:
    """Tahmini likidasyon fiyatının stop-loss'tan yeterince uzakta olduğunu doğrular."""
    liq_price = estimate_isolated_liquidation_price(
        entry_price=entry_price,
        leverage=leverage,
        direction=direction,
        maintenance_margin_rate=maintenance_margin_rate,
    )
    stop_dist_pct = abs(entry_price - stop_loss) / entry_price * 100.0

    if direction == SignalDirection.LONG:
        liq_beyond_stop = liq_price < stop_loss
        liq_dist_pct = ((entry_price - liq_price) / entry_price) * 100.0
        buffer_pct = ((stop_loss - liq_price) / entry_price) * 100.0
    else:
        liq_beyond_stop = liq_price > stop_loss
        liq_dist_pct = ((liq_price - entry_price) / entry_price) * 100.0
        buffer_pct = ((liq_price - stop_loss) / entry_price) * 100.0

    if not liq_beyond_stop:
        return LiquidationCheck(
            is_safe=False,
            est_liquidation_price=liq_price,
            liq_distance_pct=liq_dist_pct,
            stop_to_liq_buffer_pct=buffer_pct,
            reason=(
                f"TEHLİKE: Tahmini likidasyon ({liq_price:.4f}) stop-loss ({stop_loss:.4f}) "
                f"seviyesinden daha yakın -> işlem reddedildi."
            ),
        )

    if buffer_pct < min_liquidation_buffer_pct:
        return LiquidationCheck(
            is_safe=False,
            est_liquidation_price=liq_price,
            liq_distance_pct=liq_dist_pct,
            stop_to_liq_buffer_pct=buffer_pct,
            reason=(
                f"Likidasyon güvenlik tamponu yetersiz: stop ile likidasyon arası "
                f"%{buffer_pct:.2f} (en az %{min_liquidation_buffer_pct:.2f} gerekli)."
            ),
        )

    required_liq_dist = stop_dist_pct * liquidation_safety_multiplier
    if liq_dist_pct < required_liq_dist:
        return LiquidationCheck(
            is_safe=False,
            est_liquidation_price=liq_price,
            liq_distance_pct=liq_dist_pct,
            stop_to_liq_buffer_pct=buffer_pct,
            reason=(
                f"Likidasyon mesafesi ({liq_dist_pct:.2f}%) stop mesafesinin "
                f"{liquidation_safety_multiplier:.1f} katından ({required_liq_dist:.2f}%) küçük."
            ),
        )

    return LiquidationCheck(
        is_safe=True,
        est_liquidation_price=liq_price,
        liq_distance_pct=liq_dist_pct,
        stop_to_liq_buffer_pct=buffer_pct,
    )