# """Paper trading emir yürütme ve açık pozisyon yaşam döngüsü yöneticisi.

# Faz 6 backtest motoruyla birebir tutarlı muhasebe uygular:
# - Girişte ve stop çıkışında piyasa emri slippage + taker komisyonu uygulanır.
# - Kademeli TP1 (%40), TP2 (%30), TP3 (%30) limit (maker) olarak kapatılır.
# - TP1 vurulduktan sonra kalan kısmın stopu giriş fiyatına (breakeven) çekilir.
# - Aynı mumda hem SL hem TP görülürse muhafazakâr olarak önce SL tetiklenir.
# """

# from __future__ import annotations

# from datetime import datetime

# import pandas as pd

# from src.backtest.costs import apply_slippage, calculate_commission
# from src.core.config import PaperTradingSettings
# from src.core.time_utils import ensure_utc, ms_to_utc, utc_now
# from src.execution.store import (
#     PaperClosedTradeRecord,
#     PaperPositionRecord,
#     PaperTradingStore,
# )
# from src.risk.models import PortfolioState, RiskDecision
# from src.strategy.models import SignalDirection


# class PaperBroker:
#     """Sanal pozisyonları açan, güncelleyen ve kapatan paper trading motoru."""

#     def __init__(
#         self,
#         store: PaperTradingStore,
#         cfg: PaperTradingSettings,
#     ) -> None:
#         self.store = store
#         self.cfg = cfg

#     def get_portfolio_state(self, now_utc: datetime | None = None) -> PortfolioState:
#         """RiskManager'ın beklediği canlı sanal portföy fotoğrafını üretir."""
#         account = self.store.get_account(now_utc=now_utc)
#         open_records = self.store.get_open_positions()

#         total_unreal = sum(p.unrealized_pnl() for p in open_records)
#         used_margin = sum(p.current_margin_usd for p in open_records)

#         equity = max(0.0, account.realized_equity_usd + total_unreal)
#         free_margin = max(0.0, account.realized_equity_usd - used_margin)

#         return PortfolioState(
#             equity_usd=equity,
#             free_margin_usd=free_margin,
#             daily_realized_pnl_usd=account.daily_realized_pnl_usd,
#             daily_unrealized_pnl_usd=total_unreal,
#             open_positions=[p.to_open_position() for p in open_records],
#         )

#     def open_position(
#         self,
#         decision: RiskDecision,
#         candle_open_ms: int,
#         now_utc: datetime | None = None,
#     ) -> PaperPositionRecord:
#         """RiskManager tarafından onaylanan sinyali paper pozisyon olarak açar."""
#         if not decision.approved or decision.position_plan is None:
#             raise ValueError("Onaylanmamış sinyal için paper pozisyon açılamaz.")

#         sig = decision.signal
#         plan = decision.position_plan
#         if sig.entry_price is None or sig.stop_loss is None or sig.tp1 is None or sig.tp2 is None or sig.tp3 is None:
#             raise ValueError("Sinyal fiyat seviyeleri eksik.")

#         ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
#         account = self.store.get_account(now_utc=ref_utc)

#         ideal_entry = float(sig.entry_price)
#         exec_entry = apply_slippage(
#             price=ideal_entry,
#             direction=sig.direction,
#             is_entry=True,
#             slippage_bps=self.cfg.slippage_bps,
#         )
#         entry_slip_usd = abs(exec_entry - ideal_entry) * plan.quantity
#         entry_comm_usd = calculate_commission(
#             exec_entry * plan.quantity, self.cfg.taker_fee_rate
#         )

#         account.realized_equity_usd -= entry_comm_usd
#         account.daily_realized_pnl_usd -= entry_comm_usd
#         self.store.save_account(account, now_utc=ref_utc)

#         pos = PaperPositionRecord(
#             asset=sig.asset.upper(),
#             symbol=sig.symbol.upper(),
#             asset_class=sig.asset_class,
#             direction=sig.direction,
#             entry_time_utc=ref_utc,
#             last_bar_open_ms=int(candle_open_ms),
#             ideal_entry_price=ideal_entry,
#             entry_price=exec_entry,
#             initial_stop_loss=float(sig.stop_loss),
#             current_stop_loss=float(sig.stop_loss),
#             tp1=float(sig.tp1),
#             tp2=float(sig.tp2),
#             tp3=float(sig.tp3),
#             initial_quantity=plan.quantity,
#             remaining_quantity=plan.quantity,
#             leverage=plan.leverage,
#             initial_margin_usd=plan.margin_usd,
#             planned_risk_usd=plan.actual_risk_usd,
#             last_mark_price=exec_entry,
#             total_commission_usd=entry_comm_usd,
#             total_slippage_usd=entry_slip_usd,
#             signal_score=sig.score,
#             mtf_alignment_level=sig.mtf_alignment.alignment_level,
#             entry_regime_1h=sig.mtf_alignment.setup_1h_regime,
#         )
#         self.store.upsert_position(pos)
#         return pos

#     def _close_partial(
#         self,
#         pos: PaperPositionRecord,
#         close_qty: float,
#         ideal_exit_price: float,
#         is_limit_order: bool,
#     ) -> float:
#         qty = min(close_qty, pos.remaining_quantity)
#         if qty <= 0.0:
#             return 0.0

#         if is_limit_order:
#             exec_exit = float(ideal_exit_price)
#             fee_rate = self.cfg.maker_fee_rate
#         else:
#             exec_exit = apply_slippage(
#                 price=ideal_exit_price,
#                 direction=pos.direction,
#                 is_entry=False,
#                 slippage_bps=self.cfg.slippage_bps,
#             )
#             fee_rate = self.cfg.taker_fee_rate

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

#     def _finalize_closed_trade(
#         self,
#         pos: PaperPositionRecord,
#         exit_time_utc: datetime,
#         exit_reason: str,
#     ) -> PaperClosedTradeRecord:
#         avg_exit = (
#             pos.weighted_exit_price_sum / pos.closed_quantity_sum
#             if pos.closed_quantity_sum > 0.0
#             else pos.entry_price
#         )
#         net_pnl = (
#             pos.realized_ideal_gross_pnl
#             - pos.total_slippage_usd
#             - pos.total_commission_usd
#         )
#         r_mult = net_pnl / pos.planned_risk_usd if pos.planned_risk_usd > 0.0 else 0.0

#         self.store.delete_position(pos.asset)
#         return self.store.insert_closed_trade(
#             pos=pos,
#             exit_time_utc=exit_time_utc,
#             avg_exit_price=avg_exit,
#             net_pnl_usd=net_pnl,
#             r_multiple=r_mult,
#             exit_reason=exit_reason,
#         )

#     def update_open_positions(
#         self,
#         latest_15m_by_asset: dict[str, pd.DataFrame],
#         now_utc: datetime | None = None,
#     ) -> list[PaperClosedTradeRecord]:
#         """Açık paper pozisyonları yeni kapanan 15m mumlarına göre günceller."""
#         ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
#         open_positions = self.store.get_open_positions()
#         if not open_positions:
#             return []

#         account = self.store.get_account(now_utc=ref_utc)
#         closed_records: list[PaperClosedTradeRecord] = []

#         for pos in open_positions:
#             df_15m = latest_15m_by_asset.get(pos.asset)
#             if df_15m is None or df_15m.empty:
#                 continue

#             # Yalnızca pozisyonun son işlediği mumdan SONRA kapanmış mumları sırayla uygula
#             new_bars = df_15m[df_15m["open_time_ms"] > pos.last_bar_open_ms].sort_values(
#                 "open_time_ms"
#             )
#             if new_bars.empty:
#                 continue

#             position_closed = False
#             for bar in new_bars.itertuples(index=False):
#                 bar_open_ms = int(bar.open_time_ms)
#                 bar_close_utc = ms_to_utc(int(bar.close_time_ms) + 1)
#                 bar_open = float(bar.open)
#                 bar_high = float(bar.high)
#                 bar_low = float(bar.low)
#                 bar_close = float(bar.close)

#                 pos.last_bar_open_ms = bar_open_ms
#                 pos.bars_held += 1
#                 pos.last_mark_price = bar_close

#                 is_long = pos.direction == SignalDirection.LONG

#                 # 1. Muhafazakâr kural: ÖNCE Stop-Loss kontrolü
#                 sl_hit = (
#                     (bar_low <= pos.current_stop_loss)
#                     if is_long
#                     else (bar_high >= pos.current_stop_loss)
#                 )
#                 if sl_hit:
#                     ideal_sl = (
#                         min(bar_open, pos.current_stop_loss)
#                         if is_long
#                         else max(bar_open, pos.current_stop_loss)
#                     )
#                     cash_delta = self._close_partial(
#                         pos=pos,
#                         close_qty=pos.remaining_quantity,
#                         ideal_exit_price=ideal_sl,
#                         is_limit_order=False,
#                     )
#                     account.realized_equity_usd += cash_delta
#                     account.daily_realized_pnl_usd += cash_delta

#                     reason = (
#                         "BREAKEVEN_STOP"
#                         if (pos.tp1_hit and self.cfg.move_sl_to_breakeven_after_tp1)
#                         else "STOP_LOSS"
#                     )
#                     closed_records.append(
#                         self._finalize_closed_trade(pos, bar_close_utc, reason)
#                     )
#                     position_closed = True
#                     break

#                 # 2. Kademeli TP1 -> TP2 -> TP3 kontrolü
#                 tp1_now = False
#                 if not pos.tp1_hit:
#                     hit_1 = (bar_high >= pos.tp1) if is_long else (bar_low <= pos.tp1)
#                     if hit_1:
#                         qty_1 = pos.initial_quantity * self.cfg.tp1_close_ratio
#                         cash_delta = self._close_partial(
#                             pos, qty_1, pos.tp1, is_limit_order=True
#                         )
#                         account.realized_equity_usd += cash_delta
#                         account.daily_realized_pnl_usd += cash_delta
#                         pos.tp1_hit = True
#                         tp1_now = True

#                 if pos.tp1_hit and (not pos.tp2_hit) and pos.remaining_quantity > 1e-12:
#                     hit_2 = (bar_high >= pos.tp2) if is_long else (bar_low <= pos.tp2)
#                     if hit_2:
#                         qty_2 = pos.initial_quantity * self.cfg.tp2_close_ratio
#                         cash_delta = self._close_partial(
#                             pos, qty_2, pos.tp2, is_limit_order=True
#                         )
#                         account.realized_equity_usd += cash_delta
#                         account.daily_realized_pnl_usd += cash_delta
#                         pos.tp2_hit = True

#                 if pos.tp2_hit and (not pos.tp3_hit) and pos.remaining_quantity > 1e-12:
#                     hit_3 = (bar_high >= pos.tp3) if is_long else (bar_low <= pos.tp3)
#                     if hit_3:
#                         cash_delta = self._close_partial(
#                             pos, pos.remaining_quantity, pos.tp3, is_limit_order=True
#                         )
#                         account.realized_equity_usd += cash_delta
#                         account.daily_realized_pnl_usd += cash_delta
#                         pos.tp3_hit = True

#                 if (
#                     tp1_now
#                     and self.cfg.move_sl_to_breakeven_after_tp1
#                     and pos.remaining_quantity > 1e-12
#                 ):
#                     pos.current_stop_loss = pos.entry_price

#                 if pos.remaining_quantity <= 1e-12:
#                     closed_records.append(
#                         self._finalize_closed_trade(pos, bar_close_utc, "TP3_FULL")
#                     )
#                     position_closed = True
#                     break

#                 # 3. Maksimum taşıma süresi (48 saat)
#                 if (
#                     self.cfg.max_holding_bars_15m > 0
#                     and pos.bars_held >= self.cfg.max_holding_bars_15m
#                 ):
#                     cash_delta = self._close_partial(
#                         pos=pos,
#                         close_qty=pos.remaining_quantity,
#                         ideal_exit_price=bar_close,
#                         is_limit_order=False,
#                     )
#                     account.realized_equity_usd += cash_delta
#                     account.daily_realized_pnl_usd += cash_delta
#                     closed_records.append(
#                         self._finalize_closed_trade(pos, bar_close_utc, "TIME_EXIT")
#                     )
#                     position_closed = True
#                     break

#             if not position_closed:
#                 self.store.upsert_position(pos)

#         self.store.save_account(account, now_utc=ref_utc)
#         return closed_records

#     def get_performance_summary(self, now_utc: datetime | None = None) -> dict[str, float | int]:
#         """/rapor komutu için kümülatif paper trading istatistiklerini hesaplar."""
#         account = self.store.get_account(now_utc=now_utc)
#         open_positions = self.store.get_open_positions()
#         closed_trades = self.store.get_closed_trades()

#         unreal = sum(p.unrealized_pnl() for p in open_positions)
#         equity = account.realized_equity_usd + unreal
#         realized_pnl = account.realized_equity_usd - account.initial_equity_usd
#         return_pct = (
#             ((equity - account.initial_equity_usd) / account.initial_equity_usd) * 100.0
#             if account.initial_equity_usd > 0.0
#             else 0.0
#         )

#         wins = [t for t in closed_trades if t.net_pnl_usd > 1e-9]
#         losses = [t for t in closed_trades if t.net_pnl_usd < -1e-9]
#         gross_win = sum(t.net_pnl_usd for t in wins)
#         gross_loss = abs(sum(t.net_pnl_usd for t in losses))
#         pf = (gross_win / gross_loss) if gross_loss > 0.0 else (99.0 if gross_win > 0.0 else 0.0)
#         win_rate = (len(wins) / len(closed_trades) * 100.0) if closed_trades else 0.0
#         total_costs = sum(t.commission_usd + t.slippage_usd for t in closed_trades)

#         return {
#             "initial_equity_usd": account.initial_equity_usd,
#             "equity_usd": equity,
#             "return_pct": return_pct,
#             "realized_pnl_usd": realized_pnl,
#             "unrealized_pnl_usd": unreal,
#             "total_trades": len(closed_trades),
#             "winning_trades": len(wins),
#             "losing_trades": len(losses),
#             "win_rate_pct": win_rate,
#             "profit_factor": pf,
#             "total_costs_usd": total_costs,
#             "open_positions_count": len(open_positions),
#         }













"""Paper trading emir yürütme ve açık pozisyon yaşam döngüsü yöneticisi.

H1b BacktestEngine ile birebir tutarlı muhasebe ve yürütme uygular:
- 'limit' modunda giriş bölgesinin geri çekilme kenarına Maker (%0.02, 0 slippage) limit emri konur.
- Açılış boşluğuyla limit içine girilirse muhafazakâr olarak Taker + slippage uygulanır.
- Dolum mumunda SL kontrol edilir ama aynı mumda TP sayılmaz (sıfır look-ahead).
- Kademeli TP1 (%40), TP2 (%30), TP3 (%30) limit (maker) olarak kapatılır.
- TP1 sonrası stop başabaşa çekilir; TP2 sonrası stop TP1 seviyesine çekilir (PROFIT_LOCK_STOP).
- Aynı mumda hem SL hem TP görülürse muhafazakâr olarak önce SL tetiklenir.
"""

from __future__ import annotations

from datetime import datetime

import pandas as pd

from src.backtest.costs import apply_slippage, calculate_commission
from src.core.config import AssetProfile, PaperTradingSettings
from src.core.time_utils import ensure_utc, ms_to_utc, utc_now
from src.execution.store import (
    PaperClosedTradeRecord,
    PaperPendingLimitRecord,
    PaperPositionRecord,
    PaperTradingStore,
)
from src.risk.manager import RiskManager
from src.risk.models import (
    PortfolioState,
    RiskDecision,
    ScheduledMacroEvent,
    SymbolTradingRules,
)
from src.strategy.models import MTFAlignment, SignalDirection, TradeSignal


class PaperBroker:
    """Sanal limit emirlerini ve açık pozisyonları yöneten paper trading motoru."""

    def __init__(
        self,
        store: PaperTradingStore,
        cfg: PaperTradingSettings,
        *,
        require_limit_trade_through: bool = False,
        limit_trade_through_bps: float = 1.0,
        allow_limit_gap_taker_fill: bool = True,
    ) -> None:
        self.store = store
        self.cfg = cfg
        self.require_limit_trade_through = bool(require_limit_trade_through)
        self.limit_trade_through_bps = float(limit_trade_through_bps)
        self.allow_limit_gap_taker_fill = bool(allow_limit_gap_taker_fill)
        self.last_cancelled_gap_assets: set[str] = set()

    def configure_limit_execution(
        self,
        *,
        require_trade_through: bool,
        trade_through_bps: float = 1.0,
        allow_gap_taker_fill: bool = False,
    ) -> None:
        """UNI_P2 / P0 backtest paritesi icin pasif limit dolum kurallarini ayarlar."""
        self.require_limit_trade_through = bool(require_trade_through)
        self.limit_trade_through_bps = float(trade_through_bps)
        self.allow_limit_gap_taker_fill = bool(allow_gap_taker_fill)

    def get_portfolio_state(self, now_utc: datetime | None = None) -> PortfolioState:
        """RiskManager'ın beklediği canlı sanal portföy fotoğrafını üretir."""
        account = self.store.get_account(now_utc=now_utc)
        open_records = self.store.get_open_positions()

        total_unreal = sum(p.unrealized_pnl() for p in open_records)
        used_margin = sum(p.current_margin_usd for p in open_records)

        equity = max(0.0, account.realized_equity_usd + total_unreal)
        free_margin = max(0.0, account.realized_equity_usd - used_margin)

        return PortfolioState(
            equity_usd=equity,
            free_margin_usd=free_margin,
            daily_realized_pnl_usd=account.daily_realized_pnl_usd,
            daily_unrealized_pnl_usd=total_unreal,
            open_positions=[p.to_open_position() for p in open_records],
        )

    def place_pending_limit(
        self,
        signal: TradeSignal,
        candle_open_ms: int,
        now_utc: datetime | None = None,
        *,
        bars_remaining_override: int | None = None,
    ) -> PaperPendingLimitRecord:
        """Sinyalin geri çekilme kenarına kalıcı Maker limit emri yerleştirir."""
        if (
            signal.stop_loss is None
            or signal.tp1 is None
            or signal.tp2 is None
            or signal.tp3 is None
        ):
            raise ValueError("Limit emri için sinyal SL/TP seviyeleri eksik.")

        if signal.direction == SignalDirection.LONG and signal.entry_zone_low is not None:
            lim_px = float(signal.entry_zone_low)
        elif signal.direction == SignalDirection.SHORT and signal.entry_zone_high is not None:
            lim_px = float(signal.entry_zone_high)
        elif signal.entry_price is not None:
            lim_px = float(signal.entry_price)
        else:
            raise ValueError("Limit emri için geçerli fiyat seviyesi bulunamadı.")

        ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
        order = PaperPendingLimitRecord(
            asset=signal.asset.upper(),
            symbol=signal.symbol.upper(),
            asset_class=signal.asset_class,
            direction=signal.direction,
            created_at_utc=ref_utc,
            last_bar_open_ms=int(candle_open_ms),
            limit_price=lim_px,
            stop_loss=float(signal.stop_loss),
            tp1=float(signal.tp1),
            tp2=float(signal.tp2),
            tp3=float(signal.tp3),
            bars_remaining=(
                max(1, int(bars_remaining_override))
                if bars_remaining_override is not None
                else max(1, int(self.cfg.limit_expiry_bars_15m))
            ),
            signal_score=float(signal.score),
            mtf_alignment_level=signal.mtf_alignment.alignment_level,
            entry_regime_1h=signal.mtf_alignment.setup_1h_regime,
            risk_per_trade_pct=float(signal.risk_per_trade_pct),
            max_leverage_cap=int(signal.max_leverage_cap),
        )
        self.store.upsert_pending_limit(order)
        return order

    def open_position(
        self,
        decision: RiskDecision,
        candle_open_ms: int,
        now_utc: datetime | None = None,
        *,
        fee_rate_override: float | None = None,
        apply_entry_slippage: bool = True,
        ideal_entry_override: float | None = None,
        entered_via_limit: bool = False,
        initial_last_bar_open_ms: int | None = None,
    ) -> PaperPositionRecord:
        """RiskManager tarafından onaylanan sinyali paper pozisyon olarak açar."""
        if not decision.approved or decision.position_plan is None:
            raise ValueError("Onaylanmamış sinyal için paper pozisyon açılamaz.")

        sig = decision.signal
        plan = decision.position_plan
        if (
            sig.entry_price is None
            or sig.stop_loss is None
            or sig.tp1 is None
            or sig.tp2 is None
            or sig.tp3 is None
        ):
            raise ValueError("Sinyal fiyat seviyeleri eksik.")

        ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
        account = self.store.get_account(now_utc=ref_utc)

        if apply_entry_slippage:
            ideal_entry = float(sig.entry_price)
            exec_entry = apply_slippage(
                price=ideal_entry,
                direction=sig.direction,
                is_entry=True,
                slippage_bps=self.cfg.slippage_bps,
            )
        else:
            exec_entry = float(sig.entry_price)
            ideal_entry = float(
                ideal_entry_override if ideal_entry_override is not None else exec_entry
            )

        fee_rate = (
            self.cfg.taker_fee_rate if fee_rate_override is None else float(fee_rate_override)
        )
        entry_slip_usd = abs(exec_entry - ideal_entry) * plan.quantity
        entry_comm_usd = calculate_commission(exec_entry * plan.quantity, fee_rate)

        account.realized_equity_usd -= entry_comm_usd
        account.daily_realized_pnl_usd -= entry_comm_usd
        self.store.save_account(account, now_utc=ref_utc)

        last_bar_ms = (
            int(candle_open_ms)
            if initial_last_bar_open_ms is None
            else int(initial_last_bar_open_ms)
        )
        pos = PaperPositionRecord(
            asset=sig.asset.upper(),
            symbol=sig.symbol.upper(),
            asset_class=sig.asset_class,
            direction=sig.direction,
            entry_time_utc=ref_utc,
            last_bar_open_ms=last_bar_ms,
            ideal_entry_price=ideal_entry,
            entry_price=exec_entry,
            initial_stop_loss=float(sig.stop_loss),
            current_stop_loss=float(sig.stop_loss),
            tp1=float(sig.tp1),
            tp2=float(sig.tp2),
            tp3=float(sig.tp3),
            initial_quantity=plan.quantity,
            remaining_quantity=plan.quantity,
            leverage=plan.leverage,
            initial_margin_usd=plan.margin_usd,
            planned_risk_usd=plan.actual_risk_usd,
            last_mark_price=exec_entry,
            total_commission_usd=entry_comm_usd,
            total_slippage_usd=entry_slip_usd,
            signal_score=sig.score,
            mtf_alignment_level=sig.mtf_alignment.alignment_level,
            entry_regime_1h=sig.mtf_alignment.setup_1h_regime,
            entry_bar_open_ms=int(candle_open_ms),
            entered_via_limit=entered_via_limit,
        )
        self.store.upsert_position(pos)
        return pos

    def process_pending_limits(
        self,
        latest_15m_by_asset: dict[str, pd.DataFrame],
        asset_profiles: dict[str, AssetProfile],
        risk_manager: RiskManager,
        symbol_rules: dict[str, SymbolTradingRules] | None = None,
        macro_events: list[ScheduledMacroEvent] | None = None,
        now_utc: datetime | None = None,
    ) -> list[PaperPositionRecord]:
        """Bekleyen geri çekilme limit emirlerini yeni kapanan 15m mumlarıyla değerlendirir."""
        self.last_cancelled_gap_assets = set()
        pending_orders = self.store.get_pending_limits()
        if not pending_orders:
            return []

        ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
        open_assets = {p.asset for p in self.store.get_open_positions()}
        filled_positions: list[PaperPositionRecord] = []
        rules_map = symbol_rules or {}

        for order in pending_orders:
            if order.asset in open_assets:
                self.store.delete_pending_limit(order.asset)
                continue

            profile = asset_profiles.get(order.asset)
            df_15m = latest_15m_by_asset.get(order.asset)
            if profile is None or df_15m is None or df_15m.empty:
                continue

            new_bars = df_15m[df_15m["open_time_ms"] > order.last_bar_open_ms].sort_values(
                "open_time_ms"
            )
            if new_bars.empty:
                continue

            is_long = order.direction == SignalDirection.LONG
            order_resolved = False

            for bar in new_bars.itertuples(index=False):
                bar_open_ms = int(bar.open_time_ms)
                bar_open_utc = ms_to_utc(bar_open_ms)
                b_open = float(bar.open)
                b_high = float(bar.high)
                b_low = float(bar.low)
                lim_px = order.limit_price

                order.last_bar_open_ms = bar_open_ms

                # Açılış zaten TP1'i veya SL'yi aştıysa emri iptal et
                if is_long and (b_open >= order.tp1 or b_open <= order.stop_loss):
                    self.store.delete_pending_limit(order.asset)
                    order_resolved = True
                    break
                if (not is_long) and (b_open <= order.tp1 or b_open >= order.stop_loss):
                    self.store.delete_pending_limit(order.asset)
                    order_resolved = True
                    break

                fill_kind: str | None = None
                tt_frac = max(0.0, self.limit_trade_through_bps) / 10_000.0
                if is_long and b_open > lim_px:
                    maker_hit = (b_low < lim_px * (1.0 - tt_frac)) if self.require_limit_trade_through else (b_low <= lim_px)
                    if maker_hit:
                        fill_kind = "maker"
                elif (not is_long) and b_open < lim_px:
                    maker_hit = (b_high > lim_px * (1.0 + tt_frac)) if self.require_limit_trade_through else (b_high >= lim_px)
                    if maker_hit:
                        fill_kind = "maker"
                elif (is_long and b_open <= lim_px) or ((not is_long) and b_open >= lim_px):
                    if self.allow_limit_gap_taker_fill:
                        fill_kind = "taker_gap"
                    else:
                        self.store.delete_pending_limit(order.asset)
                        self.last_cancelled_gap_assets.add(order.asset)
                        order_resolved = True
                        break

                if fill_kind is not None:
                    self.store.delete_pending_limit(order.asset)
                    order_resolved = True

                    if fill_kind == "maker":
                        ideal_entry = lim_px
                        exec_entry = lim_px
                        fee_rate = self.cfg.maker_fee_rate
                        is_limit_fill = True
                    else:
                        ideal_entry = b_open
                        exec_entry = apply_slippage(
                            price=b_open,
                            direction=order.direction,
                            is_entry=True,
                            slippage_bps=self.cfg.slippage_bps,
                        )
                        fee_rate = self.cfg.taker_fee_rate
                        is_limit_fill = False

                    if is_long and (exec_entry <= order.stop_loss or exec_entry >= order.tp1):
                        break
                    if (not is_long) and (exec_entry >= order.stop_loss or exec_entry <= order.tp1):
                        break

                    stop_dist = abs(exec_entry - order.stop_loss)
                    stop_pct = (stop_dist / exec_entry) * 100.0
                    rr1 = abs(order.tp1 - exec_entry) / stop_dist
                    rr2 = abs(order.tp2 - exec_entry) / stop_dist
                    rr3 = abs(order.tp3 - exec_entry) / stop_dist

                    sign = 1 if is_long else -1
                    mtf_stub = MTFAlignment(
                        macro_1d_bias=sign,
                        macro_4h_bias=sign,
                        setup_1h_bias=sign,
                        entry_15m_bias=sign,
                        macro_1d_regime=order.entry_regime_1h,
                        macro_4h_regime=order.entry_regime_1h,
                        setup_1h_regime=order.entry_regime_1h,
                        entry_15m_regime=order.entry_regime_1h,
                        allowed_direction=order.direction,
                        alignment_level=order.mtf_alignment_level,  # type: ignore[arg-type]
                        summary="Bekleyen geri çekilme limit emri dolumu.",
                    )
                    rebuilt_sig = TradeSignal(
                        asset=order.asset,
                        symbol=order.symbol,
                        asset_class=order.asset_class,
                        direction=order.direction,
                        score=order.signal_score,
                        confidence_label="STRONG" if order.signal_score >= 80.0 else "MODERATE",
                        mtf_alignment=mtf_stub,
                        category_scores={},
                        entry_price=exec_entry,
                        entry_zone_low=lim_px,
                        entry_zone_high=lim_px,
                        stop_loss=order.stop_loss,
                        tp1=order.tp1,
                        tp2=order.tp2,
                        tp3=order.tp3,
                        stop_distance_pct=stop_pct,
                        rr_tp1=rr1,
                        rr_tp2=rr2,
                        rr_tp3=rr3,
                        risk_per_trade_pct=order.risk_per_trade_pct,
                        max_leverage_cap=order.max_leverage_cap,
                        recommended_leverage=None,
                        position_size=None,
                        candle_time_utc=bar_open_utc,
                        generated_at_utc=ref_utc,
                    )

                    portfolio = self.get_portfolio_state(now_utc=bar_open_utc)
                    is_single_tp_mr = (
                        abs(order.tp1 - order.tp2) < 1e-9
                        and abs(order.tp2 - order.tp3) < 1e-9
                        and str(order.entry_regime_1h).upper() == "RANGING"
                    )
                    decision = risk_manager.evaluate(
                        signal=rebuilt_sig,
                        profile=profile,
                        portfolio=portfolio,
                        now_utc=bar_open_utc,
                        macro_events=macro_events,
                        symbol_rules=rules_map.get(order.asset),
                        min_rr_override=0.95 if is_single_tp_mr else None,
                    )
                    if decision.approved and decision.position_plan is not None:
                        # initial_last_bar_open_ms = bar_open_ms - 1 sayesinde update_open_positions
                        # dolum mumunda da SL'yi muhafazakâr kontrol eder ama limit dolumunda TP saymaz
                        pos = self.open_position(
                            decision=decision,
                            candle_open_ms=bar_open_ms,
                            now_utc=bar_open_utc,
                            fee_rate_override=fee_rate,
                            apply_entry_slippage=False,
                            ideal_entry_override=ideal_entry,
                            entered_via_limit=is_limit_fill,
                            initial_last_bar_open_ms=bar_open_ms - 1,
                        )
                        open_assets.add(order.asset)
                        filled_positions.append(pos)
                    break

                order.bars_remaining -= 1
                if order.bars_remaining <= 0:
                    self.store.delete_pending_limit(order.asset)
                    order_resolved = True
                    break

            if not order_resolved:
                self.store.upsert_pending_limit(order)

        return filled_positions

    def _close_partial(
        self,
        pos: PaperPositionRecord,
        close_qty: float,
        ideal_exit_price: float,
        is_limit_order: bool,
    ) -> float:
        qty = min(close_qty, pos.remaining_quantity)
        if qty <= 0.0:
            return 0.0

        if is_limit_order:
            exec_exit = float(ideal_exit_price)
            fee_rate = self.cfg.maker_fee_rate
        else:
            exec_exit = apply_slippage(
                price=ideal_exit_price,
                direction=pos.direction,
                is_entry=False,
                slippage_bps=self.cfg.slippage_bps,
            )
            fee_rate = self.cfg.taker_fee_rate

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

    def _finalize_closed_trade(
        self,
        pos: PaperPositionRecord,
        exit_time_utc: datetime,
        exit_reason: str,
    ) -> PaperClosedTradeRecord:
        avg_exit = (
            pos.weighted_exit_price_sum / pos.closed_quantity_sum
            if pos.closed_quantity_sum > 0.0
            else pos.entry_price
        )
        net_pnl = (
            pos.realized_ideal_gross_pnl
            - pos.total_slippage_usd
            - pos.total_commission_usd
        )
        r_mult = net_pnl / pos.planned_risk_usd if pos.planned_risk_usd > 0.0 else 0.0

        self.store.delete_position(pos.asset)
        return self.store.insert_closed_trade(
            pos=pos,
            exit_time_utc=exit_time_utc,
            avg_exit_price=avg_exit,
            net_pnl_usd=net_pnl,
            r_multiple=r_mult,
            exit_reason=exit_reason,
        )

    def update_open_positions(
        self,
        latest_15m_by_asset: dict[str, pd.DataFrame],
        now_utc: datetime | None = None,
    ) -> list[PaperClosedTradeRecord]:
        """Açık paper pozisyonları yeni kapanan 15m mumlarına göre günceller."""
        ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
        open_positions = self.store.get_open_positions()
        if not open_positions:
            return []

        account = self.store.get_account(now_utc=ref_utc)
        closed_records: list[PaperClosedTradeRecord] = []

        for pos in open_positions:
            df_15m = latest_15m_by_asset.get(pos.asset)
            if df_15m is None or df_15m.empty:
                continue

            new_bars = df_15m[df_15m["open_time_ms"] > pos.last_bar_open_ms].sort_values(
                "open_time_ms"
            )
            if new_bars.empty:
                continue

            position_closed = False
            for bar in new_bars.itertuples(index=False):
                bar_open_ms = int(bar.open_time_ms)
                bar_close_utc = ms_to_utc(int(bar.close_time_ms) + 1)
                bar_open = float(bar.open)
                bar_high = float(bar.high)
                bar_low = float(bar.low)
                bar_close = float(bar.close)

                pos.last_bar_open_ms = bar_open_ms
                pos.bars_held += 1
                pos.last_mark_price = bar_close

                is_long = pos.direction == SignalDirection.LONG

                # 1. Muhafazakâr kural: ÖNCE Stop-Loss kontrolü
                sl_hit = (
                    (bar_low <= pos.current_stop_loss)
                    if is_long
                    else (bar_high >= pos.current_stop_loss)
                )
                if sl_hit:
                    ideal_sl = (
                        min(bar_open, pos.current_stop_loss)
                        if is_long
                        else max(bar_open, pos.current_stop_loss)
                    )
                    cash_delta = self._close_partial(
                        pos=pos,
                        close_qty=pos.remaining_quantity,
                        ideal_exit_price=ideal_sl,
                        is_limit_order=False,
                    )
                    account.realized_equity_usd += cash_delta
                    account.daily_realized_pnl_usd += cash_delta

                    if pos.tp2_hit and self.cfg.move_sl_to_tp1_after_tp2:
                        reason = "PROFIT_LOCK_STOP"
                    elif pos.tp1_hit and self.cfg.move_sl_to_breakeven_after_tp1:
                        reason = "BREAKEVEN_STOP"
                    else:
                        reason = "STOP_LOSS"
                    closed_records.append(
                        self._finalize_closed_trade(pos, bar_close_utc, reason)
                    )
                    position_closed = True
                    break

                # Limit dolum mumunda mum içi sıra belirsizliğine karşı TP sayma (BacktestEngine ile birebir)
                if pos.entered_via_limit and bar_open_ms == pos.entry_bar_open_ms:
                    continue

                # 2. Kademeli TP1 -> TP2 -> TP3 kontrolü
                tp1_now = False
                tp2_now = False
                if not pos.tp1_hit:
                    hit_1 = (bar_high >= pos.tp1) if is_long else (bar_low <= pos.tp1)
                    if hit_1:
                        qty_1 = pos.initial_quantity * self.cfg.tp1_close_ratio
                        cash_delta = self._close_partial(
                            pos, qty_1, pos.tp1, is_limit_order=True
                        )
                        account.realized_equity_usd += cash_delta
                        account.daily_realized_pnl_usd += cash_delta
                        pos.tp1_hit = True
                        tp1_now = True

                if pos.tp1_hit and (not pos.tp2_hit) and pos.remaining_quantity > 1e-12:
                    hit_2 = (bar_high >= pos.tp2) if is_long else (bar_low <= pos.tp2)
                    if hit_2:
                        qty_2 = pos.initial_quantity * self.cfg.tp2_close_ratio
                        cash_delta = self._close_partial(
                            pos, qty_2, pos.tp2, is_limit_order=True
                        )
                        account.realized_equity_usd += cash_delta
                        account.daily_realized_pnl_usd += cash_delta
                        pos.tp2_hit = True
                        tp2_now = True

                if pos.tp2_hit and (not pos.tp3_hit) and pos.remaining_quantity > 1e-12:
                    hit_3 = (bar_high >= pos.tp3) if is_long else (bar_low <= pos.tp3)
                    if hit_3:
                        cash_delta = self._close_partial(
                            pos, pos.remaining_quantity, pos.tp3, is_limit_order=True
                        )
                        account.realized_equity_usd += cash_delta
                        account.daily_realized_pnl_usd += cash_delta
                        pos.tp3_hit = True

                if (
                    tp2_now
                    and self.cfg.move_sl_to_tp1_after_tp2
                    and pos.remaining_quantity > 1e-12
                ):
                    if (is_long and pos.tp1 > pos.current_stop_loss) or (
                        (not is_long) and pos.tp1 < pos.current_stop_loss
                    ):
                        pos.current_stop_loss = pos.tp1
                elif (
                    tp1_now
                    and self.cfg.move_sl_to_breakeven_after_tp1
                    and pos.remaining_quantity > 1e-12
                ):
                    if (is_long and pos.entry_price > pos.current_stop_loss) or (
                        (not is_long) and pos.entry_price < pos.current_stop_loss
                    ):
                        pos.current_stop_loss = pos.entry_price

                if pos.remaining_quantity <= 1e-12:
                    closed_records.append(
                        self._finalize_closed_trade(pos, bar_close_utc, "TP3_FULL")
                    )
                    position_closed = True
                    break

                # 3. Maksimum taşıma süresi (48 saat)
                if (
                    self.cfg.max_holding_bars_15m > 0
                    and pos.bars_held >= self.cfg.max_holding_bars_15m
                ):
                    cash_delta = self._close_partial(
                        pos=pos,
                        close_qty=pos.remaining_quantity,
                        ideal_exit_price=bar_close,
                        is_limit_order=False,
                    )
                    account.realized_equity_usd += cash_delta
                    account.daily_realized_pnl_usd += cash_delta
                    closed_records.append(
                        self._finalize_closed_trade(pos, bar_close_utc, "TIME_EXIT")
                    )
                    position_closed = True
                    break

            if not position_closed:
                self.store.upsert_position(pos)

        self.store.save_account(account, now_utc=ref_utc)
        return closed_records

    def get_performance_summary(self, now_utc: datetime | None = None) -> dict[str, float | int]:
        """/rapor komutu için kümülatif paper trading istatistiklerini hesaplar."""
        account = self.store.get_account(now_utc=now_utc)
        open_positions = self.store.get_open_positions()
        pending_limits = self.store.get_pending_limits()
        closed_trades = self.store.get_closed_trades()

        unreal = sum(p.unrealized_pnl() for p in open_positions)
        equity = account.realized_equity_usd + unreal
        realized_pnl = account.realized_equity_usd - account.initial_equity_usd
        return_pct = (
            ((equity - account.initial_equity_usd) / account.initial_equity_usd) * 100.0
            if account.initial_equity_usd > 0.0
            else 0.0
        )

        wins = [t for t in closed_trades if t.net_pnl_usd > 1e-9]
        losses = [t for t in closed_trades if t.net_pnl_usd < -1e-9]
        gross_win = sum(t.net_pnl_usd for t in wins)
        gross_loss = abs(sum(t.net_pnl_usd for t in losses))
        pf = (gross_win / gross_loss) if gross_loss > 0.0 else (99.0 if gross_win > 0.0 else 0.0)
        win_rate = (len(wins) / len(closed_trades) * 100.0) if closed_trades else 0.0
        total_costs = sum(t.commission_usd + t.slippage_usd for t in closed_trades)

        return {
            "initial_equity_usd": account.initial_equity_usd,
            "equity_usd": equity,
            "return_pct": return_pct,
            "realized_pnl_usd": realized_pnl,
            "unrealized_pnl_usd": unreal,
            "total_trades": len(closed_trades),
            "winning_trades": len(wins),
            "losing_trades": len(losses),
            "win_rate_pct": win_rate,
            "profit_factor": pf,
            "total_costs_usd": total_costs,
            "open_positions_count": len(open_positions),
            "pending_limits_count": len(pending_limits),
        }