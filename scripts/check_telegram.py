"""Faz 8 Telegram bildirim kartı ve komut dinleyici doğrulama aracı.

Kullanım seçenekleri:
1. Token olmadan terminal önizlemesi (tamamen çevrimdışı):
       python -m scripts.check_telegram --preview

2. .env içindeki TELEGRAM_BOT_TOKEN ve TELEGRAM_CHAT_ID ile telefonuna test mesajı gönderme:
       python -m scripts.check_telegram --send-test

3. Telegram'dan gönderdiğin komutları (/durum, /takvim, /sinyaller, /kill, /resume) canlı dinleme:
       python -m scripts.check_telegram --listen
"""

from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from pathlib import Path

from loguru import logger

from src.core.config import load_config
from src.core.exceptions import ConfigError
from src.core.logger import setup_logger
from src.core.time_utils import utc_now
from src.news.calendar import EconomicCalendarProvider
from src.risk.manager import RiskManager
from src.risk.models import PortfolioState
from src.strategy.models import MTFAlignment, SignalDirection, TradeSignal
from src.telegram.client import TelegramClient, TelegramError
from src.telegram.commands import TelegramCommandRouter
from src.telegram.formatter import format_signal_message
from src.telegram.store import TelegramStateStore

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _build_sample_signal_and_plan(config) -> tuple[TradeSignal, object]:
    """Önizleme ve test bildirimi için gerçekçi örnek BTC sinyal kartı oluşturur."""
    now = utc_now()
    profile = config.assets.assets["BTC"]
    mtf = MTFAlignment(
        macro_1d_bias=1,
        macro_4h_bias=1,
        setup_1h_bias=1,
        entry_15m_bias=1,
        macro_1d_regime="TREND_UP",
        macro_4h_regime="TREND_UP",
        setup_1h_regime="TREND_UP",
        entry_15m_regime="TREND_UP",
        allowed_direction=SignalDirection.LONG,
        alignment_level="FULL_ALIGN",
        summary="MTF uyumu (FULL_ALIGN): LONG",
    )
    sample_sig = TradeSignal(
        asset="BTC",
        symbol=profile.symbol,
        asset_class=profile.asset_class,
        direction=SignalDirection.LONG,
        score=82.5,
        confidence_label="STRONG",
        mtf_alignment=mtf,
        category_scores={},
        entry_price=61200.0,
        entry_zone_low=61140.0,
        entry_zone_high=61260.0,
        stop_loss=60450.0,
        tp1=62437.5,
        tp2=63187.5,
        tp3=63937.5,
        stop_distance_pct=1.2255,
        rr_tp1=1.65,
        rr_tp2=2.65,
        rr_tp3=3.65,
        risk_per_trade_pct=config.settings.risk.risk_per_trade_pct,
        max_leverage_cap=profile.max_leverage,
        reasons=[
            "Trend: 1d ve 4h makro yönleri tam uyumlu (LONG).",
            "Trend: 1h fiyat > EMA20 > EMA50 yükseliş diziliminde.",
            "Momentum: 15m MACD histogramı pozitif ve ivmeleniyor.",
            "Yapı: 1h piyasa yapısı HH/HL yükseliş diziliminde.",
            "Hacim: Göreli hacim güçlü (1.42x).",
        ],
        invalidation_condition="15m kapanış 60450.00 altına inerse veya 1h Supertrend düşüşe dönerse sinyal geçersizdir.",
        candle_time_utc=now - timedelta(minutes=15),
        generated_at_utc=now,
        valid_until_utc=now + timedelta(minutes=45),
    )

    rm = RiskManager(
        risk_cfg=config.settings.risk,
        safety_cfg=config.settings.safety,
        kill_switch_path="__preview_unused__",
    )
    decision = rm.evaluate(
        signal=sample_sig,
        profile=profile,
        portfolio=PortfolioState(equity_usd=1000.0, free_margin_usd=1000.0),
        now_utc=now,
    )
    return decision.signal, decision.position_plan


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Faz 8 Telegram bildirim ve komut doğrulama aracı"
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Telegram API çağrısı yapmadan örnek sinyal mesajını terminalde önizle",
    )
    parser.add_argument(
        "--send-test",
        action="store_true",
        help="Telegram hesabına bağlantı testi ve örnek sinyal kartı gönder",
    )
    parser.add_argument(
        "--listen",
        action="store_true",
        help="Telegram komutlarını (/durum, /takvim, /kill, /resume) canlı dinle (Ctrl+C ile çık)",
    )
    args = parser.parse_args()

    try:
        config = load_config(
            config_dir=PROJECT_ROOT / "config",
            env_file=PROJECT_ROOT / ".env",
        )
    except ConfigError as exc:
        print(f"[HATA] Konfigürasyon yüklenemedi:\n{exc}", file=sys.stderr)
        return 1

    setup_logger(
        log_level=config.settings.app.log_level,
        log_dir=PROJECT_ROOT / config.settings.app.log_dir,
        secrets=config.get_secret_values(),
    )

    data_dir = PROJECT_ROOT / config.settings.app.data_dir
    store = TelegramStateStore(db_path=data_dir / "telegram_state.db")

    sig, plan = _build_sample_signal_and_plan(config)
    card_html = format_signal_message(
        signal=sig,
        plan=plan,  # type: ignore[arg-type]
        display_timezone=config.settings.app.display_timezone,
        max_reasons=config.settings.telegram.max_reasons_per_message,
        is_dry_run=config.is_dry_run,
    )

    if args.preview or (not args.send_test and not args.listen):
        logger.info("============================================================")
        logger.info("TELEGRAM SİNYAL KARTI ÖNİZLEMESİ (HTML)")
        logger.info("============================================================")
        print("\n" + card_html + "\n")
        if not args.send_test and not args.listen:
            logger.info(
                "Gerçek telefon testi için .env içine TELEGRAM_BOT_TOKEN ve TELEGRAM_CHAT_ID "
                "ekleyip 'python -m scripts.check_telegram --send-test' çalıştırın."
            )
            return 0

    token = (
        config.env.telegram_bot_token.get_secret_value()
        if config.env.telegram_bot_token
        else ""
    )
    chat_id = config.env.telegram_chat_id or ""
    client = TelegramClient(bot_token=token, default_chat_id=chat_id)

    if not client.is_configured:
        logger.error(
            "TELEGRAM_BOT_TOKEN veya TELEGRAM_CHAT_ID .env dosyasında tanımlı değil!"
        )
        return 1

    try:
        bot_info = client.get_me()
        logger.info(
            "Telegram bot bağlantısı doğrulandı: @{} (id={})",
            bot_info.get("username", "?"),
            bot_info.get("id", "?"),
        )

        if args.send_test:
            msg_id = client.send_message(
                text="✅ <b>QuantSignalBot Faz 8 Bağlantı Testi Başarılı!</b>\nÖrnek sinyal kartı aşağıdadır:"
            )
            card_id = client.send_message(text=card_html)
            logger.info(
                "Test mesajları gönderildi (message_id={}, card_id={}). Telefonunuzu kontrol edin!",
                msg_id,
                card_id,
            )

        if args.listen:
            cal = EconomicCalendarProvider(
                enable_auto_eia=config.settings.news.enable_auto_eia_schedule,
                enable_public_feed=config.settings.news.enable_public_calendar_feed,
                manual_events_path=data_dir / "macro_events.json",
            )
            router = TelegramCommandRouter(
                config=config,
                client=client,
                store=store,
                kill_switch_path=PROJECT_ROOT / config.settings.safety.kill_switch_file,
                portfolio_provider=lambda: PortfolioState(equity_usd=1000.0, free_margin_usd=1000.0),
                events_provider=lambda: cal.get_upcoming_and_recent_events(now_utc=utc_now()),
            )
            logger.info(
                "Telegram komut dinleyici başlatıldı. Botunuza /durum, /takvim veya /yardim yazın (Durdurmak için Ctrl+C)..."
            )
            while True:
                router.poll_once(timeout_seconds=10)

    except KeyboardInterrupt:
        logger.info("Telegram dinleyici kullanıcı tarafından durduruldu.")
    except TelegramError as exc:
        logger.error("Telegram hatası: {}", exc)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())