"""Günlük kayıp limiti, açık pozisyon sınırları, R:R, spread ve global kill switch modülü."""

from __future__ import annotations

from pathlib import Path

from src.core.config import AssetProfile, RiskSettings, SafetySettings
from src.core.time_utils import utc_now
from src.risk.models import PortfolioState
from src.strategy.models import TradeSignal


def is_kill_switch_active(
    kill_switch_path: Path | str,
    manual_flag: bool = False,
) -> tuple[bool, str]:
    """Dosya veya bellek tabanlı acil durdurma (kill switch) durumunu kontrol eder."""
    if manual_flag:
        return True, "Global KILL SWITCH (bellek bayrağı) AKTİF -> tüm yeni işlemler durduruldu."

    path = Path(kill_switch_path)
    if path.exists():
        return (
            True,
            f"Global KILL SWITCH dosyası ({path}) mevcut -> tüm yeni işlemler durduruldu.",
        )

    return False, ""


def activate_kill_switch(
    kill_switch_path: Path | str,
    reason: str = "Manuel acil durdurma",
) -> Path:
    """Kill switch dosyasını oluşturarak botun tüm yeni işlemlerini anında kilitler."""
    path = Path(kill_switch_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    timestamp = utc_now().strftime("%Y-%m-%d %H:%M:%S UTC")
    path.write_text(f"ACTIVATED_AT={timestamp}\nREASON={reason}\n", encoding="utf-8")
    return path


def deactivate_kill_switch(kill_switch_path: Path | str) -> bool:
    """Kill switch dosyasını kaldırır; dosya gerçekten kaldırıldıysa True döndürür."""
    path = Path(kill_switch_path)
    if path.exists():
        path.unlink()
        return True
    return False


def check_daily_loss_limit(
    portfolio: PortfolioState,
    risk_cfg: RiskSettings,
) -> tuple[bool, str]:
    """Günlük toplam kayıp yüzdesinin izin verilen üst sınırı aşıp aşmadığını kontrol eder."""
    daily_pnl_pct = portfolio.total_daily_pnl_pct
    if daily_pnl_pct <= -risk_cfg.daily_max_loss_pct:
        return (
            False,
            f"Günlük maksimum kayıp limiti aşıldı: %{daily_pnl_pct:.2f} "
            f"(limit: -%{risk_cfg.daily_max_loss_pct:.2f}) -> bugün yeni işlem kapalı.",
        )
    return True, ""


def check_position_count_limits(
    asset: str,
    portfolio: PortfolioState,
    risk_cfg: RiskSettings,
) -> tuple[bool, str]:
    """Aynı varlıkta çift pozisyon ve toplam açık pozisyon sayısı sınırını kontrol eder."""
    target = asset.upper()
    for pos in portfolio.open_positions:
        if pos.asset.upper() == target:
            return (
                False,
                f"{target} için halihazırda açık bir {pos.direction.value} pozisyonu var.",
            )

    open_count = len(portfolio.open_positions)
    if open_count >= risk_cfg.max_open_positions:
        return (
            False,
            f"Maksimum açık pozisyon sınırına ulaşıldı ({open_count}/{risk_cfg.max_open_positions}).",
        )

    return True, ""


def check_signal_quality_limits(
    signal: TradeSignal,
    profile: AssetProfile,
    risk_cfg: RiskSettings,
    safety_cfg: SafetySettings,
    current_spread_pct: float | None = None,
    min_rr_override: float | None = None,
) -> tuple[bool, list[str]]:
    """Stop-loss zorunluluğu, minimum Risk/Ödül oranı ve anlık spread limitini kontrol eder."""
    errors: list[str] = []

    if safety_cfg.require_stop_loss and signal.stop_loss is None:
        errors.append("Stop-loss zorunlu: stop seviyesi olmayan pozisyon açılamaz.")

    if signal.entry_price is None or signal.entry_price <= 0.0:
        errors.append("Geçerli giriş fiyatı (entry_price) eksik.")

    min_rr = risk_cfg.min_risk_reward_ratio if min_rr_override is None else float(min_rr_override)
    if signal.rr_tp1 is None or signal.rr_tp1 < min_rr:
        rr_val = 0.0 if signal.rr_tp1 is None else signal.rr_tp1
        errors.append(
            f"Minimum Risk/Ödül oranı sağlanmadı: 1:{rr_val:.2f} "
            f"(en az 1:{min_rr:.2f} gerekli)."
        )

    if current_spread_pct is not None and current_spread_pct > profile.max_spread_pct:
        errors.append(
            f"Anlık spread çok geniş: %{current_spread_pct:.4f} "
            f"(limit: %{profile.max_spread_pct:.4f})."
        )

    return len(errors) == 0, errors