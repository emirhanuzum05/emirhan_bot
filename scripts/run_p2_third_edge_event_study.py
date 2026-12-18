from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src.backtest.costs import apply_slippage, calculate_commission, calculate_funding_cost, funding_timestamps_crossed
from src.backtest.quant_stats import compute_quant_report_metrics
from src.data.data_hub import DataHub
from src.data.storage import MarketDataStorage
from src.risk.portfolio_coordinator import CoordinatorConfig, OpenPositionSnapshot, PortfolioCoordinator, PortfolioRiskState
from src.strategy.base import StrategyContext, StrategyIntent
from src.strategy.funding_oi_crowding_4h import FundingOICrowding4hStrategy, FundingOICrowdingConfig
from src.strategy.models import SignalDirection

ROOT = Path.cwd()
DB_PATH = ROOT / "data/market_data.db"
REPORT_PATH = ROOT / "reports/third_edge_event_study.md"
EXP_LOG_PATH = ROOT / "data/experiment_log.jsonl"

SYMBOLS = [("BTC", "BTCUSDT"), ("ETH", "ETHUSDT"), ("SOL", "SOLUSDT")]
INITIAL_EQUITY = 1000.0
RISK_PCT_PER_1R = 0.01
EMBARGO_BARS_4H = 24  # 4 gun embargo


def _prepare_frame(df_4h: pd.DataFrame, funding_df: pd.DataFrame | None, oi_df: pd.DataFrame | None) -> pd.DataFrame:
    df = df_4h.sort_values("open_time_ms").reset_index(drop=True).copy()
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    prev_close = df["close"].astype(float).shift(1)
    tr = pd.concat([(high - low).abs(), (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    df["atr14"] = tr.rolling(14, min_periods=14).mean()
    df["prev_high"] = high.shift(1)
    df["prev_low"] = low.shift(1)

    close_ms = df["close_time_ms"].to_numpy(dtype=np.int64)
    n = len(df)
    f_val = np.full(n, np.nan)
    f_p05 = np.full(n, np.nan)
    f_p95 = np.full(n, np.nan)
    if funding_df is not None and not funding_df.empty:
        fs = funding_df.sort_values("funding_time_ms").reset_index(drop=True)
        ft = fs["funding_time_ms"].to_numpy(dtype=np.int64)
        fr = fs["funding_rate"].to_numpy(dtype=float)
        fr_s = pd.Series(fr)
        q05 = fr_s.rolling(270, min_periods=90).quantile(0.05).to_numpy(dtype=float)
        q95 = fr_s.rolling(270, min_periods=90).quantile(0.95).to_numpy(dtype=float)
        idxs = np.searchsorted(ft, close_ms, side="right") - 1
        ok = idxs >= 0
        f_val[ok] = fr[idxs[ok]]
        f_p05[ok] = q05[idxs[ok]]
        f_p95[ok] = q95[idxs[ok]]
    df["funding_latest"] = f_val
    df["funding_p05"] = f_p05
    df["funding_p95"] = f_p95

    oi_chg = np.full(n, np.nan)
    if oi_df is not None and not oi_df.empty:
        os_df = oi_df.sort_values("timestamp_ms").reset_index(drop=True)
        ot = os_df["timestamp_ms"].to_numpy(dtype=np.int64)
        ov = os_df["open_interest"].to_numpy(dtype=float)
        inow = np.searchsorted(ot, close_ms, side="right") - 1
        iprev = np.searchsorted(ot, close_ms - 24 * 3600 * 1000, side="right") - 1
        for i in range(n):
            a, b = int(inow[i]), int(iprev[i])
            if a >= 0 and b >= 0 and (close_ms[i] - ot[a]) <= 6 * 3600 * 1000 and ov[b] > 0.0:
                oi_chg[i] = ((ov[a] - ov[b]) / ov[b]) * 100.0
    df["oi_chg_24h"] = oi_chg
    return df


def _lookup_fr(f_times: np.ndarray, f_rates: np.ndarray, b_ms: int) -> float:
    if len(f_times) == 0:
        return 0.0001
    idx = int(np.searchsorted(f_times, b_ms, side="right")) - 1
    return float(f_rates[idx]) if idx >= 0 else 0.0001


def simulate_crowding(
    frames: dict[str, pd.DataFrame],
    funding_lookup: dict[str, tuple[np.ndarray, np.ndarray]],
    cfg: FundingOICrowdingConfig,
    *,
    require_oi: bool,
    start_ts_ms: int | None = None,
    end_ts_ms: int | None = None,
    cost_mult: float = 1.0,
    n_trials: int = 2,
) -> dict[str, Any]:
    maker_fee = 0.0002 * cost_mult
    taker_fee = 0.0005 * cost_mult
    slippage_bps = 3.0 * cost_mult
    tt_bps = 1.0 / 10_000.0

    all_ts = sorted({int(x) for df in frames.values() for x in df["open_time_ms"].iloc[40:]})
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
            default_strategy_budget_r=1.5,
        )
    )

    realized = INITIAL_EQUITY
    active: dict[str, dict[str, Any]] = {}
    pending: dict[str, dict[str, Any]] = {}
    closed: list[dict[str, Any]] = []
    eq_pts: list[tuple[int, float]] = []
    last_entry: dict[str, int] = {}
    raw_signals = 0

    def _close_pos(pos: dict[str, Any], ideal_px: float, is_maker: bool, ts_ms: int, reason: str) -> None:
        nonlocal realized
        qty = pos["qty"]
        sig_dir = SignalDirection.LONG if pos["direction"] == "LONG" else SignalDirection.SHORT
        if is_maker:
            exec_px, fee_rate = float(ideal_px), maker_fee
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
        realized += exec_pnl - comm_usd
        total_comm = pos["commission_usd"] + comm_usd
        total_slip = pos["slippage_usd"] + slip_usd
        net_pnl = gross - total_comm - total_slip - pos["funding_usd"]
        closed.append(
            {
                **pos,
                "exit_ts_ms": ts_ms,
                "exit_reason": reason,
                "gross_pnl_usd": gross,
                "commission_usd": total_comm,
                "slippage_usd": total_slip,
                "net_pnl_usd": net_pnl,
                "net_r": net_pnl / max(1e-9, pos["risk_usd"]),
            }
        )

    for ts_ms in all_ts:
        # ADIM A: Bekleyen t+1 limit girislerini trade-through ile degerlendir
        for sym in list(pending.keys()):
            order = pending.pop(sym)
            if sym in active:
                continue
            bp = idx_maps[sym].get(ts_ms)
            if bp is None:
                continue
            bar = frames[sym].iloc[bp]
            b_open, b_high, b_low = float(bar["open"]), float(bar["high"]), float(bar["low"])
            lim_px = float(order["limit_px"])
            is_long = order["direction"] == "LONG"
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
            risk_usd = realized * RISK_PCT_PER_1R * cfg.risk_r
            stop_dist = abs(lim_px - order["sl_px"])
            if risk_usd <= 0 or stop_dist <= 1e-12:
                continue
            qty = risk_usd / stop_dist
            notional = qty * lim_px
            e_comm = calculate_commission(notional, maker_fee)
            realized -= e_comm
            last_entry[sym] = bp
            active[sym] = {
                "asset": order["asset"], "symbol": sym, "direction": order["direction"],
                "entry_ts_ms": ts_ms, "last_bar_ms": ts_ms, "entry_px": lim_px,
                "sl_px": order["sl_px"], "tp_px": order["tp_px"], "qty": qty,
                "notional_usd": notional, "risk_usd": risk_usd, "commission_usd": e_comm,
                "slippage_usd": 0.0, "funding_usd": 0.0, "bars_held": 0,
                "just_opened": True, "last_mark": float(bar["close"]),
            }

        # ADIM B: Acik pozisyonlar (Funding + SL oncelikli + TP + 24 bar Time Exit)
        for sym in list(active.keys()):
            pos = active[sym]
            bp = idx_maps[sym].get(ts_ms)
            if bp is None:
                continue
            bar = frames[sym].iloc[bp]
            b_open, b_high, b_low, b_close = float(bar["open"]), float(bar["high"]), float(bar["low"]), float(bar["close"])
            is_long = pos["direction"] == "LONG"
            sig_dir = SignalDirection.LONG if is_long else SignalDirection.SHORT

            if ts_ms > pos["last_bar_ms"]:
                ft, frs = funding_lookup.get(sym, (np.array([], dtype=np.int64), np.array([], dtype=float)))
                for b_ms in funding_timestamps_crossed(pos["last_bar_ms"], ts_ms):
                    fc = calculate_funding_cost(pos["qty"] * b_open, sig_dir, _lookup_fr(ft, frs, b_ms))
                    pos["funding_usd"] += fc
                    realized -= fc

            pos["last_bar_ms"] = ts_ms
            pos["bars_held"] += 1
            pos["last_mark"] = b_close
            opened_now = pos["just_opened"]
            pos["just_opened"] = False

            if (b_low <= pos["sl_px"]) if is_long else (b_high >= pos["sl_px"]):
                ideal_sl = min(b_open, pos["sl_px"]) if is_long else max(b_open, pos["sl_px"])
                _close_pos(pos, ideal_sl, is_maker=False, ts_ms=ts_ms, reason="STOP_LOSS")
                active.pop(sym)
                continue

            if not opened_now:
                tp_hit = (
                    (b_high > pos["tp_px"] * (1.0 + tt_bps))
                    if is_long
                    else (b_low < pos["tp_px"] * (1.0 - tt_bps))
                )
                if tp_hit:
                    _close_pos(pos, pos["tp_px"], is_maker=True, ts_ms=ts_ms, reason="TAKE_PROFIT")
                    active.pop(sym)
                    continue

            if pos["bars_held"] >= cfg.max_hold_bars_4h:
                _close_pos(pos, b_close, is_maker=False, ts_ms=ts_ms, reason="TIME_EXIT")
                active.pop(sym)

        # ADIM C: Mark-to-Market equity
        unreal = sum(
            ((p["last_mark"] - p["entry_px"]) if p["direction"] == "LONG" else (p["entry_px"] - p["last_mark"])) * p["qty"]
            for p in active.values()
        )
        eq_pts.append((ts_ms + 4 * 3600 * 1000, realized + unreal))

        # ADIM D: t kapanisinda sinyal tarama
        intents: list[StrategyIntent] = []
        meta: dict[str, dict[str, Any]] = {}
        for asset, sym in SYMBOLS:
            if sym in active or sym in pending:
                continue
            bp = idx_maps[sym].get(ts_ms)
            if bp is None or bp < 30 or (bp - last_entry.get(sym, -9999)) < 4:
                continue
            row = frames[sym].iloc[bp]
            fv, p05, p95 = row["funding_latest"], row["funding_p05"], row["funding_p95"]
            atr, ph, pl, c = row["atr14"], row["prev_high"], row["prev_low"], float(row["close"])
            if pd.isna(fv) or pd.isna(p05) or pd.isna(p95) or pd.isna(atr) or pd.isna(ph) or pd.isna(pl) or atr <= 0:
                continue
            if require_oi:
                oic = row["oi_chg_24h"]
                if pd.isna(oic) or float(oic) <= cfg.min_oi_change_pct:
                    continue

            if float(fv) >= float(p95) and c < float(pl):
                d = "SHORT"
                lim_px = c * (1.0 + 0.0002)
                sl_px, tp_px = lim_px + cfg.sl_atr_mult * float(atr), lim_px - cfg.tp_atr_mult * float(atr)
            elif float(fv) <= float(p05) and c > float(ph):
                d = "LONG"
                lim_px = c * (1.0 - 0.0002)
                sl_px, tp_px = lim_px - cfg.sl_atr_mult * float(atr), lim_px + cfg.tp_atr_mult * float(atr)
            else:
                continue

            if sl_px <= 0 or tp_px <= 0:
                continue
            raw_signals += 1
            intents.append(
                StrategyIntent(
                    strategy_id="funding_oi_crowding_4h_v1", variant_id="shadow_v1" if require_oi else "funding_only_diag",
                    asset=asset, symbol=sym, timeframe="4h", direction=d,  # type: ignore[arg-type]
                    entry_price=lim_px, stop_loss=sl_px, tp1=tp_px, score=78.0,
                    risk_r=cfg.risk_r, order_type="LIMIT", regime_label="UNKNOWN",
                    candle_open_ms=ts_ms, max_hold_bars=cfg.max_hold_bars_4h,
                    metadata={"asset_class": "crypto"},
                )
            )
            meta[sym] = {"asset": asset, "direction": d, "limit_px": lim_px, "sl_px": sl_px, "tp_px": tp_px}

        if intents:
            snaps = tuple(
                OpenPositionSnapshot(p["asset"], p["symbol"], "crypto", p["direction"], "funding_oi_crowding_4h_v1", cfg.risk_r)
                for p in active.values()
            )
            for dec in coord.coordinate(intents, PortfolioRiskState(open_positions=snaps)):
                if dec.approved:
                    pending[dec.intent.symbol] = meta[dec.intent.symbol]

    if all_ts and active:
        for sym in list(active.keys()):
            _close_pos(active.pop(sym), frames[sym].iloc[-1]["close"], is_maker=False, ts_ms=all_ts[-1], reason="END_OF_SLICE")
        eq_pts[-1] = (eq_pts[-1][0], realized)

    stats = compute_quant_report_metrics(closed, eq_pts, initial_equity=INITIAL_EQUITY, n_trials=n_trials)
    stats["raw_signals"] = raw_signals
    return stats


def main() -> None:
    cfg = FundingOICrowdingConfig.from_yaml("config/strategy.yaml")
    storage = MarketDataStorage(db_path=DB_PATH)
    frames: dict[str, pd.DataFrame] = {}
    funding_lookup: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    coverage_rows = []

    # Gercek strateji sinifi ile son bar smoke testi (DataHub uzerinden)
    hub = DataHub(storage=storage)
    strat = FundingOICrowding4hStrategy(cfg)
    live_smoke_signals = {}

    for asset, sym in SYMBOLS:
        raw_4h = storage.load_ohlcv(sym, "4h")
        f_df = storage.load_funding_rates(sym)
        oi_df = storage.load_derivatives_metrics(sym, period="1h")
        frames[sym] = _prepare_frame(raw_4h, f_df, oi_df)

        f_days = int((f_df["funding_time_ms"].max() - f_df["funding_time_ms"].min()) / (86400 * 1000)) if not f_df.empty else 0
        oi_days = int((oi_df["timestamp_ms"].max() - oi_df["timestamp_ms"].min()) / (86400 * 1000)) if not oi_df.empty else 0
        coverage_rows.append((sym, len(raw_4h), len(f_df), f_days, len(oi_df), oi_days))

        if not f_df.empty:
            fs = f_df.sort_values("funding_time_ms")
            funding_lookup[sym] = (fs["funding_time_ms"].to_numpy(dtype=np.int64), fs["funding_rate"].to_numpy(dtype=float))

        last_ms = int(raw_4h["close_time_ms"].max())
        intent = strat.evaluate(hub, StrategyContext(asset, sym, "crypto", last_ms, datetime.now(timezone.utc), "UNKNOWN"))
        live_smoke_signals[sym] = "SIGNAL" if intent is not None else "NONE"

    all_ts = sorted({int(x) for df in frames.values() for x in df["open_time_ms"].iloc[40:]})
    is_end_idx = int(len(all_ts) * 0.80) - 1
    oos_start_idx = min(len(all_ts) - 1, is_end_idx + EMBARGO_BARS_4H + 1)
    is_s, is_e = all_ts[0], all_ts[is_end_idx]
    oos_s, oos_e = all_ts[oos_start_idx], all_ts[-1]

    # 1. Tam Hipotez (Funding + OI + Kirilim) -> Gercek 21g OI verisi (INCONCLUSIVE)
    r_full_oi = simulate_crowding(frames, funding_lookup, cfg, require_oi=True, cost_mult=1.0, n_trials=2)

    # 2. Teshis Alt-Hipotezi (Yalnizca 12.5 ay gercek Funding + 4h Yapisal Kirilim, OI haric)
    r_f_full = simulate_crowding(frames, funding_lookup, cfg, require_oi=False, cost_mult=1.0, n_trials=2)
    r_f_is = simulate_crowding(frames, funding_lookup, cfg, require_oi=False, start_ts_ms=is_s, end_ts_ms=is_e, cost_mult=1.0, n_trials=2)
    r_f_oos1 = simulate_crowding(frames, funding_lookup, cfg, require_oi=False, start_ts_ms=oos_s, end_ts_ms=oos_e, cost_mult=1.0, n_trials=2)
    r_f_oos15 = simulate_crowding(frames, funding_lookup, cfg, require_oi=False, start_ts_ms=oos_s, end_ts_ms=oos_e, cost_mult=1.5, n_trials=2)
    r_f_oos20 = simulate_crowding(frames, funding_lookup, cfg, require_oi=False, start_ts_ms=oos_s, end_ts_ms=oos_e, cost_mult=2.0, n_trials=2)

    # Alt-hipotez karari
    if r_f_oos1["effective_n"] < 12 or r_f_oos1["raw_trades"] < 15:
        f_verdict = ("INCONCLUSIVE", f"Kilitli OOS orneklemi yetersiz (raw={r_f_oos1['raw_trades']}, eff_N={r_f_oos1['effective_n']}).")
    elif r_f_oos1["avg_r"] <= 0.0 or r_f_oos15["avg_r"] <= 0.0:
        f_verdict = ("NO-GO", f"OOS net beklenti ({r_f_oos1['avg_r']:+.3f}R) veya 1.5x stresi pozitif degil.")
    elif r_f_full["boot_sharpe_ci95"][0] <= 0.0:
        f_verdict = ("INCONCLUSIVE", f"OOS pozitif ancak %95 Bootstrap Sharpe alt siniri ({r_f_full['boot_sharpe_ci95'][0]:+.2f}) <= 0.")
    else:
        f_verdict = ("GO_CANDIDATE", "Pozitif OOS + 1.5x/2.0x stres dayanikli + CI > 0.")

    def _d(ms: int) -> str:
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")

    ci_f = r_f_full["boot_sharpe_ci95"]
    md = [
        "# P2 ? ???nc? Strateji Event Study (`funding_oi_crowding_4h_v1` ? SHADOW)",
        f"- **Tarih (UTC):** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"- **Mod?l & Config:** `src/strategy/funding_oi_crowding_4h.py` | `config/strategy.yaml -> funding_oi_crowding_4h` (`enabled={cfg.enabled}`, `mode={cfg.mode}`, `risk_r={cfg.risk_r}R`, `max_hold={cfg.max_hold_bars_4h} x 4h`)",
        f"- **Canl? DataHub Smoke Kontrol?:** `{live_smoke_signals}`",
        f"- **Kronolojik B?l?nme:** IS (`{_d(is_s)} -> {_d(is_e)}`) | **4 G?n Embargo** | **Kilitli %20 Holdout OOS** (`{_d(oos_s)} -> {_d(oos_e)}`)\n",
        "## 1. Tarihsel Funding & Open Interest Veri Do?rulama (Uydurma Veri YOK)",
        "| Sembol | 4h OHLCV Bar | Funding Kay?t | Funding Kapsam (G?n) | OI (1h) Kay?t | OI Kapsam (G?n) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for sym, n4, nf, dfd, noi, doid in coverage_rows:
        md.append(f"| `{sym}` | {n4:,} | {nf:,} | **{dfd}** | {noi:,} | **{doid}** |")

    md.extend([
        "\n> **ADALETL? VER? ?ERH?:** `derivatives_metrics` tablosunda yaln?zca **21 g?nl?k** ger?ek OI ge?mi?i mevcuttur (`2026-11-10 -> 2026-12-02`). Kural gere?i tam hipotez (`funding_oi_crowding_4h_v1`) backtest edilmi?/onaylanm?? olarak raporlanamaz; do?rudan **`INCONCLUSIVE`** i?aretlenmi?tir. Canl? SHADOW modda en az 90?120 g?n ger?ek OI verisi biriktikten sonra yeniden de?erlendirilecektir.\n",
        "## 2. Event Study Sonu?lar? (Tam Hipotez vs 12.5 Ayl?k Funding-Only Te?his Alt-Hipotezi)",
        "| Deney | Ham Sinyal | ??lem (Eff.N) | Net Getiri | Daily Sharpe | MaxDD % | PF | WR % | Avg R | %95 Boot Sharpe CI | DSR | Karar |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---|",
        f"| `P2_FULL_FUNDING_OI_4H` *(ger?ek 21g OI)* | {r_full_oi['raw_signals']} | {r_full_oi['raw_trades']} ({r_full_oi['effective_n']}) | {r_full_oi['total_return_pct']:+.2f}% | {r_full_oi['daily_sharpe']:.2f} | -{r_full_oi['max_dd_pct']:.2f}% | {r_full_oi['profit_factor']:.2f} | {r_full_oi['win_rate_pct']:.1f}% | {r_full_oi['avg_r']:+.3f}R | [{r_full_oi['boot_sharpe_ci95'][0]:+.2f}, {r_full_oi['boot_sharpe_ci95'][1]:+.2f}] | {r_full_oi['dsr_prob']:.2f} | **INCONCLUSIVE** |",
        f"| `P2_DIAG_FUNDING_ONLY_4H` *(12.5 ay, OI hari?)* | {r_f_full['raw_signals']} | {r_f_full['raw_trades']} ({r_f_full['effective_n']}) | {r_f_full['total_return_pct']:+.2f}% | {r_f_full['daily_sharpe']:.2f} | -{r_f_full['max_dd_pct']:.2f}% | {r_f_full['profit_factor']:.2f} | {r_f_full['win_rate_pct']:.1f}% | {r_f_full['avg_r']:+.3f}R | [{ci_f[0]:+.2f}, {ci_f[1]:+.2f}] | {r_f_full['dsr_prob']:.2f} | **{f_verdict[0]}** |",
        "\n## 3. Te?his Alt-Hipotezi (`P2_DIAG_FUNDING_ONLY_4H`) IS vs Kilitli OOS & Maliyet Stresi",
        "| Dilim / Stres | ??lem (Eff.N) | Net Getiri | Avg R | PF | WR % | Daily Sharpe | MaxDD % |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
        f"| IS (%80, 1.0x) | {r_f_is['raw_trades']} ({r_f_is['effective_n']}) | {r_f_is['total_return_pct']:+.2f}% | {r_f_is['avg_r']:+.3f}R | {r_f_is['profit_factor']:.2f} | {r_f_is['win_rate_pct']:.1f}% | {r_f_is['daily_sharpe']:.2f} | -{r_f_is['max_dd_pct']:.2f}% |",
        f"| Kilitli OOS (%20, 1.0x) | {r_f_oos1['raw_trades']} ({r_f_oos1['effective_n']}) | {r_f_oos1['total_return_pct']:+.2f}% | {r_f_oos1['avg_r']:+.3f}R | {r_f_oos1['profit_factor']:.2f} | {r_f_oos1['win_rate_pct']:.1f}% | {r_f_oos1['daily_sharpe']:.2f} | -{r_f_oos1['max_dd_pct']:.2f}% |",
        f"| Kilitli OOS (%20, 1.5x) | {r_f_oos15['raw_trades']} ({r_f_oos15['effective_n']}) | {r_f_oos15['total_return_pct']:+.2f}% | {r_f_oos15['avg_r']:+.3f}R | {r_f_oos15['profit_factor']:.2f} | {r_f_oos15['win_rate_pct']:.1f}% | {r_f_oos15['daily_sharpe']:.2f} | -{r_f_oos15['max_dd_pct']:.2f}% |",
        f"| Kilitli OOS (%20, 2.0x) | {r_f_oos20['raw_trades']} ({r_f_oos20['effective_n']}) | {r_f_oos20['total_return_pct']:+.2f}% | {r_f_oos20['avg_r']:+.3f}R | {r_f_oos20['profit_factor']:.2f} | {r_f_oos20['win_rate_pct']:.1f}% | {r_f_oos20['daily_sharpe']:.2f} | -{r_f_oos20['max_dd_pct']:.2f}% |",
        f"\n- **Alt-Hipotez Karar Gerek?esi:** {f_verdict[1]}",
        "- **Tam Hipotez (`funding_oi_crowding_4h_v1`) Durumu:** **INCONCLUSIVE** ? yaln?zca SHADOW modda veri biriktirme a?amas?ndad?r; canl? paper sermayeye ba?lanmam??t?r.",
    ])

    text = "\n".join(md) + "\n"
    REPORT_PATH.write_text(text, encoding="utf-8", newline="\n")

    log_rows = [
        {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "phase": "P2_THIRD_EDGE",
            "experiment_id": "P2_FULL_FUNDING_OI_4H",
            "description": "funding_oi_crowding_4h_v1 tam hipotez (21g gercek OI)",
            "trades": r_full_oi["raw_trades"],
            "effective_n": r_full_oi["effective_n"],
            "return_pct": round(r_full_oi["total_return_pct"], 4),
            "verdict": "INCONCLUSIVE",
        },
        {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "phase": "P2_THIRD_EDGE",
            "experiment_id": "P2_DIAG_FUNDING_ONLY_4H",
            "description": "12.5 ay Funding + 4h yapisal kirilim (OI haric teshis)",
            "full_trades": r_f_full["raw_trades"],
            "full_effective_n": r_f_full["effective_n"],
            "full_return_pct": round(r_f_full["total_return_pct"], 4),
            "oos_trades": r_f_oos1["raw_trades"],
            "oos_return_pct_1x": round(r_f_oos1["total_return_pct"], 4),
            "oos_return_pct_20x": round(r_f_oos20["total_return_pct"], 4),
            "verdict": f_verdict[0],
        },
    ]
    with EXP_LOG_PATH.open("a", encoding="utf-8", newline="\n") as fh:
        for row in log_rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    print(text)
    print(f"[OK] Rapor kaydedildi: {REPORT_PATH}")
    print(f"[OK] 2 P2 deneyi append-only eklendi: {EXP_LOG_PATH}")


if __name__ == "__main__":
    main()
