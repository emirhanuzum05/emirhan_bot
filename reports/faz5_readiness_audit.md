# FAZ 5 ? CANLIYA GECIS & RISKMANAGER/COORDINATOR PARITE DENETIM RAPORU
git_sha=edf270b7191a-dirty | strat:37a32f582b7289dc|set:bcb0a696c6a86204|ast:9f37fee9f9c01a8c

## 1. GIT DURUMU (KISA)
```text
M config/strategy.yaml
 M data/experiment_log.jsonl
 M scripts/run_step5_unified_portfolio_backtest.py
 M src/execution/runner.py
 M src/strategy/signal_engine.py
?? claude_audit_pack.md
?? data/faz1_fetch_state.json
?? data/faz3_fetch_state.json
?? reports/audit_raw_dump.md
?? reports/faz0_extra.txt
?? reports/faz0_part1_meta_db.txt
?? reports/faz0_part2_code.txt
?? reports/faz1_multiyear_report.md
?? reports/faz2_funnel_report.md
?? reports/faz3_oos_universe_report.md
?? reports/faz3_universe_prereg.json
?? reports/faz4a1_6criteria_report.md
?? reports/faz4a_candidates_report.md
?? reports/trial_log.csv
?? reports/uni_p2_yearly_profit_analysis.md
?? reports/uni_p3_3engine_comparison.md
?? scripts/audit_faz5_readiness.py
?? scripts/fetch_faz1_multiyear.py
?? scripts/run_faz1_multiyear_validation.py
?? scripts/run_faz2_funnel_and_counterfactual.py
?? scripts/run_faz3_oos_universe.py
?? scripts/run_faz4a1_verify_6criteria.py
?? scripts/run_faz4a_preregistered_candidates.py
?? scripts/select_and_fetch_faz3_universe.py
```

## 2. CONFIG RISK / EXECUTION / UNI_P2 BLOKLARI
### config/settings.yaml (Kok anahtarlar: ['app', 'timeframes', 'risk', 'news', 'telegram', 'paper_trading', 'monitoring', 'safety'])
**risk:**
```yaml
risk_per_trade_pct: 1.0
daily_max_loss_pct: 3.0
max_open_positions: 3
min_risk_reward_ratio: 1.5
max_margin_per_trade_pct: 33.0
maintenance_margin_rate: 0.005
liquidation_safety_multiplier: 2.0
min_liquidation_buffer_pct: 2.0
correlated_crypto_group:
- BTC
- ETH
- SOL
max_same_direction_correlated: 1
news_lock_minutes_before: 30
news_lock_minutes_after: 30
```
**paper_trading:**
```yaml
initial_equity_usd: 1000.0
entry_order_type: limit
limit_expiry_bars_15m: 4
tp1_close_ratio: 0.4
tp2_close_ratio: 0.3
tp3_close_ratio: 0.3
move_sl_to_breakeven_after_tp1: true
move_sl_to_tp1_after_tp2: true
max_holding_bars_15m: 192
taker_fee_rate: 0.0005
maker_fee_rate: 0.0002
slippage_bps: 3.0
```
**monitoring:**
```yaml
daily_summary_hour_utc: 0
daily_summary_minute_utc: 5
stale_data_max_minutes: 45
calendar_cache_ttl_minutes: 60
enable_watchdog_alerts: true
```
### config/strategy.yaml (Kok anahtarlar: ['weights', 'thresholds', 'cooldown', 'indicators', 'structure', 'regime', 'levels', 'scalp', 'funding_oi_crowding_4h', 'swing_symbol_isolation', 'uni_p2_paper_execution'])
**uni_p2_paper_execution:**
```yaml
enabled: true
mean_rev_variant_id: exp_c1_funding_shadow
mean_rev_allowed_assets:
- BTC
mean_rev_risk_pct: 0.75
mean_rev_limit_expiry_bars_15m: 16
require_limit_trade_through: true
limit_trade_through_bps: 1.0
allow_limit_gap_taker_fill: false
```
**cooldown:**
```yaml
same_direction_minutes: 60
signal_validity_minutes: 60
```

## 3. RISK / EXECUTION / MONITORING / DATA MIMARI HARITASI (AST)
### src/risk/
- **correlation.py** (65 satir)
    - def check_correlation_limit()
    - def count_effective_exposures()
- **leverage.py** (187 satir)
    - class LeverageAllocation (0 metot): 
    - class LiquidationCheck (0 metot): 
    - def derive_leverage_from_sizing()
    - def estimate_isolated_liquidation_price()
    - def check_liquidation_safety()
- **limits.py** (122 satir)
    - def is_kill_switch_active()
    - def activate_kill_switch()
    - def deactivate_kill_switch()
    - def check_daily_loss_limit()
    - def check_position_count_limits()
    - def check_signal_quality_limits()
- **manager.py** (287 satir)
    - class RiskManager (2 metot): __init__, evaluate
- **models.py** (219 satir)
    - class SymbolTradingRules (0 metot): 
    - class OpenPosition (0 metot): 
    - class PortfolioState (2 metot): total_daily_pnl_usd, total_daily_pnl_pct
    - class ScheduledMacroEvent (0 metot): 
    - class PositionPlan (0 metot): 
    - class RiskDecision (0 metot): 
- **news_lock.py** (77 satir)
    - def check_news_lock()
- **portfolio_coordinator.py** (411 satir)
    - class CoordinatorConfig (1 metot): from_risk_settings
    - class OpenPositionSnapshot (0 metot): 
    - class PortfolioRiskState (0 metot): 
    - class PortfolioHeatSnapshot (0 metot): 
    - class CoordinationDecision (0 metot): 
    - class RollingCorrelationTracker (3 metot): __init__, last_computed_ms, get_matrix
    - class PortfolioCoordinator (8 metot): __init__, from_risk_settings, _strategy_budget, _pair_correlation, _is_correlated, _effective_ranking_value, compute_heat_snapshot, coordinate
- **position_sizing.py** (137 satir)
    - class RawSizingResult (0 metot): 
    - def validate_stop_geometry()
    - def round_down_to_step()
    - def calculate_risk_based_size()
    - def apply_exchange_quantity_rules()
### src/execution/
- **binance_executor.py** (299 satir)
    - class BinanceExecutionError (0 metot): 
    - class LiveExecutionReceipt (0 metot): 
    - def round_price_to_tick()
    - class BinanceFuturesExecutor (5 metot): __init__, _sanitize, _sign_params, _signed_post, execute_approved_decision
- **market_sync.py** (237 satir)
    - def fetch_closed_klines_df()
    - def _fallback_sqlite_upsert()
    - class LiveMarketSyncer (2 metot): __init__, sync_all_enabled
- **paper_broker.py** (1084 satir)
    - class PaperBroker (10 metot): __init__, configure_limit_execution, get_portfolio_state, place_pending_limit, open_position, process_pending_limits, _close_partial, _finalize_closed_trade, update_open_positions, get_performance_summary
- **runner.py** (2213 satir)
    - class CycleSummary (0 metot): 
    - def compute_next_15m_run_utc()
    - class PaperTradingRunner (17 metot): __init__, _can_send_telegram, _safe_send_telegram, poll_telegram_commands, _get_process_ram_mb, _run_daily_golden_check, _compute_poisson_check, build_pulse_card_html, _load_swing_allowed_assets, _load_uni_p2_paper_cfg, _route_uni_p2_intent_to_paper_broker, _evaluate_challengers_shadow, build_shadow_report_html, _run_watchdog_and_daily_report, run_once, _safe_cycle, run_forever
- **store.py** (1259 satir)
    - class PaperAccountState (0 metot): 
    - class PaperPendingLimitRecord (0 metot): 
    - class PaperPositionRecord (3 metot): current_margin_usd, unrealized_pnl, to_open_position
    - class PaperClosedTradeRecord (0 metot): 
    - class PaperTradingStore (15 metot): __init__, _connection, _init_schema, _ensure_account_initialized, reset_account, get_account, save_account, upsert_pending_limit, delete_pending_limit, get_pending_limits, upsert_position, delete_position, get_open_positions, insert_closed_trade, get_closed_trades
### src/monitoring/
- **watchdog.py** (116 satir)
    - class BotWatchdog (5 metot): __init__, check_data_freshness, should_send_daily_summary, mark_daily_summary_sent, build_daily_summary_html
### src/data/
- **binance_client.py** (576 satir)
    - class SymbolMetadata (0 metot): 
    - class BookTicker (0 metot): 
    - class BinanceFuturesClient (19 metot): __init__, __enter__, __exit__, close, _sleep, _request, get_server_time_ms, check_clock_drift_ms, get_exchange_info, parse_symbol_metadata, find_symbols_by_keywords, get_book_ticker, get_max_leverage_bracket, get_oldest_candle_utc, get_klines_batch, fetch_ohlcv_paginated, get_funding_rate_history, get_open_interest_history ...
- **data_hub.py** (162 satir)
    - class HubStats (0 metot): 
    - class DataHub (11 metot): __init__, put_ohlcv, put_funding, put_derivatives, _load_ohlcv_raw, get_closed, get_latest_closed_row, get_funding, get_derivatives, clear, stats
- **data_quality.py** (192 satir)
    - class GapInfo (0 metot): 
    - class OutlierInfo (0 metot): 
    - class DataQualityReport (2 metot): is_clean, summary
    - def analyze_ohlcv_quality()
- **session_calendar.py** (220 satir)
    - class SessionAssessment (0 metot): 
    - def _ensure_utc()
    - def resolve_session_profile()
    - def _last_n_business_days()
    - def is_brent_rollover_window()
    - def get_session_state()
    - def evaluate_session_and_freshness()
- **storage.py** (338 satir)
    - class MarketDataStorage (11 metot): __init__, _connection, _init_schema, upsert_ohlcv, load_ohlcv, get_latest_open_time_ms, upsert_funding_rates, get_latest_funding_time_ms, load_funding_rates, upsert_derivatives_metrics, load_derivatives_metrics

## 4. RUNNER.PY ICINDE RISKMANAGER / COORDINATOR / BROKER CAGRI AKISI
```text
  L 637: 1. Çift kilitli DRY_RUN kontrolü: PaperTradingRunner gerçek borsa emri GÖNDERMEZ.
  L 638: 2. KILL_SWITCH dosyası veya Telegram /kill aktifse yeni işlem açılmaz.
  L 659: from src.execution.paper_broker import PaperBroker
  L 666: from src.risk.limits import is_kill_switch_active
  L 705: from src.risk.portfolio_coordinator import (
  L 707: PortfolioCoordinator,
  L 732: kill_switch_active: bool
  L 754: """Veri güncelleme, haber/Gemini, sinyal, risk, paper broker, watchdog ve Telegram yöneticisi."""
  L 767: if not config.is_dry_run:
  L 769: "GÜVENLİK ENGELİ: PaperTradingRunner yalnızca DRY_RUN=true modunda çalışır!"
  L 790: self.kill_switch_path = self.project_root / config.settings.safety.kill_switch_file
  L 803: self.paper_broker = PaperBroker(
  L 847: self.risk_manager = RiskManager(
  L 850: kill_switch_path=self.kill_switch_path,
  L 870: self.portfolio_coordinator = PortfolioCoordinator.from_risk_settings(
  L 879: self.uni_p2_paper_cfg: dict[str, Any] = self._load_uni_p2_paper_cfg()
  L 880: if bool(self.uni_p2_paper_cfg.get("enabled", False)):
  L 881: self.paper_broker.configure_limit_execution(
  L 882: require_trade_through=bool(self.uni_p2_paper_cfg.get("require_limit_trade_through", True)),
  L 883: trade_through_bps=float(self.uni_p2_paper_cfg.get("limit_trade_through_bps", 1.0)),
  L 884: allow_gap_taker_fill=bool(self.uni_p2_paper_cfg.get("allow_limit_gap_taker_fill", False)),
  L 922: kill_switch_path=self.kill_switch_path,
  L 923: portfolio_provider=lambda: self.paper_broker.get_portfolio_state(),
  L 926: paper_report_provider=lambda: self.paper_broker.get_performance_summary(),
  L1029: ks_active, _ = is_kill_switch_active(self.kill_switch_path)
  L1038: kill_switch_active=ks_active,
  L1061: def _load_uni_p2_paper_cfg(self) -> dict[str, Any]:
  L1075: sec = raw.get("uni_p2_paper_execution") or {}
  L1079: logger.debug("uni_p2_paper_execution okunamadi: {}", exc)
  L1082: def _route_uni_p2_intent_to_paper_broker(
  L1089: """UNI_P2 aktifse (ve yalnizca DRY_RUN=true iken) EXP-C1 niyetini PaperBroker limit emrine cevirir."""
  L1090: if not bool(self.uni_p2_paper_cfg.get("enabled", False)):
  L1092: if ks_active or not self.config.is_dry_run:
  L1094: target_variant = str(self.uni_p2_paper_cfg.get("mean_rev_variant_id", "exp_c1_funding_shadow"))
  L1097: allowed_mr = self.uni_p2_paper_cfg.get("mean_rev_allowed_assets")
  L1120: risk_pct = float(self.uni_p2_paper_cfg.get("mean_rev_risk_pct", 0.75))
  L1121: expiry_bars = int(self.uni_p2_paper_cfg.get("mean_rev_limit_expiry_bars_15m", 16))
  L1176: pending = self.paper_broker.place_pending_limit(
  L1215: """Kayitli challenger stratejileri (orn. mean_rev_4h_v1) DataHub + Coordinator uzerinden golge modda yurutur."""
  L1280: logger.debug("Challenger coordinator acik pozisyon ozeti atlandi: {}", pos_exc)
  L1305: logger.debug("Challenger coordinator bekleyen limit ozeti atlandi: {}", pend_exc)
  L1325: logger.debug("Challenger coordinator DD ozeti atlandi: {}", dd_exc)
  L1333: kill_switch_active=ks_active,
  L1336: heat_snap = self.portfolio_coordinator.compute_heat_snapshot(risk_state)
  L1354: self.portfolio_coordinator.coordinate(
  L1385: self._route_uni_p2_intent_to_paper_broker(intent=it, ref_utc=ref_utc, ks_active=ks_active)
  L1479: kill_switch_active: bool,
  L1513: perf = self.paper_broker.get_performance_summary(now_utc=ref_utc)
  L1521: kill_switch_active=kill_switch_active,
  L1632: ks_active, ks_reason = is_kill_switch_active(self.kill_switch_path)
  L1639: filled_positions = self.paper_broker.process_pending_limits(
  L1642: risk_manager=self.risk_manager,
  L1677: _gap_cancelled = getattr(self.paper_broker, "last_cancelled_gap_assets", set())
  L1684: closed_trades = self.paper_broker.update_open_positions(
  L1731: kill_switch_active=ks_active,
  L1739: a: "KILL_SWITCH AKTİF (Tarama durduruldu)" for a in frames_by_asset
  L1743: kill_switch_active=True,
  L1968: portfolio = self.paper_broker.get_portfolio_state(now_utc=ref_utc)
  L1989: decision = self.risk_manager.evaluate(
  L2008: pending_order = self.paper_broker.place_pending_limit(
```

## 5. FAZ 5 KRITIK DAYANIKLILIK MEKANIZMALARI TARAMASI (src/)
### A_PARTIAL_FILL (Eslesen dosya: 1)
  - src/execution/binance_executor.py
      L49: executed_qty: float
      L226: exec_qty = float(entry_res.get("executedQty") or plan.quantity)
      L294: executed_qty=exec_qty,
### B_SL_TP_RECONCILIATION (Eslesen dosya: 1)
  - src/execution/binance_executor.py
      L8: borsanın kendi sunucusuna STOP_MARKET ve kademeli TAKE_PROFIT_MARKET (reduceOnly)
      L236: "type": "STOP_MARKET",
      L270: "type": "TAKE_PROFIT_MARKET",
      L273: "reduceOnly": "true",
### C_LIVE_ORDER_CLIENT (Eslesen dosya: 1)
  - src/execution/binance_executor.py
      L217: "/fapi/v1/order",
      L232: "/fapi/v1/order",
      L266: "/fapi/v1/order",
### D_WEBSOCKET_RECOVERY (Eslesen dosya: 0)
  - [YOK] Aktif kaynak kodda eslesme bulunamadi.
### E_RESTART_STATE_RECOVERY (Eslesen dosya: 28)
  - src/app/main.py
      L111: config.settings.risk.max_open_positions,
  - src/backtest/engine.py
      L1130: open_positions_count: int
      L1549: open_positions=[p.to_open_position() for p in active_positions.values()],
      L1925: open_positions_count=len(active_positions),
      L2005: open_positions_count=0,
  - src/backtest/validation.py
      L65: recovery_factor: float
      L224: recovery_factor = (
      L285: recovery_factor=recovery_factor,
      L574: f"  Profit Factor        : {_fmt_pf(metrics.profit_factor)} | Recovery Factor: {_fmt_rf(metrics.recovery_facto
  - src/backtest/walk_forward.py
      L582: open_positions_count=pt.open_positions_count,
  - src/core/config.py
      L41: max_open_positions: int = Field(ge=1, le=10)
  - src/data/__init__.py
      L1: """Veri katmanı: Binance Futures istemcisi, SQLite önbelleği ve veri kalitesi."""
  - src/data/storage.py
      L1: """SQLite tabanlı yerel piyasa verisi önbelleği ve artımlı güncelleme modülü.
      L3: Neden SQLite?
      L11: import sqlite3
      L23: """OHLCV mumları, funding rate ve türev metriklerini SQLite içinde saklar."""
  - src/execution/market_sync.py
      L1: """Canlı döngüde Binance USD-M Futures son kapanmış mumlarını çekip SQLite'a yazan senkronizasyon modülü.
      L6: - Hem MarketDataStorage.upsert_ohlcv hem de doğrudan SQLite tablo yazımıyla tam uyumludur.
      L11: import sqlite3
      L115: def _fallback_sqlite_upsert(
### F_KILL_SWITCH_AND_DRY_RUN (Eslesen dosya: 12)
  - src/app/main.py
      L73: if config.is_dry_run:
      L74: logger.info("Çalışma Modu: DRY_RUN=True (Gerçek emir gönderimi KAPALI)")
      L76: logger.warning("Çalışma Modu: DRY_RUN=False (DİKKAT: Canlı emir izni açık!)")
      L79: kill_switch_path = _resolve_project_path(config.settings.safety.kill_switch_file)
  - src/backtest/engine.py
      L1430: kill_switch_path="__backtest_unused_kill_switch__",
  - src/core/config.py
      L24: dry_run: bool = True
      L106: kill_switch_file: str = "data/KILL_SWITCH"
      L322: dry_run: bool = True
      L341: def is_dry_run(self) -> bool:
  - src/execution/binance_executor.py
      L4: 1. DRY_RUN = true olduğu sürece bu sınıf başlatılamaz ve emir gönderemez.
      L6: 3. Her emirden önce KILL_SWITCH dosyası kontrol edilir.
      L28: from src.risk.limits import is_kill_switch_active
      L74: kill_switch_path: Path | str,
  - src/execution/runner.py
      L637: 1. Çift kilitli DRY_RUN kontrolü: PaperTradingRunner gerçek borsa emri GÖNDERMEZ.
      L638: 2. KILL_SWITCH dosyası veya Telegram /kill aktifse yeni işlem açılmaz.
      L666: from src.risk.limits import is_kill_switch_active
      L732: kill_switch_active: bool
  - src/monitoring/watchdog.py
      L88: kill_switch_active: bool,
      L95: ks_txt = "🚨 AKTİF" if kill_switch_active else "✅ PASİF"
  - src/observability/pulse.py
      L249: kill_switch_active: bool = False,
      L260: f"• Kill Switch: {'\U0001f534 AKT\u0130F' if kill_switch_active else '\U0001f7e2 KAPALI'} | Obs DB: {metrics.g
  - src/risk/limits.py
      L13: def is_kill_switch_active(
      L14: kill_switch_path: Path | str,
      L21: path = Path(kill_switch_path)
      L31: def activate_kill_switch(
