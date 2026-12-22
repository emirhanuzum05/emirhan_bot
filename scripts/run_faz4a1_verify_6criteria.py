"""Faz 4A-1 (Swing ETH+SOL + MR BTC-only) icin Faz 1.5 (6 Kriter) Tam Teyit Raporu."""
from __future__ import annotations

import csv
import math
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

import scripts.run_step5_unified_portfolio_backtest as s5
from src.backtest.quant_stats import deflated_sharpe_ratio
from src.observability.fingerprint import build_fingerprint

ROOT = Path.cwd()
DB_MULTI = ROOT / "data/market_data_multiyear.db"
REPORT_PATH = ROOT / "reports/faz4a1_6criteria_report.md"
TRIAL_LOG = ROOT / "reports/trial_log.csv"


def block_boot_ci(r_vals: np.ndarray, block: int = 5, n_boot: int = 2000, seed: int = 42) -> tuple[float, float]:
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


def main() -> None:
    t0 = time.time()
    fp_s = build_fingerprint("config/strategy.yaml")
    fp_t = build_fingerprint("config/settings.yaml")
    fp_a = build_fingerprint("config/assets.yaml")
    cfg_bundle = f"strat:{fp_s.config_hash}|set:{fp_t.config_hash}|ast:{fp_a.config_hash}"
    print(f"[FAZ 4A-1 TEYIT] git={fp_s.git_sha} | {cfg_bundle}", flush=True)

    config = s5.load_config(config_dir=ROOT / "config", env_file=None)
    storage = s5.MarketDataStorage(db_path=DB_MULTI)

    sw_fr, sw_pr, mr_fr, b15, flook, mlev = {}, {}, {}, {}, {}, {}
    btc_1d_close_ts, btc_1d_is_bull = None, None

    for asset, sym in s5.CRYPTO_SYMBOLS:
        prof = config.assets.assets[asset]
        mlev[sym] = float(getattr(prof, "max_leverage", 5.0) or 5.0)
        f_df = storage.load_funding_rates(sym)
        if f_df is not None and not f_df.empty:
            fs = f_df.sort_values("funding_time_ms")
            flook[sym] = (fs["funding_time_ms"].to_numpy(dtype=np.int64), fs["funding_rate"].to_numpy(dtype=float))
        r15 = storage.load_ohlcv(sym, "15m").sort_values("open_time_ms").reset_index(drop=True)
        b15[sym] = {int(r.open_time_ms): (float(r.open), float(r.high), float(r.low), float(r.close), int(r.close_time_ms)) for r in r15.itertuples(index=False)}
        r4 = storage.load_ohlcv(sym, "4h").sort_values("open_time_ms").reset_index(drop=True)
        mr_fr[sym] = s5._prepare_4h_frame(r4, f_df, None)

        if sym == "BTCUSDT":
            r1d = storage.load_ohlcv(sym, "1d").sort_values("open_time_ms").reset_index(drop=True)
            ema200 = r1d["close"].astype(float).ewm(span=200, adjust=False).mean()
            btc_1d_close_ts = r1d["close_time_ms"].to_numpy(dtype=np.int64)
            btc_1d_is_bull = (r1d["close"].astype(float) > ema200).to_numpy(dtype=bool)

        if asset in ("ETH", "SOL"):
            fmap = {}
            for tf in ("1d", "4h", "1h", "15m"):
                rtf = r15 if tf == "15m" else (r4 if tf == "4h" else storage.load_ohlcv(sym, tf).sort_values("open_time_ms").reset_index(drop=True))
                fmap[tf] = s5.prepare_timeframe_frame(
                    rtf, config.strategy,
                    funding_df=f_df if tf == "1h" else None,
                    derivatives_df=None,
                    include_derivatives=(tf == "1h"),
                )
            sw_fr[asset] = fmap
            sw_pr[asset] = prof

    tl = sorted({ts for bm in b15.values() for ts in sorted(bm.keys())[s5.WARMUP_BARS_15M:]})
    d0 = datetime.fromtimestamp(tl[0] / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
    d1 = datetime.fromtimestamp(tl[-1] / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")

    sw_ts, _, mr_all = s5._precompute_causal_signals(config, sw_fr, sw_pr, mr_fr, tl)
    mr_btc = {k: [x for x in v if x.get("symbol") == "BTCUSDT"] for k, v in mr_all.items()}
    mr_btc = {k: v for k, v in mr_btc.items() if v}

    scen = s5.UnifiedScenario("UNI_P2_4A1", "UNI_P2_4A1", True, "exp_c1", 2.0, 1.5, 3, 2, 1.0, 0.75)
    runs = {}
    for cm in (1.0, 1.5, 2.0):
        runs[f"{cm:.1f}x"] = s5.run_unified_simulation(
            scenario=scen, bars_15m_by_sym=b15, mr_frames_4h=mr_fr, funding_lookup=flook,
            max_lev_by_sym=mlev, swing_by_ts=sw_ts, mr_by_ts=mr_btc, timeline_15m=tl,
            cost_mult=cm, n_trials=70, include_details=True,
        )

    r10, r15 = runs["1.0x"], runs["1.5x"]
    tr10, tr15, eq10 = r10["closed_trades"], r15["closed_trades"], r10["equity_points"]
    st10, st15 = tstats(tr10), tstats(tr15)
    ci10_lo, ci10_hi = block_boot_ci(np.array([float(t["net_r"]) for t in tr10]))
    ci15_lo, ci15_hi = block_boot_ci(np.array([float(t["net_r"]) for t in tr15]))

    eq_df = pd.DataFrame(eq10, columns=["ts_ms", "eq"])
    eq_df["day"] = pd.to_datetime(eq_df["ts_ms"], unit="ms", utc=True).dt.floor("D")
    daily_rets = eq_df.groupby("day")["eq"].last().pct_change().dropna().to_numpy(dtype=float)
    dsr_70 = deflated_sharpe_ratio(daily_rets, n_trials=70)
    dsr_140 = deflated_sharpe_ratio(daily_rets, n_trials=140)

    # Takvim yili
    by_yr_tr = defaultdict(list)
    for t in tr10:
        by_yr_tr[datetime.fromtimestamp(int(t["exit_ts_ms"]) / 1000.0, tz=timezone.utc).year].append(t)
    by_yr_eq = defaultdict(list)
    for ts_ms, eqv in eq10:
        by_yr_eq[datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).year].append(eqv)

    yrs = sorted(by_yr_eq.keys())
    yr_rows, pos_yrs, worst_mdd, prev_eq = [], 0, 0.0, s5.INITIAL_EQUITY
    for yr in yrs:
        yeq = by_yr_eq[yr]
        ys = tstats(by_yr_tr.get(yr, []))
        yret = (yeq[-1] / prev_eq - 1.0) * 100.0 if prev_eq > 0 else 0.0
        if yret > 0:
            pos_yrs += 1
        pk, ymdd = prev_eq, 0.0
        for v in yeq:
            if v > pk:
                pk = v
            dd = (v - pk) / pk * 100.0 if pk > 0 else 0.0
            if dd < ymdd:
                ymdd = dd
        worst_mdd = min(worst_mdd, ymdd)
        yr_rows.append((yr, ys["n"], ys["wr"], ys["avg_r"], ys["pf"], yret, ymdd, ys["net_usd"]))
        prev_eq = yeq[-1]

    by_m = defaultdict(float)
    for t in tr10:
        by_m[datetime.fromtimestamp(int(t["exit_ts_ms"]) / 1000.0, tz=timezone.utc).strftime("%Y-%m")] += float(t["net_pnl_usd"])
    tot_net = sum(by_m.values())
    top2 = sorted(by_m.items(), key=lambda x: x[1], reverse=True)[:2]
    top2_pct = (sum(v for _, v in top2) / tot_net * 100.0) if tot_net > 0 else 999.0

    st_long = tstats([t for t in tr10 if str(t["direction"]).upper() == "LONG"])
    st_short = tstats([t for t in tr10 if str(t["direction"]).upper() == "SHORT"])
    bull_tr, bear_tr = [], []
    for t in tr10:
        idx = int(np.searchsorted(btc_1d_close_ts, int(t["entry_ts_ms"]), side="right")) - 1
        (bull_tr if (idx >= 0 and bool(btc_1d_is_bull[idx])) else bear_tr).append(t)
    st_bull, st_bear = tstats(bull_tr), tstats(bear_tr)

    crit_a = st10["n"] >= 300
    crit_b = (st15["avg_r"] >= 0.10) and (st15["pf"] >= 1.20)
    crit_c = ci10_lo > 0.0
    crit_d = (tot_net > 0) and (top2_pct <= 40.0)
    crit_e = (st_long["avg_r"] >= 0.0) and (st_short["avg_r"] >= 0.0)
    pos_ratio = (pos_yrs / len(yrs) * 100.0) if yrs else 0.0
    crit_f = (pos_ratio >= 60.0) and (worst_mdd >= -15.0)

    lines = [
        f"# FAZ 4A-1 (SWING ETH+SOL + MR BTC-ONLY) ? 6 KRITER TEYIT RAPORU ({d0} -> {d1})",
        f"git_sha={fp_s.git_sha} | {cfg_bundle} | sure={time.time()-t0:.1f}s\n",
        "## 1. MALIYET STRESI",
        f"{'Maliyet':8s} | {'Islem':>5s} | {'WR %':>6s} | {'Ort R':>7s} | {'PF':>5s} | {'Getiri %':>9s} | {'Sharpe':>6s} | {'MaxDD %':>8s} | {'t-stat':>6s}",
        "-" * 86,
    ]
    for cm_lbl in ("1.0x", "1.5x", "2.0x"):
        rr = runs[cm_lbl]
        st = tstats(rr["closed_trades"])
        ret = float(rr.get("total_return_pct", rr.get("net_return_pct", 0.0)))
        sh = float(rr.get("daily_sharpe", rr.get("sharpe", 0.0)))
        mdd = float(rr.get("max_drawdown_pct", rr.get("max_dd_pct", 0.0)))
        lines.append(f"{cm_lbl:8s} | {st['n']:5d} | {st['wr']:5.1f}% | {st['avg_r']:+6.3f}R | {st['pf']:5.2f} | {ret:+8.2f}% | {sh:6.2f} | {mdd:7.2f}% | {st['t_stat']:+6.2f}")

    lines.append(f"\n  Bootstrap %95 CI (1.0x): [{ci10_lo:+.4f}R, {ci10_hi:+.4f}R] | (1.5x): [{ci15_lo:+.4f}R, {ci15_hi:+.4f}R]")
    lines.append(f"  Durust-N DSR (1.0x)    : N=70 -> {dsr_70:.4f} | N=140 -> {dsr_140:.4f}")
    lines.append(f"  Top 2 Ay Payi          : {top2} -> {top2_pct:.1f}% (Toplam Net: {tot_net:+.2f} USD)")

    lines.append("\n## 2. TAKVIM YILI KIRILIMI (1.0x)")
    lines.append(f"{'Yil':6s} | {'Islem':>5s} | {'WR %':>6s} | {'Ort R':>7s} | {'PF':>5s} | {'Yil %':>8s} | {'MaxDD %':>8s} | {'Net USD':>9s}")
    lines.append("-" * 74)
    for yr, n, wr, ar, pf, yret, ymdd, netu in yr_rows:
        lines.append(f"{yr:6d} | {n:5d} | {wr:5.1f}% | {ar:+6.3f}R | {pf:5.2f} | {yret:+7.2f}% | {ymdd:7.2f}% | {netu:+9.2f}")

    lines.append("\n## 3. YON & MAKRO REJIM (1.0x)")
    for lbl, st in (("LONG", st_long), ("SHORT", st_short), ("BULL_MACRO", st_bull), ("BEAR_MACRO", st_bear)):
        lines.append(f"  {lbl:12s} | Islem: {st['n']:3d} | WR: {st['wr']:5.1f}% | Ort R: {st['avg_r']:+.3f}R | PF: {st['pf']:.2f} | Net: {st['net_usd']:+.2f} USD")

    lines.append("\n## 4. FAZ 1.5 GECIS KRITERLERI (4A-1)")
    crits = [
        ("a) Toplam islem >= 300", f"{st10['n']}", crit_a),
        ("b) 1.5x maliyette AvgR>=+0.10R ve PF>=1.20", f"AvgR={st15['avg_r']:+.3f}R, PF={st15['pf']:.2f}", crit_b),
        ("c) Blok bootstrap %95 CI alt sinir (Ort R) > 0", f"CI_lo={ci10_lo:+.4f}R", crit_c),
        ("d) En iyi 2 ayin payi <= %40", f"{top2_pct:.1f}%", crit_d),
        ("e) LONG ve SHORT her birinde AvgR >= 0", f"LONG={st_long['avg_r']:+.3f}R, SHORT={st_short['avg_r']:+.3f}R", crit_e),
        ("f) Pozitif yil >= %60 ve yillik MaxDD >= -%15", f"PozYil={pos_yrs}/{len(yrs)} ({pos_ratio:.1f}%), EnKotuDD={worst_mdd:.2f}%", crit_f),
    ]
    for desc, val, ok in crits:
        lines.append(f"  [{'PASS' if ok else 'FAIL'}] {desc:48s} | Olculen: {val}")
    lines.append(f"\nGENEL 4A-1 KARARI: {'PASS' if all(c[2] for c in crits) else 'FAIL'}")

    txt = "\n".join(lines) + "\n"
    REPORT_PATH.write_text(txt, encoding="utf-8", newline="\n")
    print("\n" + txt)

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with TRIAL_LOG.open("a", encoding="utf-8", newline="") as f:
        csv.writer(f).writerow([now_iso, "faz4a1_verify_6criteria", cfg_bundle, f"{d0}..{d1}", f"4A-1: n={st10['n']}, 1.0x AvgR={st10['avg_r']:+.3f}R, 1.5x AvgR={st15['avg_r']:+.3f}R, PF={st15['pf']:.2f}, CI10_lo={ci10_lo:+.4f}R"])
    print(f"[OK] {REPORT_PATH} ve {TRIAL_LOG} guncellendi.")


if __name__ == "__main__":
    main()
