"""Loguru tabanlı, dosya rotasyonlu ve sır (API anahtarı) maskelemeli loglama modülü.

Neden Loguru?
Python'un standart logging modülüne göre çok daha temiz kurulur, otomatik
dosya boyutu rotasyonu yapar ve hataları okunaklı biçimde kaydeder.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from loguru import logger


def _create_secret_masker(secrets: list[str]):
    """Log mesajlarında geçen gizli anahtarları '***REDACTED***' ile değiştiren filtre üretir."""
    # Çok kısa (4 karakterden küçük) metinleri maskeleme; normal kelimeleri bozmasın
    clean_secrets = [s for s in secrets if s and len(s) >= 4]

    def _patcher(record: dict[str, Any]) -> None:
        message = record["message"]
        for secret in clean_secrets:
            if secret in message:
                message = message.replace(secret, "***REDACTED***")
        record["message"] = message

    return _patcher


def setup_logger(
    log_level: str = "INFO",
    log_dir: Path | str = Path("logs"),
    secrets: list[str] | None = None,
    enable_console: bool = True,
) -> None:
    """Uygulama genelindeki Loguru yapılandırmasını başlatır.

    Args:
        log_level: Minimum log seviyesi ('DEBUG', 'INFO', 'WARNING', 'ERROR').
        log_dir: Log dosyalarının yazılacağı klasör.
        secrets: Loglarda maskelenecek gizli anahtar listesi.
        enable_console: Terminal çıktısının açık olup olmayacağı.
    """
    log_path = Path(log_dir)
    log_path.mkdir(parents=True, exist_ok=True)

    # Önceki handler'ları temizle (çift log basılmasını önler)
    logger.remove()

    # Sır maskeleme yamasını devreye al
    logger.configure(patcher=_create_secret_masker(secrets or []))

    # !UTC eki sayesinde Windows yerel saati UTC+3 olsa bile loglar gerçek UTC saatiyle yazılır
    log_format = (
        "{time:YYYY-MM-DD HH:mm:ss!UTC} UTC | "
        "{level: <8} | "
        "{name}:{function}:{line} | "
        "{message}"
    )

    if enable_console:
        logger.add(
            sys.stdout,
            level=log_level,
            format=log_format,
            colorize=True,
            enqueue=False,
        )

    # Dosya çıktısı: 10 MB dolunca yeni dosyaya geçer, son 14 günü saklar (UTF-8 güvenli)
    logger.add(
        log_path / "bot.log",
        level=log_level,
        format=log_format,
        rotation="10 MB",
        retention="14 days",
        encoding="utf-8",
        enqueue=False,
    )