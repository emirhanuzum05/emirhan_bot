"""Faz 9 Paper Trading ve Canlı 15 Dakikalık Çalışma Döngüsü Başlatıcı Betiği.

Kullanım örnekleri:
1. Tek seferlik analiz + paper işlem + Telegram kontrol turu:
       python -m scripts.run_paper_bot --once

2. Sanal bakiyeyi $1000 olarak sıfırlayıp tek tur çalıştırma:
       python -m scripts.run_paper_bot --reset-paper --equity 1000 --once

3. Sürekli 15 dakikalık canlı paper trading + Telegram komut dinleme döngüsü:
       python -m scripts.run_paper_bot --loop
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from loguru import logger

from src.core.config import load_config
from src.core.exceptions import ConfigError
from src.core.logger import setup_logger
from src.execution.runner import PaperTradingRunner

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Faz 9 Paper Trading ve 15 Dakikalık Canlı Analiz Döngüsü"
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--once",
        action="store_true",
        help="Tek bir tam analiz + paper pozisyon + Telegram döngüsü çalıştır ve çık (varsayılan)",
    )
    mode_group.add_argument(
        "--loop",
        action="store_true",
        help="7/24 sürekli 15m mum kapanışı + Telegram komut dinleme döngüsünü başlat",
    )
    parser.add_argument(
        "--reset-paper",
        action="store_true",
        help="Paper trading bakiyesini ve geçmişini sıfırla",
    )
    parser.add_argument(
        "--equity",
        type=float,
        default=None,
        help="Sıfırlama sırasında kullanılacak başlangıç sermayesi USD (varsayılan: settings.yaml)",
    )
    parser.add_argument(
        "--no-sync",
        action="store_true",
        help="Binance'ten yeni mum çekmeyi atla (mevcut yerel veritabanını kullan)",
    )
    parser.add_argument(
        "--env-file",
        default=".env",
        help="Ortam dosyasi (PC test botu icin orn: .env.dev)",
    )
    parser.add_argument(
        "--obs-db",
        default=None,
        help="Observability SQLite yolu (varsayilan: data/observability.db)",
    )
    args = parser.parse_args()

    try:
        env_path = Path(args.env_file)
        if not env_path.is_absolute():
            env_path = PROJECT_ROOT / env_path
        config = load_config(
            config_dir=PROJECT_ROOT / "config",
            env_file=env_path,
        )
    except ConfigError as exc:
        print(f"[HATA] Konfigürasyon yüklenemedi:\n{exc}", file=sys.stderr)
        return 1

    setup_logger(
        log_level=config.settings.app.log_level,
        log_dir=PROJECT_ROOT / config.settings.app.log_dir,
        secrets=config.get_secret_values(),
    )

    if not config.is_dry_run:
        logger.error(
            "GÜVENLİK ENGELİ: DRY_RUN aktif değil! Paper trading yalnızca DRY_RUN=true iken çalışır."
        )
        return 1

    try:
        obs_db_path = Path(args.obs_db) if args.obs_db else None
        if obs_db_path is None and Path(args.env_file).name != ".env":
            obs_db_path = PROJECT_ROOT / config.settings.app.data_dir / "observability_dev.db"
        runner = PaperTradingRunner(
            config=config,
            project_root=PROJECT_ROOT,
            sync_market_data=not args.no_sync,
            refresh_news=True,
            observability_db_path=obs_db_path,
        )

        if args.reset_paper:
            init_eq = (
                float(args.equity)
                if args.equity is not None
                else config.settings.paper_trading.initial_equity_usd
            )
            runner.paper_store.reset_account(initial_equity_usd=init_eq)
            logger.info("Paper trading hesabı ${:.2f} sermaye ile sıfırlandı.", init_eq)

        if args.loop:
            runner.run_forever()
        else:
            summary = runner.run_once()
            perf = runner.paper_broker.get_performance_summary()
            logger.info("============================================================")
            logger.info(
                "TEK TUR ÖZETİ | Değerlendirilen: {} | Açılan: {} | Kapanan: {} | Telegram Gönderilen: {}",
                ", ".join(summary.evaluated_assets),
                summary.opened_positions_count,
                summary.closed_positions_count,
                summary.signals_sent_count,
            )
            logger.info(
                "SANAL HESAP   | Sermaye: ${:.2f} (%{:+.2f}) | Açık Pozisyon: {} | Kapanan İşlem: {}",
                perf["equity_usd"],
                perf["return_pct"],
                perf["open_positions_count"],
                perf["total_trades"],
            )
            logger.info("============================================================")

    except KeyboardInterrupt:
        logger.info("Paper trading döngüsü kullanıcı tarafından durduruldu.")
    except Exception as exc:  # noqa: BLE001
        logger.exception("Beklenmeyen çalışma hatası: {}", exc)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())