# """Yetkili Telegram kullanıcı komutlarını işleyen güvenli yönlendirici.

# Güvenlik kuralı:
# Yalnızca konfigürasyondaki TELEGRAM_CHAT_ID ile birebir eşleşen mesajlar işlenir.
# Yetkisiz chat_id'lerden gelen hiçbir komut çalıştırılmaz (özellikle /kill, /resume).
# """

# from __future__ import annotations

# from collections.abc import Callable
# from pathlib import Path
# from typing import Any

# from loguru import logger

# from src.core.config import AppConfig
# from src.core.time_utils import utc_now
# from src.risk.limits import activate_kill_switch, deactivate_kill_switch, is_kill_switch_active
# from src.risk.models import PortfolioState, ScheduledMacroEvent
# from src.telegram.client import TelegramClient, TelegramIncomingMessage
# from src.telegram.formatter import (
#     format_calendar_message,
#     format_paper_report_message,
#     format_positions_message,
#     format_recent_signals_message,
#     format_status_message,
# )
# from src.telegram.store import TelegramStateStore


# class TelegramCommandRouter:
#     """Gelen Telegram komutlarını yetki kontrolünden geçirip yanıtlayan sınıf."""

#     def __init__(
#         self,
#         config: AppConfig,
#         client: TelegramClient,
#         store: TelegramStateStore,
#         kill_switch_path: Path | str,
#         portfolio_provider: Callable[[], PortfolioState | None] | None = None,
#         events_provider: Callable[[], list[ScheduledMacroEvent]] | None = None,
#         positions_provider: Callable[[], list[Any]] | None = None,
#         paper_report_provider: Callable[[], dict[str, Any] | None] | None = None,
#     ) -> None:
#         self.config = config
#         self.client = client
#         self.store = store
#         self.kill_switch_path = Path(kill_switch_path)
#         self.portfolio_provider = portfolio_provider
#         self.events_provider = events_provider
#         self.positions_provider = positions_provider
#         self.paper_report_provider = paper_report_provider

#     def is_authorized_chat(self, chat_id: str) -> bool:
#         """Gelen chat_id'nin .env içindeki yetkili TELEGRAM_CHAT_ID ile eşleştiğini doğrular."""
#         expected = (self.config.env.telegram_chat_id or "").strip()
#         if not expected:
#             return False
#         return str(chat_id).strip() == expected

#     def handle_message(self, msg: TelegramIncomingMessage) -> str | None:
#         """Tek bir gelen Telegram mesajını işler ve yanıt metnini döndürür (yetkisizse None)."""
#         if not self.is_authorized_chat(msg.chat_id):
#             logger.warning(
#                 "Yetkisiz Telegram chat_id ({}) komutu yok sayıldı.",
#                 msg.chat_id,
#             )
#             return None

#         raw_cmd = msg.text.strip().split()[0].lower() if msg.text.strip() else ""
#         cmd = raw_cmd.split("@")[0]

#         if cmd in ("/start", "/help", "/yardim"):
#             return (
#                 "<b>🤖 QuantSignalBot Komutları (Paper Trading Modu)</b>\n"
#                 "• <code>/durum</code> — Sistem, sanal bakiye ve Kill Switch durumu\n"
#                 "• <code>/pozisyonlar</code> — Açık paper pozisyonlar ve anlık PnL\n"
#                 "• <code>/rapor</code> — Kümülatif paper trading performans özeti\n"
#                 "• <code>/sinyaller</code> — Son gönderilen sinyallerin özeti\n"
#                 "• <code>/takvim</code> — Yaklaşan yüksek etkili ekonomik olaylar\n"
#                 "• <code>/kill</code> — Acil durdurma (Kill Switch) kilidini aktif eder\n"
#                 "• <code>/resume</code> — Acil durdurma kilidini kaldırır"
#             )

#         if cmd in ("/durum", "/status"):
#             ks_active, _ = is_kill_switch_active(self.kill_switch_path)
#             enabled_assets = [
#                 name
#                 for name, prof in self.config.assets.assets.items()
#                 if prof.enabled
#             ]
#             portfolio = self.portfolio_provider() if self.portfolio_provider else None
#             return format_status_message(
#                 now_utc=utc_now(),
#                 display_timezone=self.config.settings.app.display_timezone,
#                 enabled_assets=enabled_assets,
#                 is_dry_run=self.config.is_dry_run,
#                 kill_switch_active=ks_active,
#                 portfolio=portfolio,
#             )

#         if cmd in ("/pozisyonlar", "/positions"):
#             positions = self.positions_provider() if self.positions_provider else []
#             return format_positions_message(
#                 positions=positions,
#                 display_timezone=self.config.settings.app.display_timezone,
#             )

#         if cmd in ("/rapor", "/report"):
#             summary = self.paper_report_provider() if self.paper_report_provider else None
#             if summary is None:
#                 return "<b>📈 Paper Trading Raporu</b>\nHenüz paper trading verisi bulunmuyor."
#             return format_paper_report_message(summary)

#         if cmd in ("/sinyaller", "/signals"):
#             records = self.store.get_recent_sent_signals(limit=5)
#             return format_recent_signals_message(
#                 records=records,
#                 display_timezone=self.config.settings.app.display_timezone,
#             )

#         if cmd in ("/takvim", "/news"):
#             events = self.events_provider() if self.events_provider else []
#             return format_calendar_message(
#                 events=events,
#                 display_timezone=self.config.settings.app.display_timezone,
#             )

#         if cmd == "/kill":
#             activate_kill_switch(
#                 self.kill_switch_path,
#                 reason="Telegram /kill komutu ile acil durdurma",
#             )
#             logger.warning("Telegram /kill komutu alındı -> KILL SWITCH AKTİF EDİLDİ.")
#             return (
#                 "🚨 <b>KILL SWITCH AKTİF EDİLDİ!</b>\n"
#                 "Tüm yeni sinyal onayları ve işlemler durduruldu. "
#                 "Tekrar başlatmak için <code>/resume</code> gönderin."
#             )

#         if cmd == "/resume":
#             removed = deactivate_kill_switch(self.kill_switch_path)
#             logger.info("Telegram /resume komutu alındı (dosya kaldırıldı: {}).", removed)
#             return (
#                 "✅ <b>KILL SWITCH KALDIRILDI</b>\n"
#                 "Sistem normal çalışma moduna döndü."
#             )

#         return (
#             "❓ Tanınmayan komut. Kullanılabilir komutlar için <code>/yardim</code> yazın."
#         )

#     def poll_once(self, timeout_seconds: int | None = None) -> int:
#         """Yeni Telegram mesajlarını bir kez çeker, yanıtlar ve offset'i kaydeder."""
#         last_id = self.store.get_last_update_id()
#         offset = (last_id + 1) if last_id is not None else None
#         poll_sec = (
#             self.config.settings.telegram.polling_timeout_seconds
#             if timeout_seconds is None
#             else timeout_seconds
#         )

#         updates = self.client.get_updates(offset=offset, timeout_seconds=poll_sec)
#         processed = 0

#         for upd in updates:
#             reply = self.handle_message(upd)
#             if reply:
#                 self.client.send_message(text=reply, chat_id=upd.chat_id)
#                 processed += 1
#             self.store.set_last_update_id(upd.update_id)

#         return processed








"""Yetkili Telegram kullanıcı komutlarını işleyen güvenli yönlendirici.

Güvenlik kuralı:
Yalnızca konfigürasyondaki TELEGRAM_CHAT_ID ile birebir eşleşen mesajlar işlenir.
Yetkisiz chat_id'lerden gelen hiçbir komut çalıştırılmaz (özellikle /kill, /resume).
"""

from __future__ import annotations

import html
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from src.core.config import AppConfig
from src.core.time_utils import format_for_display, utc_now
from src.risk.limits import activate_kill_switch, deactivate_kill_switch, is_kill_switch_active
from src.risk.models import PortfolioState, ScheduledMacroEvent
from src.telegram.client import TelegramClient, TelegramIncomingMessage
from src.telegram.formatter import (
    format_calendar_message,
    format_paper_report_message,
    format_positions_message,
    format_recent_signals_message,
    format_status_message,
)
from src.telegram.store import TelegramStateStore


from src.observability.security import TelegramAccessGuard

class TelegramCommandRouter:
    """Gelen Telegram komutlarını yetki kontrolünden geçirip yanıtlayan sınıf."""

    def __init__(
        self,
        config: AppConfig,
        client: TelegramClient,
        store: TelegramStateStore,
        kill_switch_path: Path | str,
        portfolio_provider: Callable[[], PortfolioState | None] | None = None,
        events_provider: Callable[[], list[ScheduledMacroEvent]] | None = None,
        positions_provider: Callable[[], list[Any]] | None = None,
        paper_report_provider: Callable[[], dict[str, Any] | None] | None = None,
        latest_scan_provider: Callable[[], tuple[datetime | None, dict[str, str]]] | None = None,
        pulse_provider: Callable[[], str] | None = None,
        shadow_provider: Callable[[], str] | None = None,
    ) -> None:
        self.config = config
        self.client = client
        self.store = store
        self.kill_switch_path = Path(kill_switch_path)
        self.portfolio_provider = portfolio_provider
        self.events_provider = events_provider
        self.positions_provider = positions_provider
        self.paper_report_provider = paper_report_provider
        self.latest_scan_provider = latest_scan_provider
        self.pulse_provider = pulse_provider
        self.shadow_provider = shadow_provider
        self.access_guard = TelegramAccessGuard(
            allowed_chat_ids=config.env.telegram_chat_id,
            mutation_cooldown_seconds=10,
        )

    def is_authorized_chat(self, chat_id: str) -> bool:
        """Constant-time chat_id allowlist check."""
        return self.access_guard.is_authorized(chat_id)

    def handle_message(self, msg: TelegramIncomingMessage) -> str | None:
        """Tek bir gelen Telegram mesajını işler ve yanıt metnini döndürür (yetkisizse None)."""
        access = self.access_guard.authorize_command(msg.chat_id, msg.text)
        if not access.allowed:
            if not self.access_guard.is_authorized(msg.chat_id):
                logger.warning("Yetkisiz Telegram chat_id ({}) reddedildi.", msg.chat_id)
                return None
            return f"\u23f3 {access.reason}"

        cmd = access.command

        if cmd in ("/start", "/help", "/yardim"):
            return (
                "<b>🤖 QuantSignalBot Komutları (Paper Trading Modu)</b>\n"
                "• <code>/durum</code> — Sistem, sanal bakiye ve Kill Switch durumu\n"
                "• <code>/tara</code> — 4 varlığın son 15m piyasa tarama kararları\n"
                "\u2022 <code>/nabiz</code> \u2014 Kap\u0131 hunisi, near-miss, rejim ve sistem nab\u0131z kart\u0131\n"
                "\u2022 <code>/golge</code> \u2014 G\u00f6lge defteri ve filtre katk\u0131 analizi\n"
                "• <code>/pozisyonlar</code> — Açık paper pozisyonlar ve anlık PnL\n"
                "• <code>/rapor</code> — Kümülatif paper trading performans özeti\n"
                "• <code>/sinyaller</code> — Son gönderilen sinyallerin özeti\n"
                "• <code>/takvim</code> — Yaklaşan yüksek etkili ekonomik olaylar\n"
                "• <code>/kill</code> — Acil durdurma (Kill Switch) kilidini aktif eder\n"
                "• <code>/resume</code> — Acil durdurma kilidini kaldırır"
            )

        if cmd in ("/durum", "/status"):
            ks_active, _ = is_kill_switch_active(self.kill_switch_path)
            enabled_assets = [
                name
                for name, prof in self.config.assets.assets.items()
                if prof.enabled
            ]
            portfolio = self.portfolio_provider() if self.portfolio_provider else None
            return format_status_message(
                now_utc=utc_now(),
                display_timezone=self.config.settings.app.display_timezone,
                enabled_assets=enabled_assets,
                is_dry_run=self.config.is_dry_run,
                kill_switch_active=ks_active,
                portfolio=portfolio,
            )

        if cmd in ("/tara", "/scan"):
            if self.latest_scan_provider is None:
                return "<b>🔍 Son Piyasa Taraması</b>\nHenüz tamamlanmış bir analiz turu bulunmuyor."
            scan_dt, decisions = self.latest_scan_provider()
            if not decisions:
                return "<b>🔍 Son Piyasa Taraması</b>\nHenüz tamamlanmış bir analiz turu bulunmuyor."
            ts_str = (
                format_for_display(scan_dt, self.config.settings.app.display_timezone)
                if scan_dt is not None
                else "-"
            )
            lines = [
                "<b>🔍 Son 15m Piyasa Taraması</b>",
                f"🕒 <i>{html.escape(ts_str)}</i>",
            ]
            for asset, status_txt in decisions.items():
                lines.append(f"• <b>{html.escape(asset)}:</b> {html.escape(status_txt)}")
            return "\n".join(lines)

        if cmd in ("/golge", "/shadow"):
            if self.shadow_provider is None:
                return "<b>\U0001f47b G\u00f6lge Defteri</b>\nG\u00f6lge defteri sa\u011flay\u0131c\u0131s\u0131 ba\u011fl\u0131 de\u011fil."
            return self.shadow_provider()

        if cmd in ("/nabiz", "/pulse"):
            if self.pulse_provider is None:
                return "<b>\U0001fac0 Nab\u0131z Kart\u0131</b>\nG\u00f6zlemlenebilirlik sa\u011flay\u0131c\u0131s\u0131 ba\u011fl\u0131 de\u011fil."
            return self.pulse_provider()

        if cmd in ("/pozisyonlar", "/positions"):
            positions = self.positions_provider() if self.positions_provider else []
            return format_positions_message(
                positions=positions,
                display_timezone=self.config.settings.app.display_timezone,
            )

        if cmd in ("/rapor", "/report"):
            summary = self.paper_report_provider() if self.paper_report_provider else None
            if summary is None:
                return "<b>📈 Paper Trading Raporu</b>\nHenüz paper trading verisi bulunmuyor."
            return format_paper_report_message(summary)

        if cmd in ("/sinyaller", "/signals"):
            records = self.store.get_recent_sent_signals(limit=5)
            return format_recent_signals_message(
                records=records,
                display_timezone=self.config.settings.app.display_timezone,
            )

        if cmd in ("/takvim", "/news"):
            events = self.events_provider() if self.events_provider else []
            return format_calendar_message(
                events=events,
                display_timezone=self.config.settings.app.display_timezone,
            )

        if cmd == "/kill":
            activate_kill_switch(
                self.kill_switch_path,
                reason="Telegram /kill komutu ile acil durdurma",
            )
            logger.warning("Telegram /kill komutu alındı -> KILL SWITCH AKTİF EDİLDİ.")
            return (
                "🚨 <b>KILL SWITCH AKTİF EDİLDİ!</b>\n"
                "Tüm yeni sinyal onayları ve işlemler durduruldu. "
                "Tekrar başlatmak için <code>/resume</code> gönderin."
            )

        if cmd == "/resume":
            removed = deactivate_kill_switch(self.kill_switch_path)
            logger.info("Telegram /resume komutu alındı (dosya kaldırıldı: {}).", removed)
            return (
                "✅ <b>KILL SWITCH KALDIRILDI</b>\n"
                "Sistem normal çalışma moduna döndü."
            )

        return (
            "❓ Tanınmayan komut. Kullanılabilir komutlar için <code>/yardim</code> yazın."
        )

    def poll_once(self, timeout_seconds: int | None = None) -> int:
        """Yeni Telegram mesajlarını bir kez çeker, yanıtlar ve offset'i kaydeder."""
        last_id = self.store.get_last_update_id()
        offset = (last_id + 1) if last_id is not None else None
        poll_sec = (
            self.config.settings.telegram.polling_timeout_seconds
            if timeout_seconds is None
            else timeout_seconds
        )

        updates = self.client.get_updates(offset=offset, timeout_seconds=poll_sec)
        processed = 0

        for upd in updates:
            reply = self.handle_message(upd)
            if reply:
                self.client.send_message(text=reply, chat_id=upd.chat_id)
                processed += 1
            self.store.set_last_update_id(upd.update_id)

        return processed