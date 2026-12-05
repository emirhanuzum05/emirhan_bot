"""Konfigürasyon yükleme, doğrulama ve DRY_RUN çift kilit testleri."""

from __future__ import annotations

from pathlib import Path
import shutil

import pytest
import yaml

from src.core.config import load_config
from src.core.exceptions import ConfigError

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REAL_CONFIG_DIR = PROJECT_ROOT / "config"


def test_load_default_config_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Projedeki varsayılan YAML dosyalarının hatasız yüklendiğini doğrular."""
    monkeypatch.delenv("DRY_RUN", raising=False)

    cfg = load_config(config_dir=REAL_CONFIG_DIR, env_file=None)

    assert cfg.is_dry_run is True
    assert set(cfg.assets.assets.keys()) == {"BTC", "ETH", "SOL", "GOLD", "BRENT"}
    assert cfg.assets.assets["SOL"].max_leverage == 3
    assert cfg.assets.assets["BRENT"].max_leverage == 3
    assert cfg.assets.assets["BTC"].max_leverage == 5
    assert cfg.settings.risk.risk_per_trade_pct == 1.0
    assert cfg.settings.risk.daily_max_loss_pct == 3.0


def test_dry_run_double_lock_protection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """YAML veya .env'den herhangi biri True ise DRY_RUN'ın aktif kaldığını test eder."""
    monkeypatch.delenv("DRY_RUN", raising=False)
    temp_cfg_dir = tmp_path / "config"
    shutil.copytree(REAL_CONFIG_DIR, temp_cfg_dir)

    # Durum 1: YAML=false, .env=true -> güvenlik gereği DRY_RUN True kalmalı
    settings_path = temp_cfg_dir / "settings.yaml"
    settings_data = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    settings_data["app"]["dry_run"] = False
    settings_path.write_text(yaml.safe_dump(settings_data), encoding="utf-8")

    env_true = tmp_path / ".env.true"
    env_true.write_text("DRY_RUN=true\n", encoding="utf-8")

    cfg_locked = load_config(config_dir=temp_cfg_dir, env_file=env_true)
    assert cfg_locked.is_dry_run is True

    # Durum 2: YAML=false VE .env=false -> ancak ikisi birden kapatılınca False olur
    env_false = tmp_path / ".env.false"
    env_false.write_text("DRY_RUN=false\n", encoding="utf-8")

    cfg_unlocked = load_config(config_dir=temp_cfg_dir, env_file=env_false)
    assert cfg_unlocked.is_dry_run is False


def test_invalid_strategy_weights_raises_config_error(tmp_path: Path) -> None:
    """Strateji ağırlıklarının toplamı 1.00 etmediğinde ConfigError fırlatılmalıdır."""
    temp_cfg_dir = tmp_path / "config"
    shutil.copytree(REAL_CONFIG_DIR, temp_cfg_dir)

    strategy_path = temp_cfg_dir / "strategy.yaml"
    strategy_data = yaml.safe_load(strategy_path.read_text(encoding="utf-8"))
    strategy_data["weights"]["trend"] = 0.50  # Toplam 1.20 olur
    strategy_path.write_text(yaml.safe_dump(strategy_data), encoding="utf-8")

    with pytest.raises(ConfigError):
        load_config(config_dir=temp_cfg_dir, env_file=None)


def test_missing_config_file_raises_config_error(tmp_path: Path) -> None:
    """Eksik YAML dosyasında açık bir ConfigError fırlatılmalıdır."""
    with pytest.raises(ConfigError):
        load_config(config_dir=tmp_path, env_file=None)


def test_secrets_are_hidden_in_repr_and_collected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """API anahtarlarının repr çıktısında gizlendiğini ve maske listesine girdiğini test eder."""
    monkeypatch.delenv("BINANCE_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("BINANCE_API_KEY=super_secret_key_12345\n", encoding="utf-8")

    cfg = load_config(config_dir=REAL_CONFIG_DIR, env_file=env_file)

    assert "super_secret_key_12345" not in repr(cfg.env)
    assert "super_secret_key_12345" in cfg.get_secret_values()