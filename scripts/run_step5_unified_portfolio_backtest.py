from __future__ import annotations

import inspect
import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd

from scripts.run_p1_mean_rev_ablation import CRYPTO_SYMBOLS, _prepare_4h_frame
from src.backtest.costs import (
    apply_slippage,
    calculate_commission,
    calculate_funding_cost,
    funding_timestamps_crossed,
)
from src.backtest.engine import BacktestConfig
from src.backtest.quant_stats import compute_quant_report_metrics
from src.core.config import load_config
from src.core.time_utils import ms_to_utc
from src.data.storage import MarketDataStorage
from src.risk.portfolio_coordinator import (
    CoordinatorConfig,
    OpenPositionSnapshot,
    PortfolioCoordinator,
    PortfolioRiskState,
    RollingCorrelationTracker,
)
from src.strategy.base import StrategyIntent
from src.strategy.models import SignalDirection
from src.strategy.mtf import get_latest_closed_row_pos
from src.strategy.signal_engine import SignalEngine, prepare_timeframe_frame

ROOT = Path.cwd()
DB_PATH = ROOT / "data/market_data.db"
REPORT_PATH = ROOT / "reports/unified_portfolio_backtest.md"
EXP_LOG_PATH = ROOT / "data/experiment_log.jsonl"

INITIAL_EQUITY = 1000.0
RISK_PCT_PER_1R = 0.01
WARMUP_BARS_15M = 210
EMBARGO_BARS_15M = 384  # 4 gun = 384 x 15m bar


@dataclass(frozen=True)
class UnifiedScenario:
    scenario_id: str
    title: str
    enable_swing: bool
    mr_mode: Literal["none", "base", "exp_c1"]
    max_heat_r: float = 2.0
    max_corr_group_heat_r: float = 1.5
    max_open_positions: int = 3
    max_same_dir_crypto: int = 2
    swing_risk_r: float = 1.0
    mr_risk_r: float = 0.75
    dd_brake_threshold_pct: float | None = None
    dd_brake_mult: float = 0.5


def _build_signal_engine(config: Any) -> SignalEngine:
    params = inspect.signature(SignalEngine.__init__).parameters
    kwargs: dict[str, Any] = {}
    if "strategy_cfg" in params:
        kwargs["strategy_cfg"] = config.strategy
    elif "cfg" in params:
        kwargs["cfg"] = config.strategy
    if "risk_cfg" in params:
        kwargs["risk_cfg"] = config.settings.risk
    if "safety_cfg" in params:
        kwargs["safety_cfg"] = config.settings.safety
    return SignalEngine(**kwargs)


def _lookup_fr(f_times: np.ndarray, f_rates: np.ndarray, boundary_ms: int) -> float:
    if len(f_times) == 0:
        return 0.0001
    idx = int(np.searchsorted(f_times, boundary_ms, side="right")) - 1
    return float(f_rates[idx]) if idx >= 0 else 0.0001


def _precompute_causal_signals(
    config: Any,
    swing_frames: dict[str, dict[str, pd.DataFrame]],
    swing_profiles: dict[str, Any],
    mr_frames_4h: dict[str, pd.DataFrame],
    timeline_15m: list[int],
) -> tuple[
    dict[int, list[dict[str, Any]]],
    dict[int, list[dict[str, Any]]],
    dict[int, list[dict[str, Any]]],
]:
    """
    Sifir look-ahead on-hesaplama:
    - Swing sinyalleri (ETH, SOL) yalnizca kapanan 15m/1h/4h/1d verisi ve kendi sinyal cooldown'u ile uretilir.
    - Mean-Rev 4h sinyalleri (BTC, ETH, SOL) yalnizca ilgili 4h mumunun kapandigi 15m barda uretilir.
    """
    signal_engine = _build_signal_engine(config)
    swing_by_ts: dict[int, list[dict[str, Any]]] = {}
    mr_base_by_ts: dict[int, list[dict[str, Any]]] = {}
    mr_c1_by_ts: dict[int, list[dict[str, Any]]] = {}

    # 1. Swing (ETH, SOL) sinyalleri
    for asset in ("ETH", "SOL"):
        if asset not in swing_frames:
            continue
        fr = swing_frames[asset]
        prof = swing_profiles[asset]
        df_15m = fr["15m"]
        close_1d = fr["1d"]["close_time_ms"].to_numpy(dtype=np.int64)
        close_4h = fr["4h"]["close_time_ms"].to_numpy(dtype=np.int64)
        close_1h = fr["1h"]["close_time_ms"].to_numpy(dtype=np.int64)
        last_sig_by_dir: dict[SignalDirection, datetime] = {}

        for pos in range(WARMUP_BARS_15M, len(df_15m)):
            row_15m = df_15m.iloc[pos]
            entry_close_ms = int(row_15m["close_time_ms"])
            p1d = get_latest_closed_row_pos(close_1d, entry_close_ms)
            p4h = get_latest_closed_row_pos(close_4h, entry_close_ms)
            p1h = get_latest_closed_row_pos(close_1h, entry_close_ms)
            if p1d is None or p4h is None or p1h is None:
                continue
            prev_15m = df_15m.iloc[pos - 1]
            sig = signal_engine.evaluate_snapshot(
                asset=asset,
                profile=prof,
                row_1d=fr["1d"].iloc[p1d],
                row_4h=fr["4h"].iloc[p4h],
                row_1h=fr["1h"].iloc[p1h],
                row_15m=row_15m,
                prev_15m=prev_15m,
                last_signal_time_by_dir=last_sig_by_dir,
            )
            if sig.is_actionable and sig.generated_at_utc is not None:
                last_sig_by_dir[sig.direction] = sig.generated_at_utc
                is_long = sig.direction == SignalDirection.LONG
                lim_px = (
                    float(sig.entry_zone_low)
                    if (is_long and sig.entry_zone_low is not None)
                    else float(sig.entry_zone_high)
                    if ((not is_long) and sig.entry_zone_high is not None)
                    else float(sig.entry_price or 0.0)
                )
                sl_px = float(sig.stop_loss or 0.0)
                tp1_px = float(sig.tp1 or 0.0)
                tp2_px = float(sig.tp2) if sig.tp2 is not None else None
                tp3_px = float(sig.tp3) if sig.tp3 is not None else None
                if lim_px <= 0.0 or sl_px <= 0.0 or tp1_px <= 0.0:
                    continue
                if is_long and not (sl_px < lim_px < tp1_px):
                    continue
                if (not is_long) and not (tp1_px < lim_px < sl_px):
                    continue
                ts_ms = int(row_15m["open_time_ms"])
                swing_by_ts.setdefault(ts_ms, []).append(
                    {
                        "strategy_id": "swing_v1",
                        "asset": asset,
                        "symbol": prof.symbol.upper(),
                        "direction": "LONG" if is_long else "SHORT",
                        "limit_px": lim_px,
                        "sl_px": sl_px,
                        "tp1_px": tp1_px,
                        "tp2_px": tp2_px,
                        "tp3_px": tp3_px,
                        "score": float(sig.score),
                        "expiry_15m": 4,
                        "max_hold_15m": 192,
                        "signal_ts_ms": ts_ms,
                    }
                )

    # 2. Mean-Rev 4h (BTC, ETH, SOL) sinyalleri -> 4h mum kapanisinin denk geldigi 15m barina esle
    timeline_set = set(timeline_15m)
    for asset, sym in CRYPTO_SYMBOLS:
        df4 = mr_frames_4h[sym]
        for i in range(130, len(df4)):
            row = df4.iloc[i]
            if str(row["hyst_regime"]) != "RANGING":
                continue
            z = row["zscore20"]
            atr = float(row["atr"]) if pd.notna(row.get("atr")) else 0.0
            close_px = float(row["close"])
            if pd.isna(z) or atr <= 0.0 or close_px <= 0.0:
                continue

            if z <= -2.0:
                direction = "LONG"
                lim_px = close_px * (1.0 - 0.0002)
                sl_px = lim_px - 2.0 * atr
                tp1_px = lim_px + 2.0 * atr
            elif z >= 2.0:
                direction = "SHORT"
                lim_px = close_px * (1.0 + 0.0002)
                sl_px = lim_px + 2.0 * atr
                tp1_px = lim_px - 2.0 * atr
            else:
                continue

            if sl_px <= 0.0 or tp1_px <= 0.0:
                continue

            # 4h barin son 15m mumunun open_time_ms degeri = close_time_ms + 1 - 15dk
            last_15m_open_ms = int(row["close_time_ms"]) + 1 - 15 * 60 * 1000
            if last_15m_open_ms not in timeline_set:
                continue

            score = round(min(95.0, 70.0 + (abs(float(z)) - 2.0) * 15.0), 2)
            payload = {
                "strategy_id": "mean_rev_4h_v1",
                "asset": asset,
                "symbol": sym,
                "direction": direction,
                "limit_px": lim_px,
                "sl_px": sl_px,
                "tp1_px": tp1_px,
                "tp2_px": None,
                "tp3_px": None,
                "score": score,
                "expiry_15m": 16,      # 1 adet 4h bar
                "max_hold_15m": 384,   # 24 adet 4h bar = 96 saat
                "signal_ts_ms": last_15m_open_ms,
                "bar_4h_idx": i,
            }
            mr_base_by_ts.setdefault(last_15m_open_ms, []).append(payload)

            # EXP-C1: Nedensel 90g %5/%95 Funding filtresi
            fv, fp05, fp95 = row["funding_latest"], row["funding_p05_90d"], row["funding_p95_90d"]
            if pd.notna(fv) and pd.notna(fp05) and pd.notna(fp95):
                if (direction == "LONG" and float(fv) <= float(fp05)) or (
                    direction == "SHORT" and float(fv) >= float(fp95)
                ):
                    mr_c1_by_ts.setdefault(last_15m_open_ms, []).append(payload)

    return swing_by_ts, mr_base_by_ts, mr_c1_by_ts


def run_unified_simulation(
    *,
    scenario: UnifiedScenario,
    bars_15m_by_sym: dict[str, dict[int, tuple[float, float, float, float, int]]],
    mr_frames_4h: dict[str, pd.DataFrame],
    funding_lookup: dict[str, tuple[np.ndarray, np.ndarray]],
    max_lev_by_sym: dict[str, float],
    swing_by_ts: dict[int, list[dict[str, Any]]],
    mr_by_ts: dict[int, list[dict[str, Any]]],
    timeline_15m: list[int],
    start_ts_ms: int | None = None,
    end_ts_ms: int | None = None,
    cost_mult: float = 1.0,
    n_trials: int = 6,
    include_details: bool = False,
) -> dict[str, Any]:
    """
    Tek $1,000 kasa + tek PortfolioCoordinator 2.0 altinda birlesik 15m event-driven portfoy simulasyonu.
    """
    bt_def = BacktestConfig()
    tp1_pct = float(getattr(bt_def, "tp1_close_pct", 0.40))
    tp2_pct = float(getattr(bt_def, "tp2_close_pct", 0.35))
    be_buf = float(getattr(bt_def, "breakeven_fee_buffer_pct", 0.10)) / 100.0
    move_be_after_tp1 = bool(getattr(bt_def, "move_sl_to_breakeven_after_tp1", True))

    maker_fee = 0.0002 * cost_mult
    taker_fee = 0.0005 * cost_mult
    slippage_bps = 3.0 * cost_mult
    tt_bps = 1.0 / 10_000.0

    ts_list = timeline_15m
    if start_ts_ms is not None:
        ts_list = [t for t in ts_list if t >= start_ts_ms]
    if end_ts_ms is not None:
        ts_list = [t for t in ts_list if t <= end_ts_ms]

    coord = PortfolioCoordinator(
        CoordinatorConfig(
            max_portfolio_heat_r=scenario.max_heat_r,
            max_open_positions=scenario.max_open_positions,
            max_positions_per_asset=1,
            max_same_direction_crypto=scenario.max_same_dir_crypto,
            default_strategy_budget_r=min(2.0, scenario.max_heat_r),
            max_correlated_group_heat_r=scenario.max_corr_group_heat_r,
            correlation_threshold=0.70,
            max_unrealized_drawdown_pct=10.0,
        )
    )
    corr_tracker = RollingCorrelationTracker(lookback_bars_4h=360, refresh_interval_ms=24 * 3600 * 1000)

    # 4h kapanis dizileri (korelasyon cache'i icin sifir look-ahead dilimleme)
    mr_close_ts = {sym: df["close_time_ms"].to_numpy(dtype=np.int64) for sym, df in mr_frames_4h.items()}
    mr_close_series = {sym: df.set_index("open_time_ms")["close"].astype(float) for sym, df in mr_frames_4h.items()}

    realized_equity = INITIAL_EQUITY
    peak_equity = INITIAL_EQUITY
    active: dict[str, dict[str, Any]] = {}
    pending_limits: dict[str, dict[str, Any]] = {}
    closed_trades: list[dict[str, Any]] = []
    equity_points: list[tuple[int, float]] = []
    mr_last_entry_bar4h: dict[str, int] = {}
    veto_counts: Counter[str] = Counter()
    approved_counts: Counter[str] = Counter()

    def _close_leg(pos: dict[str, Any], close_qty: float, ideal_px: float, is_maker: bool) -> float:
        qty = min(close_qty, pos["rem_qty"])
        if qty <= 1e-12:
            return 0.0
        sdir = SignalDirection.LONG if pos["direction"] == "LONG" else SignalDirection.SHORT
        if is_maker:
            exec_px, fee_rate = float(ideal_px), maker_fee
        else:
            exec_px = apply_slippage(ideal_px, sdir, is_entry=False, slippage_bps=slippage_bps)
            fee_rate = taker_fee
        slip_u = abs(ideal_px - exec_px) * qty
        comm_u = calculate_commission(exec_px * qty, fee_rate)
        if pos["direction"] == "LONG":
            gross = (ideal_px - pos["entry_px"]) * qty
            exec_pnl = (exec_px - pos["entry_px"]) * qty
        else:
            gross = (pos["entry_px"] - ideal_px) * qty
            exec_pnl = (pos["entry_px"] - exec_px) * qty
        pos["gross_pnl_usd"] += gross
        pos["slippage_usd"] += slip_u
        pos["commission_usd"] += comm_u
        pos["rem_qty"] = max(0.0, pos["rem_qty"] - qty)
        return exec_pnl - comm_u

    def _finalize(pos: dict[str, Any], ts_ms: int, reason: str) -> None:
        net_pnl = pos["gross_pnl_usd"] - pos["commission_usd"] - pos["slippage_usd"] - pos["funding_usd"]
        closed_trades.append(
            {
                "strategy_id": pos["strategy_id"],
                "asset": pos["asset"],
                "symbol": pos["symbol"],
                "direction": pos["direction"],
                "entry_ts_ms": pos["entry_ts_ms"],
                "exit_ts_ms": ts_ms,
                "bars_held": pos["bars_held_15m"],
                "notional_usd": pos["notional_usd"],
                "gross_pnl_usd": pos["gross_pnl_usd"],
                "commission_usd": pos["commission_usd"],
                "slippage_usd": pos["slippage_usd"],
                "funding_usd": pos["funding_usd"],
                "net_pnl_usd": net_pnl,
                "net_r": net_pnl / max(1e-9, pos["risk_usd"]),
                "exit_reason": reason,
            }
        )

    asset_cls_map = {sym: "crypto" for _a, sym in CRYPTO_SYMBOLS}

    for ts_ms in ts_list:
        # ------------------------------------------------------------------
        # ADIM A: Bekleyen pasif limit emirlerini (Swing + Mean-Rev) t barinda yurut
        # ------------------------------------------------------------------
        for sym in list(pending_limits.keys()):
            ord_d = pending_limits.get(sym)
            if ord_d is None:
                continue
            if sym in active:
                pending_limits.pop(sym, None)
                continue
            bar = bars_15m_by_sym.get(sym, {}).get(ts_ms)
            if bar is None:
                continue
            b_open, b_high, b_low, b_close, _b_close_ms = bar
            lim_px = float(ord_d["limit_px"])
            is_long = ord_d["direction"] == "LONG"

            # Acilis TP1 veya SL'yi astiysa ya da limitin otesinde actiysa (no gap-taker) iptal et
            if is_long and (b_open >= ord_d["tp1_px"] or b_open <= ord_d["sl_px"] or b_open <= lim_px):
                pending_limits.pop(sym, None)
                continue
            if (not is_long) and (b_open <= ord_d["tp1_px"] or b_open >= ord_d["sl_px"] or b_open >= lim_px):
                pending_limits.pop(sym, None)
                continue

            filled = (
                (b_open > lim_px and b_low < lim_px * (1.0 - tt_bps))
                if is_long
                else (b_open < lim_px and b_high > lim_px * (1.0 + tt_bps))
            )
            if filled:
                pending_limits.pop(sym, None)
                risk_r = float(ord_d["risk_r"])
                risk_usd = realized_equity * RISK_PCT_PER_1R * risk_r
                stop_dist = abs(lim_px - float(ord_d["sl_px"]))
                if risk_usd <= 0.0 or stop_dist <= 1e-12:
                    continue
                qty = risk_usd / stop_dist
                max_notional = realized_equity * float(max_lev_by_sym.get(sym, 5.0))
                if qty * lim_px > max_notional and max_notional > 0.0:
                    qty = max_notional / lim_px
                notional = qty * lim_px
                e_comm = calculate_commission(notional, maker_fee)
                realized_equity -= e_comm
                if ord_d["strategy_id"] == "mean_rev_4h_v1" and "bar_4h_idx" in ord_d:
                    mr_last_entry_bar4h[sym] = int(ord_d["bar_4h_idx"])

                active[sym] = {
                    "strategy_id": ord_d["strategy_id"],
                    "asset": ord_d["asset"],
                    "symbol": sym,
                    "direction": ord_d["direction"],
                    "risk_r": risk_r,
                    "entry_ts_ms": ts_ms,
                    "last_bar_ms": ts_ms,
                    "entry_px": lim_px,
                    "sl_px": float(ord_d["sl_px"]),
                    "tp1_px": float(ord_d["tp1_px"]),
                    "tp2_px": ord_d["tp2_px"],
                    "tp3_px": ord_d["tp3_px"],
                    "init_qty": qty,
                    "rem_qty": qty,
                    "notional_usd": notional,
                    "risk_usd": risk_usd,
                    "gross_pnl_usd": 0.0,
                    "commission_usd": e_comm,
                    "slippage_usd": 0.0,
                    "funding_usd": 0.0,
                    "bars_held_15m": 0,
                    "max_hold_15m": int(ord_d["max_hold_15m"]),
                    "tp1_hit": False,
                    "tp2_hit": False,
                    "just_opened": True,
                    "last_mark": b_close,
                }
            else:
                ord_d["bars_remaining"] -= 1
                if ord_d["bars_remaining"] <= 0:
                    pending_limits.pop(sym, None)

        # ------------------------------------------------------------------
        # ADIM B: Acik pozisyonlari t 15m barinda yonet (Funding -> SL -> TP -> Time Exit)
        # ------------------------------------------------------------------
        for sym in list(active.keys()):
            pos = active[sym]
            bar = bars_15m_by_sym.get(sym, {}).get(ts_ms)
            if bar is None:
                continue
            b_open, b_high, b_low, b_close, _b_close_ms = bar
            is_long = pos["direction"] == "LONG"
            sdir = SignalDirection.LONG if is_long else SignalDirection.SHORT

            if ts_ms > pos["last_bar_ms"]:
                ft, frs = funding_lookup.get(sym, (np.array([], dtype=np.int64), np.array([], dtype=float)))
                for b_ms in funding_timestamps_crossed(pos["last_bar_ms"], ts_ms):
                    fc = calculate_funding_cost(pos["rem_qty"] * b_open, sdir, _lookup_fr(ft, frs, b_ms))
                    pos["funding_usd"] += fc
                    realized_equity -= fc

            pos["last_bar_ms"] = ts_ms
            pos["bars_held_15m"] += 1
            pos["last_mark"] = b_close
            opened_now = pos["just_opened"]
            pos["just_opened"] = False

            # 1. Muhafazakar SL kontrolu HER ZAMAN ILK
            sl_hit = (b_low <= pos["sl_px"]) if is_long else (b_high >= pos["sl_px"])
            if sl_hit:
                ideal_sl = min(b_open, pos["sl_px"]) if is_long else max(b_open, pos["sl_px"])
                realized_equity += _close_leg(pos, pos["rem_qty"], ideal_sl, is_maker=False)
                reason = "PROFIT_LOCK_STOP" if pos["tp2_hit"] else ("BREAKEVEN_STOP" if pos["tp1_hit"] else "STOP_LOSS")
                _finalize(pos, ts_ms, reason)
                active.pop(sym)
                continue

            # Giris mumunda TP sayilmaz
            if not opened_now:
                if pos["strategy_id"] == "mean_rev_4h_v1":
                    tp_hit = (
                        (b_high > pos["tp1_px"] * (1.0 + tt_bps))
                        if is_long
                        else (b_low < pos["tp1_px"] * (1.0 - tt_bps))
                    )
                    if tp_hit:
                        realized_equity += _close_leg(pos, pos["rem_qty"], pos["tp1_px"], is_maker=True)
                        _finalize(pos, ts_ms, "TAKE_PROFIT")
                        active.pop(sym)
                        continue
                else:
                    # swing_v1 kismi TP1 -> TP2 -> TP3
                    if not pos["tp1_hit"]:
                        hit1 = (b_high >= pos["tp1_px"]) if is_long else (b_low <= pos["tp1_px"])
                        if hit1:
                            q1 = pos["init_qty"] * tp1_pct
                            realized_equity += _close_leg(pos, q1, pos["tp1_px"], is_maker=True)
                            pos["tp1_hit"] = True
                            if move_be_after_tp1:
                                be_px = pos["entry_px"] * (1.0 + be_buf) if is_long else pos["entry_px"] * (1.0 - be_buf)
                                if (is_long and be_px > pos["sl_px"]) or ((not is_long) and be_px < pos["sl_px"]):
                                    pos["sl_px"] = be_px

                    if pos["tp1_hit"] and (not pos["tp2_hit"]) and pos["tp2_px"] is not None and pos["rem_qty"] > 1e-12:
                        hit2 = (b_high >= pos["tp2_px"]) if is_long else (b_low <= pos["tp2_px"])
                        if hit2:
                            q2 = pos["init_qty"] * tp2_pct
                            realized_equity += _close_leg(pos, q2, float(pos["tp2_px"]), is_maker=True)
                            pos["tp2_hit"] = True
                            # TP2 sonrasi SL -> TP1 kar kilidi
                            if (is_long and pos["tp1_px"] > pos["sl_px"]) or ((not is_long) and pos["tp1_px"] < pos["sl_px"]):
                                pos["sl_px"] = pos["tp1_px"]

                    if pos["tp2_hit"] and pos["tp3_px"] is not None and pos["rem_qty"] > 1e-12:
                        hit3 = (b_high >= pos["tp3_px"]) if is_long else (b_low <= pos["tp3_px"])
                        if hit3:
                            realized_equity += _close_leg(pos, pos["rem_qty"], float(pos["tp3_px"]), is_maker=True)

                    if pos["rem_qty"] <= 1e-12:
                        _finalize(pos, ts_ms, "TP3_FULL")
                        active.pop(sym)
                        continue

            # Time exit (Swing: sadece TP1 oncesi; Mean-Rev: 24 x 4h bar)
            should_time_exit = (
                pos["bars_held_15m"] >= pos["max_hold_15m"]
                and (pos["strategy_id"] != "swing_v1" or not pos["tp1_hit"])
            )
            if should_time_exit:
                realized_equity += _close_leg(pos, pos["rem_qty"], b_close, is_maker=False)
                _finalize(pos, ts_ms, "TIME_EXIT")
                active.pop(sym)

        # ------------------------------------------------------------------
        # ADIM C: 15m bar kapanisinda Mark-to-Market sermayeyi kaydet
        # ------------------------------------------------------------------
        unrealized = sum(
            ((p["last_mark"] - p["entry_px"]) if p["direction"] == "LONG" else (p["entry_px"] - p["last_mark"])) * p["rem_qty"]
            for p in active.values()
        )
        cur_eq = realized_equity + unrealized
        peak_equity = max(peak_equity, cur_eq)
        total_dd_pct = -((peak_equity - cur_eq) / peak_equity * 100.0) if peak_equity > 0 else 0.0
        # Yalnizca acik pozisyonlarin anlik yuzen zarari -> pozisyonlar kapaninca 0.0% (deadlock yok)
        floating_unreal_dd_pct = (
            (min(0.0, unrealized) / realized_equity * 100.0)
            if (active and realized_equity > 0.0)
            else 0.0
        )
        equity_points.append((ts_ms + 15 * 60 * 1000, cur_eq))

        # ------------------------------------------------------------------
        # ADIM D: Birlesik sinyal adaylarini TEK PortfolioCoordinator 2.0'dan gecir
        # ------------------------------------------------------------------
        raw_cands: list[dict[str, Any]] = []
        if scenario.enable_swing:
            raw_cands.extend(swing_by_ts.get(ts_ms, []))
        if scenario.mr_mode != "none":
            for mc in mr_by_ts.get(ts_ms, []):
                sym = mc["symbol"]
                if mc["bar_4h_idx"] - mr_last_entry_bar4h.get(sym, -9999) < 4:
                    continue
                raw_cands.append(mc)

        if not raw_cands:
            continue

        intents: list[StrategyIntent] = []
        payload_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        dd_scale = (
            scenario.dd_brake_mult
            if (
                scenario.dd_brake_threshold_pct is not None
                and abs(total_dd_pct) >= scenario.dd_brake_threshold_pct
            )
            else 1.0
        )
        for rc in raw_cands:
            base_r = scenario.swing_risk_r if rc["strategy_id"] == "swing_v1" else scenario.mr_risk_r
            risk_r = round(base_r * dd_scale, 4)
            key = (rc["strategy_id"], rc["symbol"])
            if key in payload_by_key:
                continue
            payload_by_key[key] = {**rc, "risk_r": risk_r}
            intents.append(
                StrategyIntent(
                    strategy_id=rc["strategy_id"],
                    variant_id=scenario.scenario_id,
                    asset=rc["asset"],
                    symbol=rc["symbol"],
                    timeframe="15m" if rc["strategy_id"] == "swing_v1" else "4h",
                    direction=rc["direction"],
                    entry_price=rc["limit_px"],
                    stop_loss=rc["sl_px"],
                    tp1=rc["tp1_px"],
                    score=rc["score"],
                    risk_r=risk_r,
                    order_type="LIMIT",
                    regime_label="RANGING" if rc["strategy_id"] == "mean_rev_4h_v1" else "TRENDING_UP",
                    candle_open_ms=ts_ms,
                    max_hold_bars=rc["max_hold_15m"],
                    metadata={"asset_class": "crypto"},
                )
            )

        # Gunluk cache'li 60g korelasyon matrisi (yalnizca as_of_ms oncesi 4h kapanislar)
        as_of_close_ms = ts_ms + 15 * 60 * 1000 - 1
        if corr_tracker.last_computed_ms is None or (as_of_close_ms - corr_tracker.last_computed_ms) >= corr_tracker.refresh_interval_ms:
            closes_slice = {}
            for _a, sym in CRYPTO_SYMBOLS:
                idx_4h = int(np.searchsorted(mr_close_ts[sym], as_of_close_ms, side="right"))
                if idx_4h >= 30:
                    closes_slice[sym] = mr_close_series[sym].iloc[max(0, idx_4h - 365) : idx_4h]
            corr_mat = corr_tracker.get_matrix(closes_slice, as_of_ms=as_of_close_ms)
        else:
            corr_mat = corr_tracker.get_matrix({}, as_of_ms=as_of_close_ms)

        open_snaps = tuple(
            OpenPositionSnapshot(p["asset"], p["symbol"], "crypto", p["direction"], p["strategy_id"], p["risk_r"])
            for p in active.values()
        )
        pend_snaps = tuple(
            OpenPositionSnapshot(p["asset"], p["symbol"], "crypto", p["direction"], p["strategy_id"], p["risk_r"], is_pending=True)
            for p in pending_limits.values()
        )
        risk_state = PortfolioRiskState(
            open_positions=open_snaps,
            pending_orders=pend_snaps,
            unrealized_drawdown_pct=floating_unreal_dd_pct,
            correlation_matrix=corr_mat,
        )
        decisions = coord.coordinate(intents, risk_state, asset_class_by_symbol=asset_cls_map)
        for dec in decisions:
            if dec.approved:
                approved_counts[dec.intent.strategy_id] += 1
                p = payload_by_key[(dec.intent.strategy_id, dec.intent.symbol)]
                pending_limits[dec.intent.symbol] = {**p, "bars_remaining": int(p["expiry_15m"])}
            else:
                for r in dec.rejection_reasons:
                    tag = r.split(" ")[0]
                    veto_counts[tag] += 1

    # Donem sonu acik pozisyonlari kapat (purge)
    if ts_list and active:
        last_ts = ts_list[-1]
        for sym in list(active.keys()):
            pos = active.pop(sym)
            realized_equity += _close_leg(pos, pos["rem_qty"], pos["last_mark"], is_maker=False)
            _finalize(pos, last_ts, "END_OF_SLICE")
        equity_points[-1] = (equity_points[-1][0], realized_equity)

    stats = compute_quant_report_metrics(
        closed_trades, equity_points, initial_equity=INITIAL_EQUITY, n_trials=n_trials, bar_hours=0.25
    )
    by_strat = {}
    for sid in ("swing_v1", "mean_rev_4h_v1"):
        st_tr = [t for t in closed_trades if t["strategy_id"] == sid]
        by_strat[sid] = {
            "trades": len(st_tr),
            "net_usd": round(sum(t["net_pnl_usd"] for t in st_tr), 2),
            "avg_r": round(float(np.mean([t["net_r"] for t in st_tr])), 3) if st_tr else 0.0,
        }
    stats["by_strategy"] = by_strat
    stats["veto_counts"] = dict(veto_counts)
    stats["approved_counts"] = dict(approved_counts)
    if include_details:
        stats["closed_trades"] = closed_trades
        stats["equity_points"] = equity_points
    return stats


def main() -> None:
    config = load_config(config_dir=ROOT / "config", env_file=None)
    storage = MarketDataStorage(db_path=DB_PATH)

    swing_frames: dict[str, dict[str, pd.DataFrame]] = {}
    swing_profiles: dict[str, Any] = {}
    mr_frames_4h: dict[str, pd.DataFrame] = {}
    bars_15m_by_sym: dict[str, dict[int, tuple[float, float, float, float, int]]] = {}
    funding_lookup: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    max_lev_by_sym: dict[str, float] = {}

    for asset, sym in CRYPTO_SYMBOLS:
        prof = config.assets.assets[asset]
        max_lev_by_sym[sym] = float(getattr(prof, "max_leverage", 5.0) or 5.0)
        f_df = storage.load_funding_rates(sym)
        d_df = storage.load_derivatives_metrics(sym, period="1h")
        if f_df is not None and not f_df.empty:
            fs = f_df.sort_values("funding_time_ms")
            funding_lookup[sym] = (fs["funding_time_ms"].to_numpy(dtype=np.int64), fs["funding_rate"].to_numpy(dtype=float))

        raw_15m = storage.load_ohlcv(sym, "15m").sort_values("open_time_ms").reset_index(drop=True)
        bars_15m_by_sym[sym] = {
            int(r.open_time_ms): (float(r.open), float(r.high), float(r.low), float(r.close), int(r.close_time_ms))
            for r in raw_15m.itertuples(index=False)
        }
        raw_4h = storage.load_ohlcv(sym, "4h")
        mr_frames_4h[sym] = _prepare_4h_frame(raw_4h, f_df, None)

        if asset in ("ETH", "SOL"):
            fr_map = {}
            for tf in ("1d", "4h", "1h", "15m"):
                raw_tf = raw_15m if tf == "15m" else (raw_4h if tf == "4h" else storage.load_ohlcv(sym, tf))
                fr_map[tf] = prepare_timeframe_frame(
                    raw_tf,
                    config.strategy,
                    funding_df=f_df if tf == "1h" else None,
                    derivatives_df=d_df if tf == "1h" else None,
                    include_derivatives=(tf == "1h"),
                )
            swing_frames[asset] = fr_map
            swing_profiles[asset] = prof

    # Ortak 15m zaman cizelgesi (tum 3 kripto sembolun warmup sonrasi kesisimi)
    timeline_15m = sorted(
        {
            ts
            for sym, bmap in bars_15m_by_sym.items()
            for ts in sorted(bmap.keys())[WARMUP_BARS_15M:]
        }
    )
    swing_by_ts, mr_base_by_ts, mr_c1_by_ts = _precompute_causal_signals(
        config, swing_frames, swing_profiles, mr_frames_4h, timeline_15m
    )

    n_ts = len(timeline_15m)
    is_end_idx = int(n_ts * 0.80) - 1
    oos_start_idx = min(n_ts - 1, is_end_idx + EMBARGO_BARS_15M + 1)
    is_s, is_e = timeline_15m[0], timeline_15m[is_end_idx]
    oos_s, oos_e = timeline_15m[oos_start_idx], timeline_15m[-1]

    # IS icinde 3 expanding walk-forward penceresi
    wf_bounds: list[tuple[int, int]] = []
    q = (is_end_idx + 1) // 4
    for k in (1, 2, 3):
        ws = min(is_end_idx, k * q + EMBARGO_BARS_15M)
        we = min(is_end_idx, (k + 1) * q - 1) if k < 3 else is_end_idx
        if we > ws + 500:
            wf_bounds.append((timeline_15m[ws], timeline_15m[we]))

    scenarios = [
        UnifiedScenario("UNI_S1_SWING_ONLY", "Tekil: Swing (ETH+SOL)", True, "none"),
        UnifiedScenario("UNI_S2_MR_BASE_ONLY", "Tekil: Mean-Rev 4h Base (BTC+ETH+SOL)", False, "base"),
        UnifiedScenario("UNI_S3_MR_C1_ONLY", "Tekil: Mean-Rev 4h EXP-C1 Funding", False, "exp_c1"),
        UnifiedScenario("UNI_P1_SWING_MR_BASE_2R", "Birlesik Tek Kasa (2.0R / 1.50R): Swing + MR Base", True, "base", 2.0, 1.5, 3, 2),
        UnifiedScenario("UNI_P1_BRAKE6_SWING_MR_BASE_2R", "Birlesik + %6 DD Freni (0.5x): Swing + MR Base", True, "base", 2.0, 1.5, 3, 2, dd_brake_threshold_pct=6.0, dd_brake_mult=0.5),
        UnifiedScenario("UNI_P2_SWING_MR_C1_2R", "Birlesik Tek Kasa (2.0R / 1.50R): Swing + MR EXP-C1", True, "exp_c1", 2.0, 1.5, 3, 2),
        UnifiedScenario("UNI_P2_BRAKE6_SWING_MR_C1_2R", "Birlesik + %6 DD Freni (0.5x): Swing + MR EXP-C1", True, "exp_c1", 2.0, 1.5, 3, 2, dd_brake_threshold_pct=6.0, dd_brake_mult=0.5),
    ]
    n_trials = len(scenarios)

    def _d(ms: int) -> str:
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")

    md = [
        "# Ad?m 5 ? Tek C?zdanl? Birle?ik Event-Driven Portf?y Backtesti (`Swing ETH+SOL` + `Mean-Rev 4h`)",
        f"- **Tarih (UTC):** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"- **Ortak 15m Zaman ?izelgesi:** `{_d(timeline_15m[0])} -> {_d(timeline_15m[-1])}` ({n_ts:,} adet 15m bar)",
        f"- **Kronolojik B?l?nme:** IS (`{_d(is_s)} -> {_d(is_e)}`) | **4 G?n Purge+Embargo (`384 x 15m`)** | **Kilitli %20 Holdout OOS** (`{_d(oos_s)} -> {_d(oos_e)}`)",
        "- **Tek Kasa & Coordinator 2.0:** Ba?lang?? `$1,000`, `swing_v1 = 1.0R`, `mean_rev_4h_v1 = 0.75R`, g?nl?k cache'li 60g korelasyon, bekleyen emir heat rezervasyonu, ters y?n ?ak??ma engeli, `1 bps` trade-through pasif limit, SL ?ncelikli Taker + 8h ger?ek funding.\n",
        "## 1. Tam D?nem Performans (Tek `$1,000` Kasa | 1.0x Base Maliyet)",
        "| Senaryo | ??lem (Eff.N) | Net Getiri | Biti? ($) | Daily Sharpe | Sortino | Calmar | MaxDD % | PF | WR % | Avg R | %95 Boot Sharpe CI | DSR |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|",
    ]

    full_map, is_map, oos1_map, oos15_map, oos20_map, wf_map, verdict_map = {}, {}, {}, {}, {}, {}, {}
    log_entries = []

    for sc in scenarios:
        mr_src = mr_base_by_ts if sc.mr_mode == "base" else (mr_c1_by_ts if sc.mr_mode == "exp_c1" else {})
        kwargs = dict(
            scenario=sc,
            bars_15m_by_sym=bars_15m_by_sym,
            mr_frames_4h=mr_frames_4h,
            funding_lookup=funding_lookup,
            max_lev_by_sym=max_lev_by_sym,
            swing_by_ts=swing_by_ts,
            mr_by_ts=mr_src,
            timeline_15m=timeline_15m,
            n_trials=n_trials,
        )
        rf = run_unified_simulation(**kwargs, cost_mult=1.0)
        ri = run_unified_simulation(**kwargs, start_ts_ms=is_s, end_ts_ms=is_e, cost_mult=1.0)
        ro1 = run_unified_simulation(**kwargs, start_ts_ms=oos_s, end_ts_ms=oos_e, cost_mult=1.0)
        ro15 = run_unified_simulation(**kwargs, start_ts_ms=oos_s, end_ts_ms=oos_e, cost_mult=1.5)
        ro20 = run_unified_simulation(**kwargs, start_ts_ms=oos_s, end_ts_ms=oos_e, cost_mult=2.0)
        wfs = [run_unified_simulation(**kwargs, start_ts_ms=ws, end_ts_ms=we, cost_mult=1.0)["avg_r"] for ws, we in wf_bounds]

        full_map[sc.scenario_id] = rf
        is_map[sc.scenario_id] = ri
        oos1_map[sc.scenario_id] = ro1
        oos15_map[sc.scenario_id] = ro15
        oos20_map[sc.scenario_id] = ro20
        wf_map[sc.scenario_id] = wfs

        if ro1["effective_n"] < 12 or ro1["raw_trades"] < 15:
            verdict_map[sc.scenario_id] = ("INCONCLUSIVE", f"Kilitli OOS orneklemi dusuk (raw={ro1['raw_trades']}, eff_N={ro1['effective_n']}).")
        elif ro1["avg_r"] <= 0.0 or ro15["avg_r"] <= 0.0 or ro20["avg_r"] <= 0.0:
            verdict_map[sc.scenario_id] = ("NO-GO", f"OOS net beklenti ({ro1['avg_r']:+.3f}R) veya stres ({ro20['avg_r']:+.3f}R) <= 0.")
        elif sum(1 for x in wfs if x > 0.0) < 2:
            verdict_map[sc.scenario_id] = ("NO-GO", f"IS WF tutarliligi yetersiz ({[round(x,3) for x in wfs]}).")
        elif rf["boot_sharpe_ci95"][0] <= 0.0:
            verdict_map[sc.scenario_id] = ("INCONCLUSIVE", f"OOS pozitif ancak %95 Bootstrap Sharpe alt siniri ({rf['boot_sharpe_ci95'][0]:+.2f}) <= 0.")
        else:
            verdict_map[sc.scenario_id] = ("GO_CANDIDATE", "Pozitif OOS + 1.5x/2.0x dayanikli + WF tutarli + %95 Boot CI > 0.")

        ci = rf["boot_sharpe_ci95"]
        md.append(
            f"| `{sc.scenario_id}` | {rf['raw_trades']} ({rf['effective_n']}) | **{rf['total_return_pct']:+.2f}%** | "
            f"${rf['final_equity']:,.2f} | **{rf['daily_sharpe']:.2f}** | {rf['daily_sortino']:.2f} | "
            f"{rf['calmar']:.2f} | -{rf['max_dd_pct']:.2f}% | {rf['profit_factor']:.2f} | "
            f"{rf['win_rate_pct']:.1f}% | {rf['avg_r']:+.3f}R | [{ci[0]:+.2f}, {ci[1]:+.2f}] | {rf['dsr_prob']:.2f} |"
        )

    md.append("\n## 2. Kronolojik IS (%80) vs Kilitli OOS (%20, 4 G?n Embargo) & 1.0x / 1.5x / 2.0x Stres")
    md.append("| Senaryo | IS Getiri (Avg R) | OOS ??lem (Eff.N) | OOS 1.0x | OOS 1.5x | OOS 2.0x | OOS Sharpe | OOS MaxDD % | IS WF 3-Pencere | Karar |")
    md.append("|---|---|---:|---:|---:|---:|---:|---:|---|---|")
    for sc in scenarios:
        ri, r1, r15, r20 = is_map[sc.scenario_id], oos1_map[sc.scenario_id], oos15_map[sc.scenario_id], oos20_map[sc.scenario_id]
        wfs = ", ".join(f"{x:+.2f}R" for x in wf_map[sc.scenario_id])
        vc, vm = verdict_map[sc.scenario_id]
        md.append(
            f"| `{sc.scenario_id}` | {ri['total_return_pct']:+.2f}% ({ri['avg_r']:+.2f}R) | {r1['raw_trades']} ({r1['effective_n']}) | "
            f"{r1['total_return_pct']:+.2f}% | {r15['total_return_pct']:+.2f}% | {r20['total_return_pct']:+.2f}% | "
            f"{r1['daily_sharpe']:.2f} | -{r1['max_dd_pct']:.2f}% | `{wfs}` | **{vc}** |"
        )
        rf = full_map[sc.scenario_id]
        log_entries.append(
            {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "phase": "STEP5_UNIFIED_PORTFOLIO",
                "experiment_id": sc.scenario_id,
                "description": sc.title,
                "full_trades": rf["raw_trades"],
                "full_effective_n": rf["effective_n"],
                "full_return_pct": round(rf["total_return_pct"], 4),
                "full_daily_sharpe": round(rf["daily_sharpe"], 4),
                "full_max_dd_pct": round(rf["max_dd_pct"], 4),
                "boot_ci95_low": round(rf["boot_sharpe_ci95"][0], 4),
                "dsr_prob": round(rf["dsr_prob"], 4),
                "oos_trades": r1["raw_trades"],
                "oos_effective_n": r1["effective_n"],
                "oos_return_pct_1x": round(r1["total_return_pct"], 4),
                "oos_return_pct_15x": round(r15["total_return_pct"], 4),
                "oos_return_pct_20x": round(r20["total_return_pct"], 4),
                "verdict": vc,
                "reason": vm,
                "veto_counts": rf["veto_counts"],
            }
        )

    md.append("\n## 3. Tek C?zdan ??inde Strateji Katk?s? ve Ger?ek Coordinator Veto D?k?m? (Tam D?nem)")
    md.append("| Senaryo | `swing_v1` Katk?s? (??lem / Net $ / Avg R) | `mean_rev_4h_v1` Katk?s? (??lem / Net $ / Avg R) | Coordinator Veto Say?lar? |")
    md.append("|---|---|---|---|")
    for sc in scenarios:
        rf = full_map[sc.scenario_id]
        sw = rf["by_strategy"]["swing_v1"]
        mr = rf["by_strategy"]["mean_rev_4h_v1"]
        vetos = ", ".join(f"{k}:{v}" for k, v in sorted(rf["veto_counts"].items())) or "Yok"
        md.append(
            f"| `{sc.scenario_id}` | {sw['trades']} / ${sw['net_usd']:+.2f} / {sw['avg_r']:+.3f}R | "
            f"{mr['trades']} / ${mr['net_usd']:+.2f} / {mr['avg_r']:+.3f}R | `{vetos}` |"
        )

    text = "\n".join(md) + "\n"
    REPORT_PATH.write_text(text, encoding="utf-8", newline="\n")
    with EXP_LOG_PATH.open("a", encoding="utf-8", newline="\n") as fh:
        for row in log_entries:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    print(text)
    print(f"[OK] Rapor kaydedildi: {REPORT_PATH}")
    print(f"[OK] {len(log_entries)} Adim-5 tek-cuzdan deneyi append-only eklendi: {EXP_LOG_PATH}")


if __name__ == "__main__":
    main()
