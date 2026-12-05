"""Yüksek korelasyonlu varlık grubu (BTC/ETH/SOL) pozisyon kilidi modülü.

Neden gerekli?
BTC, ETH ve SOL sert piyasa hareketlerinde %80-%95 oranında birlikte hareket eder.
Aynı anda 3'ünde birden LONG açmak '3 ayrı %1 risk' değil, pratikte 'tek bir %3 riskli
kripto bahsi' demektir. Bu modül aynı yöndeki korele pozisyon sayısını config limitiyle sınırlar.
"""

from __future__ import annotations

from src.core.config import RiskSettings
from src.risk.models import OpenPosition
from src.strategy.models import SignalDirection


def check_correlation_limit(
    asset: str,
    direction: SignalDirection,
    open_positions: list[OpenPosition],
    risk_cfg: RiskSettings,
) -> tuple[bool, str]:
    """Aday işlem korelasyon grubundaysa aynı yöndeki mevcut pozisyon sayısını denetler."""
    correlated_group = {a.upper() for a in risk_cfg.correlated_crypto_group}
    target_asset = asset.upper()

    # Varlık korelasyon grubunda değilse (ör. Altın, Brent) bu kuraldan etkilenmez
    if target_asset not in correlated_group:
        return True, ""

    same_dir_correlated = [
        pos
        for pos in open_positions
        if pos.asset.upper() in correlated_group and pos.direction == direction
    ]

    if len(same_dir_correlated) >= risk_cfg.max_same_direction_correlated:
        existing_names = ", ".join(pos.asset.upper() for pos in same_dir_correlated)
        return (
            False,
            f"Korelasyon kilidi: {target_asset} {direction.value} engellendi. "
            f"Kripto grubunda aynı yönde zaten açık pozisyon var ({existing_names}; "
            f"limit: {risk_cfg.max_same_direction_correlated}).",
        )

    return True, ""


def count_effective_exposures(
    open_positions: list[OpenPosition],
    risk_cfg: RiskSettings,
) -> int:
    """Korelasyon grubundaki aynı yönlü pozisyonları tek pozisyon sayarak efektif sayıyı döndürür."""
    correlated_group = {a.upper() for a in risk_cfg.correlated_crypto_group}
    seen_corr_directions: set[SignalDirection] = set()
    effective_count = 0

    for pos in open_positions:
        if pos.asset.upper() in correlated_group:
            if pos.direction not in seen_corr_directions:
                seen_corr_directions.add(pos.direction)
                effective_count += 1
        else:
            effective_count += 1

    return effective_count