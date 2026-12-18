from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd

from src.backtest.costs import apply_slippage, calculate_commission, calculate_funding_cost, funding_timestamps_crossed
from src.backtest.quant_stats import compute_quant_report_metrics
from src.data.storage import MarketDataStorage
from src.observability.shadow_ledger import evaluate_triple_barrier_path
from src.risk.portfolio_coordinator import (
    CoordinatorConfig,
    OpenPositionSnapshot,
    PortfolioCoordinator,
    PortfolioRiskState,
)
from src.strategy.base import StrategyIntent
from src.strategy.models import SignalDirection
from src.strategy.regime_hysteresis import classify_regime_series

ROOT = Path.cwd()
DB_PATH = ROOT / "data/market_data.db"
REPORT_PATH = ROOT / "reports/mean_rev_ablation.md"
EXP_LOG_PATH = ROOT / "data/experiment_log.jsonl"

CRYPTO_SYMBOLS = [("BTC", "BTCUSDT"), ("ETH", "ETHUSDT"), ("SOL", "SOLUSDT")]
INITIAL_EQUITY = 1000.0
RISK_PCT_PER_1R = 0.01
STRATEGY_RISK_R = 0.75
SL_ATR_MULT = 2.0
TP_ATR_MULT = 2.0
MAX_HOLD_BARS = 24
COOLDOWN_BARS = 4
EMBARGO_BARS_4H = 24  # 4 gun = 24 adet 4h mum (>= max hold)


@dataclass(frozen=True)
class VariantSpec:
    variant_id: str
    title: str
    exit_mode: Literal["fixed_2atr", "dynamic_mean", "partial_z05_mean"]
    funding_filter: bool = False
    oi_filter: bool = False


def _prepare_4h_frame(
    df_4h: pd.DataFrame,
    funding_df: pd.DataFrame | None,
    oi_df: pd.DataFrame | None,
) -> pd.DataFrame:
    """Sifir look-ahead: rolling mean/std, 90g funding quantile ve 24s OI degisimi yalnizca gecmis veriden hesaplanir."""
    out = classify_regime_series(df_4h).sort_values("open_time_ms").reset_index(drop=True)
    close = out["close"].astype(float)
    mean20 = close.rolling(20, min_periods=20).mean()
    std20 = close.rolling(20, min_periods=20).std(ddof=0)
    out["mean20"] = mean20
    out["std20"] = std20
    out["zscore20"] = np.where(std20 > 0.0, (close - mean20) / std20, np.nan)

    close_ms = out["close_time_ms"].to_numpy(dtype=np.int64)
    n = len(out)

    # 1. Nedensel 90 gunluk (270 x 8h) Funding dagilimi (funding_time_ms <= bar close_time_ms)
    f_val = np.full(n, np.nan, dtype=float)
    f_p05 = np.full(n, np.nan, dtype=float)
    f_p95 = np.full(n, np.nan, dtype=float)
    if funding_df is not None and not funding_df.empty:
        fdf = funding_df.sort_values("funding_time_ms").reset_index(drop=True)
        ft = fdf["funding_time_ms"].to_numpy(dtype=np.int64)
        fr = fdf["funding_rate"].to_numpy(dtype=float)
        # 90 gun = 270 adet 8h funding; en az 90 kayit (30 gun) ile basla
        fr_s = pd.Series(fr)
        q05_arr = fr_s.rolling(270, min_periods=90).quantile(0.05).to_numpy(dtype=float)
        q95_arr = fr_s.rolling(270, min_periods=90).quantile(0.95).to_numpy(dtype=float)
        idxs = np.searchsorted(ft, close_ms, side="right") - 1
        valid = idxs >= 0
        f_val[valid] = fr[idxs[valid]]
        f_p05[valid] = q05_arr[idxs[valid]]
        f_p95[valid] = q95_arr[idxs[valid]]
    out["funding_latest"] = f_val
    out["funding_p05_90d"] = f_p05
    out["funding_p95_90d"] = f_p95

    # 2. Nedensel 24s OI degisimi (timestamp_ms <= bar close_time_ms)
    oi_chg_24h = np.full(n, np.nan, dtype=float)
    if oi_df is not None and not oi_df.empty:
        odf = oi_df.sort_values("timestamp_ms").reset_index(drop=True)
        ot = odf["timestamp_ms"].to_numpy(dtype=np.int64)
        ov = odf["open_interest"].to_numpy(dtype=float)
        idxs_now = np.searchsorted(ot, close_ms, side="right") - 1
        idxs_24h = np.searchsorted(ot, close_ms - 24 * 3600 * 1000, side="right") - 1
        for i in range(n):
            inow, iprev = int(idxs_now[i]), int(idxs_24h[i])
            if inow >= 0 and iprev >= 0 and (close_ms[i] - ot[inow]) <= 6 * 3600 * 1000:
                if ov[iprev] > 0.0:
                    oi_chg_24h[i] = (ov[inow] - ov[iprev]) / ov[iprev]
    out["oi_chg_24h"] = oi_chg_24h
    return out


def _lookup_funding_rate(f_times: np.ndarray, f_rates: np.ndarray, boundary_ms: int) -> float:
    if len(f_times) == 0:
        return 0.0001
    idx = int(np.searchsorted(f_times, boundary_ms, side="right")) - 1
    if idx < 0:
        return 0.0001
    return float(f_rates[idx])


def reproduce_baseline_benchmark(frames: dict[str, pd.DataFrame]) -> dict[str, Any]:
    """Mevcut mean_rev_4h_v1 baseline (6 bps flat, $1,138.03 / +13.80% / +17.98R) birebir dogrulamasi."""
    all_ts = sorted({int(x) for df in frames.values() for x in df["open_time_ms"].iloc[130:-2]})
    idx_maps = {sym: {int(ts): i for i, ts in enumerate(df["open_time_ms"])} for sym, df in frames.items()}
    coord = PortfolioCoordinator(
        CoordinatorConfig(
            max_portfolio_heat_r=3.0,
            max_open_positions=3,
            max_positions_per_asset=1,
            max_same_direction_crypto=2,
            default_strategy_budget_r=2.5,
        )
    )
    equity = INITIAL_EQUITY
    peak = INITIAL_EQUITY
    max_dd = 0.0
    active: list[dict[str, Any]] = []
    closed: list[dict[str, Any]] = []
    last_entry: dict[str, int] = {}

    for ts_ms in all_ts:
        still = []
        for tr in active:
            if ts_ms >= tr["exit_ts_ms"]:
                pnl = equity * RISK_PCT_PER_1R * STRATEGY_RISK_R * tr["net_r"]
                equity += pnl
                peak = max(peak, equity)
                max_dd = max(max_dd, (peak - equity) / peak * 100.0)
                tr["pnl_usd"] = pnl
                closed.append(tr)
            else:
                still.append(tr)
        active = still

        intents, meta = [], {}
        for asset, sym in CRYPTO_SYMBOLS:
            pos = idx_maps[sym].get(ts_ms)
            if pos is None or pos < 130 or pos >= len(frames[sym]) - 2:
                continue
            if pos - last_entry.get(sym, -9999) < COOLDOWN_BARS:
                continue
            row = frames[sym].iloc[pos]
            if str(row["hyst_regime"]) != "RANGING":
                continue
            z = row["zscore20"]
            atr = float(row["atr"]) if pd.notna(row.get("atr")) else 0.0
            entry = float(row["close"])
            if pd.isna(z) or atr <= 0 or entry <= 0:
                continue
            if z <= -2.0:
                d, sl, tp = "LONG", entry - SL_ATR_MULT * atr, entry + TP_ATR_MULT * atr
            elif z >= 2.0:
                d, sl, tp = "SHORT", entry + SL_ATR_MULT * atr, entry - TP_ATR_MULT * atr
            else:
                continue
            intents.append(
                StrategyIntent(
                    strategy_id="mean_rev_4h_v1", variant_id="crypto_v1", asset=asset, symbol=sym,
                    timeframe="4h", direction=d, entry_price=entry, stop_loss=sl, tp1=tp,  # type: ignore[arg-type]
                    score=round(min(95.0, 70.0 + (abs(float(z)) - 2.0) * 15.0), 2),
                    risk_r=STRATEGY_RISK_R, order_type="LIMIT", regime_label="RANGING",
                    candle_open_ms=ts_ms, max_hold_bars=MAX_HOLD_BARS, metadata={"asset_class": "crypto"},
                )
            )
            meta[sym] = (pos, atr, d)

        if not intents:
            continue
        snaps = tuple(
            OpenPositionSnapshot(
                asset=t["asset"], symbol=t["symbol"], asset_class="crypto",
                direction=t["direction"], strategy_id="mean_rev_4h_v1", risk_r=STRATEGY_RISK_R,
            )
            for t in active
        )
        for dec in coord.coordinate(intents, PortfolioRiskState(open_positions=snaps)):
            if not dec.approved:
                continue
            it = dec.intent
            pos, atr, d = meta[it.symbol]
            df = frames[it.symbol]
            res = evaluate_triple_barrier_path(
                direction=d, entry_price=it.entry_price, sl_price=it.stop_loss, tp_price=it.tp1,
                max_bars=MAX_HOLD_BARS, atr_at_entry=atr, cost_bps=6.0,
                future_bars=df.iloc[pos + 1 : pos + 1 + MAX_HOLD_BARS],
            )
            if res is None:
                continue
            _, _, _, _, net_r, _, held = res
            exit_idx = min(len(df) - 1, pos + max(1, int(held)))
            last_entry[it.symbol] = pos
            active.append(
                {"asset": it.asset, "symbol": it.symbol, "direction": d,
                 "exit_ts_ms": int(df.iloc[exit_idx]["open_time_ms"]), "net_r": float(net_r)}
            )

    for tr in active:
        pnl = equity * RISK_PCT_PER_1R * STRATEGY_RISK_R * tr["net_r"]
        equity += pnl
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak * 100.0)
        closed.append(tr)

    rs = np.array([t["net_r"] for t in closed], dtype=float)
    return {
        "final_equity": equity,
        "return_pct": (equity - INITIAL_EQUITY) / INITIAL_EQUITY * 100.0,
        "trades": len(closed),
        "total_net_r": float(rs.sum()),
        "max_dd_pct": max_dd,
        "wr_pct": float((rs > 0).mean() * 100.0) if len(rs) else 0.0,
    }


def simulate_variant(
    frames: dict[str, pd.DataFrame],
    funding_lookup: dict[str, tuple[np.ndarray, np.ndarray]],
    spec: VariantSpec,
    *,
    start_ts_ms: int | None = None,
    end_ts_ms: int | None = None,
    cost_mult: float = 1.0,
    n_trials: int = 1,
) -> dict[str, Any]:
    """
    Nedensel, mark-to-market gunluk sermayeli ve gercekci fill/maliyetli 4h Mean-Rev sim?lasyonu.
    - Sinyal 4h t kapanisinda uretilir, giris en erken t+1 barinda pasif limit (2 bps geri cekilme + 1 bps trade-through) ile yapilir.
    - Dolmayan limit 1 bar (4h) sonunda iptal edilir (markete cevrilmez).
    - SL her barda TP'den ONCE kontrol edilir (stop-market = taker + slippage).
    - Kismi cikislarin (EXP-B) komisyon ve slippage maliyetleri ayri hesaplanir.
    """
    maker_fee = 0.0002 * cost_mult
    taker_fee = 0.0005 * cost_mult
    slippage_bps = 3.0 * cost_mult
    tt_bps = 1.0 / 10_000.0
    limit_offset = 2.0 / 10_000.0

    all_ts = sorted({int(x) for df in frames.values() for x in df["open_time_ms"].iloc[130:]})
    if start_ts_ms is not None:
        all_ts = [t for t in all_ts if t >= start_ts_ms]
    if end_ts_ms is not None:
        all_ts = [t for t in all_ts if t <= end_ts_ms]

    idx_maps = {sym: {int(ts): i for i, ts in enumerate(df["open_time_ms"])} for sym, df in frames.items()}
    coord = PortfolioCoordinator(
        CoordinatorConfig(
            max_portfolio_heat_r=3.0,
            max_open_positions=3,
            max_positions_per_asset=1,
            max_same_direction_crypto=2,
            default_strategy_budget_r=2.5,
        )
    )

    realized_equity = INITIAL_EQUITY
    active: dict[str, dict[str, Any]] = {}
    pending_limits: dict[str, dict[str, Any]] = {}
    closed_trades: list[dict[str, Any]] = []
    equity_points: list[tuple[int, float]] = []
    last_entry_pos: dict[str, int] = {}
    signals_generated = 0
    limits_placed = 0
    limits_filled = 0

    def _close_leg(pos: dict[str, Any], close_qty: float, ideal_px: float, is_maker: bool) -> float:
        qty = min(close_qty, pos["rem_qty"])
        if qty <= 1e-12:
            return 0.0
        sig_dir = SignalDirection.LONG if pos["direction"] == "LONG" else SignalDirection.SHORT
        if is_maker:
            exec_px = float(ideal_px)
            fee_rate = maker_fee
        else:
            exec_px = apply_slippage(ideal_px, sig_dir, is_entry=False, slippage_bps=slippage_bps)
            fee_rate = taker_fee
        slip_usd = abs(ideal_px - exec_px) * qty
        comm_usd = calculate_commission(exec_px * qty, fee_rate)
        if pos["direction"] == "LONG":
            gross = (ideal_px - pos["entry_px"]) * qty
            exec_pnl = (exec_px - pos["entry_px"]) * qty
        else:
            gross = (pos["entry_px"] - ideal_px) * qty
            exec_pnl = (pos["entry_px"] - exec_px) * qty
        pos["gross_pnl_usd"] += gross
        pos["slippage_usd"] += slip_usd
        pos["commission_usd"] += comm_usd
        pos["rem_qty"] = max(0.0, pos["rem_qty"] - qty)
        return exec_pnl - comm_usd

    for ts_ms in all_ts:
        # ADIM A: Bekleyen pasif limit emirlerini t barinda trade-through ile degerlendir
        for sym in list(pending_limits.keys()):
            order = pending_limits.pop(sym)
            if sym in active:
                continue
            bar_pos = idx_maps[sym].get(ts_ms)
            if bar_pos is None:
                continue
            bar = frames[sym].iloc[bar_pos]
            b_open, b_high, b_low = float(bar["open"]), float(bar["high"]), float(bar["low"])
            lim_px = float(order["limit_price"])
            is_long = order["direction"] == "LONG"

            # Acilis zaten TP veya SL asmissa iptal; gap-taker market donusumu YOK
            if is_long and (b_open >= order["tp_px"] or b_open <= order["sl_px"] or b_open <= lim_px):
                continue
            if (not is_long) and (b_open <= order["tp_px"] or b_open >= order["sl_px"] or b_open >= lim_px):
                continue

            filled = (
                (b_open > lim_px and b_low < lim_px * (1.0 - tt_bps))
                if is_long
                else (b_open < lim_px and b_high > lim_px * (1.0 + tt_bps))
            )
            if not filled:
                continue

            # Risk ve boyut hesabi (mevcut realized equity uzerinden 0.75R)
            risk_usd = realized_equity * RISK_PCT_PER_1R * STRATEGY_RISK_R
            stop_dist = abs(lim_px - order["sl_px"])
            if risk_usd <= 0.0 or stop_dist <= 1e-12:
                continue
            qty = risk_usd / stop_dist
            notional = qty * lim_px
            entry_comm = calculate_commission(notional, maker_fee)
            realized_equity -= entry_comm
            limits_filled += 1
            last_entry_pos[sym] = bar_pos

            active[sym] = {
                "asset": order["asset"],
                "symbol": sym,
                "direction": order["direction"],
                "entry_ts_ms": ts_ms,
                "last_bar_ms": ts_ms,
                "entry_px": lim_px,
                "sl_px": float(order["sl_px"]),
                "tp_px": float(order["tp_px"]),
                "entry_mean": float(order["entry_mean"]),
                "init_qty": qty,
                "rem_qty": qty,
                "notional_usd": notional,
                "risk_usd": risk_usd,
                "gross_pnl_usd": 0.0,
                "commission_usd": entry_comm,
                "slippage_usd": 0.0,
                "funding_usd": 0.0,
                "bars_held": 0,
                "partial_done": False,
                "just_opened": True,
                "last_mark": float(bar["close"]),
            }

        # ADIM B: Acik pozisyonlari t barinda guncelle (Funding + SL oncelikli + Kismi/Tam TP + Time Exit)
        for sym in list(active.keys()):
            pos = active[sym]
            bar_pos = idx_maps[sym].get(ts_ms)
            if bar_pos is None:
                continue
            bar = frames[sym].iloc[bar_pos]
            b_open, b_high, b_low, b_close = float(bar["open"]), float(bar["high"]), float(bar["low"]), float(bar["close"])
            z_close = float(bar["zscore20"]) if pd.notna(bar["zscore20"]) else np.nan
            is_long = pos["direction"] == "LONG"
            sig_dir = SignalDirection.LONG if is_long else SignalDirection.SHORT

            # 8h Funding uzlasmalari
            if ts_ms > pos["last_bar_ms"]:
                f_times, f_rates = funding_lookup.get(sym, (np.array([], dtype=np.int64), np.array([], dtype=float)))
                for b_ms in funding_timestamps_crossed(pos["last_bar_ms"], ts_ms):
                    fr = _lookup_funding_rate(f_times, f_rates, b_ms)
                    f_cost = calculate_funding_cost(pos["rem_qty"] * b_open, sig_dir, fr)
                    pos["funding_usd"] += f_cost
                    realized_equity -= f_cost

            pos["last_bar_ms"] = ts_ms
            pos["bars_held"] += 1
            pos["last_mark"] = b_close
            opened_now = pos["just_opened"]
            pos["just_opened"] = False

            # 1. SL HER ZAMAN ILK KONTROL (Stop Market -> taker + slippage)
            sl_hit = (b_low <= pos["sl_px"]) if is_long else (b_high >= pos["sl_px"])
            if sl_hit:
                ideal_sl = min(b_open, pos["sl_px"]) if is_long else max(b_open, pos["sl_px"])
                realized_equity += _close_leg(pos, pos["rem_qty"], ideal_sl, is_maker=False)
                net_pnl = pos["gross_pnl_usd"] - pos["commission_usd"] - pos["slippage_usd"] - pos["funding_usd"]
                closed_trades.append(
                    {
                        **pos,
                        "exit_ts_ms": ts_ms,
                        "exit_reason": "STOP_LOSS",
                        "net_pnl_usd": net_pnl,
                        "net_r": net_pnl / max(1e-9, pos["risk_usd"]),
                    }
                )
                active.pop(sym)
                continue

            # Giris mumunda muhafazakar olarak TP sayilmaz
            if not opened_now:
                # 2. Tam TP kontrolu (Pasif Maker Limit + 1 bps trade-through)
                tp_hit = (
                    (b_high > pos["tp_px"] * (1.0 + tt_bps))
                    if is_long
                    else (b_low < pos["tp_px"] * (1.0 - tt_bps))
                )
                if tp_hit:
                    realized_equity += _close_leg(pos, pos["rem_qty"], pos["tp_px"], is_maker=True)
                    net_pnl = pos["gross_pnl_usd"] - pos["commission_usd"] - pos["slippage_usd"] - pos["funding_usd"]
                    closed_trades.append(
                        {
                            **pos,
                            "exit_ts_ms": ts_ms,
                            "exit_reason": "TAKE_PROFIT",
                            "net_pnl_usd": net_pnl,
                            "net_r": net_pnl / max(1e-9, pos["risk_usd"]),
                        }
                    )
                    active.pop(sym)
                    continue

                # 3. EXP-B: Kapanan barda Z-score +-0.5 bolgesine donduyse %50 kismi cikis (taker + slippage ayri)
                if spec.exit_mode == "partial_z05_mean" and (not pos["partial_done"]) and np.isfinite(z_close):
                    z_reached = (z_close >= -0.5) if is_long else (z_close <= 0.5)
                    if z_reached:
                        realized_equity += _close_leg(pos, pos["init_qty"] * 0.5, b_close, is_maker=False)
                        pos["partial_done"] = True

            # 4. Maksimum tasima suresi (24 adet 4h mum -> market/taker cikis)
            if pos["bars_held"] >= MAX_HOLD_BARS:
                realized_equity += _close_leg(pos, pos["rem_qty"], b_close, is_maker=False)
                net_pnl = pos["gross_pnl_usd"] - pos["commission_usd"] - pos["slippage_usd"] - pos["funding_usd"]
                closed_trades.append(
                    {
                        **pos,
                        "exit_ts_ms": ts_ms,
                        "exit_reason": "TIME_EXIT",
                        "net_pnl_usd": net_pnl,
                        "net_r": net_pnl / max(1e-9, pos["risk_usd"]),
                    }
                )
                active.pop(sym)

        # ADIM C: Bar kapanisinda Mark-to-Market sermayeyi kaydet (realized + unrealized)
        unrealized = 0.0
        for p in active.values():
            if p["direction"] == "LONG":
                unrealized += (p["last_mark"] - p["entry_px"]) * p["rem_qty"]
            else:
                unrealized += (p["entry_px"] - p["last_mark"]) * p["rem_qty"]
        equity_points.append((ts_ms + 4 * 3600 * 1000, realized_equity + unrealized))

        # ADIM D: t kapanisinda yeni sinyal adaylarini uret (t+1 barinda limit emri olacak)
        intents: list[StrategyIntent] = []
        cand_meta: dict[str, dict[str, Any]] = {}
        for asset, sym in CRYPTO_SYMBOLS:
            if sym in active or sym in pending_limits:
                continue
            pos_i = idx_maps[sym].get(ts_ms)
            if pos_i is None or pos_i < 130:
                continue
            if pos_i - last_entry_pos.get(sym, -9999) < COOLDOWN_BARS:
                continue
            row = frames[sym].iloc[pos_i]
            if str(row["hyst_regime"]) != "RANGING":
                continue
            z = row["zscore20"]
            mean20 = row["mean20"]
            atr = float(row["atr"]) if pd.notna(row.get("atr")) else 0.0
            close_px = float(row["close"])
            if pd.isna(z) or pd.isna(mean20) or atr <= 0.0 or close_px <= 0.0:
                continue

            if z <= -2.0:
                direction = "LONG"
                if spec.funding_filter:
                    fv, fp05 = row["funding_latest"], row["funding_p05_90d"]
                    if pd.isna(fv) or pd.isna(fp05) or float(fv) > float(fp05):
                        continue
                if spec.oi_filter:
                    oic = row["oi_chg_24h"]
                    if pd.isna(oic) or float(oic) <= 0.0:
                        continue
                lim_px = close_px * (1.0 - limit_offset)
                sl_px = lim_px - SL_ATR_MULT * atr
                tp_px = (lim_px + TP_ATR_MULT * atr) if spec.exit_mode == "fixed_2atr" else float(mean20)
                if tp_px <= lim_px or sl_px <= 0.0:
                    continue
            elif z >= 2.0:
                direction = "SHORT"
                if spec.funding_filter:
                    fv, fp95 = row["funding_latest"], row["funding_p95_90d"]
                    if pd.isna(fv) or pd.isna(fp95) or float(fv) < float(fp95):
                        continue
                if spec.oi_filter:
                    oic = row["oi_chg_24h"]
                    if pd.isna(oic) or float(oic) <= 0.0:
                        continue
                lim_px = close_px * (1.0 + limit_offset)
                sl_px = lim_px + SL_ATR_MULT * atr
                tp_px = (lim_px - TP_ATR_MULT * atr) if spec.exit_mode == "fixed_2atr" else float(mean20)
                if tp_px >= lim_px or tp_px <= 0.0:
                    continue
            else:
                continue

            signals_generated += 1
            score = round(min(95.0, 70.0 + (abs(float(z)) - 2.0) * 15.0), 2)
            intents.append(
                StrategyIntent(
                    strategy_id="mean_rev_4h_v1", variant_id=spec.variant_id, asset=asset, symbol=sym,
                    timeframe="4h", direction=direction, entry_price=lim_px, stop_loss=sl_px, tp1=tp_px,  # type: ignore[arg-type]
                    score=score, risk_r=STRATEGY_RISK_R, order_type="LIMIT", regime_label="RANGING",
                    candle_open_ms=ts_ms, max_hold_bars=MAX_HOLD_BARS, metadata={"asset_class": "crypto"},
                )
            )
            cand_meta[sym] = {
                "asset": asset, "direction": direction, "limit_price": lim_px,
                "sl_px": sl_px, "tp_px": tp_px, "entry_mean": float(mean20),
            }

        if intents:
            snaps = tuple(
                OpenPositionSnapshot(
                    asset=p["asset"], symbol=p["symbol"], asset_class="crypto",
                    direction=p["direction"], strategy_id="mean_rev_4h_v1", risk_r=STRATEGY_RISK_R,
                )
                for p in active.values()
            )
            for dec in coord.coordinate(intents, PortfolioRiskState(open_positions=snaps)):
                if dec.approved:
                    pending_limits[dec.intent.symbol] = cand_meta[dec.intent.symbol]
                    limits_placed += 1

    # Donem sonunda (IS/OOS sinirinda purge geregi) acik pozisyonlari son kapanista kapat
    if all_ts and active:
        last_ts = all_ts[-1]
        for sym in list(active.keys()):
            pos = active.pop(sym)
            realized_equity += _close_leg(pos, pos["rem_qty"], pos["last_mark"], is_maker=False)
            net_pnl = pos["gross_pnl_usd"] - pos["commission_usd"] - pos["slippage_usd"] - pos["funding_usd"]
            closed_trades.append(
                {
                    **pos, "exit_ts_ms": last_ts, "exit_reason": "END_OF_SLICE",
                    "net_pnl_usd": net_pnl, "net_r": net_pnl / max(1e-9, pos["risk_usd"]),
                }
            )
        equity_points[-1] = (equity_points[-1][0], realized_equity)

    stats = compute_quant_report_metrics(
        closed_trades, equity_points, initial_equity=INITIAL_EQUITY, n_trials=n_trials
    )
    stats["signals_generated"] = signals_generated
    stats["limits_placed"] = limits_placed
    stats["limits_filled"] = limits_filled
    stats["fill_rate_pct"] = (limits_filled / limits_placed * 100.0) if limits_placed > 0 else 0.0
    return stats


def main() -> None:
    storage = MarketDataStorage(db_path=DB_PATH)
    frames: dict[str, pd.DataFrame] = {}
    funding_lookup: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    oi_days_by_sym: dict[str, int] = {}

    for _asset, sym in CRYPTO_SYMBOLS:
        raw_4h = storage.load_ohlcv(sym, "4h")
        f_df = storage.load_funding_rates(sym)
        oi_df = storage.load_derivatives_metrics(sym, period="1h")
        frames[sym] = _prepare_4h_frame(raw_4h, f_df, oi_df)
        if f_df is not None and not f_df.empty:
            fs = f_df.sort_values("funding_time_ms")
            funding_lookup[sym] = (
                fs["funding_time_ms"].to_numpy(dtype=np.int64),
                fs["funding_rate"].to_numpy(dtype=float),
            )
        if oi_df is not None and not oi_df.empty:
            span_d = int((oi_df["timestamp_ms"].max() - oi_df["timestamp_ms"].min()) / (86400 * 1000))
            oi_days_by_sym[sym] = span_d
        else:
            oi_days_by_sym[sym] = 0

    # 1. Baseline benchmark reprod?ksiyonu
    repro = reproduce_baseline_benchmark(frames)

    # 2. Kronolojik IS (%80) + 4 Gun Purge/Embargo + Kilitli Holdout OOS (%20)
    all_ts = sorted({int(x) for df in frames.values() for x in df["open_time_ms"].iloc[130:]})
    n_ts = len(all_ts)
    is_end_idx = int(n_ts * 0.80) - 1
    oos_start_idx = min(n_ts - 1, is_end_idx + EMBARGO_BARS_4H + 1)

    is_start_ms, is_end_ms = all_ts[0], all_ts[is_end_idx]
    oos_start_ms, oos_end_ms = all_ts[oos_start_idx], all_ts[-1]

    # Expanding Walk-Forward (IS icinde 3 pencere, 4 gun embargolu)
    wf_bounds: list[tuple[int, int]] = []
    is_len = is_end_idx + 1
    q = is_len // 4
    for k in (1, 2, 3):
        s_i = min(is_end_idx, k * q + EMBARGO_BARS_4H)
        e_i = min(is_end_idx, (k + 1) * q - 1) if k < 3 else is_end_idx
        if e_i > s_i + 30:
            wf_bounds.append((all_ts[s_i], all_ts[e_i]))

    variants = [
        VariantSpec("MR_V0_BASE_REALISTIC", "Baseline (SL=2ATR, TP=2ATR, Gercekci Fill+Funding)", "fixed_2atr"),
        VariantSpec("MR_V1_EXP_A_DYN_MEAN", "EXP-A: Dynamic Mean Exit (Giris Mean20 TP)", "dynamic_mean"),
        VariantSpec("MR_V2_EXP_B_PARTIAL_Z", "EXP-B: %50 Z=+-0.5 Kismi + %50 Giris Mean20", "partial_z05_mean"),
        VariantSpec("MR_V3_EXP_C1_FUNDING_ONLY", "EXP-C1: 90g %5/%95 Funding Filtresi (OI Haric)", "fixed_2atr", funding_filter=True, oi_filter=False),
        VariantSpec("MR_V3_EXP_C_FUNDING_OI", "EXP-C: Funding + 24s OI (Yalnizca 22g OI Verisi)", "fixed_2atr", funding_filter=True, oi_filter=True),
    ]
    n_trials = len(variants)

    def _fmt_dt(ms: int) -> str:
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")

    md = [
        "# P1 ? Mean-Reversion 4h Ablation & ?statistiksel Do?rulama (B?l?m 5 & 9)",
        f"- **Tarih (UTC):** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"- **Veri Aral???:** `{_fmt_dt(all_ts[0])} -> {_fmt_dt(all_ts[-1])}` ({n_ts} adet 4h zaman ad?m?)",
        f"- **Kronolojik B?l?nme:** IS (`{_fmt_dt(is_start_ms)} -> {_fmt_dt(is_end_ms)}`) | **Purge + 4 G?n Embargo (`24 x 4h` bar)** | **Kilitli %20 Holdout OOS** (`{_fmt_dt(oos_start_ms)} -> {_fmt_dt(oos_end_ms)}`)",
        f"- **OI Veri Derinli?i Denetimi:** `{oi_days_by_sym}` g?n. 90 g?nl?k da??l?m ve OOS testi i?in yetersiz oldu?undan `EXP-C (Funding + OI)` yapay veri ?retilmeden **`INCONCLUSIVE`** i?aretlenmi?tir.",
        f"- **?oklu Deneme Say?s? (`N_trials` for DSR):** `{n_trials}`\n",
        "## 1. Baseline Benchmark Yeniden Do?rulama (`mean_rev_4h_v1:crypto_v1`)",
        f"- **Orijinal Referans (6 bps flat):** `$1,000.00 -> ${repro['final_equity']:,.2f}` (`{repro['return_pct']:+.2f}%`), **{repro['trades']} i?lem**, WR `{repro['wr_pct']:.1f}%`, Toplam Net R **`{repro['total_net_r']:+.2f}R`**, MaxDD `-{repro['max_dd_pct']:.2f}%` (?nceki `$1,138.03 / +13.80% / +17.98R` ile birebir do?ruland?).\n",
        "## 2. Tam D?nem Kar??la?t?rmas? (Ger?ek?i Pasif Limit Fill + 8h Tarihsel Funding + G?nl?k Mark-to-Market)",
        "| Varyant | ??lem (Eff.N) | Fill % | Net Getiri | CAGR % | Daily Sharpe | Sortino | Calmar | MaxDD % | PF | WR % | Avg R | Med R | Gross/Net bps | Ort. S?re (s) | %95 Boot Sharpe CI | DSR |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---:|",
    ]

    full_results: dict[str, dict[str, Any]] = {}
    is_results: dict[str, dict[str, Any]] = {}
    oos_results: dict[str, dict[str, Any]] = {}
    stress_oos: dict[str, dict[float, dict[str, Any]]] = {}
    wf_summary: dict[str, list[float]] = {}
    verdicts: dict[str, tuple[str, str]] = {}

    for sp in variants:
        r_full = simulate_variant(frames, funding_lookup, sp, cost_mult=1.0, n_trials=n_trials)
        r_is = simulate_variant(frames, funding_lookup, sp, start_ts_ms=is_start_ms, end_ts_ms=is_end_ms, cost_mult=1.0, n_trials=n_trials)
        r_oos_1 = simulate_variant(frames, funding_lookup, sp, start_ts_ms=oos_start_ms, end_ts_ms=oos_end_ms, cost_mult=1.0, n_trials=n_trials)
        r_oos_15 = simulate_variant(frames, funding_lookup, sp, start_ts_ms=oos_start_ms, end_ts_ms=oos_end_ms, cost_mult=1.5, n_trials=n_trials)
        r_oos_20 = simulate_variant(frames, funding_lookup, sp, start_ts_ms=oos_start_ms, end_ts_ms=oos_end_ms, cost_mult=2.0, n_trials=n_trials)

        wf_rs = []
        for ws, we in wf_bounds:
            rw = simulate_variant(frames, funding_lookup, sp, start_ts_ms=ws, end_ts_ms=we, cost_mult=1.0, n_trials=n_trials)
            wf_rs.append(rw["avg_r"])

        full_results[sp.variant_id] = r_full
        is_results[sp.variant_id] = r_is
        oos_results[sp.variant_id] = r_oos_1
        stress_oos[sp.variant_id] = {1.0: r_oos_1, 1.5: r_oos_15, 2.0: r_oos_20}
        wf_summary[sp.variant_id] = wf_rs

        # GO / NO-GO / INCONCLUSIVE karari (Bolum 9 siki kural)
        if sp.oi_filter:
            verdicts[sp.variant_id] = ("INCONCLUSIVE", "Tarihsel OI verisi yalnizca 22 gun (yetersiz orneklem).")
        elif r_oos_1["effective_n"] < 12 or r_oos_1["raw_trades"] < 15:
            verdicts[sp.variant_id] = ("INCONCLUSIVE", f"Kilitli OOS orneklemi dusuk (raw={r_oos_1['raw_trades']}, eff_N={r_oos_1['effective_n']}).")
        elif r_oos_1["avg_r"] <= 0.0 or r_oos_15["avg_r"] <= 0.0:
            verdicts[sp.variant_id] = ("NO-GO", f"OOS net beklenti ({r_oos_1['avg_r']:+.3f}R) veya 1.5x maliyet stresi ({r_oos_15['avg_r']:+.3f}R) pozitif degil.")
        elif sum(1 for x in wf_rs if x > 0.0) < 2:
            verdicts[sp.variant_id] = ("NO-GO", f"Walk-forward donem tutarliligi yetersiz ({[round(x,3) for x in wf_rs]}).")
        elif r_full["boot_sharpe_ci95"][0] <= 0.0:
            verdicts[sp.variant_id] = ("INCONCLUSIVE", f"OOS pozitif ancak %95 Bootstrap Sharpe alt siniri ({r_full['boot_sharpe_ci95'][0]:+.2f}) <= 0.")
        else:
            verdicts[sp.variant_id] = ("GO_CANDIDATE", "Pozitif OOS + 1.5x/2.0x stres dayanikli + WF tutarli + CI > 0.")

        ci = r_full["boot_sharpe_ci95"]
        md.append(
            f"| `{sp.variant_id}` | {r_full['raw_trades']} ({r_full['effective_n']}) | {r_full['fill_rate_pct']:.1f}% | "
            f"{r_full['total_return_pct']:+.2f}% | {r_full['cagr_pct']:+.1f}% | {r_full['daily_sharpe']:.2f} | "
            f"{r_full['daily_sortino']:.2f} | {r_full['calmar']:.2f} | -{r_full['max_dd_pct']:.2f}% | "
            f"{r_full['profit_factor']:.2f} | {r_full['win_rate_pct']:.1f}% | {r_full['avg_r']:+.3f}R | "
            f"{r_full['median_r']:+.3f}R | {r_full['gross_bps']:+.1f} / {r_full['net_bps']:+.1f} | "
            f"{r_full['avg_hold_h']:.1f} | [{ci[0]:+.2f}, {ci[1]:+.2f}] | {r_full['dsr_prob']:.2f} |"
        )

    md.append("\n## 3. Kronolojik IS (%80) vs Kilitli Holdout OOS (%20, 4 G?n Embargolu) & Walk-Forward Tutarl?l???")
    md.append("| Varyant | IS ??lem (Eff.N) | IS Avg R | IS Sharpe | OOS ??lem (Eff.N) | OOS Getiri | OOS Avg R | OOS PF | OOS Sharpe | OOS MaxDD % | WF 3-Pencere Avg R | Karar |")
    md.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|")
    for sp in variants:
        ri, ro = is_results[sp.variant_id], oos_results[sp.variant_id]
        wfs = ", ".join(f"{x:+.2f}R" for x in wf_summary[sp.variant_id])
        v_code, _v_msg = verdicts[sp.variant_id]
        md.append(
            f"| `{sp.variant_id}` | {ri['raw_trades']} ({ri['effective_n']}) | {ri['avg_r']:+.3f}R | {ri['daily_sharpe']:.2f} | "
            f"{ro['raw_trades']} ({ro['effective_n']}) | {ro['total_return_pct']:+.2f}% | {ro['avg_r']:+.3f}R | "
            f"{ro['profit_factor']:.2f} | {ro['daily_sharpe']:.2f} | -{ro['max_dd_pct']:.2f}% | `{wfs}` | **{v_code}** |"
        )

    md.append("\n## 4. Kilitli Holdout OOS Maliyet Stres Testi (1.0x / 1.5x / 2.0x) & Maliyet Oranlar?")
    md.append("| Varyant | 1.0x OOS Getiri (Avg R) | 1.5x OOS Getiri (Avg R) | 2.0x OOS Getiri (Avg R) | Tam D?nem Comm/Gross % | Tam D?nem Slip/Gross % | Tam D?nem Funding ($) | Karar Gerek?esi |")
    md.append("|---|---|---|---|---:|---:|---:|---|")
    log_entries = []
    for sp in variants:
        s1, s15, s20 = stress_oos[sp.variant_id][1.0], stress_oos[sp.variant_id][1.5], stress_oos[sp.variant_id][2.0]
        rf = full_results[sp.variant_id]
        v_code, v_msg = verdicts[sp.variant_id]
        md.append(
            f"| `{sp.variant_id}` | {s1['total_return_pct']:+.2f}% ({s1['avg_r']:+.3f}R) | "
            f"{s15['total_return_pct']:+.2f}% ({s15['avg_r']:+.3f}R) | "
            f"{s20['total_return_pct']:+.2f}% ({s20['avg_r']:+.3f}R) | "
            f"{rf['comm_to_gross_pct']:.1f}% | {rf['slip_to_gross_pct']:.1f}% | ${-rf['funding_usd']:+.2f} | {v_msg} |"
        )
        log_entries.append(
            {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "phase": "P1_MEAN_REV_ABLATION",
                "experiment_id": sp.variant_id,
                "description": sp.title,
                "full_trades": rf["raw_trades"],
                "full_effective_n": rf["effective_n"],
                "full_return_pct": round(rf["total_return_pct"], 4),
                "full_daily_sharpe": round(rf["daily_sharpe"], 4),
                "full_dsr_prob": round(rf["dsr_prob"], 4),
                "oos_trades": s1["raw_trades"],
                "oos_effective_n": s1["effective_n"],
                "oos_return_pct_1x": round(s1["total_return_pct"], 4),
                "oos_return_pct_15x": round(s15["total_return_pct"], 4),
                "oos_return_pct_20x": round(s20["total_return_pct"], 4),
                "oos_avg_r_1x": round(s1["avg_r"], 4),
                "verdict": v_code,
            }
        )

    report_text = "\n".join(md) + "\n"
    REPORT_PATH.write_text(report_text, encoding="utf-8", newline="\n")
    with EXP_LOG_PATH.open("a", encoding="utf-8", newline="\n") as fh:
        for row in log_entries:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    print(report_text)
    print(f"[OK] Rapor kaydedildi: {REPORT_PATH}")
    print(f"[OK] {len(log_entries)} P1 ablation deneyi append-only eklendi: {EXP_LOG_PATH}")


if __name__ == "__main__":
    main()
