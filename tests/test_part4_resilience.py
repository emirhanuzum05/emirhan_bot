from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.core.config import load_config
from src.data.storage import MarketDataStorage
from src.execution.runner import PaperTradingRunner
from src.observability.resilience import CandleCursorStore, HealthcheckPinger, read_env_value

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


def test_candle_cursor_persists_across_restart_and_stays_monotonic(tmp_path):
    db = tmp_path / "obs.db"
    c1 = CandleCursorStore(db_path=db)
    assert c1.is_already_processed("BTC", 1000) is False

    c1.mark_processed("BTC", 1000)
    assert c1.is_already_processed("BTC", 1000) is True
    assert c1.is_already_processed("BTC", 900) is True
    assert c1.is_already_processed("BTC", 1900) is False

    # Eski degerle geriye gitmemeli (monotonic)
    c1.mark_processed("BTC", 500)
    assert c1.get_last_candle_ms("BTC") == 1000
    c1.close()

    # Yeniden baslatma simulasyonu
    c2 = CandleCursorStore(db_path=db)
    assert c2.get_last_candle_ms("BTC") == 1000
    assert c2.is_already_processed("BTC", 1000) is True
    assert c2.is_already_processed("BTC", 1900) is False
    c2.close()


def test_healthcheck_pinger_endpoints_and_fail_safe():
    calls: list[tuple[str, bytes]] = []

    def _ok_post(url: str, data: bytes = b"", timeout: float = 5.0):
        calls.append((url, data))
        return SimpleNamespace(status_code=200)

    # Bos URL -> devre disi, ag cagrisi yapmaz
    disabled = HealthcheckPinger(ping_url="", http_post=_ok_post)
    assert disabled.enabled is False
    assert disabled.ping_start() is False
    assert calls == []

    # Aktif URL -> /start, root, /fail
    hc = HealthcheckPinger(ping_url="https://hc-ping.com/test-uuid/", http_post=_ok_post)
    assert hc.enabled is True
    assert hc.ping_start() is True
    assert hc.ping_ok("ok-cycle") is True
    assert hc.ping_fail("boom") is True
    assert [u for u, _ in calls] == [
        "https://hc-ping.com/test-uuid/start",
        "https://hc-ping.com/test-uuid",
        "https://hc-ping.com/test-uuid/fail",
    ]

    # Ag hatasinda exception firlatmamali (botu cokertmez)
    def _broken_post(*_a, **_kw):
        raise ConnectionError("offline")

    broken = HealthcheckPinger(ping_url="https://hc-ping.com/test-uuid", http_post=_broken_post)
    assert broken.ping_ok("test") is False
    assert broken.last_error is not None and "offline" in broken.last_error


def test_read_env_value_parses_dotenv_file(tmp_path, monkeypatch):
    monkeypatch.delenv("HEALTHCHECKS_PING_URL", raising=False)
    env_p = tmp_path / ".env.test"
    env_p.write_text('# comment\nHEALTHCHECKS_PING_URL="https://hc-ping.com/abc-123"\n', encoding="utf-8")
    assert read_env_value("HEALTHCHECKS_PING_URL", env_file=env_p) == "https://hc-ping.com/abc-123"


def test_supervised_shell_script_has_lf_endings_and_backoff():
    p = Path("scripts/run_bot_supervised.sh")
    raw = p.read_bytes()
    assert b"\r\n" not in raw, "Termux uyumu icin CRLF olmamali (yalnizca LF)"
    txt = raw.decode("utf-8")
    assert "MIN_BACKOFF=15" in txt
    assert "MAX_BACKOFF=300" in txt
    assert "termux-wake-lock" in txt
    assert "scripts.run_paper_bot" in txt


@pytest.mark.skipif(not DB_PATH.exists(), reason="data/market_data.db mevcut degil")
def test_runner_cursor_makes_second_run_on_same_candle_idempotent(tmp_path):
    cfg = load_config()
    cfg.settings.app.data_dir = str(tmp_path / "isolated_data")
    cfg.settings.safety.kill_switch_file = str(tmp_path / "KILL_SWITCH")
    cfg.env.telegram_chat_id = "8103842990"

    obs_db = tmp_path / "obs_cursor.db"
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

    # 1. Tur -> normal isler ve cursor kaydeder
    runner.run_once(now_utc=ref_utc)
    cursors = runner.cursor_store.get_all()
    assert len(cursors) >= 1

    # 2. Tur (ayni 15m mumu, restart simulasyonu) -> cursor atlar, tekrar islem/Gemini cagrisi yapmaz
    runner.run_once(now_utc=ref_utc)
    active_decisions = {
        k: v for k, v in runner._last_scan_decisions.items()
        if runner.swing_allowed_assets is None or k in runner.swing_allowed_assets
    }
    assert len(active_decisions) >= 1
    assert all("cursor" in v.lower() for v in active_decisions.values())

    runner.cursor_store.close()
    runner.obs_store.close()
