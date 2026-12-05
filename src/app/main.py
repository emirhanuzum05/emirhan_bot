"""Trading bot başlangıç (entry point) modülü.

Faz 0 kapsamında bu dosya:
1. Konfigürasyon dosyalarını (YAML + .env) yükler ve doğrular.
2. Loglama ve sır maskeleme sistemini başlatır.
3. Acil durdurma (kill switch) dosyasını kontrol eder.
4. Sistemin özet durumunu (UTC ve Türkiye saati ile) loglar ve hatasız kapanır.

Çalıştırma:
    python -m src.app.main
"""

from __future__ import annotations

import sys
from pathlib import Path

from loguru import logger

from src.core.config import load_config
from src.core.exceptions import ConfigError
from src.core.logger import setup_logger
from src.core.time_utils import format_for_display, utc_now

# Proje kök dizini (src/app/main.py -> 2 üst klasör proje köküdür)
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _resolve_project_path(relative_or_abs: str) -> Path:
    """Göreli yolları her zaman proje köküne göre çözer (Windows/Linux uyumlu)."""
    path = Path(relative_or_abs)
    if path.is_absolute():
        return path
    return PROJECT_ROOT / path


def main() -> int:
    """Uygulamayı başlatır ve çıkış kodu döndürür (0: başarılı, 1: hata)."""
    config_dir = PROJECT_ROOT / "config"
    env_file = PROJECT_ROOT / ".env"

    try:
        config = load_config(config_dir=config_dir, env_file=env_file)
    except ConfigError as exc:
        print(f"[HATA] Konfigürasyon yüklenemedi:\n{exc}", file=sys.stderr)
        return 1

    log_dir = _resolve_project_path(config.settings.app.log_dir)
    setup_logger(
        log_level=config.settings.app.log_level,
        log_dir=log_dir,
        secrets=config.get_secret_values(),
    )

    now_utc = utc_now()
    display_time = format_for_display(
        now_utc, tz_name=config.settings.app.display_timezone
    )

    logger.info("============================================================")
    logger.info(
        "{} başlatıldı | Ortam: {}",
        config.settings.app.name,
        config.settings.app.environment,
    )
    logger.info(
        "Zaman | UTC: {} | Gösterim ({}): {}",
        now_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
        config.settings.app.display_timezone,
        display_time,
    )

    if config.is_dry_run:
        logger.info("Çalışma Modu: DRY_RUN=True (Gerçek emir gönderimi KAPALI)")
    else:
        logger.warning("Çalışma Modu: DRY_RUN=False (DİKKAT: Canlı emir izni açık!)")

    # Kill switch dosyası kontrolü
    kill_switch_path = _resolve_project_path(config.settings.safety.kill_switch_file)
    if kill_switch_path.exists():
        logger.warning(
            "KILL SWITCH AKTİF ({})! Yeni sinyal/emir üretimi engellenecek.",
            kill_switch_path,
        )
    else:
        logger.info("Kill switch durumu: PASİF (normal çalışma)")

    # Varlık ve risk özeti
    enabled_assets = [
        f"{name} ({profile.symbol}, max {profile.max_leverage}x)"
        for name, profile in config.assets.assets.items()
        if profile.enabled
    ]
    unverified_assets = [
        name
        for name, profile in config.assets.assets.items()
        if profile.enabled and not profile.symbol_verified
    ]

    logger.info("Aktif varlıklar ({}): {}", len(enabled_assets), ", ".join(enabled_assets))
    if unverified_assets:
        logger.warning(
            "Faz 1'de borsa üzerinden doğrulanacak semboller: {}",
            ", ".join(unverified_assets),
        )

    logger.info(
        "Risk Limitleri | İşlem başı: %{} | Günlük max kayıp: %{} | Max pozisyon: {} | Min R:R: 1:{}",
        config.settings.risk.risk_per_trade_pct,
        config.settings.risk.daily_max_loss_pct,
        config.settings.risk.max_open_positions,
        config.settings.risk.min_risk_reward_ratio,
    )
    logger.info("Faz 0 sistem kontrolü başarıyla tamamlandı. Bot temiz şekilde kapanıyor.")
    logger.info("============================================================")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())