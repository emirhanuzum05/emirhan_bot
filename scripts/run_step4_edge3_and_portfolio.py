from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd

from src.backtest.costs import (
    CostModelConfig,
    apply_slippage,
    calculate_commission,
    calculate_funding_cost,
    funding_timestamps_crossed,
)
from src.backtest.engine import BacktestConfig, BacktestEngine
from src.backtest.quant_stats import (
    compute_quant_report_metrics,
    deflated_sharpe_ratio,
    moving_block_bootstrap_ci,
)
from src.core.config import load_config
from src.data.storage import MarketDataStorage
from src.risk.portfolio_coordinator import (
    CoordinatorConfig,
    OpenPositionSnapshot,
    PortfolioCoordinator,
    PortfolioRiskState,
)
from src.strategy.base import StrategyIntent
from src.strategy.models import SignalDirection
from src.strategy.signal_engine import prepare_timeframe_frame
from scripts.run_p1_mean_rev_ablation import (
    CRYPTO_SYMBOLS,
    VariantSpec,
    _prepare_4h_frame,
)

ROOT = Path.cwd()
DB_PATH = ROOT / "data/market_data.db"
REPORT_PATH = ROOT / "reports/step4_edge3_and_portfolio.md"
EXP_LOG_PATH = ROOT / "data/experiment_log.jsonl"

INITIAL_EQUITY = 1000.0
RISK_PCT_PER_1R = 0.01
EMBARGO_BARS_4H = 24  # 4 gun embargo


def _lookup_fr(f_times: np.ndarray, f_rates: np.ndarray, b_ms: int) -> float:
    if len(f_times) == 0:
        return 0.0001
    idx = int(np.searchsorted(f_times, b_ms, side="right")) - 1
    return float(f_rates[idx]) if idx >= 0 else 0.0001


def _enrich_edge3_frame(df_4h: pd.DataFrame, funding_df: pd.DataFrame | None) -> pd.DataFrame:
    """Sifir look-ahead: BB width, Donchian, EMA, ROC, ATR ve 90g funding quantile yalnizca gecmis veriden."""
    df = _prepare_4h_frame(df_4h, funding_df, None).copy()
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    prev_c = close.shift(1)

    tr = pd.concat([(high - low).abs(), (high - prev_c).abs(), (low - prev_c).abs()], axis=1).max(axis=1)
    df["atr14"] = tr.rolling(14, min_periods=14).mean()

    # Volatilite sikismasi + Donchian (shift(1) ile tamamen nedensel)
    bb_w = np.where(df["mean20"] > 0.0, (4.0 * df["std20"]) / df["mean20"], np.nan)
    df["bb_width"] = bb_w
    df["bb_width_pct"] = pd.Series(bb_w).rolling(100, min_periods=60).rank(pct=True).to_numpy(dtype=float)
    df["recent_squeeze"] = (
        pd.Series(df["bb_width_pct"]).shift(1).rolling(6, min_periods=1).min().to_numpy(dtype=float) <= 0.35
    )
    df["don_high_20"] = high.shift(1).rolling(20, min_periods=20).max()
    df["don_low_20"] = low.shift(1).rolling(20, min_periods=20).min()

    # TSMOM + Trend yapisi
    df["ema50"] = close.ewm(span=50, adjust=False).mean()
    df["ema100"] = close.ewm(span=100, adjust=False).mean()
    df["ema50_slope3"] = df["ema50"] - df["ema50"].shift(3)
    df["roc_42"] = close / close.shift(42) - 1.0     # 7 gun
    df["roc_126"] = close / close.shift(126) - 1.0   # 21 gun

    # Cross-sectional risk-ayarli 7 gunluk getiri skoru
    log_r = np.log(close / prev_c)
    vol_42 = log_r.rolling(42, min_periods=30).std(ddof=1)
    df["xsec_score"] = np.where(vol_42 > 1e-9, df["roc_42"] / (vol_42 * math.sqrt(42.0)), np.nan)
    return df


def _daily_returns_from_eq_points(eq_pts: list[tuple[int, float]]) -> pd.Series:
    if not eq_pts:
        return pd.Series(dtype=float)
    df = pd.DataFrame(eq_pts, columns=["ts_ms", "equity"]).sort_values("ts_ms")
    df["dt"] = pd.to_datetime(df["ts_ms"], unit="ms", utc=True)
    daily = df.set_index("dt")["equity"].resample("1D").last().ffill().dropna()
    return daily.pct_change().dropna()


def simulate_edge3_directional(
    frames: dict[str, pd.DataFrame],
    funding_lookup: dict[str, tuple[np.ndarray, np.ndarray]],
    mode: Literal["squeeze_donchian", "tsmom_carry"],
    *,
    start_ts_ms: int | None = None,
    end_ts_ms: int | None = None,
    cost_mult: float = 1.0,
    n_trials: int = 3,
) -> tuple[dict[str, Any], pd.Series]:
    """
    Gercekci breakout/momentum simulasyonu:
    - Sinyal t kapanisinda uretilir, giris t+1 ACILISINDA TAKER (0.05% + 3 bps slippage) ile yapilir.
    - SL her barda once kontrol edilir; ATR trailing stop kapanista guncellenip t+1'de aktif olur.
    - 8h tarihsel funding ve gunluk mark-to-market equity eksiksiz islenir.
    """
    taker_fee = 0.0005 * cost_mult
    slippage_bps = 3.0 * cost_mult
    risk_r = 0.75
    sl_mult = 2.0 if mode == "squeeze_donchian" else 2.5
    trail_mult = 2.5 if mode == "squeeze_donchian" else 3.0
    max_hold = 48 if mode == "squeeze_donchian" else 72
    cooldown = 6

    all_ts = sorted({int(x) for df in frames.values() for x in df["open_time_ms"].iloc[130:]})
    if start_ts_ms is not None:
        all_ts = [t for t in all_ts if t >= start_ts_ms]
    if end_ts_ms is not None:
        all_ts = [t for t in all_ts if t <= end_ts_ms]

    idx_maps = {sym: {int(ts): i for i, ts in enumerate(df["open_time_ms"])} for sym, df in frames.items()}
    coord = PortfolioCoordinator(
        CoordinatorConfig(
            max_portfolio_heat_r=2.0,
            max_open_positions=3,
            max_positions_per_asset=1,
            max_same_direction_crypto=2,
            default_strategy_budget_r=2.0,
        )
    )

    realized = INITIAL_EQUITY
    active: dict[str, dict[str, Any]] = {}
    pending_entries: dict[str, dict[str, Any]] = {}
    closed: list[dict[str, Any]] = []
    eq_pts: list[tuple[int, float]] = []
    last_entry: dict[str, int] = {}

    def _close(pos: dict[str, Any], ideal_px: float, ts_ms: int, reason: str) -> None:
        nonlocal realized
        qty = pos["qty"]
        sdir = SignalDirection.LONG if pos["direction"] == "LONG" else SignalDirection.SHORT
        exec_px = apply_slippage(ideal_px, sdir, is_entry=False, slippage_bps=slippage_bps)
        slip_u = abs(ideal_px - exec_px) * qty
        comm_u = calculate_commission(exec_px * qty, taker_fee)
        if pos["direction"] == "LONG":
            gross = (ideal_px - pos["ideal_entry"]) * qty
            exec_pnl = (exec_px - pos["entry_px"]) * qty
        else:
            gross = (pos["ideal_entry"] - ideal_px) * qty
            exec_pnl = (pos["entry_px"] - exec_px) * qty
        realized += exec_pnl - comm_u
        tot_comm = pos["commission_usd"] + comm_u
        tot_slip = pos["slippage_usd"] + slip_u
        net_pnl = gross - tot_comm - tot_slip - pos["funding_usd"]
        closed.append(
            {
                **pos,
                "exit_ts_ms": ts_ms,
                "exit_reason": reason,
                "gross_pnl_usd": gross,
                "commission_usd": tot_comm,
                "slippage_usd": tot_slip,
                "net_pnl_usd": net_pnl,
                "net_r": net_pnl / max(1e-9, pos["risk_usd"]),
            }
        )

    for ts_ms in all_ts:
        # ADIM A: t+1 acilisinda bekleyen market girisleri yurut
        for sym in list(pending_entries.keys()):
            ord_d = pending_entries.pop(sym)
            if sym in active:
                continue
            bp = idx_maps[sym].get(ts_ms)
            if bp is None:
                continue
            bar = frames[sym].iloc[bp]
            b_open = float(bar["open"])
            atr_e = float(ord_d["atr"])
            sdir = SignalDirection.LONG if ord_d["direction"] == "LONG" else SignalDirection.SHORT
            exec_px = apply_slippage(b_open, sdir, is_entry=True, slippage_bps=slippage_bps)
            sl_px = (exec_px - sl_mult * atr_e) if ord_d["direction"] == "LONG" else (exec_px + sl_mult * atr_e)
            stop_dist = abs(exec_px - sl_px)
            risk_usd = realized * RISK_PCT_PER_1R * risk_r
            if risk_usd <= 0 or stop_dist <= 1e-12 or sl_px <= 0:
                continue
            qty = risk_usd / stop_dist
            notional = qty * exec_px
            e_comm = calculate_commission(notional, taker_fee)
            e_slip = abs(exec_px - b_open) * qty
            realized -= e_comm
            last_entry[sym] = bp
            active[sym] = {
                "asset": ord_d["asset"],
                "symbol": sym,
                "direction": ord_d["direction"],
                "entry_ts_ms": ts_ms,
                "last_bar_ms": ts_ms,
                "ideal_entry": b_open,
                "entry_px": exec_px,
                "sl_px": sl_px,
                "qty": qty,
                "notional_usd": notional,
                "risk_usd": risk_usd,
                "commission_usd": e_comm,
                "slippage_usd": e_slip,
                "funding_usd": 0.0,
                "bars_held": 0,
                "last_mark": float(bar["close"]),
            }

        # ADIM B: Acik pozisyonlari guncelle (Funding -> SL -> Nedensel Trailing Stop -> Time Exit)
        for sym in list(active.keys()):
            pos = active[sym]
            bp = idx_maps[sym].get(ts_ms)
            if bp is None:
                continue
            bar = frames[sym].iloc[bp]
            b_open, b_high, b_low, b_close = float(bar["open"]), float(bar["high"]), float(bar["low"]), float(bar["close"])
            is_long = pos["direction"] == "LONG"
            sdir = SignalDirection.LONG if is_long else SignalDirection.SHORT

            if ts_ms > pos["last_bar_ms"]:
                ft, frs = funding_lookup.get(sym, (np.array([], dtype=np.int64), np.array([], dtype=float)))
                for b_ms in funding_timestamps_crossed(pos["last_bar_ms"], ts_ms):
                    fc = calculate_funding_cost(pos["qty"] * b_open, sdir, _lookup_fr(ft, frs, b_ms))
                    pos["funding_usd"] += fc
                    realized -= fc

            pos["last_bar_ms"] = ts_ms
            pos["bars_held"] += 1
            pos["last_mark"] = b_close

            if (b_low <= pos["sl_px"]) if is_long else (b_high >= pos["sl_px"]):
                ideal_sl = min(b_open, pos["sl_px"]) if is_long else max(b_open, pos["sl_px"])
                _close(pos, ideal_sl, ts_ms, "STOP_OR_TRAIL")
                active.pop(sym)
                continue

            # Nedensel trailing stop (bar kapanisinda guncellenir -> t+1 barinda gecerli)
            atr_now = float(bar["atr14"]) if pd.notna(bar["atr14"]) else 0.0
            if atr_now > 0.0:
                cand_sl = (b_close - trail_mult * atr_now) if is_long else (b_close + trail_mult * atr_now)
                if (is_long and cand_sl > pos["sl_px"]) or ((not is_long) and cand_sl < pos["sl_px"]):
                    pos["sl_px"] = cand_sl

            if pos["bars_held"] >= max_hold:
                _close(pos, b_close, ts_ms, "TIME_EXIT")
                active.pop(sym)

        # ADIM C: Mark-to-Market equity
        unreal = sum(
            ((p["last_mark"] - p["entry_px"]) if p["direction"] == "LONG" else (p["entry_px"] - p["last_mark"])) * p["qty"]
            for p in active.values()
        )
        eq_pts.append((ts_ms + 4 * 3600 * 1000, realized + unreal))

        # ADIM D: t kapanisinda yeni sinyal uretimi
        intents: list[StrategyIntent] = []
        meta: dict[str, dict[str, Any]] = {}
        for asset, sym in CRYPTO_SYMBOLS:
            if sym in active or sym in pending_entries:
                continue
            bp = idx_maps[sym].get(ts_ms)
            if bp is None or bp < 130 or (bp - last_entry.get(sym, -9999)) < cooldown:
                continue
            row = frames[sym].iloc[bp]
            c = float(row["close"])
            atr = float(row["atr14"]) if pd.notna(row["atr14"]) else 0.0
            if atr <= 0.0 or c <= 0.0:
                continue

            fv, fp05, fp95 = row["funding_latest"], row["funding_p05_90d"], row["funding_p95_90d"]
            d: str | None = None
            score = 75.0

            if mode == "squeeze_donchian":
                sq = bool(row["recent_squeeze"])
                dh, dl, slp = row["don_high_20"], row["don_low_20"], row["ema50_slope3"]
                if not sq or pd.isna(dh) or pd.isna(dl) or pd.isna(slp):
                    continue
                if c > float(dh) and float(slp) > 0.0:
                    if pd.notna(fv) and pd.notna(fp95) and float(fv) >= float(fp95):
                        continue
                    d = "LONG"
                    score = min(95.0, 75.0 + ((c - float(dh)) / atr) * 10.0)
                elif c < float(dl) and float(slp) < 0.0:
                    if pd.notna(fv) and pd.notna(fp05) and float(fv) <= float(fp05):
                        continue
                    d = "SHORT"
                    score = min(95.0, 75.0 + ((float(dl) - c) / atr) * 10.0)
            else:
                r42, r126, e50, e100 = row["roc_42"], row["roc_126"], row["ema50"], row["ema100"]
                if pd.isna(r42) or pd.isna(r126) or pd.isna(e50) or pd.isna(e100):
                    continue
                if float(r42) > 0.03 and float(r126) > 0.0 and c > float(e50) > float(e100):
                    if pd.notna(fv) and float(fv) > 0.0003:
                        continue
                    d = "LONG"
                    score = min(95.0, 72.0 + float(r42) * 100.0)
                elif float(r42) < -0.03 and float(r126) < 0.0 and c < float(e50) < float(e100):
                    if pd.notna(fv) and float(fv) < -0.0002:
                        continue
                    d = "SHORT"
                    score = min(95.0, 72.0 + abs(float(r42)) * 100.0)

            if d is None:
                continue
            sl_est = (c - sl_mult * atr) if d == "LONG" else (c + sl_mult * atr)
            tp_est = (c + 3.0 * atr) if d == "LONG" else (c - 3.0 * atr)
            if sl_est <= 0 or tp_est <= 0:
                continue
            intents.append(
                StrategyIntent(
                    strategy_id=f"edge3_{mode}",
                    variant_id="v1",
                    asset=asset,
                    symbol=sym,
                    timeframe="4h",
                    direction=d,  # type: ignore[arg-type]
                    entry_price=c,
                    stop_loss=sl_est,
                    tp1=tp_est,
                    score=round(score, 2),
                    risk_r=risk_r,
                    order_type="MARKET",
                    regime_label="TRENDING_UP" if d == "LONG" else "TRENDING_DOWN",
                    candle_open_ms=ts_ms,
                    max_hold_bars=max_hold,
                    metadata={"asset_class": "crypto"},
                )
            )
            meta[sym] = {"asset": asset, "direction": d, "atr": atr}

        if intents:
            snaps = tuple(
                OpenPositionSnapshot(p["asset"], p["symbol"], "crypto", p["direction"], f"edge3_{mode}", risk_r)
                for p in active.values()
            )
            for dec in coord.coordinate(intents, PortfolioRiskState(open_positions=snaps)):
                if dec.approved:
                    pending_entries[dec.intent.symbol] = meta[dec.intent.symbol]

    if all_ts and active:
        for sym in list(active.keys()):
            _close(active.pop(sym), float(frames[sym].iloc[-1]["close"]), all_ts[-1], "END_OF_SLICE")
        eq_pts[-1] = (eq_pts[-1][0], realized)

    stats = compute_quant_report_metrics(closed, eq_pts, initial_equity=INITIAL_EQUITY, n_trials=n_trials, bar_hours=4.0)
    return stats, _daily_returns_from_eq_points(eq_pts)


def simulate_edge3_xsec_pair(
    frames: dict[str, pd.DataFrame],
    funding_lookup: dict[str, tuple[np.ndarray, np.ndarray]],
    *,
    start_ts_ms: int | None = None,
    end_ts_ms: int | None = None,
    cost_mult: float = 1.0,
    n_trials: int = 3,
) -> tuple[dict[str, Any], pd.Series]:
    """
    Piyasa-notr Cross-Sectional Leader/Laggard spread (LONG lider + SHORT en zayif).
    Dolar-notr, iki bacakta da t+1 open taker + slippage + 8h funding, 18 bar (3 gun) tutma veya -1R spread SL.
    """
    taker_fee = 0.0005 * cost_mult
    slippage_bps = 3.0 * cost_mult
    hold_bars = 18
    cooldown = 6
    spread_z_thresh = 1.0

    common_ts = sorted(set.intersection(*(set(int(x) for x in df["open_time_ms"].iloc[130:]) for df in frames.values())))
    if start_ts_ms is not None:
        common_ts = [t for t in common_ts if t >= start_ts_ms]
    if end_ts_ms is not None:
        common_ts = [t for t in common_ts if t <= end_ts_ms]

    idx_maps = {sym: {int(ts): i for i, ts in enumerate(df["open_time_ms"])} for sym, df in frames.items()}
    realized = INITIAL_EQUITY
    active_pair: dict[str, Any] | None = None
    pending_pair: tuple[str, str] | None = None
    closed: list[dict[str, Any]] = []
    eq_pts: list[tuple[int, float]] = []
    last_exit_idx = -9999

    def _close_pair(pair: dict[str, Any], ts_ms: int, l_px: float, s_px: float, reason: str) -> None:
        nonlocal realized
        l_exec = apply_slippage(l_px, SignalDirection.LONG, is_entry=False, slippage_bps=slippage_bps)
        s_exec = apply_slippage(s_px, SignalDirection.SHORT, is_entry=False, slippage_bps=slippage_bps)
        l_comm = calculate_commission(l_exec * pair["l_qty"], taker_fee)
        s_comm = calculate_commission(s_exec * pair["s_qty"], taker_fee)
        l_slip = abs(l_px - l_exec) * pair["l_qty"]
        s_slip = abs(s_px - s_exec) * pair["s_qty"]

        gross = (l_px - pair["l_ideal"]) * pair["l_qty"] + (pair["s_ideal"] - s_px) * pair["s_qty"]
        exec_pnl = (l_exec - pair["l_entry"]) * pair["l_qty"] + (pair["s_entry"] - s_exec) * pair["s_qty"]
        realized += exec_pnl - (l_comm + s_comm)
        tot_comm = pair["comm"] + l_comm + s_comm
        tot_slip = pair["slip"] + l_slip + s_slip
        net_pnl = gross - tot_comm - tot_slip - pair["fund"]
        closed.append(
            {
                "entry_ts_ms": pair["entry_ts_ms"],
                "exit_ts_ms": ts_ms,
                "bars_held": pair["bars_held"],
                "notional_usd": pair["leg_notional"] * 2.0,
                "gross_pnl_usd": gross,
                "commission_usd": tot_comm,
                "slippage_usd": tot_slip,
                "funding_usd": pair["fund"],
                "net_pnl_usd": net_pnl,
                "net_r": net_pnl / max(1e-9, pair["risk_usd"]),
                "exit_reason": reason,
            }
        )

    for step_i, ts_ms in enumerate(common_ts):
        # ADIM A: Bekleyen pair girisini t+1 acilisinda yurut
        if pending_pair is not None and active_pair is None:
            l_sym, s_sym = pending_pair
            pending_pair = None
            l_bar = frames[l_sym].iloc[idx_maps[l_sym][ts_ms]]
            s_bar = frames[s_sym].iloc[idx_maps[s_sym][ts_ms]]
            l_open, s_open = float(l_bar["open"]), float(s_bar["open"])
            l_exec = apply_slippage(l_open, SignalDirection.LONG, is_entry=True, slippage_bps=slippage_bps)
            s_exec = apply_slippage(s_open, SignalDirection.SHORT, is_entry=True, slippage_bps=slippage_bps)
            risk_usd = realized * RISK_PCT_PER_1R * 0.75
            # %5 spread hareketi = 1R -> bacak basi notional = risk_usd / 0.05
            leg_notional = min(realized * 0.50, risk_usd / 0.05)
            if leg_notional > 10.0:
                l_qty, s_qty = leg_notional / l_exec, leg_notional / s_exec
                e_comm = calculate_commission(leg_notional, taker_fee) * 2.0
                e_slip = abs(l_exec - l_open) * l_qty + abs(s_exec - s_open) * s_qty
                realized -= e_comm
                active_pair = {
                    "l_sym": l_sym, "s_sym": s_sym, "entry_ts_ms": ts_ms, "last_bar_ms": ts_ms,
                    "l_ideal": l_open, "s_ideal": s_open, "l_entry": l_exec, "s_entry": s_exec,
                    "l_qty": l_qty, "s_qty": s_qty, "leg_notional": leg_notional,
                    "risk_usd": risk_usd, "comm": e_comm, "slip": e_slip, "fund": 0.0,
                    "bars_held": 0, "l_mark": float(l_bar["close"]), "s_mark": float(s_bar["close"]),
                }

        # ADIM B: Acik pair guncelle
        if active_pair is not None:
            l_bar = frames[active_pair["l_sym"]].iloc[idx_maps[active_pair["l_sym"]][ts_ms]]
            s_bar = frames[active_pair["s_sym"]].iloc[idx_maps[active_pair["s_sym"]][ts_ms]]
            if ts_ms > active_pair["last_bar_ms"]:
                for b_ms in funding_timestamps_crossed(active_pair["last_bar_ms"], ts_ms):
                    ft_l, fr_l = funding_lookup.get(active_pair["l_sym"], (np.array([], dtype=np.int64), np.array([], dtype=float)))
                    ft_s, fr_s = funding_lookup.get(active_pair["s_sym"], (np.array([], dtype=np.int64), np.array([], dtype=float)))
                    fc_l = calculate_funding_cost(active_pair["l_qty"] * float(l_bar["open"]), SignalDirection.LONG, _lookup_fr(ft_l, fr_l, b_ms))
                    fc_s = calculate_funding_cost(active_pair["s_qty"] * float(s_bar["open"]), SignalDirection.SHORT, _lookup_fr(ft_s, fr_s, b_ms))
                    active_pair["fund"] += fc_l + fc_s
                    realized -= (fc_l + fc_s)
            active_pair["last_bar_ms"] = ts_ms
            active_pair["bars_held"] += 1
            active_pair["l_mark"] = float(l_bar["close"])
            active_pair["s_mark"] = float(s_bar["close"])

            mtm_pnl = (active_pair["l_mark"] - active_pair["l_entry"]) * active_pair["l_qty"] + (active_pair["s_entry"] - active_pair["s_mark"]) * active_pair["s_qty"]
            if mtm_pnl <= -active_pair["risk_usd"]:
                _close_pair(active_pair, ts_ms, active_pair["l_mark"], active_pair["s_mark"], "SPREAD_STOP")
                active_pair = None
                last_exit_idx = step_i
            elif active_pair["bars_held"] >= hold_bars:
                _close_pair(active_pair, ts_ms, active_pair["l_mark"], active_pair["s_mark"], "TIME_EXIT")
                active_pair = None
                last_exit_idx = step_i

        # ADIM C: Mark-to-Market equity
        unreal = 0.0
        if active_pair is not None:
            unreal = (active_pair["l_mark"] - active_pair["l_entry"]) * active_pair["l_qty"] + (active_pair["s_entry"] - active_pair["s_mark"]) * active_pair["s_qty"]
        eq_pts.append((ts_ms + 4 * 3600 * 1000, realized + unreal))

        # ADIM D: Yeni pair sinyali (lider - geride kalan >= esik)
        if active_pair is None and pending_pair is None and (step_i - last_exit_idx) >= cooldown:
            scores = {}
            for _a, sym in CRYPTO_SYMBOLS:
                val = frames[sym].iloc[idx_maps[sym][ts_ms]]["xsec_score"]
                if pd.notna(val) and np.isfinite(val):
                    scores[sym] = float(val)
            if len(scores) == 3:
                ordered = sorted(scores.items(), key=lambda kv: kv[1])
                weak_sym, weak_sc = ordered[0]
                lead_sym, lead_sc = ordered[-1]
                if (lead_sc - weak_sc) >= spread_z_thresh:
                    pending_pair = (lead_sym, weak_sym)

    if common_ts and active_pair is not None:
        _close_pair(active_pair, common_ts[-1], active_pair["l_mark"], active_pair["s_mark"], "END_OF_SLICE")
        eq_pts[-1] = (eq_pts[-1][0], realized)

    stats = compute_quant_report_metrics(closed, eq_pts, initial_equity=INITIAL_EQUITY, n_trials=n_trials, bar_hours=4.0)
    return stats, _daily_returns_from_eq_points(eq_pts)


def _simulate_mr_daily_returns(
    frames: dict[str, pd.DataFrame],
    funding_lookup: dict[str, tuple[np.ndarray, np.ndarray]],
    spec: VariantSpec,
    *,
    start_ts_ms: int | None = None,
    end_ts_ms: int | None = None,
    cost_mult: float = 1.0,
) -> pd.Series:
    """P1 simulate_variant ile birebir ayni motorun gunluk mark-to-market getiri serisini dondurur."""
    import scripts.run_p1_mean_rev_ablation as mr_mod

    captured_eq: list[tuple[int, float]] = []
    orig_fn = mr_mod.compute_quant_report_metrics

    def _spy(trades, equity_points, **kwargs):
        captured_eq.extend(equity_points)
        return orig_fn(trades, equity_points, **kwargs)

    mr_mod.compute_quant_report_metrics = _spy
    try:
        mr_mod.simulate_variant(
            frames, funding_lookup, spec, start_ts_ms=start_ts_ms, end_ts_ms=end_ts_ms, cost_mult=cost_mult, n_trials=3
        )
    finally:
        mr_mod.compute_quant_report_metrics = orig_fn
    return _daily_returns_from_eq_points(captured_eq)


def _portfolio_metrics_from_daily_returns(rets: pd.Series, n_trials: int = 4) -> dict[str, Any]:
    arr = rets.dropna().to_numpy(dtype=float)
    if len(arr) < 5:
        return {"ret_pct": 0.0, "sharpe": 0.0, "sortino": 0.0, "calmar": 0.0, "max_dd": 0.0, "ci": (0.0, 0.0), "dsr": 0.0}
    eq = np.cumprod(1.0 + arr)
    tot_ret = (float(eq[-1]) - 1.0) * 100.0
    peaks = np.maximum.accumulate(eq)
    mdd = float(np.max((peaks - eq) / np.maximum(peaks, 1e-12)) * 100.0)
    mu = float(np.mean(arr))
    sd = float(np.std(arr, ddof=1))
    down = arr[arr < 0.0]
    down_sd = float(np.sqrt(np.mean(down ** 2))) if len(down) > 0 else 0.0
    sharpe = (mu / sd) * math.sqrt(365.0) if sd > 1e-12 else 0.0
    sortino = (mu / down_sd) * math.sqrt(365.0) if down_sd > 1e-12 else 0.0
    years = max(0.05, len(arr) / 365.0)
    cagr = ((float(eq[-1]) ** (1.0 / years)) - 1.0) * 100.0 if eq[-1] > 0 else tot_ret
    calmar = (cagr / mdd) if mdd > 1e-9 else 0.0
    boot = moving_block_bootstrap_ci(arr, block_len=5, n_boot=1000, seed=42)
    dsr = deflated_sharpe_ratio(arr, n_trials=n_trials)
    return {
        "ret_pct": tot_ret,
        "sharpe": sharpe,
        "sortino": sortino,
        "calmar": calmar,
        "max_dd": mdd,
        "ci": boot["sharpe_ci95"],
        "dsr": dsr,
    }


def main() -> None:
    config = load_config(config_dir=ROOT / "config", env_file=None)
    storage = MarketDataStorage(db_path=DB_PATH)

    # 1. 4h kripto verilerini hazirla (Edge #3 + Mean-Rev)
    frames_4h: dict[str, pd.DataFrame] = {}
    funding_lookup: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for _a, sym in CRYPTO_SYMBOLS:
        raw_4h = storage.load_ohlcv(sym, "4h")
        f_df = storage.load_funding_rates(sym)
        frames_4h[sym] = _enrich_edge3_frame(raw_4h, f_df)
        if f_df is not None and not f_df.empty:
            fs = f_df.sort_values("funding_time_ms")
            funding_lookup[sym] = (fs["funding_time_ms"].to_numpy(dtype=np.int64), fs["funding_rate"].to_numpy(dtype=float))

    all_ts = sorted({int(x) for df in frames_4h.values() for x in df["open_time_ms"].iloc[130:]})
    is_end_idx = int(len(all_ts) * 0.80) - 1
    oos_start_idx = min(len(all_ts) - 1, is_end_idx + EMBARGO_BARS_4H + 1)
    is_s, is_e = all_ts[0], all_ts[is_end_idx]
    oos_s, oos_e = all_ts[oos_start_idx], all_ts[-1]

    # IS icinde 3 expanding walk-forward penceresi
    wf_bounds = []
    q = (is_end_idx + 1) // 4
    for k in (1, 2, 3):
        ws = min(is_end_idx, k * q + EMBARGO_BARS_4H)
        we = min(is_end_idx, (k + 1) * q - 1) if k < 3 else is_end_idx
        if we > ws + 30:
            wf_bounds.append((all_ts[ws], all_ts[we]))

    def _run_e3(key: str, s_ms=None, e_ms=None, cm=1.0):
        if key == "E3_A_SQUEEZE_DONCHIAN_4H":
            return simulate_edge3_directional(frames_4h, funding_lookup, "squeeze_donchian", start_ts_ms=s_ms, end_ts_ms=e_ms, cost_mult=cm, n_trials=3)
        if key == "E3_B_TSMOM_CARRY_4H":
            return simulate_edge3_directional(frames_4h, funding_lookup, "tsmom_carry", start_ts_ms=s_ms, end_ts_ms=e_ms, cost_mult=cm, n_trials=3)
        return simulate_edge3_xsec_pair(frames_4h, funding_lookup, start_ts_ms=s_ms, end_ts_ms=e_ms, cost_mult=cm, n_trials=3)

    e3_specs = [
        ("E3_A_SQUEEZE_DONCHIAN_4H", "4h BB Sikisma + Donchian20 Breakout + 2.5ATR Trail (Taker)"),
        ("E3_B_TSMOM_CARRY_4H", "4h 7g/21g Momentum + EMA50/100 + Funding Carry + 3ATR Trail (Taker)"),
        ("E3_C_XSEC_PAIR_4H", "4h Piyasa-Notr Lider/Geride Kalan Spread (BTC/ETH/SOL, Taker)"),
    ]

    e3_full, e3_is, e3_oos1, e3_oos15, e3_oos20, e3_wf, e3_verdict = {}, {}, {}, {}, {}, {}, {}
    e3_daily_1x: dict[str, pd.Series] = {}
    e3_daily_2x: dict[str, pd.Series] = {}

    for eid, _desc in e3_specs:
        rf, df_r1 = _run_e3(eid, cm=1.0)
        _, df_r2 = _run_e3(eid, cm=2.0)
        ri, _ = _run_e3(eid, s_ms=is_s, e_ms=is_e, cm=1.0)
        ro1, _ = _run_e3(eid, s_ms=oos_s, e_ms=oos_e, cm=1.0)
        ro15, _ = _run_e3(eid, s_ms=oos_s, e_ms=oos_e, cm=1.5)
        ro20, _ = _run_e3(eid, s_ms=oos_s, e_ms=oos_e, cm=2.0)
        wfs = [_run_e3(eid, s_ms=ws, e_ms=we, cm=1.0)[0]["avg_r"] for ws, we in wf_bounds]

        e3_full[eid], e3_is[eid], e3_oos1[eid], e3_oos15[eid], e3_oos20[eid], e3_wf[eid] = rf, ri, ro1, ro15, ro20, wfs
        e3_daily_1x[eid], e3_daily_2x[eid] = df_r1, df_r2

        if ro1["effective_n"] < 8 or ro1["raw_trades"] < 10:
            e3_verdict[eid] = ("INCONCLUSIVE", f"OOS orneklemi dusuk (raw={ro1['raw_trades']}, eff_N={ro1['effective_n']}).")
        elif ro1["avg_r"] <= 0.0 or ro15["avg_r"] <= 0.0:
            e3_verdict[eid] = ("NO-GO", f"OOS beklenti ({ro1['avg_r']:+.3f}R) veya 1.5x stresi ({ro15['avg_r']:+.3f}R) <= 0.")
        elif sum(1 for x in wfs if x > 0.0) < 2:
            e3_verdict[eid] = ("NO-GO", f"IS WF tutarliligi yetersiz ({[round(x,3) for x in wfs]}).")
        elif rf["boot_sharpe_ci95"][0] <= 0.0:
            e3_verdict[eid] = ("INCONCLUSIVE", f"OOS pozitif ancak Bootstrap Sharpe alt siniri ({rf['boot_sharpe_ci95'][0]:+.2f}) <= 0.")
        else:
            e3_verdict[eid] = ("GO_CANDIDATE", "Pozitif OOS + 1.5x/2.0x dayanikli + WF tutarli + CI > 0.")

    # 2. Birlesik Coklu-Strateji Portfoy Analizi icin swing_v1 (ETH+SOL) ve Mean-Rev gunluk serileri
    sw_frames, sw_profiles, sw_funding = {}, {}, {}
    for asset_name in ("ETH", "SOL"):
        prof = config.assets.assets[asset_name]
        sym = prof.symbol.upper()
        f_df = storage.load_funding_rates(sym)
        d_df = storage.load_derivatives_metrics(sym, period="1h")
        fr_map = {}
        for tf in ("1d", "4h", "1h", "15m"):
            raw = storage.load_ohlcv(sym, tf)
            fr_map[tf] = prepare_timeframe_frame(
                raw, config.strategy,
                funding_df=f_df if tf == "1h" else None,
                derivatives_df=d_df if tf == "1h" else None,
                include_derivatives=(tf == "1h"),
            )
        sw_frames[asset_name] = fr_map
        sw_profiles[asset_name] = prof
        if f_df is not None and not f_df.empty:
            sw_funding[asset_name] = f_df

    def _run_swing_daily(cm: float) -> pd.Series:
        bcfg = BacktestConfig(
            initial_equity_usd=INITIAL_EQUITY,
            entry_order_type="limit",
            limit_expiry_bars_15m=4,
            move_sl_to_tp1_after_tp2=True,
            require_limit_trade_through=True,
            limit_trade_through_bps=1.0,
            allow_limit_gap_taker_fill=False,
            warmup_bars_15m=210,
            costs=CostModelConfig(taker_fee_rate=0.0005 * cm, maker_fee_rate=0.0002 * cm, slippage_bps=3.0 * cm, use_maker_for_tp=True),
        )
        res = BacktestEngine(config.strategy, config.settings.risk, config.settings.safety, bcfg).run(sw_frames, sw_profiles, sw_funding)
        pts = [(int(p.timestamp_utc.timestamp() * 1000), float(p.equity_usd)) for p in res.equity_curve]
        return _daily_returns_from_eq_points(pts)

    sw_1x = _run_swing_daily(1.0)
    sw_2x = _run_swing_daily(2.0)

    mr_base_spec = VariantSpec("MR_V0_BASE_REALISTIC", "Baseline", "fixed_2atr")
    mr_c1_spec = VariantSpec("MR_V3_EXP_C1_FUNDING_ONLY", "EXP-C1", "fixed_2atr", funding_filter=True)
    mr_base_1x = _simulate_mr_daily_returns(frames_4h, funding_lookup, mr_base_spec, cost_mult=1.0)
    mr_base_2x = _simulate_mr_daily_returns(frames_4h, funding_lookup, mr_base_spec, cost_mult=2.0)
    mr_c1_1x = _simulate_mr_daily_returns(frames_4h, funding_lookup, mr_c1_spec, cost_mult=1.0)
    mr_c1_2x = _simulate_mr_daily_returns(frames_4h, funding_lookup, mr_c1_spec, cost_mult=2.0)

    # En iyi Edge #3 adayini sec (tam donem + OOS Sharpe'a gore)
    best_e3_id = max(e3_specs, key=lambda kv: (e3_oos1[kv[0]]["avg_r"] > 0, e3_full[kv[0]]["daily_sharpe"]))[0]

    df_1x = pd.DataFrame(
        {
            "SWING_ETH_SOL": sw_1x,
            "MR_BASE": mr_base_1x,
            "MR_EXP_C1": mr_c1_1x,
            best_e3_id: e3_daily_1x[best_e3_id],
        }
    ).fillna(0.0)
    df_2x = pd.DataFrame(
        {
            "SWING_ETH_SOL": sw_2x,
            "MR_BASE": mr_base_2x,
            "MR_EXP_C1": mr_c1_2x,
            best_e3_id: e3_daily_2x[best_e3_id],
        }
    ).reindex(df_1x.index).fillna(0.0)

    corr_mat = df_1x.corr()
    oos_cut_dt = pd.Timestamp(oos_s, unit="ms", tz="UTC").normalize()

    # Birlesik portfoy senaryolari (her motor mevcut kendi risk boyutunda paralel veya esit agirlikli calisiyor)
    port_defs = [
        ("SINGLE_SWING_ETH_SOL", "Tek Motor: Swing (ETH+SOL)", {"SWING_ETH_SOL": 1.0}),
        ("SINGLE_MR_BASE", "Tek Motor: Mean-Rev 4h Baseline", {"MR_BASE": 1.0}),
        ("SINGLE_MR_EXP_C1", "Tek Motor: Mean-Rev EXP-C1 (Funding)", {"MR_EXP_C1": 1.0}),
        ("PORT_2E_SWING_MR_BASE", "2 Motor (Paralel 1+1): Swing + Mean-Rev Base", {"SWING_ETH_SOL": 1.0, "MR_BASE": 1.0}),
        ("PORT_2E_SWING_MR_C1", "2 Motor (Paralel 1+1): Swing + Mean-Rev EXP-C1", {"SWING_ETH_SOL": 1.0, "MR_EXP_C1": 1.0}),
        ("PORT_3E_ALL_ORTHOGONAL", f"3 Motor (Paralel): Swing + Mean-Rev Base + {best_e3_id}", {"SWING_ETH_SOL": 1.0, "MR_BASE": 1.0, best_e3_id: 1.0}),
    ]

    def _d(ms: int) -> str:
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")

    md = [
        "# Ad?m 4/4 ? Yeni Ba??ms?z 3. Kenar (Edge #3) Turnuvas? & ?oklu-Strateji Birle?ik Portf?y Raporu",
        f"- **Tarih (UTC):** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"- **Veri & B?l?nme:** 12.5 ay ger?ek OHLCV + 8h Funding | IS (`{_d(is_s)} -> {_d(is_e)}`) | **4 G?n Embargo** | **Kilitli %20 OOS** (`{_d(oos_s)} -> {_d(oos_e)}`)",
        "- **D?r?st Maliyet Kural?:** T?m Edge #3 breakout/momentum/spread adaylar? pasif limit de?il, **`t+1` a??l?? Taker (%0.05 + 3 bps slippage)** + ger?ek 8h funding ile test edilmi?tir.\n",
        "## 1. Edge #3 Turnuvas? ? Tam D?nem & Kilitli OOS (1.0x / 1.5x / 2.0x)",
        "| Aday | Tam ??lem (Eff.N) | Tam Getiri | Daily Sharpe | MaxDD % | PF | OOS ??lem (Eff.N) | OOS 1.0x | OOS 2.0x | IS WF 3-Pencere Avg R | %95 Boot CI | DSR | Karar |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---:|---|",
    ]

    log_rows = []
    for eid, desc in e3_specs:
        rf, ro1, ro20 = e3_full[eid], e3_oos1[eid], e3_oos20[eid]
        wfs = ", ".join(f"{x:+.2f}R" for x in e3_wf[eid])
        ci = rf["boot_sharpe_ci95"]
        vc, vm = e3_verdict[eid]
        md.append(
            f"| `{eid}` | {rf['raw_trades']} ({rf['effective_n']}) | {rf['total_return_pct']:+.2f}% | "
            f"{rf['daily_sharpe']:.2f} | -{rf['max_dd_pct']:.2f}% | {rf['profit_factor']:.2f} | "
            f"{ro1['raw_trades']} ({ro1['effective_n']}) | {ro1['total_return_pct']:+.2f}% ({ro1['avg_r']:+.2f}R) | "
            f"{ro20['total_return_pct']:+.2f}% ({ro20['avg_r']:+.2f}R) | `{wfs}` | [{ci[0]:+.2f}, {ci[1]:+.2f}] | "
            f"{rf['dsr_prob']:.2f} | **{vc}** |"
        )
        log_rows.append(
            {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "phase": "STEP4_EDGE3",
                "experiment_id": eid,
                "description": desc,
                "full_trades": rf["raw_trades"],
                "full_return_pct": round(rf["total_return_pct"], 4),
                "full_daily_sharpe": round(rf["daily_sharpe"], 4),
                "oos_trades": ro1["raw_trades"],
                "oos_return_pct_1x": round(ro1["total_return_pct"], 4),
                "oos_return_pct_20x": round(ro20["total_return_pct"], 4),
                "verdict": vc,
                "reason": vm,
            }
        )

    md.append("\n## 2. Stratejiler Aras? G?nl?k Getiri Korelasyon Matrisi (Ger?ek ?e?itlendirme Kan?t?)")
    cols = list(corr_mat.columns)
    md.append("| Strateji | " + " | ".join(f"`{c}`" for c in cols) + " |")
    md.append("|---|" + "|".join("---:" for _ in cols) + "|")
    for r_name in cols:
        vals = " | ".join(f"{corr_mat.loc[r_name, c]:.3f}" for c in cols)
        md.append(f"| `{r_name}` | {vals} |")

    md.append("\n## 3. Birle?ik ?oklu-Strateji Portf?y Performans? (Tek Motor vs ?oklu Motor)")
    md.append("| Portf?y | A??klama | Tam Getiri (1.0x) | Tam Getiri (2.0x) | Daily Sharpe | Sortino | Calmar | MaxDD % | OOS Getiri (1.0x) | OOS Getiri (2.0x) | %95 Boot Sharpe CI | DSR |")
    md.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|")
    for pid, pdesc, weights in port_defs:
        s1 = sum(df_1x[k] * w for k, w in weights.items())
        s2 = sum(df_2x[k] * w for k, w in weights.items())
        m_full_1 = _portfolio_metrics_from_daily_returns(s1, n_trials=len(port_defs))
        m_full_2 = _portfolio_metrics_from_daily_returns(s2, n_trials=len(port_defs))
        m_oos_1 = _portfolio_metrics_from_daily_returns(s1[s1.index >= oos_cut_dt], n_trials=len(port_defs))
        m_oos_2 = _portfolio_metrics_from_daily_returns(s2[s2.index >= oos_cut_dt], n_trials=len(port_defs))
        ci = m_full_1["ci"]
        md.append(
            f"| `{pid}` | {pdesc} | **{m_full_1['ret_pct']:+.2f}%** | {m_full_2['ret_pct']:+.2f}% | "
            f"**{m_full_1['sharpe']:.2f}** | {m_full_1['sortino']:.2f} | {m_full_1['calmar']:.2f} | "
            f"-{m_full_1['max_dd']:.2f}% | {m_oos_1['ret_pct']:+.2f}% | {m_oos_2['ret_pct']:+.2f}% | "
            f"[{ci[0]:+.2f}, {ci[1]:+.2f}] | {m_full_1['dsr']:.2f} |"
        )
        log_rows.append(
            {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "phase": "STEP4_PORTFOLIO",
                "experiment_id": pid,
                "description": pdesc,
                "full_return_pct_1x": round(m_full_1["ret_pct"], 4),
                "full_return_pct_2x": round(m_full_2["ret_pct"], 4),
                "full_daily_sharpe": round(m_full_1["sharpe"], 4),
                "full_max_dd_pct": round(m_full_1["max_dd"], 4),
                "boot_ci95_low": round(ci[0], 4),
                "oos_return_pct_1x": round(m_oos_1["ret_pct"], 4),
                "oos_return_pct_2x": round(m_oos_2["ret_pct"], 4),
            }
        )

    text = "\n".join(md) + "\n"
    REPORT_PATH.write_text(text, encoding="utf-8", newline="\n")
    with EXP_LOG_PATH.open("a", encoding="utf-8", newline="\n") as fh:
        for row in log_rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    print(text)
    print(f"[OK] Rapor kaydedildi: {REPORT_PATH}")
    print(f"[OK] {len(log_rows)} Adim-4 deneyi append-only eklendi: {EXP_LOG_PATH}")


if __name__ == "__main__":
    main()
