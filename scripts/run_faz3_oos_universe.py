"""Faz 3.2-3.3: Dondurulmus 4A-1 Kurallariyla 8 Dokunulmamis Likit Coinde Gercek OOS Evren Testi."""
from __future__ import annotations

import csv
import inspect
import json
import math
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

import scripts.run_step5_unified_portfolio_backtest as s5
from src.data.storage import MarketDataStorage
from src.observability.fingerprint import build_fingerprint
from src.strategy.models import SignalDirection
from src.strategy.mtf import get_latest_closed_row_pos

ROOT = Path.cwd()
PREREG_PATH = ROOT / "reports/faz3_universe_prereg.json"
DB_OOS = ROOT / "data/market_data_faz3_oos.db"
REPORT_PATH = ROOT / "reports/faz3_oos_universe_report.md"
TRIAL_LOG = ROOT / "reports/trial_log.csv"

TEST_START_MS = int(datetime(2022, 1, 1, 0, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)


def _make_generic_crypto_profile(config: Any, sym: str) -> Any:
    """ETH profilinden coin-ozel tum override'lar sifirlanarak saf varsayilan kripto profili uretir."""
    base = config.assets.assets["ETH"]
    return base.model_copy(
        update={
            "symbol": sym,
            "asset_class": "crypto",
            "enabled": True,
            "max_leverage": 5,
            "uses_derivatives_data": True,
            "min_score_override": None,
            "sl_atr_mult_override": None,
            "min_stop_pct_override": None,
        }
    )


def _extract_signals_for_symbol(sym: str) -> dict[str, Any]:
    """Tek coin icin indikatorleri hazirlar ve 2022-01-01 sonrasi nedensel Swing + MR EXP-C1 sinyallerini uretir."""
    t0 = time.time()
    asset = sym.replace("USDT", "")
    config = s5.load_config(config_dir=ROOT / "config", env_file=None)
    storage = MarketDataStorage(db_path=DB_OOS)
    prof = _make_generic_crypto_profile(config, sym)

    f_df = storage.load_funding_rates(sym)
    f_arr = None
    if f_df is not None and not f_df.empty:
        fs = f_df.sort_values("funding_time_ms")
        f_arr = (
            fs["funding_time_ms"].to_numpy(dtype=np.int64),
            fs["funding_rate"].to_numpy(dtype=float),
        )

    raw_1d = storage.load_ohlcv(sym, "1d").sort_values("open_time_ms").reset_index(drop=True)
    raw_4h = storage.load_ohlcv(sym, "4h").sort_values("open_time_ms").reset_index(drop=True)
    raw_1h = storage.load_ohlcv(sym, "1h").sort_values("open_time_ms").reset_index(drop=True)
    raw_15m = storage.load_ohlcv(sym, "15m").sort_values("open_time_ms").reset_index(drop=True)

    mr_4h = s5._prepare_4h_frame(raw_4h, f_df, None)

    fr_map = {
        "1d": s5.prepare_timeframe_frame(raw_1d, config.strategy, include_derivatives=False),
        "4h": s5.prepare_timeframe_frame(raw_4h, config.strategy, include_derivatives=False),
        "1h": s5.prepare_timeframe_frame(raw_1h, config.strategy, funding_df=f_df, derivatives_df=None, include_derivatives=True),
        "15m": s5.prepare_timeframe_frame(raw_15m, config.strategy, include_derivatives=False),
    }

    # Test penceresi 15m bar haritasi (yalnizca >= 2022-01-01)
    r15_test = raw_15m[raw_15m["open_time_ms"] >= TEST_START_MS]
    bars_15m = {
        int(r.open_time_ms): (float(r.open), float(r.high), float(r.low), float(r.close), int(r.close_time_ms))
        for r in r15_test.itertuples(index=False)
    }
    tl_sym = sorted(bars_15m.keys())

    # Swing sinyalleri: s5._precompute_causal_signals ile tam parite (veya fallback)
    src_pre = inspect.getsource(s5._precompute_causal_signals)
    if '"ETH"' in src_pre or "'ETH'" in src_pre:
        # Sabit kodlu ETH/SOL varsa dogrudan SignalEngine kullan
        engine = s5._build_signal_engine(config)
        df_15m = fr_map["15m"]
        c1d = fr_map["1d"]["close_time_ms"].to_numpy(dtype=np.int64)
        c4h = fr_map["4h"]["close_time_ms"].to_numpy(dtype=np.int64)
        c1h = fr_map["1h"]["close_time_ms"].to_numpy(dtype=np.int64)
        last_dir: dict[SignalDirection, datetime] = {}
        sw_ts: dict[int, list[dict[str, Any]]] = {}
        pt_cfg = getattr(config, "paper_trading", None) or getattr(getattr(config, "settings", None), "paper_trading", None)
        exp_bars = int(getattr(pt_cfg, "limit_expiry_bars_15m", 4) or 4)
        max_hold = int(getattr(pt_cfg, "max_holding_bars_15m", 192) or 192)
        for pos in range(s5.WARMUP_BARS_15M, len(df_15m)):
            row15 = df_15m.iloc[pos]
            oms = int(row15["open_time_ms"])
            if oms < TEST_START_MS:
                continue
            cms = int(row15["close_time_ms"])
            p1d = get_latest_closed_row_pos(c1d, cms)
            p4h = get_latest_closed_row_pos(c4h, cms)
            p1h = get_latest_closed_row_pos(c1h, cms)
            if p1d is None or p4h is None or p1h is None:
                continue
            sig = engine.evaluate_snapshot(
                asset=asset, profile=prof,
                row_1d=fr_map["1d"].iloc[p1d], row_4h=fr_map["4h"].iloc[p4h],
                row_1h=fr_map["1h"].iloc[p1h], row_15m=row15,
                prev_15m=df_15m.iloc[pos - 1], last_signal_time_by_dir=last_dir,
            )
            if sig.is_actionable and sig.generated_at_utc is not None:
                last_dir[sig.direction] = sig.generated_at_utc
                is_l = sig.direction == SignalDirection.LONG
                lim = float(sig.entry_zone_low if is_l and sig.entry_zone_low is not None else (sig.entry_zone_high if (not is_l) and sig.entry_zone_high is not None else sig.entry_price))
                sw_ts.setdefault(oms, []).append({
                    "strategy_id": "swing_v1",
                    "asset": asset,
                    "symbol": sym,
                    "direction": sig.direction.value,
                    "limit_px": lim,
                    "sl_px": float(sig.stop_loss),
                    "tp1_px": float(sig.tp1),
                    "tp2_px": float(sig.tp2),
                    "tp3_px": float(sig.tp3),
                    "score": float(sig.score),
                    "expiry_15m": exp_bars,
                    "max_hold_15m": max_hold,
                    "signal_ts_ms": oms,
                })
        s5.CRYPTO_SYMBOLS = ((asset, sym),)
        _, _, mr_raw = s5._precompute_causal_signals(config, {}, {}, {sym: mr_4h}, tl_sym)
    else:
        sw_raw, _, mr_raw = s5._precompute_causal_signals(config, {asset: fr_map}, {asset: prof}, {sym: mr_4h}, tl_sym)
        sw_ts = {k: v for k, v in sw_raw.items() if k >= TEST_START_MS}

    mr_ts = {k: v for k, v in mr_raw.items() if k >= TEST_START_MS}

    return {
        "sym": sym,
        "asset": asset,
        "bars_15m": bars_15m,
        "mr_4h": mr_4h,
        "funding": f_arr,
        "sw_ts": sw_ts,
        "mr_ts": mr_ts,
        "elapsed": time.time() - t0,
    }


def tstats(trades: list[dict[str, Any]]) -> dict[str, float]:
    n = len(trades)
    if n == 0:
        return {"n": 0, "wr": 0.0, "avg_r": 0.0, "pf": 0.0, "net_usd": 0.0, "t_stat": 0.0}
    r_arr = np.array([float(t["net_r"]) for t in trades], dtype=float)
    p_arr = np.array([float(t["net_pnl_usd"]) for t in trades], dtype=float)
    gw = float(np.sum(p_arr[p_arr > 0]))
    gl = float(abs(np.sum(p_arr[p_arr < 0])))
    pf = gw / gl if gl > 1e-12 else (99.0 if gw > 0 else 0.0)
    mr = float(np.mean(r_arr))
    sr = float(np.std(r_arr, ddof=1)) if n > 1 else 0.0
    ts = (mr / (sr / math.sqrt(n))) if sr > 1e-12 else 0.0
    return {"n": n, "wr": float(np.mean(p_arr > 0) * 100.0), "avg_r": mr, "pf": pf, "net_usd": float(np.sum(p_arr)), "t_stat": ts}


def coin_cluster_bootstrap_ci(trades_by_sym: dict[str, list[float]], n_boot: int = 2000, seed: int = 42) -> tuple[float, float]:
    """8 coini yerine koyarak ornekleyen muhafazakar coin-kumeli bootstrap %95 CI (ortalama R)."""
    syms = list(trades_by_sym.keys())
    k = len(syms)
    if k == 0:
        return (0.0, 0.0)
    rng = np.random.default_rng(seed)
    means = np.empty(n_boot, dtype=float)
    for b in range(n_boot):
        chosen = rng.choice(syms, size=k, replace=True)
        pooled = [r for s in chosen for r in trades_by_sym[s]]
        means[b] = float(np.mean(pooled)) if pooled else 0.0
    return (float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5)))


def block_bootstrap_ci(r_vals: np.ndarray, block: int = 5, n_boot: int = 2000, seed: int = 42) -> tuple[float, float]:
    n = len(r_vals)
    if n < 5:
        return (0.0, 0.0)
    rng = np.random.default_rng(seed)
    b = max(1, min(block, n))
    nb = int(math.ceil(n / b))
    ms = n - b + 1
    means = np.empty(n_boot, dtype=float)
    for k in range(n_boot):
        st = rng.integers(0, ms, size=nb)
        means[k] = float(np.mean(np.concatenate([r_vals[s : s + b] for s in st])[:n]))
    return (float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5)))


def worst_5day_crash_window(eq_pts: list[tuple[int, float]], closed_tr: list[dict[str, Any]]) -> dict[str, Any]:
    """Havuzlanmis portfoyde en sert 5 takvim gunluk equity dususunu ve o penceredeki islemleri bulur."""
    eq_df = pd.DataFrame(eq_pts, columns=["ts_ms", "eq"])
    eq_df["day"] = pd.to_datetime(eq_df["ts_ms"], unit="ms", utc=True).dt.floor("D")
    daily = eq_df.groupby("day")["eq"].agg(["first", "min", "last"]).reset_index()
    if len(daily) < 5:
        return {"dd_pct": 0.0, "start": "-", "end": "-", "trades": 0, "syms": []}

    worst_dd = 0.0
    best_i = 0
    for i in range(len(daily) - 4):
        start_eq = float(daily.loc[i, "first"])
        win_min = float(daily.loc[i : i + 4, "min"].min())
        dd = (win_min / start_eq - 1.0) * 100.0 if start_eq > 0 else 0.0
        if dd < worst_dd:
            worst_dd = dd
            best_i = i

    d_start = daily.loc[best_i, "day"]
    d_end = daily.loc[best_i + 4, "day"]
    ms0 = int(d_start.timestamp() * 1000)
    ms1 = int((d_end + pd.Timedelta(days=1)).timestamp() * 1000) - 1
    active = [t for t in closed_tr if int(t["entry_ts_ms"]) <= ms1 and int(t["exit_ts_ms"]) >= ms0]
    syms = sorted({str(t["symbol"]) for t in active})
    net_r = sum(float(t["net_r"]) for t in active)
    return {
        "dd_pct": worst_dd,
        "start": d_start.strftime("%Y-%m-%d"),
        "end": d_end.strftime("%Y-%m-%d"),
        "trades": len(active),
        "net_r": net_r,
        "syms": syms,
    }


def main() -> None:
    t0 = time.time()
    prereg = json.loads(PREREG_PATH.read_text(encoding="utf-8"))
    symbols: list[str] = prereg["selected_symbols"]

    fp_s = build_fingerprint("config/strategy.yaml")
    fp_t = build_fingerprint("config/settings.yaml")
    fp_a = build_fingerprint("config/assets.yaml")
    cfg_bundle = f"strat:{fp_s.config_hash}|set:{fp_t.config_hash}|ast:{fp_a.config_hash}"
    print(f"[FAZ 3 OOS] Baslangic | 8 Coin={symbols} | git={fp_s.git_sha} | {cfg_bundle}", flush=True)

    # 1) 4 paralel cekirdekte 8 coin indikator + nedensel sinyal cikarimi
    per_sym: dict[str, dict[str, Any]] = {}
    with ProcessPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(_extract_signals_for_symbol, sym): sym for sym in symbols}
        for fut in as_completed(futs):
            sym = futs[fut]
            res = fut.result()
            per_sym[sym] = res
            n_sw = sum(len(v) for v in res["sw_ts"].values())
            n_mr = sum(len(v) for v in res["mr_ts"].values())
            print(f"  [OK] {sym:10s} | Ham Swing={n_sw:4d} | Ham MR EXP-C1={n_mr:3d} ({res['elapsed']:.1f}s)", flush=True)

    # s5 modulunu 8 OOS coinine bagla (sadece bellek ici)
    s5.CRYPTO_SYMBOLS = tuple((sym.replace("USDT", ""), sym) for sym in symbols)

    b15_all = {sym: per_sym[sym]["bars_15m"] for sym in symbols}
    mr4_all = {sym: per_sym[sym]["mr_4h"] for sym in symbols}
    flook_all = {sym: per_sym[sym]["funding"] for sym in symbols if per_sym[sym]["funding"] is not None}
    mlev_all = {sym: 5.0 for sym in symbols}
    tl_all = sorted({ts for bm in b15_all.values() for ts in bm.keys()})

    sw_all: dict[int, list[dict[str, Any]]] = defaultdict(list)
    mr_all: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for sym in symbols:
        for ts, lst in per_sym[sym]["sw_ts"].items():
            sw_all[ts].extend(lst)
        for ts, lst in per_sym[sym]["mr_ts"].items():
            mr_all[ts].extend(lst)

    empty_ts: dict[int, list[dict[str, Any]]] = {}

    # 2) Tekil Coin Sonuclari (1.0x): Swing ve MR EXP-C1 ayri ayri
    print("\n  [SIM] Tekil coin simulasyonlari (Swing & MR EXP-C1 | 1.0x)...", flush=True)
    iso_sw_rows = []
    iso_mr_rows = []
    sw_r_by_sym: dict[str, list[float]] = {}
    mr_r_by_sym: dict[str, list[float]] = {}
    pos_sw_coins = 0
    pos_mr_coins = 0

    for sym in symbols:
        s5.CRYPTO_SYMBOLS = ((sym.replace("USDT", ""), sym),)
        tl_s = sorted(b15_all[sym].keys())
        r_sw = s5.run_unified_simulation(
            scenario=s5.UnifiedScenario(f"SW_{sym}", sym, True, "none", 2.0, 1.5, 3, 2, 1.0, 0.0),
            bars_15m_by_sym={sym: b15_all[sym]}, mr_frames_4h={sym: mr4_all[sym]},
            funding_lookup={sym: flook_all[sym]} if sym in flook_all else {},
            max_lev_by_sym={sym: 5.0}, swing_by_ts=per_sym[sym]["sw_ts"], mr_by_ts=empty_ts,
            timeline_15m=tl_s, cost_mult=1.0, n_trials=71, include_details=True,
        )
        st_sw = tstats(r_sw["closed_trades"])
        ret_sw = float(r_sw.get("total_return_pct", r_sw.get("net_return_pct", 0.0)))
        mdd_sw = float(r_sw.get("max_drawdown_pct", r_sw.get("max_dd_pct", 0.0)))
        sw_r_by_sym[sym] = [float(t["net_r"]) for t in r_sw["closed_trades"]]
        if st_sw["avg_r"] > 0.0:
            pos_sw_coins += 1
        iso_sw_rows.append((sym, st_sw["n"], st_sw["wr"], st_sw["avg_r"], st_sw["pf"], ret_sw, mdd_sw))

        r_mr = s5.run_unified_simulation(
            scenario=s5.UnifiedScenario(f"MR_{sym}", sym, False, "exp_c1", 2.0, 1.5, 3, 2, 0.0, 0.75),
            bars_15m_by_sym={sym: b15_all[sym]}, mr_frames_4h={sym: mr4_all[sym]},
            funding_lookup={sym: flook_all[sym]} if sym in flook_all else {},
            max_lev_by_sym={sym: 5.0}, swing_by_ts=empty_ts, mr_by_ts=per_sym[sym]["mr_ts"],
            timeline_15m=tl_s, cost_mult=1.0, n_trials=71, include_details=True,
        )
        st_mr = tstats(r_mr["closed_trades"])
        ret_mr = float(r_mr.get("total_return_pct", r_mr.get("net_return_pct", 0.0)))
        mdd_mr = float(r_mr.get("max_drawdown_pct", r_mr.get("max_dd_pct", 0.0)))
        mr_r_by_sym[sym] = [float(t["net_r"]) for t in r_mr["closed_trades"]]
        if st_mr["avg_r"] > 0.0:
            pos_mr_coins += 1
        iso_mr_rows.append((sym, st_mr["n"], st_mr["wr"], st_mr["avg_r"], st_mr["pf"], ret_mr, mdd_mr))

    s5.CRYPTO_SYMBOLS = tuple((sym.replace("USDT", ""), sym) for sym in symbols)
    # 3) Havuzlanmis 8-Coin Portfoy (Dondurulmus Coordinator: heat 2.0R, corr_group 1.5R, max_open 3, max_same_dir 2)
    print("  [SIM] 8-Coin Havuzlanmis Swing Portfoy (1.0x / 1.5x / 2.0x) ve Havuzlanmis MR Teshis...", flush=True)
    pooled_sw = {}
    for cm in (1.0, 1.5, 2.0):
        pooled_sw[f"{cm:.1f}x"] = s5.run_unified_simulation(
            scenario=s5.UnifiedScenario("OOS8_SWING", "OOS8_SWING", True, "none", 2.0, 1.5, 3, 2, 1.0, 0.0),
            bars_15m_by_sym=b15_all, mr_frames_4h=mr4_all, funding_lookup=flook_all,
            max_lev_by_sym=mlev_all, swing_by_ts=dict(sw_all), mr_by_ts=empty_ts,
            timeline_15m=tl_all, cost_mult=cm, n_trials=71, include_details=True,
        )

    pooled_mr_10 = s5.run_unified_simulation(
        scenario=s5.UnifiedScenario("OOS8_MR_DIAG", "OOS8_MR_DIAG", False, "exp_c1", 2.0, 1.5, 3, 2, 0.0, 0.75),
        bars_15m_by_sym=b15_all, mr_frames_4h=mr4_all, funding_lookup=flook_all,
        max_lev_by_sym=mlev_all, swing_by_ts=empty_ts, mr_by_ts=dict(mr_all),
        timeline_15m=tl_all, cost_mult=1.0, n_trials=71, include_details=True,
    )

    # 4) Bootstrap CI'lar & 5-gunluk cokus stresi
    r10 = pooled_sw["1.0x"]
    r15 = pooled_sw["1.5x"]
    tr10 = r10["closed_trades"]
    st10 = tstats(tr10)
    st15 = tstats(r15["closed_trades"])

    # Coin-kumeli bootstrap (hem tekil havuz hem portfoy ici coinlere gore)
    port_r_by_sym = {sym: [float(t["net_r"]) for t in tr10 if str(t["symbol"]) == sym] for sym in symbols}
    c_iso_lo, c_iso_hi = coin_cluster_bootstrap_ci(sw_r_by_sym, n_boot=2000, seed=42)
    c_port_lo, c_port_hi = coin_cluster_bootstrap_ci(port_r_by_sym, n_boot=2000, seed=42)
    b10_lo, b10_hi = block_bootstrap_ci(np.array([float(t["net_r"]) for t in tr10]), block=5, n_boot=2000, seed=42)
    b15_lo, b15_hi = block_bootstrap_ci(np.array([float(t["net_r"]) for t in r15["closed_trades"]]), block=5, n_boot=2000, seed=42)
    c_mr_lo, c_mr_hi = coin_cluster_bootstrap_ci(mr_r_by_sym, n_boot=2000, seed=42)

    crash5 = worst_5day_crash_window(r10["equity_points"], tr10)

    # Takvim yili (Havuzlanmis 8-coin Swing 1.0x)
    by_yr_tr = defaultdict(list)
    for t in tr10:
        by_yr_tr[datetime.fromtimestamp(int(t["exit_ts_ms"]) / 1000.0, tz=timezone.utc).year].append(t)
    by_yr_eq = defaultdict(list)
    for ts_ms, eqv in r10["equity_points"]:
        by_yr_eq[datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).year].append(eqv)
    yr_rows, prev_eq = [], s5.INITIAL_EQUITY
    for yr in sorted(by_yr_eq.keys()):
        yeq = by_yr_eq[yr]
        ys = tstats(by_yr_tr.get(yr, []))
        yret = (yeq[-1] / prev_eq - 1.0) * 100.0 if prev_eq > 0 else 0.0
        pk, ymdd = prev_eq, 0.0
        for v in yeq:
            if v > pk:
                pk = v
            dd = (v - pk) / pk * 100.0 if pk > 0 else 0.0
            if dd < ymdd:
                ymdd = dd
        yr_rows.append((yr, ys["n"], ys["wr"], ys["avg_r"], ys["pf"], yret, ymdd, ys["net_usd"]))
        prev_eq = yeq[-1]

    st_long = tstats([t for t in tr10 if str(t["direction"]).upper() == "LONG"])
    st_short = tstats([t for t in tr10 if str(t["direction"]).upper() == "SHORT"])

    # On-kayitli Faz 3 OOS gecis kriterleri
    crit_a = pos_sw_coins >= 5
    crit_b = (st15["avg_r"] >= 0.08) and (st15["pf"] >= 1.15)
    crit_c = (c_iso_lo > 0.0) and (c_port_lo > 0.0)
    crit_d = (st_long["avg_r"] >= 0.0) and (st_short["avg_r"] >= 0.0)
    crit_e = crash5["dd_pct"] >= -12.0
    all_pass = all([crit_a, crit_b, crit_c, crit_d, crit_e])

    lines = [
        "# FAZ 3.2-3.3 ? 8 DOKUNULMAMIS LIKIT COIN GERCEK OOS EVREN RAPORU (2022-01-01 -> 2026-12-06)",
        f"git_sha={fp_s.git_sha} | {cfg_bundle} | sure={time.time()-t0:.1f}s",
        f"Kilitli Evren (2021-12 30g hacim Top-8, BTC/ETH/SOL haric): {', '.join(symbols)}\n",
        "## 1. TEKIL COIN SONUCLARI ? DONDURULMUS SWING (1.0x Maliyet, Saf Varsayilan Profil)",
        f"{'Sembol':10s} | {'Islem':>5s} | {'WR %':>6s} | {'Ort R':>7s} | {'PF':>5s} | {'Getiri %':>9s} | {'MaxDD %':>8s}",
        "-" * 66,
    ]
    all_iso_sw_r = [r for lst in sw_r_by_sym.values() for r in lst]
    for sym, n, wr, ar, pf, ret, mdd in iso_sw_rows:
        lines.append(f"{sym:10s} | {n:5d} | {wr:5.1f}% | {ar:+6.3f}R | {pf:5.2f} | {ret:+8.2f}% | {mdd:7.2f}%")
    lines.append(f"Pozitif Coin: {pos_sw_coins}/8 | Tekil Havuz Ort R: {float(np.mean(all_iso_sw_r)):+.3f}R (N={len(all_iso_sw_r)}) | Coin-Kumeli %95 CI: [{c_iso_lo:+.4f}R, {c_iso_hi:+.4f}R]\n")

    lines.append("## 2. HAVUZLANMIS 8-COIN SWING PORTFOYU (Kilitli Coordinator: Heat 2.0R, CorrGroup 1.5R, MaxOpen 3)")
    lines.append(f"{'Maliyet':8s} | {'Islem':>5s} | {'WR %':>6s} | {'Ort R':>7s} | {'PF':>5s} | {'Getiri %':>9s} | {'Sharpe':>6s} | {'MaxDD %':>8s} | {'t-stat':>6s}")
    lines.append("-" * 86)
    for cm_lbl in ("1.0x", "1.5x", "2.0x"):
        rr = pooled_sw[cm_lbl]
        st = tstats(rr["closed_trades"])
        ret = float(rr.get("total_return_pct", rr.get("net_return_pct", 0.0)))
        sh = float(rr.get("daily_sharpe", rr.get("sharpe", 0.0)))
        mdd = float(rr.get("max_drawdown_pct", rr.get("max_dd_pct", 0.0)))
        lines.append(f"{cm_lbl:8s} | {st['n']:5d} | {st['wr']:5.1f}% | {st['avg_r']:+6.3f}R | {st['pf']:5.2f} | {ret:+8.2f}% | {sh:6.2f} | {mdd:7.2f}% | {st['t_stat']:+6.2f}")

    lines.append(f"\n  Coin-Kumeli %95 CI (Portfoy 1.0x): [{c_port_lo:+.4f}R, {c_port_hi:+.4f}R]")
    lines.append(f"  Blok Bootstrap %95 CI (1.0x)     : [{b10_lo:+.4f}R, {b10_hi:+.4f}R] | (1.5x): [{b15_lo:+.4f}R, {b15_hi:+.4f}R]")
    lines.append(f"  En Sert 5 Gunluk Cokus Penceresi : {crash5['start']} -> {crash5['end']} | DD={crash5['dd_pct']:.2f}% | Aktif Islem={crash5['trades']} ({crash5['net_r']:+.2f}R) | Coinler={crash5['syms']}")

    lines.append("\n## 3. TAKVIM YILI & YON KIRILIMI (Havuzlanmis 8-Coin Swing 1.0x)")
    lines.append(f"{'Yil':6s} | {'Islem':>5s} | {'WR %':>6s} | {'Ort R':>7s} | {'PF':>5s} | {'Yil %':>8s} | {'MaxDD %':>8s} | {'Net USD':>9s}")
    lines.append("-" * 74)
    for yr, n, wr, ar, pf, yret, ymdd, netu in yr_rows:
        lines.append(f"{yr:6d} | {n:5d} | {wr:5.1f}% | {ar:+6.3f}R | {pf:5.2f} | {yret:+7.2f}% | {ymdd:7.2f}% | {netu:+9.2f}")
    lines.append(f"  LONG : n={st_long['n']:4d} | WR={st_long['wr']:5.1f}% | Ort R={st_long['avg_r']:+.3f}R | PF={st_long['pf']:.2f} | Net={st_long['net_usd']:+.2f} USD")
    lines.append(f"  SHORT: n={st_short['n']:4d} | WR={st_short['wr']:5.1f}% | Ort R={st_short['avg_r']:+.3f}R | PF={st_short['pf']:.2f} | Net={st_short['net_usd']:+.2f} USD")

    lines.append("\n## 4. EK TESHIS: MR EXP-C1 (8 DOKUNULMAMIS ALTCOIN | 4A-1 KARARININ OOS SAGLAMASI | 1.0x)")
    lines.append(f"{'Sembol':10s} | {'Islem':>5s} | {'WR %':>6s} | {'Ort R':>7s} | {'PF':>5s} | {'Getiri %':>9s} | {'MaxDD %':>8s}")
    lines.append("-" * 66)
    for sym, n, wr, ar, pf, ret, mdd in iso_mr_rows:
        lines.append(f"{sym:10s} | {n:5d} | {wr:5.1f}% | {ar:+6.3f}R | {pf:5.2f} | {ret:+8.2f}% | {mdd:7.2f}%")
    st_mr_p = tstats(pooled_mr_10["closed_trades"])
    ret_mr_p = float(pooled_mr_10.get("total_return_pct", pooled_mr_10.get("net_return_pct", 0.0)))
    mdd_mr_p = float(pooled_mr_10.get("max_drawdown_pct", pooled_mr_10.get("max_dd_pct", 0.0)))
    lines.append(f"  MR Pozitif Coin: {pos_mr_coins}/8 | Coin-Kumeli CI: [{c_mr_lo:+.4f}R, {c_mr_hi:+.4f}R]")
    lines.append(f"  MR Havuzlanmis (1.0x): n={st_mr_p['n']}, WR={st_mr_p['wr']:.1f}%, Ort R={st_mr_p['avg_r']:+.3f}R, PF={st_mr_p['pf']:.2f}, Getiri={ret_mr_p:+.2f}%, MaxDD={mdd_mr_p:.2f}%")

    lines.append("\n## 5. ON-KAYITLI FAZ 3 OOS GECIS KRITERLERI")
    crits = [
        ("a) Tekil Swing >= 5/8 coin pozitif AvgR (1.0x)", f"{pos_sw_coins}/8", crit_a),
        ("b) Havuzlanmis 1.5x: AvgR>=+0.08R ve PF>=1.15", f"AvgR={st15['avg_r']:+.3f}R, PF={st15['pf']:.2f}", crit_b),
        ("c) Coin-kumeli %95 CI alt sinir (1.0x) > 0", f"Iso={c_iso_lo:+.4f}R, Port={c_port_lo:+.4f}R", crit_c),
        ("d) LONG ve SHORT her birinde AvgR >= 0", f"LONG={st_long['avg_r']:+.3f}R, SHORT={st_short['avg_r']:+.3f}R", crit_d),
        ("e) En sert 5 gunluk cokus DD >= -%12.0", f"{crash5['dd_pct']:.2f}% ({crash5['start']}..{crash5['end']})", crit_e),
    ]
    for desc, val, ok in crits:
        lines.append(f"  [{'PASS' if ok else 'FAIL'}] {desc:48s} | Olculen: {val}")
    lines.append(f"\nGENEL FAZ 3 OOS KARARI: {'PASS' if all_pass else 'FAIL'}")

    txt = "\n".join(lines) + "\n"
    REPORT_PATH.write_text(txt, encoding="utf-8", newline="\n")
    print("\n" + txt)

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with TRIAL_LOG.open("a", encoding="utf-8", newline="") as f:
        csv.writer(f).writerow([
            now_iso,
            "faz3_8coin_true_oos_universe",
            cfg_bundle,
            "2022-01-01..2026-12-06",
            f"OOS8 Swing 1.0x: n={st10['n']}, AvgR={st10['avg_r']:+.3f}R, PF={st10['pf']:.2f}, PosCoins={pos_sw_coins}/8, 1.5x AvgR={st15['avg_r']:+.3f}R; MR PosCoins={pos_mr_coins}/8; PASS={all_pass}",
        ])
    print(f"[OK] {REPORT_PATH} ve {TRIAL_LOG} guncellendi.")


if __name__ == "__main__":
    main()
