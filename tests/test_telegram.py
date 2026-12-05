"""Faz 8 Telegram istemcisi, HTML biçimlendirme, tekrar engeli ve komut güvenliği testleri."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from src.core.config import load_config
from src.risk.limits import is_kill_switch_active
from src.risk.models import PortfolioState, PositionPlan, ScheduledMacroEvent
from src.strategy.models import MTFAlignment, SignalDirection, TradeSignal
from src.telegram.client import TelegramClient, TelegramError
from src.telegram.commands import TelegramCommandRouter
from src.telegram.formatter import format_signal_message
from src.telegram.store import TelegramStateStore

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class FakeResponse:
    def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeSession:
    def __init__(self, responses: list[FakeResponse | Exception]) -> None:
        self.responses = list(responses)
        self.sent_payloads: list[dict[str, Any]] = []

    def post(self, url: str, json: dict[str, Any], timeout: float) -> FakeResponse:
        self.sent_payloads.append({"url": url, "json": json, "timeout": timeout})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _sample_signal(candle_dt: datetime | None = None) -> TradeSignal:
    c_dt = candle_dt or datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    gen_dt = c_dt + timedelta(minutes=15)
    mtf = MTFAlignment(1, 1, 1, 1, "TREND_UP", "TREND_UP", "TREND_UP", "TREND_UP", SignalDirection.LONG, "FULL_ALIGN", "Uyumlu")
    return TradeSignal(
        asset="BTC",
        symbol="BTCUSDT",
        asset_class="crypto",
        direction=SignalDirection.LONG,
        score=81.0,
        confidence_label="STRONG",
        mtf_alignment=mtf,
        category_scores={},
        entry_price=60000.0,
        entry_zone_low=59950.0,
        entry_zone_high=60050.0,
        stop_loss=59100.0,
        tp1=61485.0,
        tp2=62385.0,
        tp3=63285.0,
        stop_distance_pct=1.5,
        rr_tp1=1.65,
        rr_tp2=2.65,
        rr_tp3=3.65,
        risk_per_trade_pct=1.0,
        max_leverage_cap=5,
        reasons=["Fiyat > EMA20 & <dirence açık>"],
        invalidation_condition="15m kapanış 59100 altına inerse geçersiz.",
        candle_time_utc=c_dt,
        generated_at_utc=gen_dt,
        valid_until_utc=gen_dt + timedelta(minutes=45),
    )


def test_formatter_escapes_html_and_includes_all_levels() -> None:
    """HTML özel karakterleri (<, >, &) kaçışlanmalı ve tüm TP/SL/Kaldıraç alanları görünmelidir."""
    sig = _sample_signal()
    plan = PositionPlan(
        quantity=0.011,
        notional_usd=660.0,
        margin_usd=220.0,
        planned_risk_usd=10.0,
        actual_risk_usd=9.9,
        actual_risk_pct=0.99,
        leverage=3,
        effective_account_leverage=0.66,
        stop_distance_pct=1.5,
        est_liquidation_price=40300.0,
        liq_distance_pct=32.8,
        stop_to_liq_buffer_pct=31.3,
    )

    msg = format_signal_message(sig, plan=plan, is_dry_run=True)

    assert "LONG SİNYALİ" in msg
    assert "BTCUSDT" in msg
    assert "61,485.00" in msg
    assert "62,385.00" in msg
    assert "63,285.00" in msg
    assert "3x" in msg
    # Ham '<dirence' HTML etiketi gibi kalmamalı
    assert "<dirence" not in msg
    assert "&lt;dirence açık&gt;" in msg


def test_state_store_prevents_duplicate_signal_notifications(tmp_path: Path) -> None:
    """Aynı mumun sinyali ikinci kez gönderilmemeli; farklı mumun sinyali gönderilebilmelidir."""
    store = TelegramStateStore(db_path=tmp_path / "tg.db")
    t1 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 2, 10, 15, tzinfo=timezone.utc)

    sig1 = _sample_signal(candle_dt=t1)
    sig2_same = _sample_signal(candle_dt=t1)
    sig3_next = _sample_signal(candle_dt=t2)

    assert store.was_signal_sent(sig1) is False
    store.record_sent_signal(sig1, telegram_message_id=101, sent_at_utc=t1)

    assert store.was_signal_sent(sig2_same) is True
    assert store.was_signal_sent(sig3_next) is False

    recent = store.get_recent_sent_signals(limit=5)
    assert len(recent) == 1
    assert recent[0].telegram_message_id == 101


def test_telegram_client_masks_token_on_network_error() -> None:
    """Ağ hatası fırlatıldığında hata mesajında bot token'ı ASLA görünmemelidir."""
    secret_token = "987654321:SECRET_ABC_XYZ_TOKEN"
    err = requests.ConnectionError(
        f"Failed to connect to https://api.telegram.org/bot{secret_token}/sendMessage"
    )
    session = FakeSession([err, err])
    client = TelegramClient(
        bot_token=secret_token,
        default_chat_id="12345",
        max_retries=1,
        session=session,  # type: ignore[arg-type]
    )

    try:
        client.send_message("Merhaba")
        assert False, "TelegramError bekleniyordu"
    except TelegramError as caught:
        assert secret_token not in str(caught)
        assert "***MASKED_TOKEN***" in str(caught)


def test_command_router_blocks_unauthorized_chat_and_controls_kill_switch(tmp_path: Path) -> None:
    """Yetkisiz chat_id reddedilmeli; yetkili chat_id /durum, /takvim, /kill ve /resume çalıştırmalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    cfg.env.telegram_chat_id = "777888999"

    store = TelegramStateStore(db_path=tmp_path / "tg_cmd.db")
    ks_path = tmp_path / "KILL_SWITCH"

    fake_updates = {
        "ok": True,
        "result": [
            {
                "update_id": 10,
                "message": {
                    "text": "/kill",
                    "chat": {"id": 111222333},  # Yetkisiz yabancı kullanıcı!
                    "from": {"username": "hacker"},
                },
            },
            {
                "update_id": 11,
                "message": {
                    "text": "/kill",
                    "chat": {"id": 777888999},  # Yetkili kullanıcı
                    "from": {"username": "emirhan"},
                },
            },
            {
                "update_id": 12,
                "message": {
                    "text": "/durum",
                    "chat": {"id": 777888999},
                    "from": {"username": "emirhan"},
                },
            },
            {
                "update_id": 13,
                "message": {
                    "text": "/resume",
                    "chat": {"id": 777888999},
                    "from": {"username": "emirhan"},
                },
            },
        ],
    }

    session = FakeSession(
        [
            FakeResponse(200, fake_updates),
            FakeResponse(200, {"ok": True, "result": {"message_id": 501}}),
            FakeResponse(200, {"ok": True, "result": {"message_id": 502}}),
            FakeResponse(200, {"ok": True, "result": {"message_id": 503}}),
        ]
    )
    client = TelegramClient(
        bot_token="123:TEST",
        default_chat_id="777888999",
        session=session,  # type: ignore[arg-type]
    )

    ev = ScheduledMacroEvent(
        event_type="EIA_CRUDE",
        title="EIA Stokları",
        event_time_utc=datetime(2026, 12, 2, 15, 30, tzinfo=timezone.utc),
    )
    router = TelegramCommandRouter(
        config=cfg,
        client=client,
        store=store,
        kill_switch_path=ks_path,
        portfolio_provider=lambda: PortfolioState(equity_usd=1000.0, free_margin_usd=1000.0),
        events_provider=lambda: [ev],
    )

    # 1. Toplu poll_once çağrısında yabancı (update_id=10) yanıtlanmamalı, 3 yetkili komut yanıtlanmalı
    sent_count = router.poll_once(timeout_seconds=1)
    assert sent_count == 3
    assert store.get_last_update_id() == 13
    # /resume en son çalıştığı için kill switch kaldırılmış olmalı
    ks_active, _ = is_kill_switch_active(ks_path)
    assert ks_active is False
    # H1b üretim portföyünde 5 varlığın tamamı aktif görünmeli
    durum_text = session.sent_payloads[2]["json"]["text"]
    assert "BTC, ETH, SOL, GOLD, BRENT" in durum_text