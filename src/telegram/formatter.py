# """Telegram HTML mesaj biçimlendiricisi (sinyal kartı, sistem durumu, ekonomik takvim).

# Tüm dinamik metinler html.escape() ile temizlenir; böylece gerekçelerdeki '<', '>'
# veya '&' karakterleri Telegram API'nin HTML ayrıştırıcısını asla bozmaz.
# """

# from __future__ import annotations

# import html
# from datetime import datetime

# from src.core.time_utils import format_for_display
# from src.news.models import GeminiSentimentAssessment
# from src.risk.models import PortfolioState, PositionPlan, ScheduledMacroEvent
# from src.strategy.models import SignalDirection, TradeSignal
# from src.telegram.store import SentSignalRecord


# def _esc(text: object) -> str:
#     return html.escape(str(text), quote=False)


# def _fmt_price(val: float | None) -> str:
#     if val is None:
#         return "-"
#     if abs(val) >= 1000.0:
#         return f"{val:,.2f}"
#     if abs(val) >= 10.0:
#         return f"{val:.3f}"
#     return f"{val:.4f}"


# def format_signal_message(
#     signal: TradeSignal,
#     plan: PositionPlan | None = None,
#     display_timezone: str = "Europe/Istanbul",
#     news_assessment: GeminiSentimentAssessment | None = None,
#     max_reasons: int = 6,
#     is_dry_run: bool = True,
# ) -> str:
#     """Onaylı bir LONG / SHORT sinyalini eksiksiz Türkçe Telegram HTML kartına dönüştürür."""
#     is_long = signal.direction == SignalDirection.LONG
#     dir_badge = "🟢 LONG SİNYALİ" if is_long else "🔴 SHORT SİNYALİ"
#     conf_tr = "GÜÇLÜ" if signal.confidence_label == "STRONG" else "ORTA"

#     gen_tr = (
#         format_for_display(signal.generated_at_utc, display_timezone)
#         if signal.generated_at_utc
#         else "-"
#     )
#     valid_tr = (
#         format_for_display(signal.valid_until_utc, display_timezone)
#         if signal.valid_until_utc
#         else "-"
#     )

#     lines: list[str] = [
#         f"<b>{dir_badge} — {_esc(signal.asset)} ({_esc(signal.symbol)})</b>",
#         f"📊 <b>Skor:</b> {signal.score:.1f}/100 ({conf_tr}) | <b>MTF:</b> {_esc(signal.mtf_alignment.alignment_level)}",
#         f"🕒 <b>Üretim:</b> {_esc(gen_tr)}",
#         f"⏳ <b>Geçerlilik:</b> {_esc(valid_tr)}",
#         "",
#         "<b>🎯 İşlem Seviyeleri</b>",
#         f"• <b>Giriş Bölgesi:</b> <code>{_fmt_price(signal.entry_zone_low)} - {_fmt_price(signal.entry_zone_high)}</code> (Ref: <code>{_fmt_price(signal.entry_price)}</code>)",
#         f"• <b>Stop-Loss:</b> <code>{_fmt_price(signal.stop_loss)}</code> (-%{signal.stop_distance_pct or 0.0:.2f})",
#         f"• <b>TP1:</b> <code>{_fmt_price(signal.tp1)}</code> (1:{signal.rr_tp1 or 0.0:.2f})",
#         f"• <b>TP2:</b> <code>{_fmt_price(signal.tp2)}</code> (1:{signal.rr_tp2 or 0.0:.2f})",
#         f"• <b>TP3:</b> <code>{_fmt_price(signal.tp3)}</code> (1:{signal.rr_tp3 or 0.0:.2f})",
#         "",
#         "<b>🛡️ Risk ve Pozisyon Planı</b>",
#     ]

#     if plan is not None:
#         lines.extend(
#             [
#                 f"• <b>Risk Bütçesi:</b> %{plan.actual_risk_pct:.2f} (${plan.actual_risk_usd:.2f})",
#                 f"• <b>Önerilen Kaldıraç:</b> {plan.leverage}x (Üst sınır: {signal.max_leverage_cap}x)",
#                 f"• <b>Pozisyon Boyutu:</b> <code>{plan.quantity}</code> {_esc(signal.asset)} (${plan.notional_usd:.2f})",
#                 f"• <b>Gerekli Teminat:</b> ${plan.margin_usd:.2f}",
#                 f"• <b>Tahmini Likidasyon:</b> <code>{_fmt_price(plan.est_liquidation_price)}</code> (Stop tamponu: %{plan.stop_to_liq_buffer_pct:.1f})",
#             ]
#         )
#     else:
#         lines.extend(
#             [
#                 f"• <b>Planlanan Risk:</b> %{signal.risk_per_trade_pct:.1f} / işlem",
#                 f"• <b>Max Kaldıraç Sınırı:</b> {signal.max_leverage_cap}x",
#             ]
#         )

#     lines.extend(
#         [
#             "",
#             "<b>🧭 Zaman Dilimi Rejimleri</b>",
#             f"• 1d: <code>{_esc(signal.mtf_alignment.macro_1d_regime)}</code> | 4h: <code>{_esc(signal.mtf_alignment.macro_4h_regime)}</code>",
#             f"• 1h: <code>{_esc(signal.mtf_alignment.setup_1h_regime)}</code> | 15m: <code>{_esc(signal.mtf_alignment.entry_15m_regime)}</code>",
#         ]
#     )

#     if news_assessment is not None and news_assessment.analyzed_headlines_count > 0:
#         lines.extend(
#             [
#                 "",
#                 f"<b>📰 Haber &amp; Gemini Özeti ({_esc(news_assessment.sentiment)})</b>",
#                 f"• {_esc(news_assessment.summary_tr)}",
#             ]
#         )

#     if signal.reasons:
#         lines.append("")
#         lines.append("<b>✅ Gerekçeler</b>")
#         for reason in signal.reasons[:max(1, max_reasons)]:
#             lines.append(f"• {_esc(reason)}")

#     lines.extend(
#         [
#             "",
#             f"<b>❌ Geçersizlik:</b> {_esc(signal.invalidation_condition)}",
#             "",
#             f"<i>⚠️ Kural tabanlı olasılıksal sinyaldir; kesin kâr garantisi yoktur. [{'DRY_RUN / Sinyal Modu' if is_dry_run else 'CANLI'}]</i>",
#         ]
#     )

#     return "\n".join(lines)


# def format_status_message(
#     now_utc: datetime,
#     display_timezone: str,
#     enabled_assets: list[str],
#     is_dry_run: bool,
#     kill_switch_active: bool,
#     portfolio: PortfolioState | None = None,
# ) -> str:
#     """/durum komutu için sistem sağlık ve portföy özetini HTML olarak döndürür."""
#     now_tr = format_for_display(now_utc, display_timezone)
#     ks_text = "🚨 AKTİF (Yeni işlemler kilitli)" if kill_switch_active else "✅ PASİF (Normal)"
#     mode_text = "DRY_RUN (Sadece Sinyal / Güvenli Mod)" if is_dry_run else "⚠️ LIVE"
#     assets_str = ", ".join(enabled_assets) if enabled_assets else "YOK"

#     lines = [
#         "<b>🤖 QuantSignalBot — Sistem Durumu</b>",
#         f"🕒 <b>Zaman:</b> {_esc(now_tr)}",
#         f"🔒 <b>Çalışma Modu:</b> {_esc(mode_text)}",
#         f"🛑 <b>Kill Switch:</b> {_esc(ks_text)}",
#         f"📈 <b>Aktif Varlıklar:</b> <code>{_esc(assets_str)}</code>",
#     ]

#     if portfolio is not None:
#         lines.extend(
#             [
#                 "",
#                 "<b>💼 Hesap &amp; Günlük Risk Özeti</b>",
#                 f"• <b>Sermaye (Equity):</b> ${portfolio.equity_usd:.2f}",
#                 f"• <b>Serbest Teminat:</b> ${portfolio.free_margin_usd:.2f}",
#                 f"• <b>Günlük Net PnL:</b> ${portfolio.total_daily_pnl_usd:+.2f} (%{portfolio.total_daily_pnl_pct:+.2f})",
#                 f"• <b>Açık Pozisyon:</b> {len(portfolio.open_positions)}",
#             ]
#         )

#     return "\n".join(lines)


# def format_recent_signals_message(
#     records: list[SentSignalRecord],
#     display_timezone: str = "Europe/Istanbul",
# ) -> str:
#     """/sinyaller komutu için son gönderilen sinyalleri listeler."""
#     if not records:
#         return "<b>📭 Son Sinyaller</b>\nHenüz Telegram'a gönderilmiş bir sinyal kaydı bulunmuyor."

#     lines = [f"<b>📋 Son {len(records)} Gönderilen Sinyal</b>"]
#     for rec in records:
#         icon = "🟢" if rec.direction == "LONG" else "🔴"
#         ts_tr = format_for_display(rec.sent_at_utc, display_timezone)
#         lines.append(
#             f"• {icon} <b>{_esc(rec.asset)} {rec.direction}</b> (Skor: {rec.score:.1f}) | "
#             f"Giriş: <code>{_fmt_price(rec.entry_price)}</code> | SL: <code>{_fmt_price(rec.stop_loss)}</code> | "
#             f"TP1: <code>{_fmt_price(rec.tp1)}</code>\n  <i>{_esc(ts_tr)}</i>"
#         )
#     return "\n".join(lines)


# def format_calendar_message(
#     events: list[ScheduledMacroEvent],
#     display_timezone: str = "Europe/Istanbul",
# ) -> str:
#     """/takvim komutu için yaklaşan yüksek etkili ekonomik olayları listeler."""
#     if not events:
#         return "<b>📅 Makro Ekonomik Takvim</b>\nÖnümüzdeki 72 saat içinde kayıtlı yüksek etkili (HIGH) olay bulunamadı."

#     lines = [f"<b>📅 Yüksek Etkili Makro Takvim ({len(events)} Olay)</b>"]
#     for ev in events[:10]:
#         ts_tr = format_for_display(ev.event_time_utc, display_timezone)
#         ts_utc = ev.event_time_utc.strftime("%H:%M UTC")
#         lines.append(
#             f"• <b>[{_esc(ev.event_type)}]</b> {_esc(ev.title)}\n"
#             f"  🕒 {_esc(ts_tr)} (<code>{ts_utc}</code>)"
#         )
#     return "\n".join(lines)



















"""Telegram HTML mesaj biçimlendiricisi (sinyal kartı, sistem durumu, pozisyonlar, rapor, takvim).

Tüm dinamik metinler html.escape() ile temizlenir; böylece gerekçelerdeki '<', '>'
veya '&' karakterleri Telegram API'nin HTML ayrıştırıcısını asla bozmaz.
"""

from __future__ import annotations

import html
from datetime import datetime
from typing import Any

from src.core.time_utils import format_for_display
from src.news.models import GeminiSentimentAssessment
from src.risk.models import PortfolioState, PositionPlan, ScheduledMacroEvent
from src.strategy.models import SignalDirection, TradeSignal
from src.telegram.store import SentSignalRecord


def _esc(text: object) -> str:
    return html.escape(str(text), quote=False)


def _fmt_price(val: float | None) -> str:
    if val is None:
        return "-"
    if abs(val) >= 1000.0:
        return f"{val:,.2f}"
    if abs(val) >= 10.0:
        return f"{val:.3f}"
    return f"{val:.4f}"


def format_signal_message(
    signal: TradeSignal,
    plan: PositionPlan | None = None,
    display_timezone: str = "Europe/Istanbul",
    news_assessment: GeminiSentimentAssessment | None = None,
    max_reasons: int = 6,
    is_dry_run: bool = True,
) -> str:
    """Onaylı bir LONG / SHORT sinyalini eksiksiz Türkçe Telegram HTML kartına dönüştürür."""
    is_long = signal.direction == SignalDirection.LONG
    dir_badge = "🟢 LONG SİNYALİ" if is_long else "🔴 SHORT SİNYALİ"
    conf_tr = "GÜÇLÜ" if signal.confidence_label == "STRONG" else "ORTA"

    gen_tr = (
        format_for_display(signal.generated_at_utc, display_timezone)
        if signal.generated_at_utc
        else "-"
    )
    valid_tr = (
        format_for_display(signal.valid_until_utc, display_timezone)
        if signal.valid_until_utc
        else "-"
    )

    lines: list[str] = [
        f"<b>{dir_badge} — {_esc(signal.asset)} ({_esc(signal.symbol)})</b>",
        f"📊 <b>Skor:</b> {signal.score:.1f}/100 ({conf_tr}) | <b>MTF:</b> {_esc(signal.mtf_alignment.alignment_level)}",
        f"🕒 <b>Üretim:</b> {_esc(gen_tr)}",
        f"⏳ <b>Geçerlilik:</b> {_esc(valid_tr)}",
        "",
        "<b>🎯 İşlem Seviyeleri</b>",
        f"• <b>Giriş Bölgesi:</b> <code>{_fmt_price(signal.entry_zone_low)} - {_fmt_price(signal.entry_zone_high)}</code> (Ref: <code>{_fmt_price(signal.entry_price)}</code>)",
        f"• <b>Stop-Loss:</b> <code>{_fmt_price(signal.stop_loss)}</code> (-%{signal.stop_distance_pct or 0.0:.2f})",
        f"• <b>TP1:</b> <code>{_fmt_price(signal.tp1)}</code> (1:{signal.rr_tp1 or 0.0:.2f})",
        f"• <b>TP2:</b> <code>{_fmt_price(signal.tp2)}</code> (1:{signal.rr_tp2 or 0.0:.2f})",
        f"• <b>TP3:</b> <code>{_fmt_price(signal.tp3)}</code> (1:{signal.rr_tp3 or 0.0:.2f})",
        "",
        "<b>🛡️ Risk ve Pozisyon Planı</b>",
    ]

    if plan is not None:
        lines.extend(
            [
                f"• <b>Risk Bütçesi:</b> %{plan.actual_risk_pct:.2f} (${plan.actual_risk_usd:.2f})",
                f"• <b>Önerilen Kaldıraç:</b> {plan.leverage}x (Üst sınır: {signal.max_leverage_cap}x)",
                f"• <b>Pozisyon Boyutu:</b> <code>{plan.quantity}</code> {_esc(signal.asset)} (${plan.notional_usd:.2f})",
                f"• <b>Gerekli Teminat:</b> ${plan.margin_usd:.2f}",
                f"• <b>Tahmini Likidasyon:</b> <code>{_fmt_price(plan.est_liquidation_price)}</code> (Stop tamponu: %{plan.stop_to_liq_buffer_pct:.1f})",
            ]
        )
    else:
        lines.extend(
            [
                f"• <b>Planlanan Risk:</b> %{signal.risk_per_trade_pct:.1f} / işlem",
                f"• <b>Max Kaldıraç Sınırı:</b> {signal.max_leverage_cap}x",
            ]
        )

    lines.extend(
        [
            "",
            "<b>🧭 Zaman Dilimi Rejimleri</b>",
            f"• 1d: <code>{_esc(signal.mtf_alignment.macro_1d_regime)}</code> | 4h: <code>{_esc(signal.mtf_alignment.macro_4h_regime)}</code>",
            f"• 1h: <code>{_esc(signal.mtf_alignment.setup_1h_regime)}</code> | 15m: <code>{_esc(signal.mtf_alignment.entry_15m_regime)}</code>",
        ]
    )

    if news_assessment is not None and news_assessment.analyzed_headlines_count > 0:
        lines.extend(
            [
                "",
                f"<b>📰 Haber &amp; Gemini Özeti ({_esc(news_assessment.sentiment)})</b>",
                f"• {_esc(news_assessment.summary_tr)}",
            ]
        )

    if signal.reasons:
        lines.append("")
        lines.append("<b>✅ Gerekçeler</b>")
        for reason in signal.reasons[:max(1, max_reasons)]:
            lines.append(f"• {_esc(reason)}")

    lines.extend(
        [
            "",
            f"<b>❌ Geçersizlik:</b> {_esc(signal.invalidation_condition)}",
            "",
            f"<i>⚠️ Kural tabanlı olasılıksal sinyaldir; kesin kâr garantisi yoktur. [{'PAPER TRADING / DRY_RUN' if is_dry_run else 'CANLI'}]</i>",
        ]
    )

    return "\n".join(lines)


def format_status_message(
    now_utc: datetime,
    display_timezone: str,
    enabled_assets: list[str],
    is_dry_run: bool,
    kill_switch_active: bool,
    portfolio: PortfolioState | None = None,
) -> str:
    """/durum komutu için sistem sağlık ve portföy özetini HTML olarak döndürür."""
    now_tr = format_for_display(now_utc, display_timezone)
    ks_text = "🚨 AKTİF (Yeni işlemler kilitli)" if kill_switch_active else "✅ PASİF (Normal)"
    mode_text = "PAPER TRADING (DRY_RUN)" if is_dry_run else "⚠️ LIVE"
    assets_str = ", ".join(enabled_assets) if enabled_assets else "YOK"

    lines = [
        "<b>🤖 QuantSignalBot — Sistem Durumu</b>",
        f"🕒 <b>Zaman:</b> {_esc(now_tr)}",
        f"🔒 <b>Çalışma Modu:</b> {_esc(mode_text)}",
        f"🛑 <b>Kill Switch:</b> {_esc(ks_text)}",
        f"📈 <b>Aktif Varlıklar:</b> <code>{_esc(assets_str)}</code>",
    ]

    if portfolio is not None:
        lines.extend(
            [
                "",
                "<b>💼 Sanal Hesap &amp; Günlük Risk Özeti</b>",
                f"• <b>Sermaye (Equity):</b> ${portfolio.equity_usd:.2f}",
                f"• <b>Serbest Teminat:</b> ${portfolio.free_margin_usd:.2f}",
                f"• <b>Günlük Net PnL:</b> ${portfolio.total_daily_pnl_usd:+.2f} (%{portfolio.total_daily_pnl_pct:+.2f})",
                f"• <b>Açık Pozisyon:</b> {len(portfolio.open_positions)}",
            ]
        )

    return "\n".join(lines)


def format_recent_signals_message(
    records: list[SentSignalRecord],
    display_timezone: str = "Europe/Istanbul",
) -> str:
    """/sinyaller komutu için son gönderilen sinyalleri listeler."""
    if not records:
        return "<b>📭 Son Sinyaller</b>\nHenüz Telegram'a gönderilmiş bir sinyal kaydı bulunmuyor."

    lines = [f"<b>📋 Son {len(records)} Gönderilen Sinyal</b>"]
    for rec in records:
        icon = "🟢" if rec.direction == "LONG" else "🔴"
        ts_tr = format_for_display(rec.sent_at_utc, display_timezone)
        lines.append(
            f"• {icon} <b>{_esc(rec.asset)} {rec.direction}</b> (Skor: {rec.score:.1f}) | "
            f"Giriş: <code>{_fmt_price(rec.entry_price)}</code> | SL: <code>{_fmt_price(rec.stop_loss)}</code> | "
            f"TP1: <code>{_fmt_price(rec.tp1)}</code>\n  <i>{_esc(ts_tr)}</i>"
        )
    return "\n".join(lines)


def format_calendar_message(
    events: list[ScheduledMacroEvent],
    display_timezone: str = "Europe/Istanbul",
) -> str:
    """/takvim komutu için yaklaşan yüksek etkili ekonomik olayları listeler."""
    if not events:
        return "<b>📅 Makro Ekonomik Takvim</b>\nÖnümüzdeki 72 saat içinde kayıtlı yüksek etkili (HIGH) olay bulunamadı."

    lines = [f"<b>📅 Yüksek Etkili Makro Takvim ({len(events)} Olay)</b>"]
    for ev in events[:10]:
        ts_tr = format_for_display(ev.event_time_utc, display_timezone)
        ts_utc = ev.event_time_utc.strftime("%H:%M UTC")
        lines.append(
            f"• <b>[{_esc(ev.event_type)}]</b> {_esc(ev.title)}\n"
            f"  🕒 {_esc(ts_tr)} (<code>{ts_utc}</code>)"
        )
    return "\n".join(lines)


def format_positions_message(
    positions: list[Any],
    display_timezone: str = "Europe/Istanbul",
) -> str:
    """/pozisyonlar komutu için açık paper trading pozisyonlarını listeler."""
    if not positions:
        return "<b>📂 Açık Paper Pozisyonlar</b>\nŞu anda açık pozisyon bulunmuyor."

    lines = [f"<b>📂 Açık Paper Pozisyonlar ({len(positions)})</b>"]
    for pos in positions:
        dir_val = pos.direction.value if hasattr(pos.direction, "value") else str(pos.direction)
        icon = "🟢" if dir_val == "LONG" else "🔴"
        upnl = pos.unrealized_pnl() if hasattr(pos, "unrealized_pnl") else 0.0
        tp1_badge = " ✅TP1(BE)" if getattr(pos, "tp1_hit", False) else ""
        opened_tr = (
            format_for_display(pos.entry_time_utc, display_timezone)
            if getattr(pos, "entry_time_utc", None)
            else "-"
        )
        lines.append(
            f"• {icon} <b>{_esc(pos.asset)} {dir_val}</b> ({pos.leverage}x){tp1_badge}\n"
            f"  Giriş: <code>{_fmt_price(pos.entry_price)}</code> | Son: <code>{_fmt_price(pos.last_mark_price)}</code> | "
            f"Açık PnL: <b>${upnl:+.2f}</b>\n"
            f"  SL: <code>{_fmt_price(pos.current_stop_loss)}</code> | TP1: <code>{_fmt_price(pos.tp1)}</code> | "
            f"Kalan Miktar: <code>{pos.remaining_quantity:.4f}</code>\n"
            f"  <i>Açılış: {_esc(opened_tr)}</i>"
        )
    return "\n".join(lines)


def format_paper_report_message(summary: dict[str, Any]) -> str:
    """/rapor komutu için paper trading kümülatif performans özetini biçimlendirir."""
    return "\n".join(
        [
            "<b>📈 Paper Trading Performans Özeti</b>",
            f"• <b>Başlangıç -> Güncel Sermaye:</b> ${summary['initial_equity_usd']:.2f} -> <b>${summary['equity_usd']:.2f}</b> (%{summary['return_pct']:+.2f})",
            f"• <b>Gerçekleşen Net PnL:</b> ${summary['realized_pnl_usd']:+.2f} | <b>Açık PnL:</b> ${summary['unrealized_pnl_usd']:+.2f}",
            f"• <b>Toplam Kapanan İşlem:</b> {summary['total_trades']} (Kazanan: {summary['winning_trades']}, Kaybeden: {summary['losing_trades']})",
            f"• <b>Win Rate:</b> %{summary['win_rate_pct']:.1f} | <b>Profit Factor:</b> {summary['profit_factor']:.2f}",
            f"• <b>Toplam Komisyon + Slippage:</b> -${summary['total_costs_usd']:.2f}",
            f"• <b>Açık Pozisyon Sayısı:</b> {summary['open_positions_count']}",
        ]
    )


def format_trade_closed_message(
    trade: Any,
    new_equity_usd: float,
    display_timezone: str = "Europe/Istanbul",
) -> str:
    """Bir paper pozisyon SL/TP/TIME_EXIT ile kapandığında gönderilen bildirim mesajı."""
    dir_val = trade.direction.value if hasattr(trade.direction, "value") else str(trade.direction)
    is_win = trade.net_pnl_usd > 0.0
    header = "✅ PAPER İŞLEM KÂRLA KAPANDI" if is_win else "🛑 PAPER İŞLEM ZARARLA KAPANDI"
    exit_tr = format_for_display(trade.exit_time_utc, display_timezone)

    return "\n".join(
        [
            f"<b>{header} — {_esc(trade.asset)} ({dir_val})</b>",
            f"• <b>Kapanış Sebebi:</b> <code>{_esc(trade.exit_reason)}</code>",
            f"• <b>Giriş -> Ort. Çıkış:</b> <code>{_fmt_price(trade.entry_price)}</code> -> <code>{_fmt_price(trade.avg_exit_price)}</code>",
            f"• <b>Net PnL:</b> <b>${trade.net_pnl_usd:+.2f}</b> ({trade.r_multiple:+.2f}R)",
            f"• <b>Kesilen Maliyet (Kom+Slip):</b> -${trade.commission_usd + trade.slippage_usd:.2f}",
            f"• <b>Güncel Sanal Sermaye:</b> <b>${new_equity_usd:.2f}</b>",
            f"🕒 <i>{_esc(exit_tr)}</i>",
        ]
    )