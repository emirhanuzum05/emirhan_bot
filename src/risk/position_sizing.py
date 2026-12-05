"""Risk bazlı pozisyon boyutlandırma ve borsa adım hassasiyeti modülü.

Temel kural:
    risk_usd = hesap_bakiyesi * (risk_per_trade_pct / 100)
    stop_distance = |entry_price - stop_loss|
    quantity = risk_usd / stop_distance

Borsa step_size yuvarlaması daima AŞAĞI (ROUND_DOWN) yapılır; böylece gerçek
risk hiçbir zaman planlanan %1 risk bütçesinin üzerine çıkmaz.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN

from src.risk.models import SymbolTradingRules
from src.strategy.models import SignalDirection


@dataclass(frozen=True)
class RawSizingResult:
    """Kaldıraç sınırı uygulanmadan önceki saf %1 risk bazlı boyut hesabı."""

    risk_usd: float
    stop_distance: float
    stop_distance_pct: float
    raw_quantity: float
    raw_notional_usd: float


def validate_stop_geometry(
    direction: SignalDirection,
    entry_price: float,
    stop_loss: float,
) -> tuple[bool, str]:
    """Stop-loss fiyatının işlem yönüne göre doğru tarafta olduğunu doğrular."""
    if entry_price <= 0.0 or stop_loss <= 0.0:
        return False, "Giriş fiyatı ve stop-loss pozitif olmalıdır."

    if direction == SignalDirection.LONG and stop_loss >= entry_price:
        return (
            False,
            f"LONG işlemde stop-loss ({stop_loss:.4f}) giriş fiyatından ({entry_price:.4f}) küçük olmalıdır.",
        )

    if direction == SignalDirection.SHORT and stop_loss <= entry_price:
        return (
            False,
            f"SHORT işlemde stop-loss ({stop_loss:.4f}) giriş fiyatından ({entry_price:.4f}) büyük olmalıdır.",
        )

    return True, ""


def round_down_to_step(quantity: float, step_size: float) -> float:
    """Miktarı borsanın izin verdiği step_size katına AŞAĞI yuvarlar (hassas Decimal hesabı)."""
    if quantity <= 0.0:
        return 0.0
    if step_size <= 0.0:
        return float(quantity)

    qty_dec = Decimal(str(quantity))
    step_dec = Decimal(str(step_size))
    units = (qty_dec / step_dec).to_integral_value(rounding=ROUND_DOWN)
    return float(units * step_dec)


def calculate_risk_based_size(
    equity_usd: float,
    risk_per_trade_pct: float,
    entry_price: float,
    stop_loss: float,
    direction: SignalDirection,
) -> RawSizingResult:
    """Sabit % risk kuralına göre ham pozisyon miktarını ve notional değerini hesaplar."""
    if equity_usd <= 0.0:
        raise ValueError("Hesap bakiyesi (equity_usd) pozitif olmalıdır.")
    if risk_per_trade_pct <= 0.0:
        raise ValueError("risk_per_trade_pct pozitif olmalıdır.")

    valid, err = validate_stop_geometry(direction, entry_price, stop_loss)
    if not valid:
        raise ValueError(err)

    stop_distance = abs(entry_price - stop_loss)
    stop_distance_pct = (stop_distance / entry_price) * 100.0
    risk_usd = equity_usd * (risk_per_trade_pct / 100.0)

    raw_quantity = risk_usd / stop_distance
    raw_notional_usd = raw_quantity * entry_price

    return RawSizingResult(
        risk_usd=risk_usd,
        stop_distance=stop_distance,
        stop_distance_pct=stop_distance_pct,
        raw_quantity=raw_quantity,
        raw_notional_usd=raw_notional_usd,
    )


def apply_exchange_quantity_rules(
    quantity: float,
    entry_price: float,
    rules: SymbolTradingRules | None = None,
) -> tuple[float, float, list[str]]:
    """Hesaplanan miktarı borsa step_size / min_qty / min_notional kurallarına göre doğrular."""
    errors: list[str] = []
    if rules is None:
        final_qty = float(quantity)
        final_notional = final_qty * entry_price
        if final_qty <= 0.0:
            errors.append("Hesaplanan pozisyon miktarı sıfır veya negatif.")
        return final_qty, final_notional, errors

    final_qty = round_down_to_step(quantity, rules.step_size)
    final_notional = final_qty * entry_price

    if final_qty <= 0.0:
        errors.append(
            f"Borsa step_size ({rules.step_size}) yuvarlaması sonrası miktar 0 oldu "
            "(hesap bakiyesi veya risk tutarı bu kontrat için yetersiz)."
        )
        return 0.0, 0.0, errors

    if rules.min_qty > 0.0 and final_qty < rules.min_qty:
        errors.append(
            f"Hesaplanan miktar ({final_qty}) borsa minimum miktarının ({rules.min_qty}) altında."
        )

    if rules.min_notional > 0.0 and final_notional < rules.min_notional:
        errors.append(
            f"Pozisyon büyüklüğü (${final_notional:.2f}) borsa minNotional "
            f"(${rules.min_notional:.2f}) sınırının altında."
        )

    return final_qty, final_notional, errors