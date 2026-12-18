from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.core.config import load_config
from src.data.storage import MarketDataStorage
from src.execution.runner import PaperTradingRunner
from src.telegram.client import TelegramIncomingMessage
from src.telegram.commands import TelegramCommandRouter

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


def test_router_golge_command_and_help(tmp_path):
    cfg = SimpleNamespace(
        env=SimpleNamespace(telegram_chat_id="8103842990"),
        is_dry_run=True,
        assets=SimpleNamespace(assets={}),
        settings=SimpleNamespace(
            app=SimpleNamespace(display_timezone="Europe/Istanbul"),
            telegram=SimpleNamespace(polling_timeout_seconds=5),
        ),
    )
    router = TelegramCommandRouter(
        config=cfg,
        client=SimpleNamespace(),
        store=SimpleNamespace(get_recent_sent_signals=lambda limit=5: []),
        kill_switch_path=tmp_path / "KILL_SWITCH",
        shadow_provider=lambda: "<b>GOLGE TEST OK</b>",
    )

    help_txt = router.handle_message(
        TelegramIncomingMessage(update_id=1, chat_id="8103842990", text="/yardim", sender_username="emirhan")
    )
    assert help_txt is not None and "/golge" in help_txt

    reply = router.handle_message(
        TelegramIncomingMessage(update_id=2, chat_id="8103842990", text="/golge@emirhan_dev_bot", sender_username="emirhan")
    )
    assert reply == "<b>GOLGE TEST OK</b>"

    # Yetkisiz chat reddedilmeli
    denied = router.handle_message(
        TelegramIncomingMessage(update_id=3, chat_id="999999999", text="/golge", sender_username="other")
    )
    assert denied is None


@pytest.mark.skipif(not DB_PATH.exists(), reason="data/market_data.db mevcut degil")
def test_runner_p1_part3_hysteresis_regime_and_golge_end_to_end(tmp_path):
    cfg = load_config()
    cfg.settings.app.data_dir = str(tmp_path / "isolated_data")
    cfg.settings.safety.kill_switch_file = str(tmp_path / "KILL_SWITCH")
    cfg.env.telegram_chat_id = "8103842990"

    obs_db = tmp_path / "obs_p1.db"
    runner = PaperTradingRunner(
        config=cfg,
        project_root=Path.cwd(),
        sync_market_data=False,
        refresh_news=False,
        telegram_client=_StubTelegramClient(),
        observability_db_path=obs_db,
        healthcheck_url="",
    )
    runner.market_storage = MarketDataStorage(db_path=DB_PATH)
    btc_15m = runner.market_storage.load_ohlcv("BTCUSDT", "15m")
    last_close_ms = int(btc_15m["close_time_ms"].iloc[-1])
    ref_utc = datetime.fromtimestamp((last_close_ms + 5000) / 1000.0, tz=timezone.utc)

    runner.run_once(now_utc=ref_utc)

    # regime_log icinde vol_pct ve bb_width_pct dolmus olmali
    row = runner.obs_store._conn.execute(
        "SELECT vol_pct, bb_width_pct FROM regime_log WHERE symbol IN ('ETHUSDT', 'SOLUSDT', 'BTCUSDT') ORDER BY candle_ts_utc DESC LIMIT 1"
    ).fetchone()
    assert row is not None
    assert row["vol_pct"] is not None
    assert row["bb_width_pct"] is not None

    # /golge komutu HTML kart uretmeli
    golge_html = runner.command_router.handle_message(
        TelegramIncomingMessage(update_id=10, chat_id="8103842990", text="/golge", sender_username="emirhan")
    )
    assert golge_html is not None
    assert "LGE DEFTER" in golge_html

    runner.cursor_store.close()
    runner.obs_store.close()
