from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.core.config import load_config
from src.data.storage import MarketDataStorage
from src.execution.runner import PaperTradingRunner
from src.telegram.client import TelegramIncomingMessage

DB_PATH = Path("data/market_data.db")


class _StubTelegramClient:
    is_configured = True
    def __init__(self) -> None:
        self.sent_messages: list[str] = []

    def get_updates(self, offset=None, timeout_seconds=1):
        return []

    def send_message(self, text: str, chat_id: str | None = None) -> int:
        self.sent_messages.append(text)
        return len(self.sent_messages)


@pytest.mark.skipif(not DB_PATH.exists(), reason="data/market_data.db mevcut degil")
def test_runner_part3b_observability_and_nabiz_end_to_end(tmp_path):
    cfg = load_config()
    cfg.settings.app.data_dir = str(tmp_path / "isolated_data")
    cfg.settings.safety.kill_switch_file = str(tmp_path / "KILL_SWITCH")
    cfg.env.telegram_chat_id = "8103842990"

    obs_db = tmp_path / "obs_test.db"
    stub_tg = _StubTelegramClient()

    runner = PaperTradingRunner(
        config=cfg,
        project_root=Path.cwd(),
        sync_market_data=False,
        refresh_news=False,
        telegram_client=stub_tg,
        observability_db_path=obs_db,
    )
    # Sadece okuma icin gercek market_data.db'yi bagla (paper/telegram/obs tamamen tmp_path'te)
    runner.market_storage = MarketDataStorage(db_path=DB_PATH)

    # BTC son kapanis zamanina hizali tek tur kos (taze veri senaryosu)
    btc_15m = runner.market_storage.load_ohlcv("BTCUSDT", "15m")
    last_close_ms = int(btc_15m["close_time_ms"].iloc[-1])
    ref_utc = datetime.fromtimestamp((last_close_ms + 5000) / 1000.0, tz=timezone.utc)

    summary = runner.run_once(now_utc=ref_utc)
    assert len(summary.evaluated_assets) >= 1

    counts = runner.obs_store.table_counts()
    assert counts["gate_log"] >= 9
    assert counts["regime_log"] >= 1
    assert counts["decision_journal"] >= 1

    # Telegram /nabiz komutu calismali ve Altin Ornek PASS icermeli
    reply = runner.command_router.handle_message(
        TelegramIncomingMessage(update_id=10, chat_id="8103842990", text="/nabiz", sender_username="emirhan")
    )
    assert reply is not None
    assert "NABIZ KARTI" in reply
    assert "PASS" in reply

    # Yetkisiz chat_id reddedilmeli
    denied = runner.command_router.handle_message(
        TelegramIncomingMessage(update_id=11, chat_id="999999999", text="/nabiz", sender_username="emirhan")
    )
    assert denied is None
    runner.obs_store.close()
