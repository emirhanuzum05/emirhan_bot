
# """15 dakikalık canlı analiz, paper trading yürütme, watchdog ve Telegram döngüsü.

# Güvenlik mimarisi:
# 1. Çift kilitli DRY_RUN kontrolü: PaperTradingRunner gerçek borsa emri GÖNDERMEZ.
# 2. KILL_SWITCH dosyası veya Telegram /kill aktifse yeni işlem açılmaz.
# 3. Aynı 15m mumu için ne ikinci paper pozisyon açılır ne ikinci Telegram mesajı atılır.
# 4. BotWatchdog veri kesintilerini izler, bağlantı dönüşünde bilgi verir ve günlük özet atar.
# """

# from __future__ import annotations

# import html
# import time
# from dataclasses import dataclass
# from datetime import datetime, timedelta
# from pathlib import Path

# import pandas as pd
# from loguru import logger

# from src.core.config import AppConfig
# from src.core.time_utils import ensure_utc, format_for_display, utc_now
# from src.data.storage import MarketDataStorage
# from src.execution.market_sync import LiveMarketSyncer, REQUIRED_TIMEFRAMES
# from src.execution.paper_broker import PaperBroker
# from src.execution.store import PaperTradingStore
# from src.monitoring.watchdog import BotWatchdog
# from src.news.cache import NewsCacheStorage
# from src.news.calendar import EconomicCalendarProvider
# from src.news.news_fetcher import NewsFetcher
# from src.news.sentiment_gemini import GeminiNewsAnalyzer, build_external_veto_reasons
# from src.risk.limits import is_kill_switch_active
# from src.risk.manager import RiskManager
# from src.risk.models import SymbolTradingRules
# from src.strategy.mtf import get_latest_closed_row_pos
# from src.strategy.signal_engine import SignalEngine, prepare_timeframe_frame
# from src.telegram.client import TelegramClient, TelegramError
# from src.telegram.commands import TelegramCommandRouter
# from src.telegram.formatter import format_signal_message, format_trade_closed_message
# from src.telegram.store import TelegramStateStore

# DEFAULT_SYMBOL_RULES: dict[str, SymbolTradingRules] = {
#     "BTC": SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=50.0, tick_size=0.1),
#     "ETH": SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=20.0, tick_size=0.01),
#     "SOL": SymbolTradingRules(step_size=0.01, min_qty=0.01, min_notional=5.0, tick_size=0.01),
#     "GOLD": SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=5.0, tick_size=0.01),
#     "BRENT": SymbolTradingRules(step_size=0.01, min_qty=0.01, min_notional=5.0, tick_size=0.01),
# }


# @dataclass(frozen=True)
# class CycleSummary:
#     """Tek bir 15m analiz & paper trading döngüsünün sonuç özeti."""

#     run_at_utc: datetime
#     kill_switch_active: bool
#     closed_positions_count: int
#     opened_positions_count: int
#     signals_sent_count: int
#     evaluated_assets: list[str]
#     daily_summary_sent: bool = False
#     stale_warnings_count: int = 0


# def compute_next_15m_run_utc(now_utc: datetime, buffer_seconds: int = 3) -> datetime:
#     """Bir sonraki 15 dakikalık mum kapanış + tampon anını (UTC) hesaplar."""
#     cur = ensure_utc(now_utc)
#     next_quarter_min = ((cur.minute // 15) + 1) * 15
#     base = cur.replace(minute=0, second=0, microsecond=0)
#     target = base + timedelta(minutes=next_quarter_min, seconds=max(1, buffer_seconds))
#     if target <= cur:
#         target += timedelta(minutes=15)
#     return target


# class PaperTradingRunner:
#     """Veri güncelleme, haber/Gemini, sinyal, risk, paper broker, watchdog ve Telegram yöneticisi."""

#     def __init__(
#         self,
#         config: AppConfig,
#         project_root: Path,
#         sync_market_data: bool = True,
#         refresh_news: bool = True,
#         telegram_client: TelegramClient | None = None,
#         symbol_rules: dict[str, SymbolTradingRules] | None = None,
#     ) -> None:
#         if not config.is_dry_run:
#             raise RuntimeError(
#                 "GÜVENLİK ENGELİ: PaperTradingRunner yalnızca DRY_RUN=true modunda çalışır!"
#             )

#         self.config = config
#         self.project_root = Path(project_root)
#         self.sync_market_data = sync_market_data
#         self.refresh_news = refresh_news
#         self.symbol_rules = DEFAULT_SYMBOL_RULES if symbol_rules is None else symbol_rules

#         self._network_offline: bool = False
#         self._last_scan_at: datetime | None = None
#         self._last_scan_decisions: dict[str, str] = {}

#         data_dir = self.project_root / config.settings.app.data_dir
#         data_dir.mkdir(parents=True, exist_ok=True)

#         self.market_db_path = data_dir / "market_data.db"
#         self.kill_switch_path = self.project_root / config.settings.safety.kill_switch_file

#         self.market_storage = MarketDataStorage(db_path=self.market_db_path)
#         self.market_syncer = LiveMarketSyncer(
#             config=config,
#             storage=self.market_storage,
#             db_path=self.market_db_path,
#         )

#         self.paper_store = PaperTradingStore(
#             db_path=data_dir / "paper_trading.db",
#             initial_equity_usd=config.settings.paper_trading.initial_equity_usd,
#         )
#         self.paper_broker = PaperBroker(
#             store=self.paper_store,
#             cfg=config.settings.paper_trading,
#         )

#         self.news_cache = NewsCacheStorage(db_path=data_dir / "news_cache.db")
#         self.calendar_provider = EconomicCalendarProvider(
#             enable_auto_eia=config.settings.news.enable_auto_eia_schedule,
#             enable_public_feed=config.settings.news.enable_public_calendar_feed,
#             manual_events_path=data_dir / "macro_events.json",
#             cache_path=data_dir / "calendar_cache.json",
#             cache_ttl_minutes=config.settings.monitoring.calendar_cache_ttl_minutes,
#         )
#         self.news_fetcher = NewsFetcher(
#             cache=self.news_cache,
#             finnhub_api_key=(
#                 config.env.finnhub_api_key.get_secret_value()
#                 if config.env.finnhub_api_key
#                 else None
#             ),
#             cryptopanic_api_key=(
#                 config.env.cryptopanic_api_key.get_secret_value()
#                 if config.env.cryptopanic_api_key
#                 else None
#             ),
#             enable_rss_fallback=config.settings.news.enable_rss_fallback,
#         )
#         self.gemini_analyzer = GeminiNewsAnalyzer(
#             api_key=(
#                 config.env.gemini_api_key.get_secret_value()
#                 if config.env.gemini_api_key
#                 else None
#             ),
#             cache=self.news_cache,
#             model_name=config.settings.news.gemini_model,
#             cache_ttl_minutes=config.settings.news.cache_ttl_minutes,
#             veto_confidence_threshold=config.settings.news.veto_confidence_threshold,
#             timeout_seconds=config.settings.news.gemini_timeout_seconds,
#         )

#         self.signal_engine = SignalEngine(
#             strategy_cfg=config.strategy,
#             risk_cfg=config.settings.risk,
#         )
#         self.risk_manager = RiskManager(
#             risk_cfg=config.settings.risk,
#             safety_cfg=config.settings.safety,
#             kill_switch_path=self.kill_switch_path,
#         )

#         self.telegram_store = TelegramStateStore(db_path=data_dir / "telegram_state.db")
#         self.watchdog = BotWatchdog(
#             store=self.telegram_store,
#             cfg=config.settings.monitoring,
#             display_timezone=config.settings.app.display_timezone,
#         )

#         if telegram_client is not None:
#             self.telegram_client = telegram_client
#         else:
#             tok = (
#                 config.env.telegram_bot_token.get_secret_value()
#                 if config.env.telegram_bot_token
#                 else ""
#             )
#             self.telegram_client = TelegramClient(
#                 bot_token=tok,
#                 default_chat_id=config.env.telegram_chat_id or "",
#             )

#         self.command_router = TelegramCommandRouter(
#             config=config,
#             client=self.telegram_client,
#             store=self.telegram_store,
#             kill_switch_path=self.kill_switch_path,
#             portfolio_provider=lambda: self.paper_broker.get_portfolio_state(),
#             events_provider=lambda: self.calendar_provider.get_upcoming_and_recent_events(),
#             positions_provider=lambda: self.paper_store.get_open_positions(),
#             paper_report_provider=lambda: self.paper_broker.get_performance_summary(),
#             latest_scan_provider=lambda: (self._last_scan_at, dict(self._last_scan_decisions)),
#         )

#     def _can_send_telegram(self) -> bool:
#         return (
#             self.config.settings.telegram.enabled
#             and self.telegram_client.is_configured
#         )

#     def _safe_send_telegram(self, html_text: str) -> int | None:
#         if not self._can_send_telegram():
#             return None
#         try:
#             return self.telegram_client.send_message(text=html_text)
#         except TelegramError as exc:
#             logger.warning("Telegram mesajı gönderilemedi: {}", exc)
#             return None

#     def poll_telegram_commands(self, timeout_seconds: int = 1) -> int:
#         """Bekleyen Telegram komutlarını güvenli biçimde işler."""
#         if not self._can_send_telegram():
#             return 0
#         try:
#             return self.command_router.poll_once(timeout_seconds=timeout_seconds)
#         except TelegramError as exc:
#             logger.warning("Telegram komut kontrolü hatası: {}", exc)
#             return 0

#     def _run_watchdog_and_daily_report(
#         self,
#         ref_utc: datetime,
#         latest_15m_map: dict[str, pd.DataFrame],
#         kill_switch_active: bool,
#     ) -> tuple[bool, int]:
#         """Veri tazeliğini kontrol eder ve zamanı geldiyse günlük UTC özetini gönderir."""
#         stale_warnings = self.watchdog.check_data_freshness(
#             latest_15m_by_asset=latest_15m_map,
#             profiles=self.config.assets.assets,
#             now_utc=ref_utc,
#         )
#         for warn in stale_warnings:
#             logger.warning("WATCHDOG VERİ UYARISI | {}", warn)

#         daily_sent = False
#         if self.watchdog.should_send_daily_summary(ref_utc):
#             perf = self.paper_broker.get_performance_summary(now_utc=ref_utc)
#             enabled_assets = [
#                 name for name, prof in self.config.assets.assets.items() if prof.enabled
#             ]
#             summary_html = self.watchdog.build_daily_summary_html(
#                 now_utc=ref_utc,
#                 perf_summary=perf,
#                 enabled_assets=enabled_assets,
#                 kill_switch_active=kill_switch_active,
#                 stale_warnings=stale_warnings,
#             )
#             self._safe_send_telegram(summary_html)
#             self.watchdog.mark_daily_summary_sent(ref_utc)
#             daily_sent = True
#             logger.info("Günlük otomatik UTC performans özeti gönderildi/kaydedildi.")

#         return daily_sent, len(stale_warnings)

#     def run_once(self, now_utc: datetime | None = None) -> CycleSummary:
#         """Tek bir 15 dakikalık analiz + paper pozisyon + watchdog + bildirim turunu yürütür."""
#         ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
#         display_tz = self.config.settings.app.display_timezone

#         # 1. Önce Telegram komutlarını kontrol et (/kill gelmiş olabilir)
#         self.poll_telegram_commands(timeout_seconds=1)

#         # 2. Piyasa verilerini güncelle ve bağlantı kesintisi/geri dönüşünü izle
#         if self.sync_market_data:
#             sync_counts = self.market_syncer.sync_all_enabled(now_utc=ref_utc)
#             logger.info("Piyasa verisi güncellendi: {}", sync_counts)
#             total_synced = sum(sync_counts.values())
#             if sync_counts and total_synced == 0:
#                 if not self._network_offline:
#                     logger.warning(
#                         "Borsa veri akışına erişilemedi (internet kesintisi); bağlantı gelince Telegram'a bilgi verilecek."
#                     )
#                 self._network_offline = True
#             elif total_synced > 0 and self._network_offline:
#                 self._network_offline = False
#                 self._safe_send_telegram(
#                     "🌐 <b>QuantSignalBot — Bağlantı Yeniden Sağlandı</b>\n"
#                     "Borsa veri akışı normale döndü, 15m analiz döngüsü kesintisiz devam ediyor."
#                 )

#         # 3. Aktif varlıkların 4 zaman dilimli verilerini hazırla
#         frames_by_asset: dict[str, dict[str, pd.DataFrame]] = {}
#         latest_15m_map: dict[str, pd.DataFrame] = {}

#         for asset_name, profile in self.config.assets.assets.items():
#             if not profile.enabled:
#                 continue

#             symbol = profile.symbol.upper()
#             funding_df = (
#                 self.market_storage.load_funding_rates(symbol)
#                 if profile.uses_derivatives_data
#                 else None
#             )
#             deriv_df = (
#                 self.market_storage.load_derivatives_metrics(symbol, period="1h")
#                 if profile.uses_derivatives_data
#                 else None
#             )

#             frames: dict[str, pd.DataFrame] = {}
#             missing_tf = False
#             for tf in REQUIRED_TIMEFRAMES:
#                 raw = self.market_storage.load_ohlcv(symbol, tf)
#                 if raw.empty:
#                     logger.warning("{} ({}) için {} verisi boş, atlanıyor.", asset_name, symbol, tf)
#                     missing_tf = True
#                     break
#                 frames[tf] = prepare_timeframe_frame(
#                     ohlcv_df=raw,
#                     strategy_cfg=self.config.strategy,
#                     funding_df=funding_df if tf == "1h" else None,
#                     derivatives_df=deriv_df if tf == "1h" else None,
#                     include_derivatives=(tf == "1h" and profile.uses_derivatives_data),
#                 )

#             if missing_tf:
#                 continue

#             frames_by_asset[asset_name] = frames
#             latest_15m_map[asset_name] = frames["15m"]

#         # 4. Açık paper pozisyonları yeni kapanan 15m mumlarıyla güncelle (SL/TP kontrolü)
#         closed_trades = self.paper_broker.update_open_positions(
#             latest_15m_by_asset=latest_15m_map,
#             now_utc=ref_utc,
#         )
#         if closed_trades:
#             acct = self.paper_store.get_account(now_utc=ref_utc)
#             for tr in closed_trades:
#                 logger.info(
#                     "PAPER KAPANIŞ | {} {} ({}) | Net: ${:+.2f} ({:+.2f}R) | Yeni Sermaye: ${:.2f}",
#                     tr.asset,
#                     tr.direction.value,
#                     tr.exit_reason,
#                     tr.net_pnl_usd,
#                     tr.r_multiple,
#                     acct.realized_equity_usd,
#                 )
#                 msg_html = format_trade_closed_message(
#                     trade=tr,
#                     new_equity_usd=acct.realized_equity_usd,
#                     display_timezone=display_tz,
#                 )
#                 self._safe_send_telegram(msg_html)

#         # 5. Watchdog veri kontrolü ve günlük UTC rapor kontrolü
#         ks_active, ks_reason = is_kill_switch_active(self.kill_switch_path)
#         daily_sent, stale_count = self._run_watchdog_and_daily_report(
#             ref_utc=ref_utc,
#             latest_15m_map=latest_15m_map,
#             kill_switch_active=ks_active,
#         )

#         # 6. Kill Switch kontrolü — aktifse yeni sinyal/pozisyon açmadan çık
#         if ks_active:
#             logger.warning("Kill Switch aktif -> yeni işlem taraması atlandı ({})", ks_reason)
#             self._last_scan_at = ref_utc
#             self._last_scan_decisions = {
#                 a: "KILL_SWITCH AKTİF (Tarama durduruldu)" for a in frames_by_asset
#             }
#             return CycleSummary(
#                 run_at_utc=ref_utc,
#                 kill_switch_active=True,
#                 closed_positions_count=len(closed_trades),
#                 opened_positions_count=0,
#                 signals_sent_count=0,
#                 evaluated_assets=list(frames_by_asset.keys()),
#                 daily_summary_sent=daily_sent,
#                 stale_warnings_count=stale_count,
#             )

#         # 7. Ekonomik takvim ve haberleri yenile
#         macro_events = self.calendar_provider.get_upcoming_and_recent_events(now_utc=ref_utc)
#         if self.refresh_news:
#             try:
#                 self.news_fetcher.refresh_news(now_utc=ref_utc)
#             except Exception as exc:  # noqa: BLE001
#                 logger.warning("Haber yenileme uyarısı (teknik + takvim devam ediyor): {}", exc)

#         # 8. Her aktif varlık için sinyal + Gemini veto + Risk + Paper açılış + Telegram
#         opened_count = 0
#         sent_count = 0
#         current_decisions: dict[str, str] = {}

#         for asset_name, frames in frames_by_asset.items():
#             profile = self.config.assets.assets[asset_name]
#             df_15m = frames["15m"]
#             if len(df_15m) < 210:
#                 current_decisions[asset_name] = "Yetersiz 15m ısınma mumu"
#                 continue

#             row_15m = df_15m.iloc[-1]
#             prev_15m = df_15m.iloc[-2]
#             entry_close_ms = int(row_15m["close_time_ms"])
#             candle_open_ms = int(row_15m["open_time_ms"])

#             pos_1d = get_latest_closed_row_pos(
#                 frames["1d"]["close_time_ms"].to_numpy(), entry_close_ms
#             )
#             pos_4h = get_latest_closed_row_pos(
#                 frames["4h"]["close_time_ms"].to_numpy(), entry_close_ms
#             )
#             pos_1h = get_latest_closed_row_pos(
#                 frames["1h"]["close_time_ms"].to_numpy(), entry_close_ms
#             )
#             if pos_1d is None or pos_4h is None or pos_1h is None:
#                 current_decisions[asset_name] = "Üst zaman dilimi kapanış hizası bekleniyor"
#                 continue

#             articles = self.news_cache.get_recent_articles(
#                 asset=asset_name,
#                 now_utc=ref_utc,
#                 lookback_hours=self.config.settings.news.lookback_hours,
#             )
#             assessment = self.gemini_analyzer.analyze_asset_news(
#                 asset=asset_name,
#                 articles=articles,
#                 now_utc=ref_utc,
#             )
#             external_vetoes = build_external_veto_reasons(
#                 assessment=assessment,
#                 veto_confidence_threshold=self.config.settings.news.veto_confidence_threshold,
#             )

#             sig = self.signal_engine.evaluate_snapshot(
#                 asset=asset_name,
#                 profile=profile,
#                 row_1d=frames["1d"].iloc[pos_1d],
#                 row_4h=frames["4h"].iloc[pos_4h],
#                 row_1h=frames["1h"].iloc[pos_1h],
#                 row_15m=row_15m,
#                 prev_15m=prev_15m,
#                 external_veto_reasons=external_vetoes if external_vetoes else None,
#             )

#             if not sig.is_actionable:
#                 reason_txt = sig.veto_reasons[0] if sig.veto_reasons else "NO_TRADE"
#                 logger.info("{:<5} | Karar: NO_TRADE ({})", asset_name, reason_txt)
#                 current_decisions[asset_name] = f"NO_TRADE ({reason_txt})"
#                 continue

#             dir_vetoes = build_external_veto_reasons(
#                 assessment=assessment,
#                 candidate_direction=sig.direction,
#                 veto_confidence_threshold=self.config.settings.news.veto_confidence_threshold,
#             )
#             if dir_vetoes:
#                 logger.info("{:<5} | Gemini yön vetosu: {}", asset_name, dir_vetoes[0])
#                 current_decisions[asset_name] = f"GEMINI VETO ({dir_vetoes[0]})"
#                 continue

#             if self.telegram_store.was_signal_sent(sig):
#                 logger.info(
#                     "{:<5} | {} sinyali bu 15m mumu için zaten işlendi (idempotency).",
#                     asset_name,
#                     sig.direction.value,
#                 )
#                 current_decisions[asset_name] = (
#                     f"{sig.direction.value} (Bu 15m mumu için zaten bildirildi)"
#                 )
#                 continue

#             portfolio = self.paper_broker.get_portfolio_state(now_utc=ref_utc)
#             decision = self.risk_manager.evaluate(
#                 signal=sig,
#                 profile=profile,
#                 portfolio=portfolio,
#                 now_utc=ref_utc,
#                 macro_events=macro_events,
#                 symbol_rules=self.symbol_rules.get(asset_name),
#             )

#             if not decision.approved or decision.position_plan is None:
#                 rej_txt = "; ".join(decision.rejection_reasons)
#                 logger.info(
#                     "{:<5} | {} sinyali Risk Yöneticisi tarafından reddedildi: {}",
#                     asset_name,
#                     sig.direction.value,
#                     rej_txt,
#                 )
#                 current_decisions[asset_name] = f"RİSK REDDİ ({rej_txt})"
#                 continue

#             opened_pos = self.paper_broker.open_position(
#                 decision=decision,
#                 candle_open_ms=candle_open_ms,
#                 now_utc=ref_utc,
#             )
#             opened_count += 1
#             current_decisions[asset_name] = (
#                 f"{opened_pos.direction.value} AÇILDI (Giriş: {opened_pos.entry_price:.4f}, Skor: {sig.score:.1f})"
#             )
#             logger.info(
#                 "PAPER AÇILIŞ | {} {} | Giriş={:.4f} SL={:.4f} TP1={:.4f} | "
#                 "Miktar={} | Kaldıraç={}x | Risk=${:.2f}",
#                 opened_pos.asset,
#                 opened_pos.direction.value,
#                 opened_pos.entry_price,
#                 opened_pos.initial_stop_loss,
#                 opened_pos.tp1,
#                 opened_pos.initial_quantity,
#                 opened_pos.leverage,
#                 opened_pos.planned_risk_usd,
#             )

#             card_html = format_signal_message(
#                 signal=decision.signal,
#                 plan=decision.position_plan,
#                 display_timezone=display_tz,
#                 news_assessment=assessment,
#                 max_reasons=self.config.settings.telegram.max_reasons_per_message,
#                 is_dry_run=self.config.is_dry_run,
#             )
#             msg_id = self._safe_send_telegram(card_html)
#             self.telegram_store.record_sent_signal(
#                 signal=decision.signal,
#                 telegram_message_id=msg_id,
#                 sent_at_utc=ref_utc,
#             )
#             sent_count += 1

#         self._last_scan_at = ref_utc
#         self._last_scan_decisions = current_decisions

#         return CycleSummary(
#             run_at_utc=ref_utc,
#             kill_switch_active=False,
#             closed_positions_count=len(closed_trades),
#             opened_positions_count=opened_count,
#             signals_sent_count=sent_count,
#             evaluated_assets=list(frames_by_asset.keys()),
#             daily_summary_sent=daily_sent,
#             stale_warnings_count=stale_count,
#         )

#     def _safe_cycle(self) -> None:
#         """Geçici ağ/API hatalarında döngüyü çökertmeden yakalayıp loglar."""
#         try:
#             self.run_once()
#         except Exception as exc:  # noqa: BLE001
#             self._network_offline = True
#             logger.exception("Döngü sırasında yakalanan hata (sonraki periyotta devam edilecek): {}", exc)
#             if self.config.settings.monitoring.enable_watchdog_alerts:
#                 safe_err = html.escape(str(exc)[:300])
#                 self._safe_send_telegram(
#                     f"⚠️ <b>QuantSignalBot Watchdog Uyarısı</b>\n"
#                     f"Analiz turunda geçici bir hata oluştu, sonraki 15m periyodunda devam edilecek:\n"
#                     f"<code>{safe_err}</code>"
#                 )

#     def run_forever(self) -> None:
#         """7/24 kesintisiz 15m mum kapanışı + canlı Telegram komut dinleme döngüsü."""
#         buffer_sec = self.config.settings.app.candle_close_buffer_seconds
#         display_tz = self.config.settings.app.display_timezone

#         logger.info("============================================================")
#         logger.info("QUANT SIGNAL BOT — PAPER TRADING CANLI DÖNGÜ BAŞLADI (DRY_RUN)")
#         logger.info("Durdurmak için Ctrl+C tuşlarına basın.")
#         logger.info("============================================================")

#         acct = self.paper_store.get_account()
#         enabled_assets = [
#             name for name, prof in self.config.assets.assets.items() if prof.enabled
#         ]
#         self._safe_send_telegram(
#             "🟢 <b>QuantSignalBot Başlatıldı (7/24 Aktif)</b>\n"
#             f"• <b>Mod:</b> {'PAPER TRADING (DRY_RUN)' if self.config.is_dry_run else 'CANLI'}\n"
#             f"• <b>Aktif Varlıklar:</b> <code>{html.escape(', '.join(enabled_assets))}</code>\n"
#             f"• <b>Güncel Sermaye:</b> ${acct.realized_equity_usd:.2f}\n"
#             "• <b>Komutlar:</b> <code>/durum</code>, <code>/tara</code>, <code>/pozisyonlar</code>, <code>/rapor</code>"
#         )

#         try:
#             self._safe_cycle()

#             while True:
#                 now = utc_now()
#                 next_run = compute_next_15m_run_utc(now, buffer_seconds=buffer_sec)
#                 logger.info(
#                     "Sonraki 15m analiz zamanı: {} (TR: {})",
#                     next_run.strftime("%H:%M:%S UTC"),
#                     format_for_display(next_run, display_tz),
#                 )

#                 while True:
#                     cur = utc_now()
#                     remaining = (next_run - cur).total_seconds()
#                     if remaining <= 0:
#                         break
#                     poll_wait = int(min(5, max(1, remaining)))
#                     self.poll_telegram_commands(timeout_seconds=poll_wait)
#                     if remaining <= 1.0:
#                         time.sleep(0.5)

#                 self._safe_cycle()
#         except KeyboardInterrupt:
#             self._safe_send_telegram(
#                 "🔴 <b>QuantSignalBot Durduruldu</b>\n"
#                 "Bot terminal üzerinden durduruldu. Yeniden başlatılana kadar yeni sinyal gönderilmeyecek."
#             )
#             raise























"""15 dakikalık canlı analiz, H1b paper trading yürütme, watchdog ve Telegram döngüsü.

Güvenlik mimarisi:
1. Çift kilitli DRY_RUN kontrolü: PaperTradingRunner gerçek borsa emri GÖNDERMEZ.
2. KILL_SWITCH dosyası veya Telegram /kill aktifse yeni işlem açılmaz.
3. Aynı 15m mumu için ne ikinci emir konur ne ikinci Telegram mesajı atılır.
4. 'limit' modunda bekleyen geri çekilme emirleri SQLite'ta tutulur, sonraki 4 mumda
   geri çekilme yakalanırsa Maker (%0.02, 0 slippage) ile açılır.
"""

from __future__ import annotations

import html
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
from loguru import logger

from src.core.config import AppConfig
from src.core.time_utils import ensure_utc, format_for_display, utc_now
from src.data.storage import MarketDataStorage
from src.execution.market_sync import LiveMarketSyncer, REQUIRED_TIMEFRAMES
from src.execution.paper_broker import PaperBroker
from src.execution.store import PaperTradingStore
from src.monitoring.watchdog import BotWatchdog
from src.news.cache import NewsCacheStorage
from src.news.calendar import EconomicCalendarProvider
from src.news.news_fetcher import NewsFetcher
from src.news.sentiment_gemini import GeminiNewsAnalyzer, build_external_veto_reasons
from src.risk.limits import is_kill_switch_active
from src.risk.manager import RiskManager
from src.risk.models import SymbolTradingRules
from src.strategy.models import SignalDirection
from src.strategy.mtf import get_latest_closed_row_pos
from src.strategy.signal_engine import SignalEngine, prepare_timeframe_frame
from src.telegram.client import TelegramClient, TelegramError
from src.telegram.commands import TelegramCommandRouter
from src.telegram.formatter import format_signal_message, format_trade_closed_message
from src.telegram.store import TelegramStateStore

from src.core.time_utils import ms_to_utc as _obs_ms_to_utc
from src.data.session_calendar import evaluate_session_and_freshness
from src.observability import ObservabilityStore, build_fingerprint
from src.observability.funnel import extract_cycle_observation, record_cycle_observation
from src.observability.parity import verify_golden_sample
from src.observability.pulse import (
    AlertMessage,
    TieredAlertDispatcher,
    build_daily_pulse_html,
    collect_pulse_metrics,
    evaluate_poisson_signal_rate,
    format_immediate_alert_html,
)

from src.observability.resilience import CandleCursorStore, HealthcheckPinger

from src.observability.funnel import CycleObservation
from src.observability.limit_telemetry import LimitOrderTelemetryStore
from src.observability.shadow_ledger import (
    ShadowLedger,
    build_shadow_from_near_miss,
    build_shadow_from_signal,
)
from src.strategy.regime_hysteresis import classify_latest_regime

from src.data.data_hub import DataHub
from src.observability.schemas import ShadowTrade
from src.observability.shadow_ledger import default_cost_bps
from src.risk.portfolio_coordinator import (
    OpenPositionSnapshot,
    PortfolioCoordinator,
    PortfolioRiskState,
    RollingCorrelationTracker,
)
from src.strategy.base import StrategyContext, StrategyRegistry
from src.strategy.mean_reversion_4h import (
    CryptoMeanRev4hFundingShadowStrategy,
    CryptoMeanRev4hPartialZShadowStrategy,
    CryptoMeanReversion4hStrategy,
)

DEFAULT_SYMBOL_RULES: dict[str, SymbolTradingRules] = {
    "BTC": SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=50.0, tick_size=0.1),
    "ETH": SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=20.0, tick_size=0.01),
    "SOL": SymbolTradingRules(step_size=0.01, min_qty=0.01, min_notional=5.0, tick_size=0.01),
    "GOLD": SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=5.0, tick_size=0.01),
    "BRENT": SymbolTradingRules(step_size=0.01, min_qty=0.01, min_notional=5.0, tick_size=0.01),
}


@dataclass(frozen=True)
class CycleSummary:
    """Tek bir 15m analiz & paper trading döngüsünün sonuç özeti."""

    run_at_utc: datetime
    kill_switch_active: bool
    closed_positions_count: int
    opened_positions_count: int
    signals_sent_count: int
    evaluated_assets: list[str]
    daily_summary_sent: bool = False
    stale_warnings_count: int = 0
    pending_limits_placed_count: int = 0


def compute_next_15m_run_utc(now_utc: datetime, buffer_seconds: int = 3) -> datetime:
    """Bir sonraki 15 dakikalık mum kapanış + tampon anını (UTC) hesaplar."""
    cur = ensure_utc(now_utc)
    next_quarter_min = ((cur.minute // 15) + 1) * 15
    base = cur.replace(minute=0, second=0, microsecond=0)
    target = base + timedelta(minutes=next_quarter_min, seconds=max(1, buffer_seconds))
    if target <= cur:
        target += timedelta(minutes=15)
    return target


class PaperTradingRunner:
    """Veri güncelleme, haber/Gemini, sinyal, risk, paper broker, watchdog ve Telegram yöneticisi."""

    def __init__(
        self,
        config: AppConfig,
        project_root: Path,
        sync_market_data: bool = True,
        refresh_news: bool = True,
        telegram_client: TelegramClient | None = None,
        symbol_rules: dict[str, SymbolTradingRules] | None = None,
        observability_db_path: Path | str | None = None,
        healthcheck_url: str | None = None,
    ) -> None:
        if not config.is_dry_run:
            raise RuntimeError(
                "GÜVENLİK ENGELİ: PaperTradingRunner yalnızca DRY_RUN=true modunda çalışır!"
            )

        self.config = config
        self.project_root = Path(project_root)
        self.sync_market_data = sync_market_data
        self.refresh_news = refresh_news
        self.symbol_rules = DEFAULT_SYMBOL_RULES if symbol_rules is None else symbol_rules

        self._network_offline: bool = False
        self._last_scan_at: datetime | None = None
        self._last_scan_decisions: dict[str, str] = {}
        self._started_at_utc: datetime = utc_now()
        self._last_regime_by_symbol: dict[str, tuple[str, int]] = {}
        self._last_signal_time_by_asset_dir: dict[str, dict[SignalDirection, datetime]] = {}
        self._last_golden_result: tuple[bool | None, str] = (None, "")

        data_dir = self.project_root / config.settings.app.data_dir
        data_dir.mkdir(parents=True, exist_ok=True)

        self.market_db_path = data_dir / "market_data.db"
        self.kill_switch_path = self.project_root / config.settings.safety.kill_switch_file

        self.market_storage = MarketDataStorage(db_path=self.market_db_path)
        self.market_syncer = LiveMarketSyncer(
            config=config,
            storage=self.market_storage,
            db_path=self.market_db_path,
        )

        self.paper_store = PaperTradingStore(
            db_path=data_dir / "paper_trading.db",
            initial_equity_usd=config.settings.paper_trading.initial_equity_usd,
        )
        self.paper_broker = PaperBroker(
            store=self.paper_store,
            cfg=config.settings.paper_trading,
        )

        self.news_cache = NewsCacheStorage(db_path=data_dir / "news_cache.db")
        self.calendar_provider = EconomicCalendarProvider(
            enable_auto_eia=config.settings.news.enable_auto_eia_schedule,
            enable_public_feed=config.settings.news.enable_public_calendar_feed,
            manual_events_path=data_dir / "macro_events.json",
            cache_path=data_dir / "calendar_cache.json",
            cache_ttl_minutes=config.settings.monitoring.calendar_cache_ttl_minutes,
        )
        self.news_fetcher = NewsFetcher(
            cache=self.news_cache,
            finnhub_api_key=(
                config.env.finnhub_api_key.get_secret_value()
                if config.env.finnhub_api_key
                else None
            ),
            cryptopanic_api_key=(
                config.env.cryptopanic_api_key.get_secret_value()
                if config.env.cryptopanic_api_key
                else None
            ),
            enable_rss_fallback=config.settings.news.enable_rss_fallback,
        )
        self.gemini_analyzer = GeminiNewsAnalyzer(
            api_key=(
                config.env.gemini_api_key.get_secret_value()
                if config.env.gemini_api_key
                else None
            ),
            cache=self.news_cache,
            model_name=config.settings.news.gemini_model,
            cache_ttl_minutes=config.settings.news.cache_ttl_minutes,
            veto_confidence_threshold=config.settings.news.veto_confidence_threshold,
            timeout_seconds=config.settings.news.gemini_timeout_seconds,
        )

        self.signal_engine = SignalEngine(
            strategy_cfg=config.strategy,
            risk_cfg=config.settings.risk,
        )
        self.risk_manager = RiskManager(
            risk_cfg=config.settings.risk,
            safety_cfg=config.settings.safety,
            kill_switch_path=self.kill_switch_path,
        )

        self.telegram_store = TelegramStateStore(db_path=data_dir / "telegram_state.db")
        self.observability_db_path = (
            Path(observability_db_path)
            if observability_db_path is not None
            else (data_dir / "observability.db")
        )
        self.obs_store = ObservabilityStore(db_path=self.observability_db_path)
        self.shadow_ledger = ShadowLedger(self.obs_store)
        self.data_hub = DataHub(storage=self.market_storage, max_ohlcv_bars=400, max_funding_rows=400, max_deriv_rows=240)
        self.strategy_registry = StrategyRegistry()
        self.strategy_registry.register(CryptoMeanReversion4hStrategy())
        self.strategy_registry.register(CryptoMeanRev4hFundingShadowStrategy())
        self.strategy_registry.register(CryptoMeanRev4hPartialZShadowStrategy())
        self.correlation_tracker = RollingCorrelationTracker(
            lookback_bars_4h=360,
            refresh_interval_ms=24 * 3600 * 1000,
        )
        self.portfolio_coordinator = PortfolioCoordinator.from_risk_settings(
            config.settings.risk,
            max_portfolio_heat_r=2.0,
            max_correlated_group_heat_r=1.5,
            correlation_threshold=0.70,
            max_unrealized_drawdown_pct=10.0,
            max_same_direction_crypto_override=2,
        )
        self.swing_allowed_assets: tuple[str, ...] | None = self._load_swing_allowed_assets()
        self.uni_p2_paper_cfg: dict[str, Any] = self._load_uni_p2_paper_cfg()
        if bool(self.uni_p2_paper_cfg.get("enabled", False)):
            self.paper_broker.configure_limit_execution(
                require_trade_through=bool(self.uni_p2_paper_cfg.get("require_limit_trade_through", True)),
                trade_through_bps=float(self.uni_p2_paper_cfg.get("limit_trade_through_bps", 1.0)),
                allow_gap_taker_fill=bool(self.uni_p2_paper_cfg.get("allow_limit_gap_taker_fill", False)),
            )
        self.limit_telemetry = LimitOrderTelemetryStore(db_path=self.obs_store.db_path)
        self.cursor_store = CandleCursorStore(db_path=self.observability_db_path)
        self.healthcheck = (
            HealthcheckPinger(ping_url=healthcheck_url)
            if healthcheck_url is not None
            else HealthcheckPinger.from_env(env_file=self.project_root / ".env")
        )
        self.alert_dispatcher = TieredAlertDispatcher(cooldown_minutes=60)
        self.fingerprint = build_fingerprint(
            config.strategy.model_dump() if hasattr(config.strategy, "model_dump") else str(config.strategy),
            repo_dir=self.project_root,
        )

        self.watchdog = BotWatchdog(
            store=self.telegram_store,
            cfg=config.settings.monitoring,
            display_timezone=config.settings.app.display_timezone,
        )

        if telegram_client is not None:
            self.telegram_client = telegram_client
        else:
            tok = (
                config.env.telegram_bot_token.get_secret_value()
                if config.env.telegram_bot_token
                else ""
            )
            self.telegram_client = TelegramClient(
                bot_token=tok,
                default_chat_id=config.env.telegram_chat_id or "",
            )

        self.command_router = TelegramCommandRouter(
            config=config,
            client=self.telegram_client,
            store=self.telegram_store,
            kill_switch_path=self.kill_switch_path,
            portfolio_provider=lambda: self.paper_broker.get_portfolio_state(),
            events_provider=lambda: self.calendar_provider.get_upcoming_and_recent_events(),
            positions_provider=lambda: self.paper_store.get_open_positions(),
            paper_report_provider=lambda: self.paper_broker.get_performance_summary(),
            latest_scan_provider=lambda: (self._last_scan_at, dict(self._last_scan_decisions)),
            pulse_provider=lambda: self.build_pulse_card_html(now_utc=utc_now()),
            shadow_provider=lambda: self.build_shadow_report_html(),
        )

    def _can_send_telegram(self) -> bool:
        return (
            self.config.settings.telegram.enabled
            and self.telegram_client.is_configured
        )

    def _safe_send_telegram(self, html_text: str) -> int | None:
        if not self._can_send_telegram():
            return None
        try:
            return self.telegram_client.send_message(text=html_text)
        except TelegramError as exc:
            logger.warning("Telegram mesajı gönderilemedi: {}", exc)
            return None

    def poll_telegram_commands(self, timeout_seconds: int = 1) -> int:
        """Bekleyen Telegram komutlarını güvenli biçimde işler."""
        if not self._can_send_telegram():
            return 0
        try:
            return self.command_router.poll_once(timeout_seconds=timeout_seconds)
        except TelegramError as exc:
            logger.warning("Telegram komut kontrolü hatası: {}", exc)
            return 0

    def _get_process_ram_mb(self) -> float | None:
        status_p = Path("/proc/self/status")
        if not status_p.exists():
            return None
        try:
            for line in status_p.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return round(float(parts[1]) / 1024.0, 1)
        except OSError:
            return None
        return None

    def _run_daily_golden_check(self) -> tuple[bool | None, str]:
        golden_p = self.project_root / "tests" / "fixtures" / "golden_sample.json.gz"
        if not golden_p.exists():
            self._last_golden_result = (None, "(fixture yok)")
            return self._last_golden_result
        try:
            res = verify_golden_sample(fixture_path=golden_p, config=self.config)
            if res.passed:
                note = f"({res.asset} {res.actual_direction} {res.actual_score:.2f})"
            else:
                note = f"({res.asset}: {'; '.join(res.diffs[:2])})"
            self._last_golden_result = (res.passed, note)
            return self._last_golden_result
        except Exception as exc:  # noqa: BLE001
            self._last_golden_result = (False, f"(hata: {str(exc)[:80]})")
            return self._last_golden_result

    def _compute_poisson_check(self, now_utc: datetime):
        ref = ensure_utc(now_utc)
        hours_since = max(0.0, (ref - self._started_at_utc).total_seconds() / 3600.0)
        signals_24h = 0
        try:
            recent = self.telegram_store.get_recent_sent_signals(limit=25)
            cutoff_ms = int((ref - timedelta(hours=24)).timestamp() * 1000)
            sent_ms_list: list[int] = []
            for rec in recent:
                ms_val = getattr(rec, "sent_at_ms", None)
                if ms_val is None and isinstance(rec, dict):
                    ms_val = rec.get("sent_at_ms")
                if ms_val is not None:
                    iv = int(ms_val)
                    sent_ms_list.append(iv)
                    if iv >= cutoff_ms:
                        signals_24h += 1
            if sent_ms_list:
                latest_dt = _obs_ms_to_utc(max(sent_ms_list))
                hours_since = max(0.0, (ref - latest_dt).total_seconds() / 3600.0)
        except Exception:  # noqa: BLE001
            pass
        return evaluate_poisson_signal_rate(
            hours_since_last_signal=hours_since,
            expected_monthly_signals=7.5,
            signals_last_24h=signals_24h,
        )

    def build_pulse_card_html(
        self,
        now_utc: datetime | None = None,
        stale_warnings: list[str] | None = None,
        run_golden: bool = False,
    ) -> str:
        ref = utc_now() if now_utc is None else ensure_utc(now_utc)
        if run_golden or self._last_golden_result[0] is None:
            golden_ok, golden_note = self._run_daily_golden_check()
        else:
            golden_ok, golden_note = self._last_golden_result
        metrics = collect_pulse_metrics(db_path=self.observability_db_path, now_utc=ref, lookback_hours=24)
        p_chk = self._compute_poisson_check(ref)
        ks_active, _ = is_kill_switch_active(self.kill_switch_path)
        return build_daily_pulse_html(
            now_utc=ref,
            metrics=metrics,
            poisson_check=p_chk,
            golden_passed=golden_ok,
            golden_note=golden_note,
            git_sha=self.fingerprint.git_sha,
            config_hash=self.fingerprint.config_hash,
            kill_switch_active=ks_active,
            ram_mb=self._get_process_ram_mb(),
            stale_warnings=stale_warnings,
        )

    def _load_swing_allowed_assets(self) -> tuple[str, ...] | None:
        """config/strategy.yaml -> swing_symbol_isolation aktifse yalnizca izinli swing varliklarini dondurur."""
        import yaml

        cfg_p = self.project_root / "config" / "strategy.yaml"
        if not cfg_p.exists():
            return None
        try:
            raw = yaml.safe_load(cfg_p.read_text(encoding="utf-8-sig")) or {}
            sec = raw.get("swing_symbol_isolation") or {}
            if isinstance(sec, dict) and bool(sec.get("enabled", False)):
                assets = sec.get("allowed_assets") or []
                cleaned = tuple(str(a).upper().strip() for a in assets if str(a).strip())
                return cleaned if cleaned else None
        except Exception as exc:  # noqa: BLE001
            logger.debug("swing_symbol_isolation okunamadi: {}", exc)
        return None

    def _load_uni_p2_paper_cfg(self) -> dict[str, Any]:
        import yaml

        default_cfg = {
            "enabled": False,
            "mean_rev_variant_id": "exp_c1_funding_shadow",
            "mean_rev_risk_pct": 0.75,
            "mean_rev_limit_expiry_bars_15m": 16,
        }
        cfg_p = self.project_root / "config" / "strategy.yaml"
        if not cfg_p.exists():
            return default_cfg
        try:
            raw = yaml.safe_load(cfg_p.read_text(encoding="utf-8-sig")) or {}
            sec = raw.get("uni_p2_paper_execution") or {}
            if isinstance(sec, dict):
                default_cfg.update(sec)
        except Exception as exc:  # noqa: BLE001
            logger.debug("uni_p2_paper_execution okunamadi: {}", exc)
        return default_cfg

    def _route_uni_p2_intent_to_paper_broker(
        self,
        *,
        intent: Any,
        ref_utc: datetime,
        ks_active: bool,
    ) -> bool:
        """UNI_P2 aktifse (ve yalnizca DRY_RUN=true iken) EXP-C1 niyetini PaperBroker limit emrine cevirir."""
        if not bool(self.uni_p2_paper_cfg.get("enabled", False)):
            return False
        if ks_active or not self.config.is_dry_run:
            return False
        target_variant = str(self.uni_p2_paper_cfg.get("mean_rev_variant_id", "exp_c1_funding_shadow"))
        if intent.strategy_id != "mean_rev_4h_v1" or intent.variant_id != target_variant:
            return False
        allowed_mr = self.uni_p2_paper_cfg.get("mean_rev_allowed_assets")
        if allowed_mr:
            allowed_set = {str(a).upper() for a in allowed_mr}
            if str(intent.asset).upper() not in allowed_set and str(intent.symbol).upper() not in allowed_set:
                return False

        from src.strategy.models import CategoryScore, MTFAlignment, SignalDirection, TradeSignal

        existing_assets = {p.asset for p in self.paper_store.get_open_positions()}
        existing_pending = {p.asset for p in self.paper_store.get_pending_limits()}
        if intent.asset in existing_assets or intent.asset in existing_pending:
            return False

        sdir = SignalDirection.LONG if intent.direction == "LONG" else SignalDirection.SHORT
        is_long = sdir == SignalDirection.LONG
        lim_px = round(intent.entry_price * (1.0 - 0.0002 if is_long else 1.0 + 0.0002), 6)
        sl_px = float(intent.stop_loss)
        tp1_px = float(intent.tp1)
        if (is_long and not (sl_px < lim_px < tp1_px)) or ((not is_long) and not (tp1_px < lim_px < sl_px)):
            return False

        prof = self.config.assets.assets.get(intent.asset)
        max_lev = int(getattr(prof, "max_leverage", 5) or 5)
        risk_pct = float(self.uni_p2_paper_cfg.get("mean_rev_risk_pct", 0.75))
        expiry_bars = int(self.uni_p2_paper_cfg.get("mean_rev_limit_expiry_bars_15m", 16))
        stop_dist_pct = round(abs(lim_px - sl_px) / lim_px * 100.0, 4)
        rr1 = round(abs(tp1_px - lim_px) / max(1e-12, abs(lim_px - sl_px)), 4)
        bias_int = 1 if is_long else -1

        mtf = MTFAlignment(
            macro_1d_bias=0,
            macro_4h_bias=bias_int,
            setup_1h_bias=bias_int,
            entry_15m_bias=bias_int,
            macro_1d_regime="RANGING",
            macro_4h_regime="RANGING",
            setup_1h_regime="RANGING",
            entry_15m_regime="RANGING",
            allowed_direction=sdir,
            alignment_level="PARTIAL_ALIGN",
            summary=f"4H Mean-Rev EXP-C1 ({intent.direction})",
        )
        sig = TradeSignal(
            asset=intent.asset,
            symbol=intent.symbol.upper(),
            asset_class="crypto",
            direction=sdir,
            score=float(intent.score),
            confidence_label="STRONG" if float(intent.score) >= 80.0 else "MODERATE",
            mtf_alignment=mtf,
            category_scores={
                "mean_rev_4h": CategoryScore(
                    name="mean_rev_4h",
                    score=float(intent.score),
                    weight=1.0,
                    reasons=list(intent.reasons),
                )
            },
            entry_price=lim_px,
            entry_zone_low=lim_px,
            entry_zone_high=lim_px,
            stop_loss=sl_px,
            tp1=tp1_px,
            tp2=tp1_px,
            tp3=tp1_px,
            stop_distance_pct=stop_dist_pct,
            rr_tp1=rr1,
            rr_tp2=rr1,
            rr_tp3=rr1,
            risk_per_trade_pct=risk_pct,
            max_leverage_cap=max_lev,
            reasons=list(intent.reasons),
            generated_at_utc=ensure_utc(ref_utc),
        )
        candle_ms = (
            int(intent.candle_open_ms)
            if intent.candle_open_ms > 0
            else int(ensure_utc(ref_utc).timestamp() * 1000)
        )
        pending = self.paper_broker.place_pending_limit(
            signal=sig,
            candle_open_ms=candle_ms,
            now_utc=ref_utc,
            bars_remaining_override=expiry_bars,
        )
        self.limit_telemetry.record_placed(
            placed_ts_ms=int(ensure_utc(ref_utc).timestamp() * 1000),
            asset=pending.asset,
            symbol=pending.symbol,
            strategy_id=intent.strategy_id,
            variant_id=intent.variant_id,
            direction=intent.direction,
            limit_price=pending.limit_price,
            stop_loss=pending.stop_loss,
            tp1=pending.tp1,
            bars_ttl=pending.bars_remaining,
        )
        logger.info(
            "UNI_P2 PAPER LIMIT | {}/{} {} {} | Limit={:.4f} SL={:.4f} TP1={:.4f} | TTL={} mum | Risk=%{:.2f}",
            intent.strategy_id,
            intent.variant_id,
            pending.asset,
            intent.direction,
            pending.limit_price,
            pending.stop_loss,
            pending.tp1,
            pending.bars_remaining,
            pending.risk_per_trade_pct,
        )
        return True

    def _build_portfolio_risk_state(
        self,
        *,
        ref_utc: datetime,
        ks_active: bool,
        closes_4h_by_sym: dict[str, pd.Series] | None = None,
        as_of_ms: int | None = None,
    ) -> PortfolioRiskState:
        """Acik pozisyon, bekleyen limit, gunluk realize R ve DD verilerini tek kaynakli PortfolioRiskState'e derler."""
        base_r_pct = max(1e-6, float(getattr(self.config.settings.risk, "risk_per_trade_pct", 1.0) or 1.0))

        acct = None
        bal_val = 0.0
        unreal_dd_pct = 0.0
        daily_realized_r = 0.0
        try:
            acct = self.paper_store.get_account(now_utc=ref_utc)
            bal_val = float(
                getattr(acct, "balance_usd", None)
                or getattr(acct, "realized_equity_usd", None)
                or getattr(acct, "equity_usd", 0.0)
                or 0.0
            )
            port_state = self.paper_broker.get_portfolio_state(now_utc=ref_utc)
            daily_pnl_pct = float(getattr(port_state, "total_daily_pnl_pct", 0.0) or 0.0)
            daily_realized_r = daily_pnl_pct / base_r_pct
        except Exception as acc_exc:  # noqa: BLE001
            logger.debug("Coordinator hesap/gunluk R ozeti atlandi: {}", acc_exc)

        open_snaps: list[OpenPositionSnapshot] = []
        try:
            for pos in self.paper_store.get_open_positions():
                p_asset = str(getattr(pos, "asset", ""))
                p_prof = self.config.assets.assets.get(p_asset)
                p_sym = str(getattr(pos, "symbol", "") or (p_prof.symbol if p_prof else p_asset)).upper()
                p_cls = p_prof.asset_class if p_prof else "crypto"
                raw_dir = getattr(pos, "direction", "LONG")
                p_dir = str(getattr(raw_dir, "value", raw_dir)).upper()
                if p_dir not in ("LONG", "SHORT"):
                    continue
                pos_risk_pct = getattr(pos, "risk_per_trade_pct", None)
                if pos_risk_pct is not None and float(pos_risk_pct) > 0.0:
                    pos_risk_r = round(float(pos_risk_pct) / base_r_pct, 4)
                else:
                    planned_usd = float(getattr(pos, "planned_risk_usd", 0.0) or 0.0)
                    if planned_usd > 0.0 and bal_val > 0.0:
                        pos_risk_r = round(((planned_usd / bal_val) * 100.0) / base_r_pct, 4)
                    else:
                        pos_risk_r = 1.0
                open_snaps.append(
                    OpenPositionSnapshot(
                        asset=p_asset,
                        symbol=p_sym,
                        asset_class=p_cls,
                        direction=p_dir,  # type: ignore[arg-type]
                        strategy_id=str(getattr(pos, "strategy_id", "swing_v1")),
                        risk_r=max(0.1, pos_risk_r),
                    )
                )
        except Exception as pos_exc:  # noqa: BLE001
            logger.debug("Coordinator acik pozisyon ozeti atlandi: {}", pos_exc)

        pending_snaps: list[OpenPositionSnapshot] = []
        try:
            for p_ord in self.paper_store.get_pending_limits():
                po_asset = str(getattr(p_ord, "asset", ""))
                po_prof = self.config.assets.assets.get(po_asset)
                po_sym = str(getattr(p_ord, "symbol", "") or (po_prof.symbol if po_prof else po_asset)).upper()
                po_cls = po_prof.asset_class if po_prof else "crypto"
                raw_pdir = getattr(p_ord, "direction", "LONG")
                po_dir = str(getattr(raw_pdir, "value", raw_pdir)).upper()
                if po_dir not in ("LONG", "SHORT"):
                    continue
                ord_risk_pct = getattr(p_ord, "risk_per_trade_pct", None)
                if ord_risk_pct is not None and float(ord_risk_pct) > 0.0:
                    ord_risk_r = round(float(ord_risk_pct) / base_r_pct, 4)
                else:
                    ord_risk_r = float(getattr(p_ord, "risk_r", 1.0) or 1.0)
                pending_snaps.append(
                    OpenPositionSnapshot(
                        asset=po_asset,
                        symbol=po_sym,
                        asset_class=po_cls,
                        direction=po_dir,  # type: ignore[arg-type]
                        strategy_id=str(getattr(p_ord, "strategy_id", "swing_v1")),
                        risk_r=max(0.1, ord_risk_r),
                        is_pending=True,
                    )
                )
        except Exception as pend_exc:  # noqa: BLE001
            logger.debug("Coordinator bekleyen limit ozeti atlandi: {}", pend_exc)

        if open_snaps and acct is not None:
            try:
                unreal_val = getattr(acct, "unrealized_pnl_usd", None)
                if unreal_val is None:
                    eq_val = float(getattr(acct, "equity_usd", bal_val) or bal_val)
                    unreal_val = eq_val - bal_val
                unreal_f = float(unreal_val or 0.0)
                if bal_val > 0.0 and unreal_f < 0.0:
                    unreal_dd_pct = (unreal_f / bal_val) * 100.0
            except Exception as dd_exc:  # noqa: BLE001
                logger.debug("Coordinator DD ozeti atlandi: {}", dd_exc)

        corr_matrix: dict[tuple[str, str], float] = {}
        if closes_4h_by_sym:
            ref_ms = int(as_of_ms) if as_of_ms is not None else int(ensure_utc(ref_utc).timestamp() * 1000)
            corr_matrix = self.correlation_tracker.get_matrix(closes_4h_by_sym, as_of_ms=ref_ms)

        corr_assets = {str(a).upper() for a in getattr(self.config.settings.risk, "correlated_crypto_group", [])}
        corr_syms = sorted(
            {
                str(self.config.assets.assets[a].symbol).upper()
                for a in corr_assets
                if a in self.config.assets.assets
            }
        )
        for i in range(len(corr_syms)):
            for j in range(i + 1, len(corr_syms)):
                pair_key = (corr_syms[i], corr_syms[j])
                rev_key = (corr_syms[j], corr_syms[i])
                if pair_key not in corr_matrix and rev_key not in corr_matrix:
                    corr_matrix[pair_key] = 0.85

        return PortfolioRiskState(
            open_positions=tuple(open_snaps),
            pending_orders=tuple(pending_snaps),
            daily_realized_r=daily_realized_r,
            unrealized_drawdown_pct=unreal_dd_pct,
            kill_switch_active=ks_active,
            correlation_matrix=corr_matrix,
        )

    def _check_swing_coordinator_parity(
        self,
        *,
        asset_name: str,
        profile: AssetProfile,
        sig: TradeSignal,
        entry_px: float,
        candle_open_ms: int,
        ref_utc: datetime,
        ks_active: bool,
        frames_by_asset: dict[str, dict[str, pd.DataFrame]],
    ) -> tuple[bool, str]:
        """Swing (champion) girisini de UNI_P2 PortfolioCoordinator tavanlarindan (heat/corr_group/slot) gecirir."""
        from src.strategy.base import StrategyIntent

        closes_4h_by_sym: dict[str, pd.Series] = {}
        asset_cls_by_sym: dict[str, str] = {}
        for a_name, prof_a in self.config.assets.assets.items():
            sym_u = str(prof_a.symbol).upper()
            asset_cls_by_sym[sym_u] = str(prof_a.asset_class)
            fr_a = frames_by_asset.get(a_name, {})
            df4 = fr_a.get("4h")
            if df4 is not None and not df4.empty and "close" in df4.columns:
                closes_4h_by_sym[sym_u] = df4["close"].astype(float)

        risk_state = self._build_portfolio_risk_state(
            ref_utc=ref_utc,
            ks_active=ks_active,
            closes_4h_by_sym=closes_4h_by_sym,
            as_of_ms=int(ensure_utc(ref_utc).timestamp() * 1000),
        )
        base_r_pct = max(1e-6, float(getattr(self.config.settings.risk, "risk_per_trade_pct", 1.0) or 1.0))
        sig_risk_r = round(float(getattr(sig, "risk_per_trade_pct", base_r_pct) or base_r_pct) / base_r_pct, 4)

        intent = StrategyIntent(
            strategy_id="swing_v1",
            variant_id="champion",
            asset=asset_name,
            symbol=str(profile.symbol).upper(),
            timeframe="15m",
            direction=sig.direction.value,  # type: ignore[arg-type]
            score=float(sig.score),
            entry_price=float(entry_px),
            stop_loss=float(sig.stop_loss or entry_px),
            tp1=float(sig.tp1 or entry_px),
            tp2=float(sig.tp2) if sig.tp2 is not None else None,
            tp3=float(sig.tp3) if sig.tp3 is not None else None,
            risk_r=max(0.1, sig_risk_r),
            order_type="LIMIT",
            max_hold_bars=int(getattr(getattr(self.config.settings, 'paper_trading', None), 'max_holding_bars_15m', 192) or 192),
            candle_open_ms=int(candle_open_ms),
            regime_label=str(sig.mtf_alignment.setup_1h_regime) if sig.mtf_alignment else "UNKNOWN",
            reasons=tuple(sig.reasons),
        )
        decisions = self.portfolio_coordinator.coordinate(
            [intent],
            risk_state,
            asset_class_by_symbol=asset_cls_by_sym,
        )
        if decisions and not decisions[0].approved:
            return False, "; ".join(decisions[0].rejection_reasons)
        return True, ""

    def _evaluate_challengers_shadow(
        self,
        *,
        ref_utc: datetime,
        frames_by_asset: dict[str, dict[str, pd.DataFrame]],
        ks_active: bool,
    ) -> list[ShadowTrade]:
        """Kayitli challenger stratejileri (orn. mean_rev_4h_v1) DataHub + Coordinator uzerinden golge modda yurutur."""
        if not frames_by_asset:
            return []

        self.data_hub.clear()
        as_of_ms = int(ensure_utc(ref_utc).timestamp() * 1000)
        asset_cls_by_sym: dict[str, str] = {}
        closes_4h_by_sym: dict[str, pd.Series] = {}
        challenger_intents = []

        for asset_name, frames in frames_by_asset.items():
            prof = self.config.assets.assets.get(asset_name)
            if prof is None or not prof.enabled:
                continue
            sym = prof.symbol.upper()
            asset_cls_by_sym[sym] = prof.asset_class

            for tf_key in ("15m", "1h", "4h"):
                df_tf = frames.get(tf_key)
                if df_tf is not None and not df_tf.empty:
                    self.data_hub.put_ohlcv(sym, tf_key, df_tf)

            closed_4h = self.data_hub.get_closed(sym, "4h", as_of_ms=as_of_ms, limit=365)
            if closed_4h.empty:
                continue
            if "open_time_ms" in closed_4h.columns and "close" in closed_4h.columns:
                closes_4h_by_sym[sym] = closed_4h.set_index("open_time_ms")["close"].astype(float)

            hyst_4h = classify_latest_regime(closed_4h, tail_bars=240)
            ctx = StrategyContext(
                asset=asset_name,
                symbol=sym,
                asset_class=prof.asset_class,
                as_of_ms=as_of_ms,
                now_utc=ensure_utc(ref_utc),
                regime_label=hyst_4h.regime_label,
                squeeze_active=hyst_4h.squeeze_active,
            )
            challenger_intents.extend(self.strategy_registry.evaluate_all(self.data_hub, ctx))

        if not challenger_intents:
            return []

        risk_state = self._build_portfolio_risk_state(
            ref_utc=ref_utc,
            ks_active=ks_active,
            closes_4h_by_sym=closes_4h_by_sym,
            as_of_ms=as_of_ms,
        )
        corr_matrix = risk_state.correlation_matrix
        unreal_dd_pct = risk_state.unrealized_drawdown_pct
        heat_snap = self.portfolio_coordinator.compute_heat_snapshot(risk_state)
        logger.debug(
            "CHALLENGER COORD STATE | open_heat={:.2f}R pending_heat={:.2f}R total={:.2f}R corr_pairs={} dd={:.2f}%",
            heat_snap.open_position_heat_r,
            heat_snap.pending_order_heat_r,
            heat_snap.total_heat_r,
            len(corr_matrix),
            unreal_dd_pct,
        )
        # Her SHADOW varyanti (crypto_v1, exp_c1, exp_b) gercek portfoy riskine karsi ayri koordine edilir;
        # boylece ayni bardaki kardes SHADOW varyantlar birbirini MAX_PER_ASSET ile bloklamaz.
        intents_by_variant: dict[tuple[str, str], list] = {}
        for ci in challenger_intents:
            intents_by_variant.setdefault((ci.strategy_id, ci.variant_id), []).append(ci)

        decisions = []
        for _vkey, v_intents in intents_by_variant.items():
            decisions.extend(
                self.portfolio_coordinator.coordinate(
                    v_intents,
                    risk_state,
                    asset_class_by_symbol=asset_cls_by_sym,
                )
            )

        out_shadows: list[ShadowTrade] = []
        for dec in decisions:
            if not dec.approved:
                logger.debug(
                    "CHALLENGER GOLGE RED | {} {} ({}) | {}",
                    dec.intent.strategy_id,
                    dec.intent.symbol,
                    dec.intent.direction,
                    "; ".join(dec.rejection_reasons),
                )
                continue

            it = dec.intent
            atr_val = float(it.metadata.get("atr_4h") or (abs(it.entry_price - it.stop_loss) / 2.0))
            if atr_val <= 0:
                continue
            cls_name = asset_cls_by_sym.get(it.symbol.upper(), "crypto")
            eff_cost = 6.0 if (it.order_type == "LIMIT" and cls_name == "crypto") else default_cost_bps(it.symbol)
            cost_to_atr = round((it.entry_price * (eff_cost / 10_000.0)) / atr_val, 6)
            candle_dt = (
                _obs_ms_to_utc(it.candle_open_ms)
                if it.candle_open_ms > 0
                else ensure_utc(ref_utc)
            )
            self._route_uni_p2_intent_to_paper_broker(intent=it, ref_utc=ref_utc, ks_active=ks_active)
            out_shadows.append(
                ShadowTrade(
                    candle_ts_utc=candle_dt,
                    symbol=it.symbol.upper(),
                    timeframe=it.timeframe,
                    strategy_id=it.strategy_id,
                    variant_id=it.variant_id,
                    source_type="challenger",
                    direction=it.direction,
                    entry_price=it.entry_price,
                    sl_price=it.stop_loss,
                    tp_price=it.tp1,
                    max_bars=it.max_hold_bars,
                    atr_at_entry=atr_val,
                    cost_bps=eff_cost,
                    status="OPEN",
                    cost_to_atr=cost_to_atr,
                    regime_label=it.regime_label,
                    git_sha=self.fingerprint.git_sha,
                    config_hash=self.fingerprint.config_hash,
                )
            )
            logger.info(
                "CHALLENGER GOLGE ACILIS | {}/{} {} {} | Giris={:.4f} SL={:.4f} TP={:.4f} Skor={:.1f}",
                it.strategy_id,
                it.variant_id,
                it.symbol,
                it.direction,
                it.entry_price,
                it.stop_loss,
                it.tp1,
                it.score,
            )
        return out_shadows

    def build_shadow_report_html(self) -> str:
        """Telegram /golge komutu icin golge defteri ve filtre katki karti uretir."""
        open_trades = self.shadow_ledger.get_open_trades()
        perf_rows = self.shadow_ledger.get_performance_summary()
        attrib_rows = self.shadow_ledger.get_filter_attribution(min_samples=3)

        lines = [
            "\U0001f47b <b>G\u00d6LGE DEFTER\u0130 &amp; F\u0130LTRE KATKISI</b>",
            f"\u2022 A\u00e7\u0131k G\u00f6lge \u0130\u015flem: <b>{len(open_trades)}</b>",
            "",
            "<b>1. Strateji / Varyant \u00d6zeti (Kapal\u0131)</b>",
        ]
        if perf_rows:
            for r in perf_rows[:5]:
                pf_txt = f" | PF {r['profit_factor']:.2f}" if r.get("profit_factor") is not None else ""
                lines.append(
                    f"\u2022 <code>{html.escape(str(r['strategy_id']))}/{html.escape(str(r['variant_id']))}</code> "
                    f"({html.escape(str(r['source_type']))}): n={r['n_closed']} | WR %{r['win_rate_pct']} "
                    f"| Ort {r['avg_net_r']:+.2f}R{pf_txt}"
                )
        else:
            lines.append("\u2022 Hen\u00fcz sonu\u00e7lanan g\u00f6lge i\u015flem yok.")

        lines.append("")
        lines.append("<b>2. Filtre Katk\u0131 Analizi (Near-Miss)</b>")
        if attrib_rows:
            for a in attrib_rows[:5]:
                lines.append(
                    f"\u2022 <code>{html.escape(str(a['blocking_gate']))}</code>: "
                    f"n={a['n_closed']} | Ort {a['avg_net_r']:+.2f}R | {html.escape(str(a['filter_verdict']))}"
                )
        else:
            lines.append("\u2022 Hen\u00fcz yeterli kapal\u0131 near-miss verisi yok.")

        tel = self.limit_telemetry.get_summary()
        lines.append("")
        lines.append("<b>3. Pasif Limit Telemetrisi (Fill-Rate &amp; Adverse Selection)</b>")
        if tel.total_placed > 0:
            adv15 = f"{tel.avg_adv_sel_15m_bps:+.1f} bps" if tel.avg_adv_sel_15m_bps is not None else "bekleniyor"
            adv60 = f"{tel.avg_adv_sel_1h_bps:+.1f} bps" if tel.avg_adv_sel_1h_bps is not None else "bekleniyor"
            lines.append(
                f"\u2022 Toplam: <b>{tel.total_placed}</b> | Doldu: <b>{tel.filled}</b> | "
                f"S\u00fcre/\u0130ptal: {tel.expired} | Bekleyen: {tel.pending} | "
                f"Fill-Rate: <b>%{tel.fill_rate_pct:.1f}</b>"
            )
            lines.append(
                f"\u2022 Ort. Bekleme: <b>{tel.avg_wait_bars:.1f}</b> mum | "
                f"AdvSel 15dk: <code>{adv15}</code> | 1sa: <code>{adv60}</code>"
            )
        else:
            lines.append("\u2022 Hen\u00fcz kaydedilen pasif limit emri yok.")

        return "\n".join(lines)

    def _run_watchdog_and_daily_report(
        self,
        ref_utc: datetime,
        latest_15m_map: dict[str, pd.DataFrame],
        kill_switch_active: bool,
    ) -> tuple[bool, int]:
        """Veri tazeliğini kontrol eder ve zamanı geldiyse günlük UTC özetini gönderir."""
        stale_warnings: list[str] = []
        for a_name, prof in self.config.assets.assets.items():
            if not prof.enabled:
                continue
            df_15 = latest_15m_map.get(a_name)
            if df_15 is None or df_15.empty:
                stale_warnings.append(f"{a_name}: 15m verisi eksik.")
                continue
            last_end = _obs_ms_to_utc(int(df_15["close_time_ms"].iloc[-1]))
            sess = evaluate_session_and_freshness(
                symbol=prof.symbol,
                asset_class=prof.asset_class,
                now_utc=ref_utc,
                last_closed_candle_end_utc=last_end,
            )
            if sess.should_alert_stale:
                w_txt = f"{a_name} ({prof.symbol}): {sess.reason}"
                stale_warnings.append(w_txt)
                logger.warning("WATCHDOG BAYAT VERI | {}", w_txt)
                alert = AlertMessage(
                    key=f"stale_{prof.symbol}",
                    severity="WARN",
                    title=f"Bayat Veri: {a_name}",
                    body=sess.reason,
                    created_at_utc=ref_utc,
                )
                if self.config.settings.monitoring.enable_watchdog_alerts and self.alert_dispatcher.submit(alert):
                    self._safe_send_telegram(format_immediate_alert_html(alert))

        daily_sent = False
        if self.watchdog.should_send_daily_summary(ref_utc):
            perf = self.paper_broker.get_performance_summary(now_utc=ref_utc)
            enabled_assets = [
                name for name, prof in self.config.assets.assets.items() if prof.enabled
            ]
            summary_html = self.watchdog.build_daily_summary_html(
                now_utc=ref_utc,
                perf_summary=perf,
                enabled_assets=enabled_assets,
                kill_switch_active=kill_switch_active,
                stale_warnings=stale_warnings,
            )
            self._safe_send_telegram(summary_html)
            self.watchdog.mark_daily_summary_sent(ref_utc)
            try:
                pulse_html = self.build_pulse_card_html(
                    now_utc=ref_utc,
                    stale_warnings=stale_warnings,
                    run_golden=True,
                )
                self._safe_send_telegram(pulse_html)
                g_ok, g_note = self._last_golden_result
                if g_ok is False:
                    g_alert = AlertMessage(
                        key="golden_fail",
                        severity="CRIT",
                        title="Altin Ornek Regresyonu",
                        body=f"Gunluk altin ornek dogrulamasi basarisiz: {g_note}",
                        created_at_utc=ref_utc,
                    )
                    if self.alert_dispatcher.submit(g_alert):
                        self._safe_send_telegram(format_immediate_alert_html(g_alert))
                p_chk = self._compute_poisson_check(ref_utc)
                if p_chk.severity in ("WARN", "CRIT"):
                    p_alert = AlertMessage(
                        key=f"poisson_{p_chk.severity}",
                        severity=p_chk.severity,
                        title="Poisson Sinyal Hizi Anomalisi",
                        body=p_chk.summary,
                        created_at_utc=ref_utc,
                    )
                    if self.alert_dispatcher.submit(p_alert):
                        self._safe_send_telegram(format_immediate_alert_html(p_alert))
                self.obs_store.prune_old_records(gate_days=30, now_utc=ref_utc)
            except Exception as obs_exc:  # noqa: BLE001
                logger.warning("Gunluk Nabiz Karti hatasi (ana akis korundu): {}", obs_exc)
            daily_sent = True
            logger.info("Günlük otomatik UTC performans özeti gönderildi/kaydedildi.")

        return daily_sent, len(stale_warnings)

    def run_once(self, now_utc: datetime | None = None) -> CycleSummary:
        """Tek bir 15 dakikalık analiz + paper pozisyon + watchdog + bildirim turunu yürütür."""
        ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
        display_tz = self.config.settings.app.display_timezone
        use_limit_mode = self.config.settings.paper_trading.entry_order_type == "limit"

        # 1. Önce Telegram komutlarını kontrol et (/kill gelmiş olabilir)
        self.poll_telegram_commands(timeout_seconds=1)

        # 2. Piyasa verilerini güncelle ve bağlantı kesintisi/geri dönüşünü izle
        if self.sync_market_data:
            sync_counts = self.market_syncer.sync_all_enabled(now_utc=ref_utc)
            logger.info("Piyasa verisi güncellendi: {}", sync_counts)
            total_synced = sum(sync_counts.values())
            if sync_counts and total_synced == 0:
                if not self._network_offline:
                    logger.warning(
                        "Borsa veri akışına erişilemedi (internet kesintisi); bağlantı gelince Telegram'a bilgi verilecek."
                    )
                self._network_offline = True
            elif total_synced > 0 and self._network_offline:
                self._network_offline = False
                self._safe_send_telegram(
                    "🌐 <b>QuantSignalBot — Bağlantı Yeniden Sağlandı</b>\n"
                    "Borsa veri akışı normale döndü, 15m analiz döngüsü kesintisiz devam ediyor."
                )

        # 3. Aktif varlıkların 4 zaman dilimli verilerini hazırla
        frames_by_asset: dict[str, dict[str, pd.DataFrame]] = {}
        latest_15m_map: dict[str, pd.DataFrame] = {}

        for asset_name, profile in self.config.assets.assets.items():
            if not profile.enabled:
                continue

            symbol = profile.symbol.upper()
            funding_df = (
                self.market_storage.load_funding_rates(symbol)
                if profile.uses_derivatives_data
                else None
            )
            deriv_df = (
                self.market_storage.load_derivatives_metrics(symbol, period="1h")
                if profile.uses_derivatives_data
                else None
            )

            frames: dict[str, pd.DataFrame] = {}
            missing_tf = False
            for tf in REQUIRED_TIMEFRAMES:
                raw = self.market_storage.load_ohlcv(symbol, tf)
                if raw.empty:
                    logger.warning("{} ({}) için {} verisi boş, atlanıyor.", asset_name, symbol, tf)
                    missing_tf = True
                    break
                frames[tf] = prepare_timeframe_frame(
                    ohlcv_df=raw,
                    strategy_cfg=self.config.strategy,
                    funding_df=funding_df if tf == "1h" else None,
                    derivatives_df=deriv_df if tf == "1h" else None,
                    include_derivatives=(tf == "1h" and profile.uses_derivatives_data),
                )

            if missing_tf:
                continue

            frames_by_asset[asset_name] = frames
            latest_15m_map[asset_name] = frames["15m"]

        ks_active, ks_reason = is_kill_switch_active(self.kill_switch_path)
        macro_events = self.calendar_provider.get_upcoming_and_recent_events(now_utc=ref_utc)

        # 4a. Limit modunda bekleyen geri çekilme emirlerini yeni 15m mumlarıyla doldur/iptal et
        opened_count = 0
        if use_limit_mode and not ks_active:
            _pre_pending_assets = {p.asset: p for p in self.paper_store.get_pending_limits()}
            filled_positions = self.paper_broker.process_pending_limits(
                latest_15m_by_asset=latest_15m_map,
                asset_profiles=self.config.assets.assets,
                risk_manager=self.risk_manager,
                symbol_rules=self.symbol_rules,
                macro_events=macro_events,
                now_utc=ref_utc,
            )
            for pos in filled_positions:
                opened_count += 1
                fill_tag = "MAKER (%0.02, 0 slippage)" if pos.entered_via_limit else "TAKER (Gap)"
                logger.info(
                    "PAPER LİMİT DOLUMU | {} {} ({}) | Giriş={:.4f} SL={:.4f} TP1={:.4f} | Miktar={} | {}x",
                    pos.asset,
                    pos.direction.value,
                    fill_tag,
                    pos.entry_price,
                    pos.initial_stop_loss,
                    pos.tp1,
                    pos.initial_quantity,
                    pos.leverage,
                )
                self._safe_send_telegram(
                    f"✅ <b>PAPER LİMİT EMİR DOLDU — {html.escape(pos.asset)} {pos.direction.value}</b>\n"
                    f"• <b>Yürütme:</b> {fill_tag}\n"
                    f"• <b>Dolum:</b> <code>{pos.entry_price:.4f}</code> | <b>SL:</b> <code>{pos.initial_stop_loss:.4f}</code>\n"
                    f"• <b>TP1/TP2/TP3:</b> <code>{pos.tp1:.4f}</code> / <code>{pos.tp2:.4f}</code> / <code>{pos.tp3:.4f}</code>\n"
                    f"• <b>Miktar:</b> {pos.initial_quantity} ({pos.leverage}x) | <b>Risk:</b> ${pos.planned_risk_usd:.2f}"
                )

            _post_pending_assets = {p.asset for p in self.paper_store.get_pending_limits()}
            _filled_assets = {p.asset for p in filled_positions}
            for _fpos in filled_positions:
                self.limit_telemetry.record_filled(
                    asset=_fpos.asset,
                    fill_price=float(_fpos.entry_price),
                    filled_ts_ms=int(ensure_utc(ref_utc).timestamp() * 1000),
                )
            _gap_cancelled = getattr(self.paper_broker, "last_cancelled_gap_assets", set())
            for _exp_asset in set(_pre_pending_assets.keys()) - _post_pending_assets - _filled_assets:
                _st = "CANCELLED_GAP" if _exp_asset in _gap_cancelled else "EXPIRED"
                self.limit_telemetry.record_expired(asset=_exp_asset, status=_st)
            self.limit_telemetry.update_adverse_selection(latest_15m_map)

        # 4b. Açık paper pozisyonları yeni kapanan 15m mumlarıyla güncelle (SL/TP/PROFIT_LOCK kontrolü)
        closed_trades = self.paper_broker.update_open_positions(
            latest_15m_by_asset=latest_15m_map,
            now_utc=ref_utc,
        )
        if closed_trades:
            acct = self.paper_store.get_account(now_utc=ref_utc)
            for tr in closed_trades:
                logger.info(
                    "PAPER KAPANIŞ | {} {} ({}) | Net: ${:+.2f} ({:+.2f}R) | Yeni Sermaye: ${:.2f}",
                    tr.asset,
                    tr.direction.value,
                    tr.exit_reason,
                    tr.net_pnl_usd,
                    tr.r_multiple,
                    acct.realized_equity_usd,
                )
                msg_html = format_trade_closed_message(
                    trade=tr,
                    new_equity_usd=acct.realized_equity_usd,
                    display_timezone=display_tz,
                )
                self._safe_send_telegram(msg_html)

        # 5. Watchdog veri kontrolü ve günlük UTC rapor kontrolü
        # 4c. Acik golge islemleri yeni kapanmis 15m mumlariyla sonuclandir
        try:
            ohlcv_by_sym = {
                self.config.assets.assets[a].symbol.upper(): df
                for a, df in latest_15m_map.items()
                if a in self.config.assets.assets
            }
            settled_shadows = self.shadow_ledger.settle_open_trades(ohlcv_by_sym, timeframe="15m")
            ohlcv_4h_by_sym = {
                self.config.assets.assets[a].symbol.upper(): fr['4h']
                for a, fr in frames_by_asset.items()
                if a in self.config.assets.assets and '4h' in fr
            }
            settled_4h = self.shadow_ledger.settle_open_trades(ohlcv_4h_by_sym, timeframe="4h")
            settled_shadows = list(settled_shadows) + list(settled_4h)
            if settled_shadows:
                logger.info("GOLGE DEFTERI | {} acik golge islem sonuclandi.", len(settled_shadows))
        except Exception as sh_exc:  # noqa: BLE001
            logger.warning("Golge defteri sonuclandirma atlandi: {}", sh_exc)

        daily_sent, stale_count = self._run_watchdog_and_daily_report(
            ref_utc=ref_utc,
            latest_15m_map=latest_15m_map,
            kill_switch_active=ks_active,
        )

        # 6. Kill Switch kontrolü — aktifse yeni sinyal/pozisyon açmadan çık
        if ks_active:
            logger.warning("Kill Switch aktif -> yeni işlem taraması atlandı ({})", ks_reason)
            self._last_scan_at = ref_utc
            self._last_scan_decisions = {
                a: "KILL_SWITCH AKTİF (Tarama durduruldu)" for a in frames_by_asset
            }
            return CycleSummary(
                run_at_utc=ref_utc,
                kill_switch_active=True,
                closed_positions_count=len(closed_trades),
                opened_positions_count=opened_count,
                signals_sent_count=0,
                evaluated_assets=list(frames_by_asset.keys()),
                daily_summary_sent=daily_sent,
                stale_warnings_count=stale_count,
                pending_limits_placed_count=0,
            )

        # 7. Haberleri yenile
        if self.refresh_news:
            try:
                self.news_fetcher.refresh_news(now_utc=ref_utc)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Haber yenileme uyarısı (teknik + takvim devam ediyor): {}", exc)

        # 8. Tüm aktif varlıkları tara ve aksiyon sinyallerini skora göre sırala (BacktestEngine ile birebir)
        sent_count = 0
        pending_placed_count = 0
        current_decisions: dict[str, str] = {}
        actionable_candidates = []
        cycle_observations = []
        shadow_candidates = []
        processed_cursors: list[tuple[str, str, int]] = []

        for asset_name, frames in frames_by_asset.items():
            if self.swing_allowed_assets is not None and asset_name.upper() not in self.swing_allowed_assets:
                current_decisions[asset_name] = "Swing strateji sembol izolasyonu (pasif)"
                continue
            profile = self.config.assets.assets[asset_name]
            df_15m = frames["15m"]
            if len(df_15m) < 210:
                current_decisions[asset_name] = "Yetersiz 15m ısınma mumu"
                continue

            row_15m = df_15m.iloc[-1]
            prev_15m = df_15m.iloc[-2]
            entry_close_ms = int(row_15m["close_time_ms"])
            candle_open_ms = int(row_15m["open_time_ms"])
            if self.cursor_store.is_already_processed(asset_name, candle_open_ms, timeframe="15m"):
                logger.debug("{:<5} | 15m mumu ({}) daha once islendi (cursor idempotent).", asset_name, candle_open_ms)
                current_decisions[asset_name] = "Zaten islendi (cursor)"
                continue

            pos_1d = get_latest_closed_row_pos(
                frames["1d"]["close_time_ms"].to_numpy(), entry_close_ms
            )
            pos_4h = get_latest_closed_row_pos(
                frames["4h"]["close_time_ms"].to_numpy(), entry_close_ms
            )
            pos_1h = get_latest_closed_row_pos(
                frames["1h"]["close_time_ms"].to_numpy(), entry_close_ms
            )
            if pos_1d is None or pos_4h is None or pos_1h is None:
                current_decisions[asset_name] = "Üst zaman dilimi kapanış hizası bekleniyor"
                continue

            sess_assessment = evaluate_session_and_freshness(
                symbol=profile.symbol,
                asset_class=profile.asset_class,
                now_utc=ref_utc,
                last_closed_candle_end_utc=_obs_ms_to_utc(entry_close_ms),
                prev_close=float(prev_15m["close"]) if pd.notna(prev_15m.get("close")) else None,
                curr_open=float(row_15m["open"]) if pd.notna(row_15m.get("open")) else None,
                atr=float(row_15m["atr"]) if pd.notna(row_15m.get("atr")) else None,
            )

            articles = self.news_cache.get_recent_articles(
                asset=asset_name,
                now_utc=ref_utc,
                lookback_hours=self.config.settings.news.lookback_hours,
            )
            assessment = self.gemini_analyzer.analyze_asset_news(
                asset=asset_name,
                articles=articles,
                now_utc=ref_utc,
            )
            external_vetoes = build_external_veto_reasons(
                assessment=assessment,
                veto_confidence_threshold=self.config.settings.news.veto_confidence_threshold,
            )

            sig = self.signal_engine.evaluate_snapshot(
                asset=asset_name,
                profile=profile,
                row_1d=frames["1d"].iloc[pos_1d],
                row_4h=frames["4h"].iloc[pos_4h],
                row_1h=frames["1h"].iloc[pos_1h],
                row_15m=row_15m,
                prev_15m=prev_15m,
                external_veto_reasons=external_vetoes if external_vetoes else None,
                last_signal_time_by_dir=self._last_signal_time_by_asset_dir.get(asset_name),
            )

            try:
                prev_reg, prev_bars = self._last_regime_by_symbol.get(profile.symbol, ("UNKNOWN", 0))
                default_min_sc = getattr(self.config.strategy.thresholds, "min_score", getattr(self.config.strategy.thresholds, "min_signal_score", 70.0))
                min_sc = float(profile.min_score_override if profile.min_score_override is not None else default_min_sc)
                obs = extract_cycle_observation(
                    sig=sig,
                    row_15m=row_15m,
                    row_1h=frames["1h"].iloc[pos_1h],
                    row_4h=frames["4h"].iloc[pos_4h],
                    session_assessment=sess_assessment,
                    external_veto_reasons=external_vetoes if external_vetoes else None,
                    min_score_threshold=min_sc,
                    fingerprint=self.fingerprint,
                    prev_regime_label=prev_reg,
                    prev_bars_in_regime=prev_bars,
                )
                self._last_regime_by_symbol[profile.symbol] = (
                    obs.regime.regime_label,
                    obs.regime.bars_in_regime,
                )
                try:
                    hyst = classify_latest_regime(frames["1h"].iloc[: pos_1h + 1], htf_slope=obs.regime.htf_slope, tail_bars=240)
                    enriched_raw = dict(obs.regime.raw_metrics or {})
                    enriched_raw["hyst_regime_1h"] = hyst.regime_label
                    enriched_raw["squeeze_active"] = hyst.squeeze_active
                    enriched_reg = obs.regime.model_copy(
                        update={
                            'vol_pct': hyst.vol_pct,
                            'bb_width_pct': hyst.bb_width_pct,
                            'raw_metrics': enriched_raw,
                        }
                    )
                    obs = CycleObservation(
                        gates=obs.gates,
                        near_miss=obs.near_miss,
                        regime=enriched_reg,
                        decision=obs.decision,
                    )
                except Exception as reg_exc:  # noqa: BLE001
                    logger.debug("{} histerezis rejim zenginlestirme atlandi: {}", asset_name, reg_exc)

                if obs.near_miss is not None:
                    sh_nm = build_shadow_from_near_miss(
                        obs.near_miss,
                        regime_label=obs.regime.regime_label,
                        fingerprint=self.fingerprint,
                    )
                    if sh_nm is not None:
                        shadow_candidates.append(sh_nm)
                elif sig.is_actionable and sess_assessment.allow_new_entries:
                    atr_15 = float(row_15m["atr"]) if pd.notna(row_15m.get("atr")) else 0.0
                    if atr_15 > 0:
                        sh_sig = build_shadow_from_signal(
                            sig,
                            atr_at_entry=atr_15,
                            regime_label=obs.regime.regime_label,
                            fingerprint=self.fingerprint,
                        )
                        if sh_sig is not None:
                            shadow_candidates.append(sh_sig)

                cycle_observations.append(obs)
                processed_cursors.append((asset_name, "15m", candle_open_ms))
            except Exception as obs_exc:  # noqa: BLE001
                logger.warning("{} gozlem kaydi atlandi: {}", asset_name, obs_exc)

            if not sess_assessment.allow_new_entries:
                logger.info("{:<5} | Seans/Veri engeli: {}", asset_name, sess_assessment.reason)
                current_decisions[asset_name] = f"SEANS/VERI ENGELI ({sess_assessment.session_state})"
                continue

            if not sig.is_actionable:
                reason_txt = sig.veto_reasons[0] if sig.veto_reasons else "NO_TRADE"
                logger.info("{:<5} | Karar: NO_TRADE ({})", asset_name, reason_txt)
                current_decisions[asset_name] = f"NO_TRADE ({reason_txt})"
                continue

            dir_vetoes = build_external_veto_reasons(
                assessment=assessment,
                candidate_direction=sig.direction,
                veto_confidence_threshold=self.config.settings.news.veto_confidence_threshold,
            )
            if dir_vetoes:
                logger.info("{:<5} | Gemini yön vetosu: {}", asset_name, dir_vetoes[0])
                current_decisions[asset_name] = f"GEMINI VETO ({dir_vetoes[0]})"
                continue

            if self.telegram_store.was_signal_sent(sig):
                logger.info(
                    "{:<5} | {} sinyali bu 15m mumu için zaten işlendi (idempotency).",
                    asset_name,
                    sig.direction.value,
                )
                current_decisions[asset_name] = (
                    f"{sig.direction.value} (Bu 15m mumu için zaten bildirildi)"
                )
                continue

            actionable_candidates.append((asset_name, profile, sig, assessment, candle_open_ms))

        # Deterministik yüksek skor önceliği (BacktestEngine ile birebir)
        try:
            challenger_shadows = self._evaluate_challengers_shadow(
                ref_utc=ref_utc,
                frames_by_asset=frames_by_asset,
                ks_active=ks_active,
            )
            shadow_candidates.extend(challenger_shadows)
        except Exception as ch_exc:  # noqa: BLE001
            logger.warning("Challenger golge strateji taramasi atlandi: {}", ch_exc)

        if cycle_observations or shadow_candidates:
            try:
                with self.obs_store.batch():
                    for obs_item in cycle_observations:
                        record_cycle_observation(self.obs_store, obs_item)
                    for sh_item in shadow_candidates:
                        self.shadow_ledger.register(sh_item)
            except Exception as obs_exc:  # noqa: BLE001
                logger.warning("Observability batch yazimi atlandi: {}", obs_exc)

        if processed_cursors:
            try:
                self.cursor_store.mark_many_processed(processed_cursors, now_utc=ref_utc)
            except Exception as cur_exc:  # noqa: BLE001
                logger.warning("Cursor kaydi atlandi: {}", cur_exc)

        actionable_candidates.sort(key=lambda item: (-item[2].score, item[0]))

        for asset_name, profile, sig, assessment, candle_open_ms in actionable_candidates:
            portfolio = self.paper_broker.get_portfolio_state(now_utc=ref_utc)

            if use_limit_mode:
                lim_px = (
                    float(sig.entry_zone_low)
                    if (sig.direction == SignalDirection.LONG and sig.entry_zone_low is not None)
                    else float(sig.entry_zone_high)
                    if (sig.direction == SignalDirection.SHORT and sig.entry_zone_high is not None)
                    else float(sig.entry_price or 0.0)
                )
                assert sig.stop_loss is not None and sig.tp1 is not None
                stop_dist = abs(lim_px - sig.stop_loss)
                if stop_dist <= 0.0 or lim_px <= 0.0:
                    current_decisions[asset_name] = "Geçersiz limit/stop geometrisi"
                    continue
                preview_sig = replace(
                    sig,
                    entry_price=lim_px,
                    stop_distance_pct=(stop_dist / lim_px) * 100.0,
                    rr_tp1=abs(sig.tp1 - lim_px) / stop_dist,
                )
                decision = self.risk_manager.evaluate(
                    signal=preview_sig,
                    profile=profile,
                    portfolio=portfolio,
                    now_utc=ref_utc,
                    macro_events=macro_events,
                    symbol_rules=self.symbol_rules.get(asset_name),
                )
                if not decision.approved or decision.position_plan is None:
                    rej_txt = "; ".join(decision.rejection_reasons)
                    logger.info(
                        "{:<5} | {} limit adayı Risk Yöneticisi tarafından reddedildi: {}",
                        asset_name,
                        sig.direction.value,
                        rej_txt,
                    )
                    current_decisions[asset_name] = f"RİSK REDDİ ({rej_txt})"
                    continue

                coord_ok, coord_rej = self._check_swing_coordinator_parity(
                    asset_name=asset_name,
                    profile=profile,
                    sig=sig,
                    entry_px=lim_px,
                    candle_open_ms=candle_open_ms,
                    ref_utc=ref_utc,
                    ks_active=ks_active,
                    frames_by_asset=frames_by_asset,
                )
                if not coord_ok:
                    logger.info(
                        "{:<5} | {} limit aday? PortfolioCoordinator taraf?ndan reddedildi: {}",
                        asset_name,
                        sig.direction.value,
                        coord_rej,
                    )
                    current_decisions[asset_name] = f"COORDINATOR REDD? ({coord_rej})"
                    continue

                pending_order = self.paper_broker.place_pending_limit(
                    signal=sig,
                    candle_open_ms=candle_open_ms,
                    now_utc=ref_utc,
                )
                self.limit_telemetry.record_placed(
                    placed_ts_ms=int(ensure_utc(ref_utc).timestamp() * 1000),
                    asset=pending_order.asset,
                    symbol=pending_order.symbol,
                    strategy_id="swing_v1",
                    variant_id="champion",
                    direction=pending_order.direction.value,
                    limit_price=pending_order.limit_price,
                    stop_loss=pending_order.stop_loss,
                    tp1=pending_order.tp1,
                    bars_ttl=pending_order.bars_remaining,
                )
                pending_placed_count += 1
                current_decisions[asset_name] = (
                    f"{pending_order.direction.value} LİMİT EMRİ KONDU "
                    f"(Limit: {pending_order.limit_price:.4f}, {pending_order.bars_remaining} mum, Skor: {sig.score:.1f})"
                )
                logger.info(
                    "PAPER LİMİT EMRİ | {} {} | Limit={:.4f} SL={:.4f} TP1={:.4f} | Süre={} mum (60 dk)",
                    pending_order.asset,
                    pending_order.direction.value,
                    pending_order.limit_price,
                    pending_order.stop_loss,
                    pending_order.tp1,
                    pending_order.bars_remaining,
                )

                card_html = format_signal_message(
                    signal=decision.signal,
                    plan=decision.position_plan,
                    display_timezone=display_tz,
                    news_assessment=assessment,
                    max_reasons=self.config.settings.telegram.max_reasons_per_message,
                    is_dry_run=self.config.is_dry_run,
                )
                msg_id = self._safe_send_telegram(card_html)
                self.telegram_store.record_sent_signal(
                    signal=decision.signal,
                    telegram_message_id=msg_id,
                    sent_at_utc=ref_utc,
                )
                self._last_signal_time_by_asset_dir.setdefault(asset_name, {})[sig.direction] = (
                    sig.generated_at_utc or ref_utc
                )
                sent_count += 1
            else:
                decision = self.risk_manager.evaluate(
                    signal=sig,
                    profile=profile,
                    portfolio=portfolio,
                    now_utc=ref_utc,
                    macro_events=macro_events,
                    symbol_rules=self.symbol_rules.get(asset_name),
                )
                if not decision.approved or decision.position_plan is None:
                    rej_txt = "; ".join(decision.rejection_reasons)
                    logger.info(
                        "{:<5} | {} sinyali Risk Yöneticisi tarafından reddedildi: {}",
                        asset_name,
                        sig.direction.value,
                        rej_txt,
                    )
                    current_decisions[asset_name] = f"RİSK REDDİ ({rej_txt})"
                    continue

                opened_pos = self.paper_broker.open_position(
                    decision=decision,
                    candle_open_ms=candle_open_ms,
                    now_utc=ref_utc,
                )
                opened_count += 1
                current_decisions[asset_name] = (
                    f"{opened_pos.direction.value} AÇILDI (Giriş: {opened_pos.entry_price:.4f}, Skor: {sig.score:.1f})"
                )
                logger.info(
                    "PAPER AÇILIŞ | {} {} | Giriş={:.4f} SL={:.4f} TP1={:.4f} | "
                    "Miktar={} | Kaldıraç={}x | Risk=${:.2f}",
                    opened_pos.asset,
                    opened_pos.direction.value,
                    opened_pos.entry_price,
                    opened_pos.initial_stop_loss,
                    opened_pos.tp1,
                    opened_pos.initial_quantity,
                    opened_pos.leverage,
                    opened_pos.planned_risk_usd,
                )

                card_html = format_signal_message(
                    signal=decision.signal,
                    plan=decision.position_plan,
                    display_timezone=display_tz,
                    news_assessment=assessment,
                    max_reasons=self.config.settings.telegram.max_reasons_per_message,
                    is_dry_run=self.config.is_dry_run,
                )
                msg_id = self._safe_send_telegram(card_html)
                self.telegram_store.record_sent_signal(
                    signal=decision.signal,
                    telegram_message_id=msg_id,
                    sent_at_utc=ref_utc,
                )
                self._last_signal_time_by_asset_dir.setdefault(asset_name, {})[sig.direction] = (
                    sig.generated_at_utc or ref_utc
                )
                sent_count += 1

        self._last_scan_at = ref_utc
        self._last_scan_decisions = current_decisions

        return CycleSummary(
            run_at_utc=ref_utc,
            kill_switch_active=False,
            closed_positions_count=len(closed_trades),
            opened_positions_count=opened_count,
            signals_sent_count=sent_count,
            evaluated_assets=list(frames_by_asset.keys()),
            daily_summary_sent=daily_sent,
            stale_warnings_count=stale_count,
            pending_limits_placed_count=pending_placed_count,
        )

    def _safe_cycle(self) -> None:
        """Geçici ağ/API hatalarında döngüyü çökertmeden yakalayıp loglar."""
        self.healthcheck.ping_start()
        try:
            summary = self.run_once()
            self.healthcheck.ping_ok(
                f"assets={len(summary.evaluated_assets)} opened={summary.opened_positions_count} sent={summary.signals_sent_count}"
            )
        except Exception as exc:  # noqa: BLE001
            self.healthcheck.ping_fail(str(exc)[:250])
            self._network_offline = True
            logger.exception("Döngü sırasında yakalanan hata (sonraki periyotta devam edilecek): {}", exc)
            if self.config.settings.monitoring.enable_watchdog_alerts:
                safe_err = html.escape(str(exc)[:300])
                self._safe_send_telegram(
                    f"⚠️ <b>QuantSignalBot Watchdog Uyarısı</b>\n"
                    f"Analiz turunda geçici bir hata oluştu, sonraki 15m periyodunda devam edilecek:\n"
                    f"<code>{safe_err}</code>"
                )

    def run_forever(self) -> None:
        """7/24 kesintisiz 15m mum kapanışı + canlı Telegram komut dinleme döngüsü."""
        buffer_sec = self.config.settings.app.candle_close_buffer_seconds
        display_tz = self.config.settings.app.display_timezone

        logger.info("============================================================")
        logger.info("QUANT SIGNAL BOT — H1b PAPER TRADING CANLI DÖNGÜ BAŞLADI (DRY_RUN)")
        logger.info("Durdurmak için Ctrl+C tuşlarına basın.")
        logger.info("============================================================")

        acct = self.paper_store.get_account()
        enabled_assets = [
            name for name, prof in self.config.assets.assets.items() if prof.enabled
        ]
        pt_cfg = self.config.settings.paper_trading
        exec_mode = (
            f"LIMIT MAKER ({pt_cfg.limit_expiry_bars_15m} mum)"
            if pt_cfg.entry_order_type == "limit"
            else "MARKET"
        )
        ema_mode = self.config.strategy.thresholds.macro_ema200_filter.upper()

        self._safe_send_telegram(
            "🟢 <b>QuantSignalBot Başlatıldı (H1b | 7/24 Aktif)</b>\n"
            f"• <b>Mod:</b> {'PAPER TRADING (DRY_RUN)' if self.config.is_dry_run else 'CANLI'} | {exec_mode}\n"
            f"• <b>Makro Filtre:</b> EMA200={ema_mode} | TP2 Kâr Kilidi={'AÇIK' if pt_cfg.move_sl_to_tp1_after_tp2 else 'KAPALI'}\n"
            f"• <b>Aktif Varlıklar:</b> <code>{html.escape(', '.join(enabled_assets))}</code>\n"
            f"• <b>Güncel Sermaye:</b> ${acct.realized_equity_usd:.2f}\n"
            "• <b>Komutlar:</b> <code>/durum</code>, <code>/tara</code>, <code>/pozisyonlar</code>, <code>/rapor</code>"
        )

        try:
            self._safe_cycle()

            while True:
                now = utc_now()
                next_run = compute_next_15m_run_utc(now, buffer_seconds=buffer_sec)
                logger.info(
                    "Sonraki 15m analiz zamanı: {} (TR: {})",
                    next_run.strftime("%H:%M:%S UTC"),
                    format_for_display(next_run, display_tz),
                )

                while True:
                    cur = utc_now()
                    remaining = (next_run - cur).total_seconds()
                    if remaining <= 0:
                        break
                    poll_wait = int(min(5, max(1, remaining)))
                    self.poll_telegram_commands(timeout_seconds=poll_wait)
                    if remaining <= 1.0:
                        time.sleep(0.5)

                self._safe_cycle()
        except KeyboardInterrupt:
            self._safe_send_telegram(
                "🔴 <b>QuantSignalBot Durduruldu</b>\n"
                "Bot terminal üzerinden durduruldu. Yeniden başlatılana kadar yeni sinyal gönderilmeyecek."
            )
            raise