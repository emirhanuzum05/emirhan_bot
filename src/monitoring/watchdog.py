"""Sistem sağlığı izleme (stale data watchdog) ve otomatik günlük UTC özet raporlayıcı."""

from __future__ import annotations

import html
from datetime import datetime
from typing import Any

import pandas as pd

from src.core.config import AssetProfile, MonitoringSettings
from src.core.time_utils import ensure_utc, format_for_display, ms_to_utc
from src.strategy.signal_engine import is_commodity_weekend_window
from src.telegram.store import TelegramStateStore


class BotWatchdog:
    """Veri akışı kesintilerini izler ve günde bir kez otomatik performans özeti üretir."""

    def __init__(
        self,
        store: TelegramStateStore,
        cfg: MonitoringSettings,
        display_timezone: str = "Europe/Istanbul",
    ) -> None:
        self.store = store
        self.cfg = cfg
        self.display_timezone = display_timezone

    def check_data_freshness(
        self,
        latest_15m_by_asset: dict[str, pd.DataFrame],
        profiles: dict[str, AssetProfile],
        now_utc: datetime,
    ) -> list[str]:
        """Aktif varlıkların son kapanmış 15m mumlarının güncel olup olmadığını denetler."""
        ref_utc = ensure_utc(now_utc)
        stale_messages: list[str] = []

        for asset, profile in profiles.items():
            if not profile.enabled:
                continue
            # Emtia hafta sonu penceresinde spot kapalıyken taze mum beklenmez
            if profile.asset_class == "commodity" and is_commodity_weekend_window(ref_utc):
                continue

            df_15m = latest_15m_by_asset.get(asset)
            if df_15m is None or df_15m.empty:
                stale_messages.append(f"{asset}: 15m verisi bulunamadı.")
                continue

            last_close_ms = int(df_15m["close_time_ms"].iloc[-1])
            last_close_dt = ms_to_utc(last_close_ms)
            age_minutes = (ref_utc - last_close_dt).total_seconds() / 60.0

            if age_minutes > self.cfg.stale_data_max_minutes:
                stale_messages.append(
                    f"{asset}: Son kapanmış 15m mumu {age_minutes:.0f} dk eski "
                    f"(limit: {self.cfg.stale_data_max_minutes} dk)."
                )

        return stale_messages

    def should_send_daily_summary(self, now_utc: datetime) -> bool:
        """Günlük özet saati geldiyse ve bugün henüz gönderilmediyse True döner."""
        ref_utc = ensure_utc(now_utc)
        today_iso = ref_utc.date().isoformat()

        if self.store.get_kv("last_daily_summary_day") == today_iso:
            return False

        target_minutes = (
            self.cfg.daily_summary_hour_utc * 60 + self.cfg.daily_summary_minute_utc
        )
        current_minutes = ref_utc.hour * 60 + ref_utc.minute
        return current_minutes >= target_minutes

    def mark_daily_summary_sent(self, now_utc: datetime) -> None:
        """Bugünkü günlük raporun gönderildiğini kaydeder."""
        ref_utc = ensure_utc(now_utc)
        self.store.set_kv("last_daily_summary_day", ref_utc.date().isoformat())

    def build_daily_summary_html(
        self,
        now_utc: datetime,
        perf_summary: dict[str, Any],
        enabled_assets: list[str],
        kill_switch_active: bool,
        stale_warnings: list[str] | None = None,
    ) -> str:
        """Telegram'a gönderilecek HTML günlük özet kartını oluşturur."""
        ref_utc = ensure_utc(now_utc)
        tr_time = html.escape(format_for_display(ref_utc, self.display_timezone))
        assets_txt = html.escape(", ".join(enabled_assets))
        ks_txt = "🚨 AKTİF" if kill_switch_active else "✅ PASİF"

        lines = [
            "<b>📊 QuantSignalBot — Günlük Sistem &amp; Performans Özeti</b>",
            f"🕒 <b>Rapor Zamanı:</b> {tr_time}",
            f"🛑 <b>Kill Switch:</b> {ks_txt} | <b>Aktif Varlıklar:</b> <code>{assets_txt}</code>",
            "",
            "<b>💼 Paper Trading Hesap Durumu</b>",
            f"• <b>Başlangıç -> Güncel Sermaye:</b> ${perf_summary['initial_equity_usd']:.2f} -> <b>${perf_summary['equity_usd']:.2f}</b> (%{perf_summary['return_pct']:+.2f})",
            f"• <b>Gerçekleşen Net PnL:</b> ${perf_summary['realized_pnl_usd']:+.2f} | <b>Açık PnL:</b> ${perf_summary['unrealized_pnl_usd']:+.2f}",
            f"• <b>Toplam Kapanan İşlem:</b> {perf_summary['total_trades']} (Kazanan: {perf_summary['winning_trades']}, Kaybeden: {perf_summary['losing_trades']})",
            f"• <b>Win Rate:</b> %{perf_summary['win_rate_pct']:.1f} | <b>Profit Factor:</b> {perf_summary['profit_factor']:.2f}",
            f"• <b>Açık Pozisyon:</b> {perf_summary['open_positions_count']}",
        ]

        if stale_warnings:
            lines.append("")
            lines.append("<b>⚠️ Veri Tazeliği Uyarıları</b>")
            for w in stale_warnings:
                lines.append(f"• {html.escape(w)}")

        return "\n".join(lines)