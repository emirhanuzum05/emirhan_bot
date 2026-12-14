from __future__ import annotations

from types import SimpleNamespace

from src.telegram.client import TelegramIncomingMessage
from src.telegram.commands import TelegramCommandRouter


class _DummyStore:
    def get_recent_sent_signals(self, limit: int = 5):
        return []


def _make_router(tmp_path, allowed_chat_id="8103842990", pulse_provider=None):
    cfg = SimpleNamespace(
        env=SimpleNamespace(telegram_chat_id=allowed_chat_id),
        is_dry_run=True,
        assets=SimpleNamespace(assets={}),
        settings=SimpleNamespace(
            app=SimpleNamespace(display_timezone="Europe/Istanbul"),
            telegram=SimpleNamespace(polling_timeout_seconds=5),
        ),
    )
    return TelegramCommandRouter(
        config=cfg,
        client=SimpleNamespace(),
        store=_DummyStore(),
        kill_switch_path=tmp_path / "KILL_SWITCH",
        pulse_provider=pulse_provider,
    )


def _msg(chat_id: str, text: str, update_id: int = 1) -> TelegramIncomingMessage:
    return TelegramIncomingMessage(update_id=update_id, chat_id=chat_id, text=text, sender_username="emirhan")


def test_router_blocks_unauthorized_chat_and_empty_allowlist(tmp_path):
    r_empty = _make_router(tmp_path, allowed_chat_id="")
    assert r_empty.handle_message(_msg("8103842990", "/durum")) is None

    router = _make_router(tmp_path, allowed_chat_id="8103842990")
    assert router.handle_message(_msg("111222333", "/kill")) is None
    assert not (tmp_path / "KILL_SWITCH").exists()
    assert router.access_guard.unauthorized_attempts == 1


def test_router_nabiz_command_and_help_listing(tmp_path):
    router = _make_router(
        tmp_path,
        pulse_provider=lambda: "<b>NABIZ TEST OK</b>",
    )
    help_txt = router.handle_message(_msg("8103842990", "/yardim"))
    assert help_txt is not None and "/nabiz" in help_txt

    nabiz_txt = router.handle_message(_msg("8103842990", "/nabiz@emirhan_dev_bot"))
    assert nabiz_txt == "<b>NABIZ TEST OK</b>"


def test_router_mutation_cooldown_blocks_double_kill(tmp_path):
    router = _make_router(tmp_path)
    first = router.handle_message(_msg("8103842990", "/kill", update_id=1))
    assert first is not None and "KILL SWITCH AKTİF" in first
    assert (tmp_path / "KILL_SWITCH").exists()

    second = router.handle_message(_msg("8103842990", "/kill", update_id=2))
    assert second is not None and "soğuma" in second.lower()
