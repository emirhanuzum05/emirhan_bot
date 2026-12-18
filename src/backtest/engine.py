# """Çoklu varlıklı, kronolojik ve look-ahead bias'sız portföy backtest motoru.

# Tasarım ilkeleri:
# 1. 'market' modunda t kapanışında üretilen sinyal t+1 açılışında (open + slippage) yürütülür.
#    'limit' modunda ise sinyal giriş bölgesinin geri çekilme kenarına (Maker) limit emri konur;
#    fiyat geçerlilik süresi içinde gerçekten o seviyeye değerse sıfır slippage + Maker (%0.02)
#    komisyonla dolar, değmezse emir iptal olur.
# 2. RiskManager (günlük %3 kayıp, max 3 pozisyon, BTC/ETH/SOL korelasyon kilidi,
#    kaldıraç sınırı, likidasyon güvenliği, borsa adım kuralları) simülasyon içinde
#    birebir çalışır.
# 3. Aynı 15m mumda hem Stop-Loss hem TP görülürse muhafazakâr kural gereği
#    ÖNCE Stop-Loss tetiklenir. Limit dolum mumunda da SL kontrol edilir ama aynı mumda TP sayılmaz.
# 4. Komisyon, slippage ve 8 saatlik UTC funding maliyetleri gerçekçi biçimde işlenir.
# """

# from __future__ import annotations

# from dataclasses import dataclass, field, replace
# from datetime import date, datetime
# from typing import Literal

# import numpy as np
# import pandas as pd

# from src.backtest.costs import (
#     CostModelConfig,
#     apply_slippage,
#     calculate_commission,
#     calculate_funding_cost,
#     funding_timestamps_crossed,
# )
# from src.core.config import AssetProfile, RiskSettings, SafetySettings, StrategyConfig
# from src.core.time_utils import ms_to_utc
# from src.risk.manager import RiskManager
# from src.risk.models import OpenPosition, PortfolioState, SymbolTradingRules
# from src.strategy.models import SignalDirection, TradeSignal
# from src.strategy.mtf import get_latest_closed_row_pos
# from src.strategy.signal_engine import SignalEngine

# # Faz 1 check_symbols.py ile doğrulanmış varsayılan Binance Futures kontrat kuralları
# DEFAULT_SYMBOL_RULES: dict[str, SymbolTradingRules] = {
#     "BTC": SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=50.0),
#     "ETH": SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=20.0),
#     "SOL": SymbolTradingRules(step_size=0.01, min_qty=0.01, min_notional=5.0),
#     "GOLD": SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=5.0),
#     "BRENT": SymbolTradingRules(step_size=0.01, min_qty=0.01, min_notional=5.0),
# }


# @dataclass(frozen=True)
# class BacktestConfig:
#     """Backtest yürütme ve kademeli kâr alma ayarları."""

#     initial_equity_usd: float = 1000.0
#     tp1_close_ratio: float = 0.40
#     tp2_close_ratio: float = 0.30
#     tp3_close_ratio: float = 0.30
#     move_sl_to_breakeven_after_tp1: bool = True
#     move_sl_to_tp1_after_tp2: bool = False
#     breakeven_fee_buffer_pct: float = 0.0
#     time_exit_only_before_tp1: bool = False
#     trailing_atr_mult_after_tp1: float = 0.0
#     # Giriş emir türü: 'market' (t+1 open taker) veya 'limit' (geri çekilme maker)
#     entry_order_type: Literal["market", "limit"] = "market"
#     limit_expiry_bars_15m: int = 4
#     # 192 adet 15m mumu = 48 saat maksimum pozisyon taşıma süresi (0 = sınırsız)
#     max_holding_bars_15m: int = 192
#     # EMA200 ısınma dönemi için 15m başlangıç minimum mum sayısı
#     warmup_bars_15m: int = 210
#     costs: CostModelConfig = field(default_factory=CostModelConfig)


# @dataclass(frozen=True)
# class CompletedTrade:
#     """Kapanmış tek bir işlemin tüm muhasebe ve analiz kayıtları."""

#     asset: str
#     symbol: str
#     direction: SignalDirection
#     entry_time_utc: datetime
#     exit_time_utc: datetime
#     ideal_entry_price: float
#     entry_price: float
#     avg_exit_price: float
#     initial_stop_loss: float
#     quantity: float
#     notional_usd: float
#     leverage: int
#     planned_risk_usd: float
#     gross_pnl_usd: float
#     commission_usd: float
#     slippage_usd: float
#     funding_usd: float
#     net_pnl_usd: float
#     r_multiple: float
#     exit_reason: str
#     tp1_hit: bool
#     tp2_hit: bool
#     tp3_hit: bool
#     bars_held: int
#     signal_score: float
#     mtf_alignment_level: str
#     entry_regime_1h: str


# @dataclass(frozen=True)
# class EquityPoint:
#     """Belirli bir 15m kapanış anındaki portföy sermaye ve düşüş (drawdown) kaydı."""

#     timestamp_utc: datetime
#     equity_usd: float
#     realized_equity_usd: float
#     unrealized_pnl_usd: float
#     open_positions_count: int
#     drawdown_pct: float


# @dataclass(frozen=True)
# class BacktestResult:
#     """Backtest koşusunun ham çıktı paketi (metrik ve rapor modüllerine girdi olur)."""

#     trades: list[CompletedTrade]
#     equity_curve: list[EquityPoint]
#     initial_equity_usd: float
#     final_equity_usd: float
#     start_utc: datetime | None
#     end_utc: datetime | None
#     signals_generated: int
#     signals_approved: int
#     signals_rejected_by_risk: int
#     signals_skipped_gap: int
#     rejection_counts: dict[str, int]
#     bias_audit_notes: list[str]


# @dataclass
# class _AssetCache:
#     """Simülasyon sırasında hızlı erişim için varlık zaman dilimi önbelleği."""

#     asset: str
#     profile: AssetProfile
#     df_1d: pd.DataFrame
#     df_4h: pd.DataFrame
#     df_1h: pd.DataFrame
#     df_15m: pd.DataFrame
#     close_1d: np.ndarray
#     close_4h: np.ndarray
#     close_1h: np.ndarray
#     open_15m_to_pos: dict[int, int]
#     funding_map_ms: dict[int, float]


# @dataclass
# class _PendingLimitOrder:
#     """Geri çekilme bekleyen Maker limit giriş emri."""

#     signal: TradeSignal
#     limit_price: float
#     bars_remaining: int


# @dataclass
# class _ActivePosition:
#     """Simülasyon boyunca izlenen açık pozisyon durumu."""

#     asset: str
#     symbol: str
#     asset_class: str
#     direction: SignalDirection
#     entry_time_utc: datetime
#     entry_bar_open_ms: int
#     last_bar_open_ms: int
#     ideal_entry_price: float
#     entry_price: float
#     initial_stop_loss: float
#     current_stop_loss: float
#     tp1: float
#     tp2: float
#     tp3: float
#     initial_quantity: float
#     remaining_quantity: float
#     leverage: int
#     initial_margin_usd: float
#     planned_risk_usd: float
#     signal_score: float
#     mtf_alignment_level: str
#     entry_regime_1h: str
#     last_mark_price: float
#     entered_via_limit: bool = False
#     total_commission_usd: float = 0.0
#     total_slippage_usd: float = 0.0
#     total_funding_usd: float = 0.0
#     realized_ideal_gross_pnl: float = 0.0
#     weighted_exit_price_sum: float = 0.0
#     closed_quantity_sum: float = 0.0
#     tp1_hit: bool = False
#     tp2_hit: bool = False
#     tp3_hit: bool = False
#     bars_held: int = 0

#     @property
#     def current_margin_usd(self) -> float:
#         if self.initial_quantity <= 0.0:
#             return 0.0
#         return self.initial_margin_usd * (self.remaining_quantity / self.initial_quantity)

#     def unrealized_pnl(self) -> float:
#         if self.remaining_quantity <= 0.0:
#             return 0.0
#         if self.direction == SignalDirection.LONG:
#             return (self.last_mark_price - self.entry_price) * self.remaining_quantity
#         return (self.entry_price - self.last_mark_price) * self.remaining_quantity

#     def to_open_position(self) -> OpenPosition:
#         return OpenPosition(
#             asset=self.asset,
#             symbol=self.symbol,
#             direction=self.direction,
#             entry_price=self.entry_price,
#             stop_loss=self.current_stop_loss,
#             quantity=self.remaining_quantity,
#             notional_usd=self.remaining_quantity * self.entry_price,
#             margin_usd=self.current_margin_usd,
#             leverage=self.leverage,
#             risk_usd=abs(self.entry_price - self.current_stop_loss) * self.remaining_quantity,
#             opened_at_utc=self.entry_time_utc,
#         )


# def _build_funding_lookup(funding_df: pd.DataFrame | None) -> dict[int, float]:
#     """Funding DataFrame'ini 8 saatlik UTC sınır milisaniye sözlüğüne çevirir."""
#     if funding_df is None or funding_df.empty:
#         return {}
#     if "funding_time_ms" not in funding_df.columns or "funding_rate" not in funding_df.columns:
#         return {}

#     mapping: dict[int, float] = {}
#     hour_ms = 3_600_000
#     for row in funding_df.itertuples(index=False):
#         ts_ms = int(row.funding_time_ms)
#         rate = float(row.funding_rate)
#         mapping[ts_ms] = rate
#         snapped = int(round(ts_ms / hour_ms) * hour_ms)
#         mapping[snapped] = rate
#     return mapping


# def _lookup_funding_rate(
#     cache: _AssetCache,
#     boundary_ms: int,
#     costs: CostModelConfig,
# ) -> float:
#     """Belirli bir 8 saatlik UTC sınırı için gerçek funding oranını veya muhafazakâr yedeği döndürür."""
#     if boundary_ms in cache.funding_map_ms:
#         return cache.funding_map_ms[boundary_ms]
#     if cache.profile.asset_class == "crypto":
#         return costs.default_crypto_funding_8h
#     return costs.default_commodity_funding_8h


# def _categorize_rejection(reason: str) -> str:
#     """Ret gerekçelerini özet rapor için okunaklı kategorilere ayırır."""
#     low = reason.lower()
#     if "korelasyon" in low:
#         return "Korelasyon Kilidi (BTC/ETH/SOL)"
#     if "günlük maksimum kayıp" in low:
#         return "Günlük -%3 Kayıp Limiti"
#     if "maksimum açık pozisyon" in low:
#         return "Maksimum Açık Pozisyon (3)"
#     if "halihazırda açık" in low:
#         return "Aynı Varlıkta Açık Pozisyon"
#     if "risk/ödül" in low:
#         return "Minimum R:R Altı"
#     if "teminat" in low:
#         return "Yetersiz Serbest Teminat"
#     if "likidasyon" in low:
#         return "Likidasyon Güvenliği"
#     if "step_size" in low or "minnotional" in low or "minimum miktar" in low:
#         return "Borsa Min Miktar/Notional"
#     if "haber kilidi" in low:
#         return "Haber Kilidi"
#     return "Diğer Risk Reddi"


# class BacktestEngine:
#     """Çoklu varlık üzerinde portföy düzeyinde maliyetli backtest çalıştıran ana motor."""

#     def __init__(
#         self,
#         strategy_cfg: StrategyConfig,
#         risk_cfg: RiskSettings,
#         safety_cfg: SafetySettings,
#         backtest_cfg: BacktestConfig | None = None,
#         symbol_rules: dict[str, SymbolTradingRules] | None = None,
#     ) -> None:
#         self.strategy_cfg = strategy_cfg
#         self.risk_cfg = risk_cfg
#         self.safety_cfg = safety_cfg
#         self.cfg = backtest_cfg or BacktestConfig()
#         self.symbol_rules = (
#             DEFAULT_SYMBOL_RULES if symbol_rules is None else symbol_rules
#         )

#     def _close_partial(
#         self,
#         pos: _ActivePosition,
#         close_qty: float,
#         ideal_exit_price: float,
#         is_limit_order: bool,
#     ) -> float:
#         """Pozisyonun bir kısmını kapatır ve gerçekleşen nakit PnL değişimini (komisyon dahil) döndürür."""
#         qty = min(close_qty, pos.remaining_quantity)
#         if qty <= 0.0:
#             return 0.0

#         costs = self.cfg.costs
#         if is_limit_order and costs.use_maker_for_tp:
#             exec_exit = float(ideal_exit_price)
#             fee_rate = costs.maker_fee_rate
#         else:
#             exec_exit = apply_slippage(
#                 price=ideal_exit_price,
#                 direction=pos.direction,
#                 is_entry=False,
#                 slippage_bps=costs.slippage_bps,
#             )
#             fee_rate = costs.taker_fee_rate

#         exit_slip_usd = abs(ideal_exit_price - exec_exit) * qty
#         exit_comm_usd = calculate_commission(exec_exit * qty, fee_rate)

#         if pos.direction == SignalDirection.LONG:
#             ideal_gross = (ideal_exit_price - pos.ideal_entry_price) * qty
#             exec_pnl = (exec_exit - pos.entry_price) * qty
#         else:
#             ideal_gross = (pos.ideal_entry_price - ideal_exit_price) * qty
#             exec_pnl = (pos.entry_price - exec_exit) * qty

#         pos.realized_ideal_gross_pnl += ideal_gross
#         pos.total_slippage_usd += exit_slip_usd
#         pos.total_commission_usd += exit_comm_usd
#         pos.weighted_exit_price_sum += exec_exit * qty
#         pos.closed_quantity_sum += qty
#         pos.remaining_quantity = max(0.0, pos.remaining_quantity - qty)

#         return exec_pnl - exit_comm_usd

#     def _finalize_trade(
#         self,
#         pos: _ActivePosition,
#         exit_time_utc: datetime,
#         exit_reason: str,
#     ) -> CompletedTrade:
#         """Tamamen kapanmış pozisyonu değişmez CompletedTrade kaydına dönüştürür."""
#         avg_exit = (
#             pos.weighted_exit_price_sum / pos.closed_quantity_sum
#             if pos.closed_quantity_sum > 0.0
#             else pos.entry_price
#         )
#         net_pnl = (
#             pos.realized_ideal_gross_pnl
#             - pos.total_slippage_usd
#             - pos.total_commission_usd
#             - pos.total_funding_usd
#         )
#         r_mult = net_pnl / pos.planned_risk_usd if pos.planned_risk_usd > 0.0 else 0.0

#         return CompletedTrade(
#             asset=pos.asset,
#             symbol=pos.symbol,
#             direction=pos.direction,
#             entry_time_utc=pos.entry_time_utc,
#             exit_time_utc=exit_time_utc,
#             ideal_entry_price=pos.ideal_entry_price,
#             entry_price=pos.entry_price,
#             avg_exit_price=avg_exit,
#             initial_stop_loss=pos.initial_stop_loss,
#             quantity=pos.initial_quantity,
#             notional_usd=pos.initial_quantity * pos.entry_price,
#             leverage=pos.leverage,
#             planned_risk_usd=pos.planned_risk_usd,
#             gross_pnl_usd=pos.realized_ideal_gross_pnl,
#             commission_usd=pos.total_commission_usd,
#             slippage_usd=pos.total_slippage_usd,
#             funding_usd=pos.total_funding_usd,
#             net_pnl_usd=net_pnl,
#             r_multiple=r_mult,
#             exit_reason=exit_reason,
#             tp1_hit=pos.tp1_hit,
#             tp2_hit=pos.tp2_hit,
#             tp3_hit=pos.tp3_hit,
#             bars_held=pos.bars_held,
#             signal_score=pos.signal_score,
#             mtf_alignment_level=pos.mtf_alignment_level,
#             entry_regime_1h=pos.entry_regime_1h,
#         )

#     def run(
#         self,
#         assets_frames: dict[str, dict[str, pd.DataFrame]],
#         asset_profiles: dict[str, AssetProfile],
#         funding_by_asset: dict[str, pd.DataFrame] | None = None,
#         start_time_ms: int | None = None,
#         end_time_ms: int | None = None,
#     ) -> BacktestResult:
#         """Hazırlanmış çoklu varlık verisi üzerinde tam portföy backtestini çalıştırır."""
#         signal_engine = SignalEngine(
#             strategy_cfg=self.strategy_cfg,
#             risk_cfg=self.risk_cfg,
#         )
#         risk_manager = RiskManager(
#             risk_cfg=self.risk_cfg,
#             safety_cfg=self.safety_cfg,
#             kill_switch_path="__backtest_unused_kill_switch__",
#         )

#         # 1. Varlık önbelleklerini ve ortak 15m zaman çizelgesini kur
#         caches: dict[str, _AssetCache] = {}
#         timeline_set: set[int] = set()
#         funding_map_input = funding_by_asset or {}

#         for asset, frames in assets_frames.items():
#             profile = asset_profiles[asset]
#             df_15m = frames["15m"]
#             if len(df_15m) <= self.cfg.warmup_bars_15m:
#                 continue

#             open_arr = df_15m["open_time_ms"].to_numpy(dtype=np.int64)
#             open_to_pos = {int(ts): idx for idx, ts in enumerate(open_arr)}

#             caches[asset] = _AssetCache(
#                 asset=asset,
#                 profile=profile,
#                 df_1d=frames["1d"],
#                 df_4h=frames["4h"],
#                 df_1h=frames["1h"],
#                 df_15m=df_15m,
#                 close_1d=frames["1d"]["close_time_ms"].to_numpy(dtype=np.int64),
#                 close_4h=frames["4h"]["close_time_ms"].to_numpy(dtype=np.int64),
#                 close_1h=frames["1h"]["close_time_ms"].to_numpy(dtype=np.int64),
#                 open_15m_to_pos=open_to_pos,
#                 funding_map_ms=_build_funding_lookup(funding_map_input.get(asset)),
#             )

#             for ts in open_arr[self.cfg.warmup_bars_15m :]:
#                 ts_int = int(ts)
#                 if start_time_ms is not None and ts_int < start_time_ms:
#                     continue
#                 if end_time_ms is not None and ts_int > end_time_ms:
#                     continue
#                 timeline_set.add(ts_int)

#         timeline = sorted(timeline_set)
#         if not timeline:
#             return BacktestResult(
#                 trades=[],
#                 equity_curve=[],
#                 initial_equity_usd=self.cfg.initial_equity_usd,
#                 final_equity_usd=self.cfg.initial_equity_usd,
#                 start_utc=None,
#                 end_utc=None,
#                 signals_generated=0,
#                 signals_approved=0,
#                 signals_rejected_by_risk=0,
#                 signals_skipped_gap=0,
#                 rejection_counts={},
#                 bias_audit_notes=["Belirtilen aralıkta taranabilir mum bulunamadı."],
#             )

#         # 2. Simülasyon portföy durumu
#         realized_equity = float(self.cfg.initial_equity_usd)
#         peak_equity = realized_equity
#         daily_realized_pnl = 0.0
#         current_utc_day: date | None = None

#         active_positions: dict[str, _ActivePosition] = {}
#         pending_signals: list[TradeSignal] = []
#         pending_limits: dict[str, _PendingLimitOrder] = {}
#         last_signal_times: dict[str, dict[SignalDirection, datetime]] = {
#             asset: {} for asset in caches
#         }

#         completed_trades: list[CompletedTrade] = []
#         equity_curve: list[EquityPoint] = []
#         rejection_counts: dict[str, int] = {}
#         signals_generated = 0
#         signals_approved = 0
#         signals_rejected_by_risk = 0
#         signals_skipped_gap = 0
#         use_limit_entry = self.cfg.entry_order_type == "limit"

#         def _try_open_position(
#             sig: TradeSignal,
#             cache: _AssetCache,
#             ideal_entry: float,
#             exec_entry: float,
#             fee_rate: float,
#             is_limit_fill: bool,
#             bar_open_utc: datetime,
#             ts_ms: int,
#         ) -> None:
#             nonlocal realized_equity, daily_realized_pnl
#             nonlocal signals_approved, signals_rejected_by_risk, signals_skipped_gap

#             assert sig.stop_loss is not None and sig.tp1 is not None
#             assert sig.tp2 is not None and sig.tp3 is not None
#             is_long = sig.direction == SignalDirection.LONG
#             if is_long and (exec_entry <= sig.stop_loss or exec_entry >= sig.tp1):
#                 signals_skipped_gap += 1
#                 return
#             if (not is_long) and (exec_entry >= sig.stop_loss or exec_entry <= sig.tp1):
#                 signals_skipped_gap += 1
#                 return

#             actual_stop_dist = abs(exec_entry - sig.stop_loss)
#             actual_stop_pct = (actual_stop_dist / exec_entry) * 100.0
#             actual_rr_tp1 = abs(sig.tp1 - exec_entry) / actual_stop_dist

#             adjusted_sig = replace(
#                 sig,
#                 entry_price=exec_entry,
#                 stop_distance_pct=actual_stop_pct,
#                 rr_tp1=actual_rr_tp1,
#             )

#             total_unreal = sum(p.unrealized_pnl() for p in active_positions.values())
#             used_margin = sum(p.current_margin_usd for p in active_positions.values())
#             portfolio = PortfolioState(
#                 equity_usd=max(0.0, realized_equity + total_unreal),
#                 free_margin_usd=max(0.0, realized_equity - used_margin),
#                 daily_realized_pnl_usd=daily_realized_pnl,
#                 daily_unrealized_pnl_usd=total_unreal,
#                 open_positions=[p.to_open_position() for p in active_positions.values()],
#             )

#             decision = risk_manager.evaluate(
#                 signal=adjusted_sig,
#                 profile=cache.profile,
#                 portfolio=portfolio,
#                 now_utc=bar_open_utc,
#                 symbol_rules=self.symbol_rules.get(sig.asset),
#             )

#             if not decision.approved or decision.position_plan is None:
#                 signals_rejected_by_risk += 1
#                 key = (
#                     _categorize_rejection(decision.rejection_reasons[0])
#                     if decision.rejection_reasons
#                     else "Diğer Risk Reddi"
#                 )
#                 rejection_counts[key] = rejection_counts.get(key, 0) + 1
#                 return

#             plan = decision.position_plan
#             entry_comm = calculate_commission(plan.notional_usd, fee_rate)
#             entry_slip = abs(exec_entry - ideal_entry) * plan.quantity

#             realized_equity -= entry_comm
#             daily_realized_pnl -= entry_comm
#             signals_approved += 1

#             active_positions[sig.asset] = _ActivePosition(
#                 asset=sig.asset,
#                 symbol=sig.symbol,
#                 asset_class=sig.asset_class,
#                 direction=sig.direction,
#                 entry_time_utc=bar_open_utc,
#                 entry_bar_open_ms=ts_ms,
#                 last_bar_open_ms=ts_ms,
#                 ideal_entry_price=ideal_entry,
#                 entry_price=exec_entry,
#                 initial_stop_loss=sig.stop_loss,
#                 current_stop_loss=sig.stop_loss,
#                 tp1=sig.tp1,
#                 tp2=sig.tp2,
#                 tp3=sig.tp3,
#                 initial_quantity=plan.quantity,
#                 remaining_quantity=plan.quantity,
#                 leverage=plan.leverage,
#                 initial_margin_usd=plan.margin_usd,
#                 planned_risk_usd=plan.actual_risk_usd,
#                 signal_score=sig.score,
#                 mtf_alignment_level=sig.mtf_alignment.alignment_level,
#                 entry_regime_1h=sig.mtf_alignment.setup_1h_regime,
#                 last_mark_price=exec_entry,
#                 entered_via_limit=is_limit_fill,
#                 total_commission_usd=entry_comm,
#                 total_slippage_usd=entry_slip,
#             )

#         for ts_ms in timeline:
#             bar_open_utc = ms_to_utc(ts_ms)
#             bar_day = bar_open_utc.date()

#             if current_utc_day is None or bar_day != current_utc_day:
#                 current_utc_day = bar_day
#                 daily_realized_pnl = 0.0

#             # ------------------------------------------------------------------
#             # ADIM A: Bekleyen piyasa (t+1 open) veya geri çekilme Limit (Maker) emirlerini yürüt
#             # ------------------------------------------------------------------
#             if not use_limit_entry:
#                 if pending_signals:
#                     pending_signals.sort(key=lambda s: (-s.score, s.asset))
#                     for sig in pending_signals:
#                         cache = caches.get(sig.asset)
#                         if cache is None or ts_ms not in cache.open_15m_to_pos:
#                             signals_skipped_gap += 1
#                             continue

#                         bar_pos = cache.open_15m_to_pos[ts_ms]
#                         ideal_open = float(cache.df_15m.iloc[bar_pos]["open"])
#                         exec_entry = apply_slippage(
#                             price=ideal_open,
#                             direction=sig.direction,
#                             is_entry=True,
#                             slippage_bps=self.cfg.costs.slippage_bps,
#                         )
#                         _try_open_position(
#                             sig=sig,
#                             cache=cache,
#                             ideal_entry=ideal_open,
#                             exec_entry=exec_entry,
#                             fee_rate=self.cfg.costs.taker_fee_rate,
#                             is_limit_fill=False,
#                             bar_open_utc=bar_open_utc,
#                             ts_ms=ts_ms,
#                         )
#                     pending_signals = []
#             elif pending_limits:
#                 ordered_assets = sorted(
#                     pending_limits.keys(),
#                     key=lambda a: (-pending_limits[a].signal.score, a),
#                 )
#                 for asset_key in ordered_assets:
#                     order = pending_limits.get(asset_key)
#                     if order is None:
#                         continue
#                     if asset_key in active_positions:
#                         pending_limits.pop(asset_key, None)
#                         continue

#                     cache = caches.get(asset_key)
#                     if cache is None or ts_ms not in cache.open_15m_to_pos:
#                         continue

#                     bar_pos = cache.open_15m_to_pos[ts_ms]
#                     row_bar = cache.df_15m.iloc[bar_pos]
#                     b_open = float(row_bar["open"])
#                     b_high = float(row_bar["high"])
#                     b_low = float(row_bar["low"])
#                     sig = order.signal
#                     lim_px = order.limit_price
#                     is_long = sig.direction == SignalDirection.LONG

#                     # Fiyat hiç geri çekilmeden zaten TP1'i veya SL'yi aştıysa emri iptal et
#                     assert sig.stop_loss is not None and sig.tp1 is not None
#                     if is_long and (b_open >= sig.tp1 or b_open <= sig.stop_loss):
#                         signals_skipped_gap += 1
#                         pending_limits.pop(asset_key, None)
#                         continue
#                     if (not is_long) and (b_open <= sig.tp1 or b_open >= sig.stop_loss):
#                         signals_skipped_gap += 1
#                         pending_limits.pop(asset_key, None)
#                         continue

#                     if is_long and b_open > lim_px and b_low <= lim_px:
#                         # Gerçek Maker Limit dolumu (sıfır slippage, %0.02 maker komisyon)
#                         pending_limits.pop(asset_key, None)
#                         _try_open_position(
#                             sig=sig,
#                             cache=cache,
#                             ideal_entry=lim_px,
#                             exec_entry=lim_px,
#                             fee_rate=self.cfg.costs.maker_fee_rate,
#                             is_limit_fill=True,
#                             bar_open_utc=bar_open_utc,
#                             ts_ms=ts_ms,
#                         )
#                     elif (not is_long) and b_open < lim_px and b_high >= lim_px:
#                         pending_limits.pop(asset_key, None)
#                         _try_open_position(
#                             sig=sig,
#                             cache=cache,
#                             ideal_entry=lim_px,
#                             exec_entry=lim_px,
#                             fee_rate=self.cfg.costs.maker_fee_rate,
#                             is_limit_fill=True,
#                             bar_open_utc=bar_open_utc,
#                             ts_ms=ts_ms,
#                         )
#                     elif (is_long and b_open <= lim_px) or ((not is_long) and b_open >= lim_px):
#                         # Açılış doğrudan limitin içine boşlukla girdi -> muhafazakâr taker + slippage
#                         pending_limits.pop(asset_key, None)
#                         exec_px = apply_slippage(
#                             price=b_open,
#                             direction=sig.direction,
#                             is_entry=True,
#                             slippage_bps=self.cfg.costs.slippage_bps,
#                         )
#                         _try_open_position(
#                             sig=sig,
#                             cache=cache,
#                             ideal_entry=b_open,
#                             exec_entry=exec_px,
#                             fee_rate=self.cfg.costs.taker_fee_rate,
#                             is_limit_fill=False,
#                             bar_open_utc=bar_open_utc,
#                             ts_ms=ts_ms,
#                         )
#                     else:
#                         order.bars_remaining -= 1
#                         if order.bars_remaining <= 0:
#                             pending_limits.pop(asset_key, None)

#             # ------------------------------------------------------------------
#             # ADIM B: Açık pozisyonları t mumu üzerinde güncelle (Funding + SL/TP)
#             # ------------------------------------------------------------------
#             closed_assets: list[str] = []

#             for asset, pos in active_positions.items():
#                 cache = caches[asset]
#                 if ts_ms not in cache.open_15m_to_pos:
#                     continue

#                 bar_pos = cache.open_15m_to_pos[ts_ms]
#                 bar = cache.df_15m.iloc[bar_pos]
#                 bar_open = float(bar["open"])
#                 bar_high = float(bar["high"])
#                 bar_low = float(bar["low"])
#                 bar_close = float(bar["close"])
#                 bar_close_utc = ms_to_utc(int(bar["close_time_ms"]) + 1)

#                 if ts_ms > pos.last_bar_open_ms:
#                     for boundary_ms in funding_timestamps_crossed(pos.last_bar_open_ms, ts_ms):
#                         fr = _lookup_funding_rate(cache, boundary_ms, self.cfg.costs)
#                         f_cost = calculate_funding_cost(
#                             notional_usd=pos.remaining_quantity * bar_open,
#                             direction=pos.direction,
#                             funding_rate=fr,
#                         )
#                         pos.total_funding_usd += f_cost
#                         realized_equity -= f_cost
#                         daily_realized_pnl -= f_cost

#                 pos.last_bar_open_ms = ts_ms
#                 pos.bars_held += 1
#                 pos.last_mark_price = bar_close

#                 is_long = pos.direction == SignalDirection.LONG

#                 # 1. Muhafazakâr kural: ÖNCE Stop-Loss kontrol edilir!
#                 sl_hit = (bar_low <= pos.current_stop_loss) if is_long else (bar_high >= pos.current_stop_loss)
#                 if sl_hit:
#                     if is_long:
#                         ideal_sl_fill = min(bar_open, pos.current_stop_loss)
#                     else:
#                         ideal_sl_fill = max(bar_open, pos.current_stop_loss)

#                     cash_delta = self._close_partial(
#                         pos=pos,
#                         close_qty=pos.remaining_quantity,
#                         ideal_exit_price=ideal_sl_fill,
#                         is_limit_order=False,
#                     )
#                     realized_equity += cash_delta
#                     daily_realized_pnl += cash_delta

#                     if pos.tp2_hit and self.cfg.move_sl_to_tp1_after_tp2:
#                         reason = "PROFIT_LOCK_STOP"
#                     elif self.cfg.trailing_atr_mult_after_tp1 > 0.0 and pos.tp1_hit:
#                         reason = "TRAILING_STOP"
#                     elif pos.tp1_hit and self.cfg.move_sl_to_breakeven_after_tp1:
#                         reason = "BREAKEVEN_STOP"
#                     else:
#                         reason = "STOP_LOSS"

#                 # Limit dolumunun gerçekleştiği mumda mum içi sıra belirsizliğine karşı TP sayma (sıfır look-ahead)
#                 if pos.entered_via_limit and pos.entry_bar_open_ms == ts_ms:
#                     continue

#                 # 2. Stop vurulmadıysa kademeli TP1 -> TP2 -> TP3 kontrolü
#                 tp1_triggered_now = False
#                 tp2_triggered_now = False

#                 if not pos.tp1_hit:
#                     hit_1 = (bar_high >= pos.tp1) if is_long else (bar_low <= pos.tp1)
#                     if hit_1:
#                         qty_1 = pos.initial_quantity * self.cfg.tp1_close_ratio
#                         cash_delta = self._close_partial(pos, qty_1, pos.tp1, is_limit_order=True)
#                         realized_equity += cash_delta
#                         daily_realized_pnl += cash_delta
#                         pos.tp1_hit = True
#                         tp1_triggered_now = True

#                 if pos.tp1_hit and (not pos.tp2_hit) and pos.remaining_quantity > 1e-12:
#                     hit_2 = (bar_high >= pos.tp2) if is_long else (bar_low <= pos.tp2)
#                     if hit_2:
#                         qty_2 = pos.initial_quantity * self.cfg.tp2_close_ratio
#                         cash_delta = self._close_partial(pos, qty_2, pos.tp2, is_limit_order=True)
#                         realized_equity += cash_delta
#                         daily_realized_pnl += cash_delta
#                         pos.tp2_hit = True
#                         tp2_triggered_now = True

#                 if pos.tp2_hit and (not pos.tp3_hit) and pos.remaining_quantity > 1e-12:
#                     hit_3 = (bar_high >= pos.tp3) if is_long else (bar_low <= pos.tp3)
#                     if hit_3:
#                         cash_delta = self._close_partial(
#                             pos, pos.remaining_quantity, pos.tp3, is_limit_order=True
#                         )
#                         realized_equity += cash_delta
#                         daily_realized_pnl += cash_delta
#                         pos.tp3_hit = True

#                 if tp2_triggered_now and self.cfg.move_sl_to_tp1_after_tp2 and pos.remaining_quantity > 1e-12:
#                     if (is_long and pos.tp1 > pos.current_stop_loss) or (
#                         (not is_long) and pos.tp1 < pos.current_stop_loss
#                     ):
#                         pos.current_stop_loss = pos.tp1
#                 elif tp1_triggered_now and self.cfg.move_sl_to_breakeven_after_tp1 and pos.remaining_quantity > 1e-12:
#                     be_buf = self.cfg.breakeven_fee_buffer_pct / 100.0
#                     be_px = (
#                         pos.entry_price * (1.0 + be_buf)
#                         if is_long
#                         else pos.entry_price * (1.0 - be_buf)
#                     )
#                     if (is_long and be_px > pos.current_stop_loss) or (
#                         (not is_long) and be_px < pos.current_stop_loss
#                     ):
#                         pos.current_stop_loss = be_px

#                 # Nedensel 1h ATR Trailing Stop (mum kapanışında hesaplanır, t+1 mumunda geçerli olur)
#                 if (
#                     self.cfg.trailing_atr_mult_after_tp1 > 0.0
#                     and pos.tp1_hit
#                     and pos.remaining_quantity > 1e-12
#                 ):
#                     p1h = get_latest_closed_row_pos(cache.close_1h, int(bar["close_time_ms"]))
#                     if p1h is not None:
#                         atr_1h_val = float(cache.df_1h.iloc[p1h].get("atr", np.nan))
#                         if np.isfinite(atr_1h_val) and atr_1h_val > 0.0:
#                             trail_dist = atr_1h_val * self.cfg.trailing_atr_mult_after_tp1
#                             cand_sl = (bar_close - trail_dist) if is_long else (bar_close + trail_dist)
#                             if (is_long and cand_sl > pos.current_stop_loss) or (
#                                 (not is_long) and cand_sl < pos.current_stop_loss
#                             ):
#                                 pos.current_stop_loss = cand_sl

#                 if pos.remaining_quantity <= 1e-12:
#                     completed_trades.append(self._finalize_trade(pos, bar_close_utc, "TP3_FULL"))
#                     closed_assets.append(asset)
#                     continue

#                 should_time_exit = (
#                     self.cfg.max_holding_bars_15m > 0
#                     and pos.bars_held >= self.cfg.max_holding_bars_15m
#                     and (not self.cfg.time_exit_only_before_tp1 or not pos.tp1_hit)
#                 )
#                 if should_time_exit:
#                     cash_delta = self._close_partial(
#                         pos=pos,
#                         close_qty=pos.remaining_quantity,
#                         ideal_exit_price=bar_close,
#                         is_limit_order=False,
#                     )
#                     realized_equity += cash_delta
#                     daily_realized_pnl += cash_delta
#                     completed_trades.append(self._finalize_trade(pos, bar_close_utc, "TIME_EXIT"))
#                     closed_assets.append(asset)

#             for asset in closed_assets:
#                 active_positions.pop(asset, None)

#             # ------------------------------------------------------------------
#             # ADIM C: t mumu kapanışında sermaye eğrisini kaydet
#             # ------------------------------------------------------------------
#             total_unrealized = sum(p.unrealized_pnl() for p in active_positions.values())
#             current_equity = realized_equity + total_unrealized
#             if current_equity > peak_equity:
#                 peak_equity = current_equity
#             dd_pct = ((peak_equity - current_equity) / peak_equity * 100.0) if peak_equity > 0.0 else 0.0

#             equity_curve.append(
#                 EquityPoint(
#                     timestamp_utc=ms_to_utc(ts_ms + 15 * 60 * 1000),
#                     equity_usd=current_equity,
#                     realized_equity_usd=realized_equity,
#                     unrealized_pnl_usd=total_unrealized,
#                     open_positions_count=len(active_positions),
#                     drawdown_pct=dd_pct,
#                 )
#             )

#             # ------------------------------------------------------------------
#             # ADIM D: t mumu kapanışında SignalEngine çalıştır
#             # ------------------------------------------------------------------
#             for asset, cache in caches.items():
#                 if ts_ms not in cache.open_15m_to_pos:
#                     continue

#                 bar_pos = cache.open_15m_to_pos[ts_ms]
#                 if bar_pos < self.cfg.warmup_bars_15m:
#                     continue

#                 row_15m = cache.df_15m.iloc[bar_pos]
#                 entry_close_ms = int(row_15m["close_time_ms"])

#                 pos_1d = get_latest_closed_row_pos(cache.close_1d, entry_close_ms)
#                 pos_4h = get_latest_closed_row_pos(cache.close_4h, entry_close_ms)
#                 pos_1h = get_latest_closed_row_pos(cache.close_1h, entry_close_ms)
#                 if pos_1d is None or pos_4h is None or pos_1h is None:
#                     continue

#                 prev_15m = cache.df_15m.iloc[bar_pos - 1] if bar_pos > 0 else None
#                 sig = signal_engine.evaluate_snapshot(
#                     asset=asset,
#                     profile=cache.profile,
#                     row_1d=cache.df_1d.iloc[pos_1d],
#                     row_4h=cache.df_4h.iloc[pos_4h],
#                     row_1h=cache.df_1h.iloc[pos_1h],
#                     row_15m=row_15m,
#                     prev_15m=prev_15m,
#                     last_signal_time_by_dir=last_signal_times[asset],
#                 )

#                 if sig.is_actionable and sig.generated_at_utc is not None:
#                     signals_generated += 1
#                     last_signal_times[asset][sig.direction] = sig.generated_at_utc
#                     if not use_limit_entry:
#                         pending_signals.append(sig)
#                     elif asset not in active_positions:
#                         lim_px = (
#                             float(sig.entry_zone_low)
#                             if (sig.direction == SignalDirection.LONG and sig.entry_zone_low is not None)
#                             else float(sig.entry_zone_high)
#                             if (sig.direction == SignalDirection.SHORT and sig.entry_zone_high is not None)
#                             else float(sig.entry_price or 0.0)
#                         )
#                         pending_limits[asset] = _PendingLimitOrder(
#                             signal=sig,
#                             limit_price=lim_px,
#                             bars_remaining=max(1, int(self.cfg.limit_expiry_bars_15m)),
#                         )

#         # 3. Simülasyon sonunda açık kalan pozisyonları son kapanış fiyatından şeffafça kapat
#         end_utc = equity_curve[-1].timestamp_utc
#         for asset, pos in list(active_positions.items()):
#             cash_delta = self._close_partial(
#                 pos=pos,
#                 close_qty=pos.remaining_quantity,
#                 ideal_exit_price=pos.last_mark_price,
#                 is_limit_order=False,
#             )
#             realized_equity += cash_delta
#             completed_trades.append(
#                 self._finalize_trade(pos, end_utc, "END_OF_BACKTEST")
#             )
#         active_positions.clear()

#         if equity_curve:
#             last_pt = equity_curve[-1]
#             peak_equity = max(peak_equity, realized_equity)
#             final_dd = ((peak_equity - realized_equity) / peak_equity * 100.0) if peak_equity > 0.0 else 0.0
#             equity_curve[-1] = EquityPoint(
#                 timestamp_utc=last_pt.timestamp_utc,
#                 equity_usd=realized_equity,
#                 realized_equity_usd=realized_equity,
#                 unrealized_pnl_usd=0.0,
#                 open_positions_count=0,
#                 drawdown_pct=final_dd,
#             )

#         exec_note = (
#             f"Look-ahead koruması: Sinyaller t kapanışında üretilip sonraki {self.cfg.limit_expiry_bars_15m} mumda "
#             "geri çekilme Limit (Maker %0.02, 0 slippage) ile yürütüldü; dolum mumunda TP sayılmadı."
#             if use_limit_entry
#             else "Look-ahead koruması: Sinyaller t kapanışında üretilip t+1 açılışında + slippage ile yürütüldü."
#         )
#         audit_notes = [
#             exec_note,
#             "Mum içi çakışma kuralı: Aynı 15m mumda hem SL hem TP görülürse muhafazakâr olarak SL öncelikli sayıldı.",
#             "Survivorship/Veri derinliği notu: 5 varlık güncel aktif Binance kontratlarıdır; Altın (2025-12) ve Brent (2026-04) listeleme geçmişi kriptolardan kısadır.",
#         ]

#         return BacktestResult(
#             trades=completed_trades,
#             equity_curve=equity_curve,
#             initial_equity_usd=self.cfg.initial_equity_usd,
#             final_equity_usd=realized_equity,
#             start_utc=ms_to_utc(timeline[0]),
#             end_utc=end_utc,
#             signals_generated=signals_generated,
#             signals_approved=signals_approved,
#             signals_rejected_by_risk=signals_rejected_by_risk,
#             signals_skipped_gap=signals_skipped_gap,
#             rejection_counts=rejection_counts,
#             bias_audit_notes=audit_notes,
#         )


















"""Çoklu varlıklı, kronolojik ve look-ahead bias'sız portföy backtest motoru.

Tasarım ilkeleri:
1. 'market' modunda t kapanışında üretilen sinyal t+1 açılışında (open + slippage) yürütülür.
   'limit' modunda ise sinyal giriş bölgesinin geri çekilme kenarına (Maker) limit emri konur;
   fiyat geçerlilik süresi içinde gerçekten o seviyeye değerse sıfır slippage + Maker (%0.02)
   komisyonla dolar, değmezse emir iptal olur.
2. RiskManager (günlük %3 kayıp, max 3 pozisyon, BTC/ETH/SOL korelasyon kilidi,
   kaldıraç sınırı, likidasyon güvenliği, borsa adım kuralları) simülasyon içinde
   birebir çalışır.
3. Aynı 15m mumda hem Stop-Loss hem TP görülürse muhafazakâr kural gereği
   ÖNCE Stop-Loss tetiklenir. Limit dolum mumunda da SL kontrol edilir ama aynı mumda TP sayılmaz.
4. Komisyon, slippage ve 8 saatlik UTC funding maliyetleri gerçekçi biçimde işlenir.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Literal

import numpy as np
import pandas as pd

from src.backtest.costs import (
    CostModelConfig,
    apply_slippage,
    calculate_commission,
    calculate_funding_cost,
    funding_timestamps_crossed,
)
from src.core.config import AssetProfile, RiskSettings, SafetySettings, StrategyConfig
from src.core.time_utils import ms_to_utc
from src.risk.manager import RiskManager
from src.risk.models import OpenPosition, PortfolioState, SymbolTradingRules
from src.strategy.models import SignalDirection, TradeSignal
from src.strategy.mtf import get_latest_closed_row_pos
from src.strategy.signal_engine import SignalEngine

DEFAULT_SYMBOL_RULES: dict[str, SymbolTradingRules] = {
    "BTC": SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=50.0),
    "ETH": SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=20.0),
    "SOL": SymbolTradingRules(step_size=0.01, min_qty=0.01, min_notional=5.0),
    "GOLD": SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=5.0),
    "BRENT": SymbolTradingRules(step_size=0.01, min_qty=0.01, min_notional=5.0),
}


@dataclass(frozen=True)
class BacktestConfig:
    """Backtest yürütme ve kademeli kâr alma ayarları."""

    initial_equity_usd: float = 1000.0
    tp1_close_ratio: float = 0.40
    tp2_close_ratio: float = 0.30
    tp3_close_ratio: float = 0.30
    move_sl_to_breakeven_after_tp1: bool = True
    move_sl_to_tp1_after_tp2: bool = False
    breakeven_fee_buffer_pct: float = 0.0
    time_exit_only_before_tp1: bool = False
    trailing_atr_mult_after_tp1: float = 0.0
    entry_order_type: Literal["market", "limit"] = "market"
    limit_expiry_bars_15m: int = 4
    require_limit_trade_through: bool = False
    limit_trade_through_bps: float = 1.0
    allow_limit_gap_taker_fill: bool = True
    max_holding_bars_15m: int = 192
    warmup_bars_15m: int = 210
    costs: CostModelConfig = field(default_factory=CostModelConfig)


@dataclass(frozen=True)
class CompletedTrade:
    """Kapanmış tek bir işlemin tüm muhasebe ve analiz kayıtları."""

    asset: str
    symbol: str
    direction: SignalDirection
    entry_time_utc: datetime
    exit_time_utc: datetime
    ideal_entry_price: float
    entry_price: float
    avg_exit_price: float
    initial_stop_loss: float
    quantity: float
    notional_usd: float
    leverage: int
    planned_risk_usd: float
    gross_pnl_usd: float
    commission_usd: float
    slippage_usd: float
    funding_usd: float
    net_pnl_usd: float
    r_multiple: float
    exit_reason: str
    tp1_hit: bool
    tp2_hit: bool
    tp3_hit: bool
    bars_held: int
    signal_score: float
    mtf_alignment_level: str
    entry_regime_1h: str


@dataclass(frozen=True)
class EquityPoint:
    """Belirli bir 15m kapanış anındaki portföy sermaye ve düşüş (drawdown) kaydı."""

    timestamp_utc: datetime
    equity_usd: float
    realized_equity_usd: float
    unrealized_pnl_usd: float
    open_positions_count: int
    drawdown_pct: float


@dataclass(frozen=True)
class BacktestResult:
    """Backtest koşusunun ham çıktı paketi."""

    trades: list[CompletedTrade]
    equity_curve: list[EquityPoint]
    initial_equity_usd: float
    final_equity_usd: float
    start_utc: datetime | None
    end_utc: datetime | None
    signals_generated: int
    signals_approved: int
    signals_rejected_by_risk: int
    signals_skipped_gap: int
    rejection_counts: dict[str, int]
    bias_audit_notes: list[str]


@dataclass
class _AssetCache:
    """Simülasyon sırasında hızlı erişim için varlık zaman dilimi önbelleği."""

    asset: str
    profile: AssetProfile
    df_1d: pd.DataFrame
    df_4h: pd.DataFrame
    df_1h: pd.DataFrame
    df_15m: pd.DataFrame
    close_1d: np.ndarray
    close_4h: np.ndarray
    close_1h: np.ndarray
    open_15m_to_pos: dict[int, int]
    funding_map_ms: dict[int, float]


@dataclass
class _PendingLimitOrder:
    """Geri çekilme bekleyen Maker limit giriş emri."""

    signal: TradeSignal
    limit_price: float
    bars_remaining: int


@dataclass
class _ActivePosition:
    """Simülasyon boyunca izlenen açık pozisyon durumu."""

    asset: str
    symbol: str
    asset_class: str
    direction: SignalDirection
    entry_time_utc: datetime
    entry_bar_open_ms: int
    last_bar_open_ms: int
    ideal_entry_price: float
    entry_price: float
    initial_stop_loss: float
    current_stop_loss: float
    tp1: float
    tp2: float
    tp3: float
    initial_quantity: float
    remaining_quantity: float
    leverage: int
    initial_margin_usd: float
    planned_risk_usd: float
    signal_score: float
    mtf_alignment_level: str
    entry_regime_1h: str
    last_mark_price: float
    entered_via_limit: bool = False
    total_commission_usd: float = 0.0
    total_slippage_usd: float = 0.0
    total_funding_usd: float = 0.0
    realized_ideal_gross_pnl: float = 0.0
    weighted_exit_price_sum: float = 0.0
    closed_quantity_sum: float = 0.0
    tp1_hit: bool = False
    tp2_hit: bool = False
    tp3_hit: bool = False
    bars_held: int = 0

    @property
    def current_margin_usd(self) -> float:
        if self.initial_quantity <= 0.0:
            return 0.0
        return self.initial_margin_usd * (self.remaining_quantity / self.initial_quantity)

    def unrealized_pnl(self) -> float:
        if self.remaining_quantity <= 0.0:
            return 0.0
        if self.direction == SignalDirection.LONG:
            return (self.last_mark_price - self.entry_price) * self.remaining_quantity
        return (self.entry_price - self.last_mark_price) * self.remaining_quantity

    def to_open_position(self) -> OpenPosition:
        return OpenPosition(
            asset=self.asset,
            symbol=self.symbol,
            direction=self.direction,
            entry_price=self.entry_price,
            stop_loss=self.current_stop_loss,
            quantity=self.remaining_quantity,
            notional_usd=self.remaining_quantity * self.entry_price,
            margin_usd=self.current_margin_usd,
            leverage=self.leverage,
            risk_usd=abs(self.entry_price - self.current_stop_loss) * self.remaining_quantity,
            opened_at_utc=self.entry_time_utc,
        )


def _build_funding_lookup(funding_df: pd.DataFrame | None) -> dict[int, float]:
    """Funding DataFrame'ini 8 saatlik UTC sınır milisaniye sözlüğüne çevirir."""
    if funding_df is None or funding_df.empty:
        return {}
    if "funding_time_ms" not in funding_df.columns or "funding_rate" not in funding_df.columns:
        return {}

    mapping: dict[int, float] = {}
    hour_ms = 3_600_000
    for row in funding_df.itertuples(index=False):
        ts_ms = int(row.funding_time_ms)
        rate = float(row.funding_rate)
        mapping[ts_ms] = rate
        snapped = int(round(ts_ms / hour_ms) * hour_ms)
        mapping[snapped] = rate
    return mapping


def _lookup_funding_rate(
    cache: _AssetCache,
    boundary_ms: int,
    costs: CostModelConfig,
) -> float:
    """Belirli bir 8 saatlik UTC sınırı için gerçek funding oranını veya yedeği döndürür."""
    if boundary_ms in cache.funding_map_ms:
        return cache.funding_map_ms[boundary_ms]
    if cache.profile.asset_class == "crypto":
        return costs.default_crypto_funding_8h
    return costs.default_commodity_funding_8h


def _categorize_rejection(reason: str) -> str:
    """Ret gerekçelerini özet rapor için okunaklı kategorilere ayırır."""
    low = reason.lower()
    if "korelasyon" in low:
        return "Korelasyon Kilidi (BTC/ETH/SOL)"
    if "günlük maksimum kayıp" in low:
        return "Günlük -%3 Kayıp Limiti"
    if "maksimum açık pozisyon" in low:
        return "Maksimum Açık Pozisyon (3)"
    if "halihazırda açık" in low:
        return "Aynı Varlıkta Açık Pozisyon"
    if "risk/ödül" in low:
        return "Minimum R:R Altı"
    if "teminat" in low:
        return "Yetersiz Serbest Teminat"
    if "likidasyon" in low:
        return "Likidasyon Güvenliği"
    if "step_size" in low or "minnotional" in low or "minimum miktar" in low:
        return "Borsa Min Miktar/Notional"
    if "haber kilidi" in low:
        return "Haber Kilidi"
    return "Diğer Risk Reddi"


class BacktestEngine:
    """Çoklu varlık üzerinde portföy düzeyinde maliyetli backtest çalıştıran ana motor."""

    def __init__(
        self,
        strategy_cfg: StrategyConfig,
        risk_cfg: RiskSettings,
        safety_cfg: SafetySettings,
        backtest_cfg: BacktestConfig | None = None,
        symbol_rules: dict[str, SymbolTradingRules] | None = None,
    ) -> None:
        self.strategy_cfg = strategy_cfg
        self.risk_cfg = risk_cfg
        self.safety_cfg = safety_cfg
        self.cfg = backtest_cfg or BacktestConfig()
        self.symbol_rules = (
            DEFAULT_SYMBOL_RULES if symbol_rules is None else symbol_rules
        )

    def _close_partial(
        self,
        pos: _ActivePosition,
        close_qty: float,
        ideal_exit_price: float,
        is_limit_order: bool,
    ) -> float:
        """Pozisyonun bir kısmını kapatır ve gerçekleşen nakit PnL değişimini (komisyon dahil) döndürür."""
        qty = min(close_qty, pos.remaining_quantity)
        if qty <= 0.0:
            return 0.0

        costs = self.cfg.costs
        if is_limit_order and costs.use_maker_for_tp:
            exec_exit = float(ideal_exit_price)
            fee_rate = costs.maker_fee_rate
        else:
            exec_exit = apply_slippage(
                price=ideal_exit_price,
                direction=pos.direction,
                is_entry=False,
                slippage_bps=costs.slippage_bps,
            )
            fee_rate = costs.taker_fee_rate

        exit_slip_usd = abs(ideal_exit_price - exec_exit) * qty
        exit_comm_usd = calculate_commission(exec_exit * qty, fee_rate)

        if pos.direction == SignalDirection.LONG:
            ideal_gross = (ideal_exit_price - pos.ideal_entry_price) * qty
            exec_pnl = (exec_exit - pos.entry_price) * qty
        else:
            ideal_gross = (pos.ideal_entry_price - ideal_exit_price) * qty
            exec_pnl = (pos.entry_price - exec_exit) * qty

        pos.realized_ideal_gross_pnl += ideal_gross
        pos.total_slippage_usd += exit_slip_usd
        pos.total_commission_usd += exit_comm_usd
        pos.weighted_exit_price_sum += exec_exit * qty
        pos.closed_quantity_sum += qty
        pos.remaining_quantity = max(0.0, pos.remaining_quantity - qty)

        return exec_pnl - exit_comm_usd

    def _finalize_trade(
        self,
        pos: _ActivePosition,
        exit_time_utc: datetime,
        exit_reason: str,
    ) -> CompletedTrade:
        """Tamamen kapanmış pozisyonu değişmez CompletedTrade kaydına dönüştürür."""
        avg_exit = (
            pos.weighted_exit_price_sum / pos.closed_quantity_sum
            if pos.closed_quantity_sum > 0.0
            else pos.entry_price
        )
        net_pnl = (
            pos.realized_ideal_gross_pnl
            - pos.total_slippage_usd
            - pos.total_commission_usd
            - pos.total_funding_usd
        )
        r_mult = net_pnl / pos.planned_risk_usd if pos.planned_risk_usd > 0.0 else 0.0

        return CompletedTrade(
            asset=pos.asset,
            symbol=pos.symbol,
            direction=pos.direction,
            entry_time_utc=pos.entry_time_utc,
            exit_time_utc=exit_time_utc,
            ideal_entry_price=pos.ideal_entry_price,
            entry_price=pos.entry_price,
            avg_exit_price=avg_exit,
            initial_stop_loss=pos.initial_stop_loss,
            quantity=pos.initial_quantity,
            notional_usd=pos.initial_quantity * pos.entry_price,
            leverage=pos.leverage,
            planned_risk_usd=pos.planned_risk_usd,
            gross_pnl_usd=pos.realized_ideal_gross_pnl,
            commission_usd=pos.total_commission_usd,
            slippage_usd=pos.total_slippage_usd,
            funding_usd=pos.total_funding_usd,
            net_pnl_usd=net_pnl,
            r_multiple=r_mult,
            exit_reason=exit_reason,
            tp1_hit=pos.tp1_hit,
            tp2_hit=pos.tp2_hit,
            tp3_hit=pos.tp3_hit,
            bars_held=pos.bars_held,
            signal_score=pos.signal_score,
            mtf_alignment_level=pos.mtf_alignment_level,
            entry_regime_1h=pos.entry_regime_1h,
        )

    def run(
        self,
        assets_frames: dict[str, dict[str, pd.DataFrame]],
        asset_profiles: dict[str, AssetProfile],
        funding_by_asset: dict[str, pd.DataFrame] | None = None,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
    ) -> BacktestResult:
        """Hazırlanmış çoklu varlık verisi üzerinde tam portföy backtestini çalıştırır."""
        signal_engine = SignalEngine(
            strategy_cfg=self.strategy_cfg,
            risk_cfg=self.risk_cfg,
        )
        risk_manager = RiskManager(
            risk_cfg=self.risk_cfg,
            safety_cfg=self.safety_cfg,
            kill_switch_path="__backtest_unused_kill_switch__",
        )

        # 1. Varlık önbelleklerini ve ortak 15m zaman çizelgesini kur
        caches: dict[str, _AssetCache] = {}
        timeline_set: set[int] = set()
        funding_map_input = funding_by_asset or {}

        for asset, frames in assets_frames.items():
            profile = asset_profiles[asset]
            df_15m = frames["15m"]
            if len(df_15m) <= self.cfg.warmup_bars_15m:
                continue

            open_arr = df_15m["open_time_ms"].to_numpy(dtype=np.int64)
            open_to_pos = {int(ts): idx for idx, ts in enumerate(open_arr)}

            caches[asset] = _AssetCache(
                asset=asset,
                profile=profile,
                df_1d=frames["1d"],
                df_4h=frames["4h"],
                df_1h=frames["1h"],
                df_15m=df_15m,
                close_1d=frames["1d"]["close_time_ms"].to_numpy(dtype=np.int64),
                close_4h=frames["4h"]["close_time_ms"].to_numpy(dtype=np.int64),
                close_1h=frames["1h"]["close_time_ms"].to_numpy(dtype=np.int64),
                open_15m_to_pos=open_to_pos,
                funding_map_ms=_build_funding_lookup(funding_map_input.get(asset)),
            )

            for ts in open_arr[self.cfg.warmup_bars_15m :]:
                ts_int = int(ts)
                if start_time_ms is not None and ts_int < start_time_ms:
                    continue
                if end_time_ms is not None and ts_int > end_time_ms:
                    continue
                timeline_set.add(ts_int)

        timeline = sorted(timeline_set)
        if not timeline:
            return BacktestResult(
                trades=[],
                equity_curve=[],
                initial_equity_usd=self.cfg.initial_equity_usd,
                final_equity_usd=self.cfg.initial_equity_usd,
                start_utc=None,
                end_utc=None,
                signals_generated=0,
                signals_approved=0,
                signals_rejected_by_risk=0,
                signals_skipped_gap=0,
                rejection_counts={},
                bias_audit_notes=["Belirtilen aralıkta taranabilir mum bulunamadı."],
            )

        # 2. Simülasyon portföy durumu
        realized_equity = float(self.cfg.initial_equity_usd)
        peak_equity = realized_equity
        daily_realized_pnl = 0.0
        current_utc_day: date | None = None

        active_positions: dict[str, _ActivePosition] = {}
        pending_signals: list[TradeSignal] = []
        pending_limits: dict[str, _PendingLimitOrder] = {}
        last_signal_times: dict[str, dict[SignalDirection, datetime]] = {
            asset: {} for asset in caches
        }

        completed_trades: list[CompletedTrade] = []
        equity_curve: list[EquityPoint] = []
        rejection_counts: dict[str, int] = {}
        signals_generated = 0
        signals_approved = 0
        signals_rejected_by_risk = 0
        signals_skipped_gap = 0
        use_limit_entry = self.cfg.entry_order_type == "limit"

        def _try_open_position(
            sig: TradeSignal,
            cache: _AssetCache,
            ideal_entry: float,
            exec_entry: float,
            fee_rate: float,
            is_limit_fill: bool,
            bar_open_utc: datetime,
            ts_ms: int,
        ) -> None:
            nonlocal realized_equity, daily_realized_pnl
            nonlocal signals_approved, signals_rejected_by_risk, signals_skipped_gap

            assert sig.stop_loss is not None and sig.tp1 is not None
            assert sig.tp2 is not None and sig.tp3 is not None
            is_long = sig.direction == SignalDirection.LONG
            if is_long and (exec_entry <= sig.stop_loss or exec_entry >= sig.tp1):
                signals_skipped_gap += 1
                return
            if (not is_long) and (exec_entry >= sig.stop_loss or exec_entry <= sig.tp1):
                signals_skipped_gap += 1
                return

            actual_stop_dist = abs(exec_entry - sig.stop_loss)
            actual_stop_pct = (actual_stop_dist / exec_entry) * 100.0
            actual_rr_tp1 = abs(sig.tp1 - exec_entry) / actual_stop_dist

            adjusted_sig = replace(
                sig,
                entry_price=exec_entry,
                stop_distance_pct=actual_stop_pct,
                rr_tp1=actual_rr_tp1,
            )

            total_unreal = sum(p.unrealized_pnl() for p in active_positions.values())
            used_margin = sum(p.current_margin_usd for p in active_positions.values())
            portfolio = PortfolioState(
                equity_usd=max(0.0, realized_equity + total_unreal),
                free_margin_usd=max(0.0, realized_equity - used_margin),
                daily_realized_pnl_usd=daily_realized_pnl,
                daily_unrealized_pnl_usd=total_unreal,
                open_positions=[p.to_open_position() for p in active_positions.values()],
            )

            decision = risk_manager.evaluate(
                signal=adjusted_sig,
                profile=cache.profile,
                portfolio=portfolio,
                now_utc=bar_open_utc,
                symbol_rules=self.symbol_rules.get(sig.asset),
            )

            if not decision.approved or decision.position_plan is None:
                signals_rejected_by_risk += 1
                key = (
                    _categorize_rejection(decision.rejection_reasons[0])
                    if decision.rejection_reasons
                    else "Diğer Risk Reddi"
                )
                rejection_counts[key] = rejection_counts.get(key, 0) + 1
                return

            plan = decision.position_plan
            entry_comm = calculate_commission(plan.notional_usd, fee_rate)
            entry_slip = abs(exec_entry - ideal_entry) * plan.quantity

            realized_equity -= entry_comm
            daily_realized_pnl -= entry_comm
            signals_approved += 1

            active_positions[sig.asset] = _ActivePosition(
                asset=sig.asset,
                symbol=sig.symbol,
                asset_class=sig.asset_class,
                direction=sig.direction,
                entry_time_utc=bar_open_utc,
                entry_bar_open_ms=ts_ms,
                last_bar_open_ms=ts_ms,
                ideal_entry_price=ideal_entry,
                entry_price=exec_entry,
                initial_stop_loss=sig.stop_loss,
                current_stop_loss=sig.stop_loss,
                tp1=sig.tp1,
                tp2=sig.tp2,
                tp3=sig.tp3,
                initial_quantity=plan.quantity,
                remaining_quantity=plan.quantity,
                leverage=plan.leverage,
                initial_margin_usd=plan.margin_usd,
                planned_risk_usd=plan.actual_risk_usd,
                signal_score=sig.score,
                mtf_alignment_level=sig.mtf_alignment.alignment_level,
                entry_regime_1h=sig.mtf_alignment.setup_1h_regime,
                last_mark_price=exec_entry,
                entered_via_limit=is_limit_fill,
                total_commission_usd=entry_comm,
                total_slippage_usd=entry_slip,
            )

        for ts_ms in timeline:
            bar_open_utc = ms_to_utc(ts_ms)
            bar_day = bar_open_utc.date()

            if current_utc_day is None or bar_day != current_utc_day:
                current_utc_day = bar_day
                daily_realized_pnl = 0.0

            # ------------------------------------------------------------------
            # ADIM A: Bekleyen piyasa (t+1 open) veya geri çekilme Limit (Maker) emirlerini yürüt
            # ------------------------------------------------------------------
            if not use_limit_entry:
                if pending_signals:
                    pending_signals.sort(key=lambda s: (-s.score, s.asset))
                    for sig in pending_signals:
                        cache = caches.get(sig.asset)
                        if cache is None or ts_ms not in cache.open_15m_to_pos:
                            signals_skipped_gap += 1
                            continue

                        bar_pos = cache.open_15m_to_pos[ts_ms]
                        ideal_open = float(cache.df_15m.iloc[bar_pos]["open"])
                        exec_entry = apply_slippage(
                            price=ideal_open,
                            direction=sig.direction,
                            is_entry=True,
                            slippage_bps=self.cfg.costs.slippage_bps,
                        )
                        _try_open_position(
                            sig=sig,
                            cache=cache,
                            ideal_entry=ideal_open,
                            exec_entry=exec_entry,
                            fee_rate=self.cfg.costs.taker_fee_rate,
                            is_limit_fill=False,
                            bar_open_utc=bar_open_utc,
                            ts_ms=ts_ms,
                        )
                    pending_signals = []
            elif pending_limits:
                ordered_assets = sorted(
                    pending_limits.keys(),
                    key=lambda a: (-pending_limits[a].signal.score, a),
                )
                for asset_key in ordered_assets:
                    order = pending_limits.get(asset_key)
                    if order is None:
                        continue
                    if asset_key in active_positions:
                        pending_limits.pop(asset_key, None)
                        continue

                    cache = caches.get(asset_key)
                    if cache is None or ts_ms not in cache.open_15m_to_pos:
                        continue

                    bar_pos = cache.open_15m_to_pos[ts_ms]
                    row_bar = cache.df_15m.iloc[bar_pos]
                    b_open = float(row_bar["open"])
                    b_high = float(row_bar["high"])
                    b_low = float(row_bar["low"])
                    sig = order.signal
                    lim_px = order.limit_price
                    is_long = sig.direction == SignalDirection.LONG

                    assert sig.stop_loss is not None and sig.tp1 is not None
                    if is_long and (b_open >= sig.tp1 or b_open <= sig.stop_loss):
                        signals_skipped_gap += 1
                        pending_limits.pop(asset_key, None)
                        continue
                    if (not is_long) and (b_open <= sig.tp1 or b_open >= sig.stop_loss):
                        signals_skipped_gap += 1
                        pending_limits.pop(asset_key, None)
                        continue

                    tt_bps = max(0.0, float(self.cfg.limit_trade_through_bps)) / 10_000.0
                    long_maker_hit = (
                        (b_open > lim_px and b_low < lim_px * (1.0 - tt_bps))
                        if self.cfg.require_limit_trade_through
                        else (b_open > lim_px and b_low <= lim_px)
                    )
                    short_maker_hit = (
                        (b_open < lim_px and b_high > lim_px * (1.0 + tt_bps))
                        if self.cfg.require_limit_trade_through
                        else (b_open < lim_px and b_high >= lim_px)
                    )
                    if is_long and long_maker_hit:
                        pending_limits.pop(asset_key, None)
                        _try_open_position(
                            sig=sig,
                            cache=cache,
                            ideal_entry=lim_px,
                            exec_entry=lim_px,
                            fee_rate=self.cfg.costs.maker_fee_rate,
                            is_limit_fill=True,
                            bar_open_utc=bar_open_utc,
                            ts_ms=ts_ms,
                        )
                    elif (not is_long) and short_maker_hit:
                        pending_limits.pop(asset_key, None)
                        _try_open_position(
                            sig=sig,
                            cache=cache,
                            ideal_entry=lim_px,
                            exec_entry=lim_px,
                            fee_rate=self.cfg.costs.maker_fee_rate,
                            is_limit_fill=True,
                            bar_open_utc=bar_open_utc,
                            ts_ms=ts_ms,
                        )
                    elif (is_long and b_open <= lim_px) or ((not is_long) and b_open >= lim_px):
                        pending_limits.pop(asset_key, None)
                        if self.cfg.allow_limit_gap_taker_fill:
                            exec_px = apply_slippage(
                                price=b_open,
                                direction=sig.direction,
                                is_entry=True,
                                slippage_bps=self.cfg.costs.slippage_bps,
                            )
                            _try_open_position(
                                sig=sig,
                                cache=cache,
                                ideal_entry=b_open,
                                exec_entry=exec_px,
                                fee_rate=self.cfg.costs.taker_fee_rate,
                                is_limit_fill=False,
                                bar_open_utc=bar_open_utc,
                                ts_ms=ts_ms,
                            )
                        else:
                            signals_skipped_gap += 1
                    else:
                        order.bars_remaining -= 1
                        if order.bars_remaining <= 0:
                            pending_limits.pop(asset_key, None)

            # ------------------------------------------------------------------
            # ADIM B: Açık pozisyonları t mumu üzerinde güncelle (Funding + SL/TP)
            # ------------------------------------------------------------------
            closed_assets: list[str] = []

            for asset, pos in active_positions.items():
                cache = caches[asset]
                if ts_ms not in cache.open_15m_to_pos:
                    continue

                bar_pos = cache.open_15m_to_pos[ts_ms]
                bar = cache.df_15m.iloc[bar_pos]
                bar_open = float(bar["open"])
                bar_high = float(bar["high"])
                bar_low = float(bar["low"])
                bar_close = float(bar["close"])
                bar_close_utc = ms_to_utc(int(bar["close_time_ms"]) + 1)

                if ts_ms > pos.last_bar_open_ms:
                    for boundary_ms in funding_timestamps_crossed(pos.last_bar_open_ms, ts_ms):
                        fr = _lookup_funding_rate(cache, boundary_ms, self.cfg.costs)
                        f_cost = calculate_funding_cost(
                            notional_usd=pos.remaining_quantity * bar_open,
                            direction=pos.direction,
                            funding_rate=fr,
                        )
                        pos.total_funding_usd += f_cost
                        realized_equity -= f_cost
                        daily_realized_pnl -= f_cost

                pos.last_bar_open_ms = ts_ms
                pos.bars_held += 1
                pos.last_mark_price = bar_close

                is_long = pos.direction == SignalDirection.LONG

                # 1. Muhafazakâr kural: ÖNCE Stop-Loss kontrol edilir!
                sl_hit = (
                    (bar_low <= pos.current_stop_loss)
                    if is_long
                    else (bar_high >= pos.current_stop_loss)
                )
                if sl_hit:
                    ideal_sl_fill = (
                        min(bar_open, pos.current_stop_loss)
                        if is_long
                        else max(bar_open, pos.current_stop_loss)
                    )
                    cash_delta = self._close_partial(
                        pos=pos,
                        close_qty=pos.remaining_quantity,
                        ideal_exit_price=ideal_sl_fill,
                        is_limit_order=False,
                    )
                    realized_equity += cash_delta
                    daily_realized_pnl += cash_delta

                    if pos.tp2_hit and self.cfg.move_sl_to_tp1_after_tp2:
                        reason = "PROFIT_LOCK_STOP"
                    elif self.cfg.trailing_atr_mult_after_tp1 > 0.0 and pos.tp1_hit:
                        reason = "TRAILING_STOP"
                    elif pos.tp1_hit and self.cfg.move_sl_to_breakeven_after_tp1:
                        reason = "BREAKEVEN_STOP"
                    else:
                        reason = "STOP_LOSS"

                    completed_trades.append(self._finalize_trade(pos, bar_close_utc, reason))
                    closed_assets.append(asset)
                    continue

                # Limit dolumunun gerçekleştiği mumda mum içi sıra belirsizliğine karşı TP sayma
                if pos.entered_via_limit and pos.entry_bar_open_ms == ts_ms:
                    continue

                # 2. Stop vurulmadıysa kademeli TP1 -> TP2 -> TP3 kontrolü
                tp1_triggered_now = False
                tp2_triggered_now = False

                if not pos.tp1_hit:
                    hit_1 = (bar_high >= pos.tp1) if is_long else (bar_low <= pos.tp1)
                    if hit_1:
                        qty_1 = pos.initial_quantity * self.cfg.tp1_close_ratio
                        cash_delta = self._close_partial(pos, qty_1, pos.tp1, is_limit_order=True)
                        realized_equity += cash_delta
                        daily_realized_pnl += cash_delta
                        pos.tp1_hit = True
                        tp1_triggered_now = True

                if pos.tp1_hit and (not pos.tp2_hit) and pos.remaining_quantity > 1e-12:
                    hit_2 = (bar_high >= pos.tp2) if is_long else (bar_low <= pos.tp2)
                    if hit_2:
                        qty_2 = pos.initial_quantity * self.cfg.tp2_close_ratio
                        cash_delta = self._close_partial(pos, qty_2, pos.tp2, is_limit_order=True)
                        realized_equity += cash_delta
                        daily_realized_pnl += cash_delta
                        pos.tp2_hit = True
                        tp2_triggered_now = True

                if pos.tp2_hit and (not pos.tp3_hit) and pos.remaining_quantity > 1e-12:
                    hit_3 = (bar_high >= pos.tp3) if is_long else (bar_low <= pos.tp3)
                    if hit_3:
                        cash_delta = self._close_partial(
                            pos, pos.remaining_quantity, pos.tp3, is_limit_order=True
                        )
                        realized_equity += cash_delta
                        daily_realized_pnl += cash_delta
                        pos.tp3_hit = True

                if tp2_triggered_now and self.cfg.move_sl_to_tp1_after_tp2 and pos.remaining_quantity > 1e-12:
                    if (is_long and pos.tp1 > pos.current_stop_loss) or (
                        (not is_long) and pos.tp1 < pos.current_stop_loss
                    ):
                        pos.current_stop_loss = pos.tp1
                elif tp1_triggered_now and self.cfg.move_sl_to_breakeven_after_tp1 and pos.remaining_quantity > 1e-12:
                    be_buf = self.cfg.breakeven_fee_buffer_pct / 100.0
                    be_px = (
                        pos.entry_price * (1.0 + be_buf)
                        if is_long
                        else pos.entry_price * (1.0 - be_buf)
                    )
                    if (is_long and be_px > pos.current_stop_loss) or (
                        (not is_long) and be_px < pos.current_stop_loss
                    ):
                        pos.current_stop_loss = be_px

                # Nedensel 1h ATR Trailing Stop (mum kapanışında güncellenir, t+1 mumunda aktif olur)
                if (
                    self.cfg.trailing_atr_mult_after_tp1 > 0.0
                    and pos.tp1_hit
                    and pos.remaining_quantity > 1e-12
                ):
                    p1h = get_latest_closed_row_pos(cache.close_1h, int(bar["close_time_ms"]))
                    if p1h is not None:
                        atr_1h_val = float(cache.df_1h.iloc[p1h].get("atr", np.nan))
                        if np.isfinite(atr_1h_val) and atr_1h_val > 0.0:
                            trail_dist = atr_1h_val * self.cfg.trailing_atr_mult_after_tp1
                            cand_sl = (bar_close - trail_dist) if is_long else (bar_close + trail_dist)
                            if (is_long and cand_sl > pos.current_stop_loss) or (
                                (not is_long) and cand_sl < pos.current_stop_loss
                            ):
                                pos.current_stop_loss = cand_sl

                if pos.remaining_quantity <= 1e-12:
                    completed_trades.append(self._finalize_trade(pos, bar_close_utc, "TP3_FULL"))
                    closed_assets.append(asset)
                    continue

                should_time_exit = (
                    self.cfg.max_holding_bars_15m > 0
                    and pos.bars_held >= self.cfg.max_holding_bars_15m
                    and (not self.cfg.time_exit_only_before_tp1 or not pos.tp1_hit)
                )
                if should_time_exit:
                    cash_delta = self._close_partial(
                        pos=pos,
                        close_qty=pos.remaining_quantity,
                        ideal_exit_price=bar_close,
                        is_limit_order=False,
                    )
                    realized_equity += cash_delta
                    daily_realized_pnl += cash_delta
                    completed_trades.append(self._finalize_trade(pos, bar_close_utc, "TIME_EXIT"))
                    closed_assets.append(asset)

            for asset in closed_assets:
                active_positions.pop(asset, None)

            # ------------------------------------------------------------------
            # ADIM C: t mumu kapanışında sermaye eğrisini kaydet
            # ------------------------------------------------------------------
            total_unrealized = sum(p.unrealized_pnl() for p in active_positions.values())
            current_equity = realized_equity + total_unrealized
            if current_equity > peak_equity:
                peak_equity = current_equity
            dd_pct = ((peak_equity - current_equity) / peak_equity * 100.0) if peak_equity > 0.0 else 0.0

            equity_curve.append(
                EquityPoint(
                    timestamp_utc=ms_to_utc(ts_ms + 15 * 60 * 1000),
                    equity_usd=current_equity,
                    realized_equity_usd=realized_equity,
                    unrealized_pnl_usd=total_unrealized,
                    open_positions_count=len(active_positions),
                    drawdown_pct=dd_pct,
                )
            )

            # ------------------------------------------------------------------
            # ADIM D: t mumu kapanışında SignalEngine çalıştır
            # ------------------------------------------------------------------
            for asset, cache in caches.items():
                if ts_ms not in cache.open_15m_to_pos:
                    continue

                bar_pos = cache.open_15m_to_pos[ts_ms]
                if bar_pos < self.cfg.warmup_bars_15m:
                    continue

                row_15m = cache.df_15m.iloc[bar_pos]
                entry_close_ms = int(row_15m["close_time_ms"])

                pos_1d = get_latest_closed_row_pos(cache.close_1d, entry_close_ms)
                pos_4h = get_latest_closed_row_pos(cache.close_4h, entry_close_ms)
                pos_1h = get_latest_closed_row_pos(cache.close_1h, entry_close_ms)
                if pos_1d is None or pos_4h is None or pos_1h is None:
                    continue

                prev_15m = cache.df_15m.iloc[bar_pos - 1] if bar_pos > 0 else None
                sig = signal_engine.evaluate_snapshot(
                    asset=asset,
                    profile=cache.profile,
                    row_1d=cache.df_1d.iloc[pos_1d],
                    row_4h=cache.df_4h.iloc[pos_4h],
                    row_1h=cache.df_1h.iloc[pos_1h],
                    row_15m=row_15m,
                    prev_15m=prev_15m,
                    last_signal_time_by_dir=last_signal_times[asset],
                )

                if sig.is_actionable and sig.generated_at_utc is not None:
                    signals_generated += 1
                    last_signal_times[asset][sig.direction] = sig.generated_at_utc
                    if not use_limit_entry:
                        pending_signals.append(sig)
                    elif asset not in active_positions:
                        lim_px = (
                            float(sig.entry_zone_low)
                            if (sig.direction == SignalDirection.LONG and sig.entry_zone_low is not None)
                            else float(sig.entry_zone_high)
                            if (sig.direction == SignalDirection.SHORT and sig.entry_zone_high is not None)
                            else float(sig.entry_price or 0.0)
                        )
                        pending_limits[asset] = _PendingLimitOrder(
                            signal=sig,
                            limit_price=lim_px,
                            bars_remaining=max(1, int(self.cfg.limit_expiry_bars_15m)),
                        )

        # 3. Simülasyon sonunda açık kalan pozisyonları son kapanış fiyatından şeffafça kapat
        end_utc = equity_curve[-1].timestamp_utc
        for asset, pos in list(active_positions.items()):
            cash_delta = self._close_partial(
                pos=pos,
                close_qty=pos.remaining_quantity,
                ideal_exit_price=pos.last_mark_price,
                is_limit_order=False,
            )
            realized_equity += cash_delta
            completed_trades.append(
                self._finalize_trade(pos, end_utc, "END_OF_BACKTEST")
            )
        active_positions.clear()

        if equity_curve:
            last_pt = equity_curve[-1]
            peak_equity = max(peak_equity, realized_equity)
            final_dd = ((peak_equity - realized_equity) / peak_equity * 100.0) if peak_equity > 0.0 else 0.0
            equity_curve[-1] = EquityPoint(
                timestamp_utc=last_pt.timestamp_utc,
                equity_usd=realized_equity,
                realized_equity_usd=realized_equity,
                unrealized_pnl_usd=0.0,
                open_positions_count=0,
                drawdown_pct=final_dd,
            )

        exec_note = (
            f"Look-ahead koruması: Sinyaller t kapanışında üretilip sonraki {self.cfg.limit_expiry_bars_15m} mumda "
            "geri çekilme Limit (Maker %0.02, 0 slippage) ile yürütüldü; dolum mumunda TP sayılmadı."
            if use_limit_entry
            else "Look-ahead koruması: Sinyaller t kapanışında üretilip t+1 açılışında + slippage ile yürütüldü."
        )
        audit_notes = [
            exec_note,
            "Mum içi çakışma kuralı: Aynı 15m mumda hem SL hem TP görülürse muhafazakâr olarak SL öncelikli sayıldı.",
            "Survivorship/Veri derinliği notu: 5 varlık güncel aktif Binance kontratlarıdır; Altın (2025-12) ve Brent (2026-04) listeleme geçmişi kriptolardan kısadır.",
        ]

        return BacktestResult(
            trades=completed_trades,
            equity_curve=equity_curve,
            initial_equity_usd=self.cfg.initial_equity_usd,
            final_equity_usd=realized_equity,
            start_utc=ms_to_utc(timeline[0]),
            end_utc=end_utc,
            signals_generated=signals_generated,
            signals_approved=signals_approved,
            signals_rejected_by_risk=signals_rejected_by_risk,
            signals_skipped_gap=signals_skipped_gap,
            rejection_counts=rejection_counts,
            bias_audit_notes=audit_notes,
        )