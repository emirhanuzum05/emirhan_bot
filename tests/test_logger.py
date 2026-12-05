"""Loglama ve gizli anahtar (secret) maskeleme testleri."""

from __future__ import annotations

from pathlib import Path

from loguru import logger

from src.core.logger import setup_logger


def test_logger_masks_secrets_in_file(tmp_path: Path) -> None:
    """Log mesajı içine sızan gizli anahtarın dosyaya maskeli yazıldığını doğrular."""
    secret_token = "my_very_secret_binance_key_999"

    try:
        setup_logger(
            log_level="INFO",
            log_dir=tmp_path,
            secrets=[secret_token],
            enable_console=False,
        )
        logger.info("Bağlantı deneniyor, anahtar: {}", secret_token)
    finally:
        # Windows'ta pytest geçici klasörü silerken dosya kilidi hatası almamak için kapatıyoruz
        logger.remove()

    log_content = (tmp_path / "bot.log").read_text(encoding="utf-8")
    assert secret_token not in log_content
    assert "***REDACTED***" in log_content