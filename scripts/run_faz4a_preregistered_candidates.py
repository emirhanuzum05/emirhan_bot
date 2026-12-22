"""Faz 4A: On-Kayitli 3 Tekil Gelistirme Adayi (DEV: 2020-2024 | VAL: 2025-2026)."""
from __future__ import annotations

import copy
import csv
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

import scripts.run_step5_unified_portfolio_backtest as s5
from src.observability.fingerprint import build_fingerprint

ROOT = Path.cwd()
DB_MULTI = ROOT / "data/market_data_multiyear.db"
REPORT_PATH = ROOT / "reports/faz4a_candidates_report.md"
TRIAL_LOG = ROOT / "reports/trial_log.csv"

SPLIT_MS = int(datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)


def block_boot_ci_lo(r_vals: np.ndarray, block: int = 5, n_boot: int = 2000, seed: int = 42) -> float:
    n = len(r_vals)
    if n < 5:
        return 0.0
    rng = np.random.default_rng(seed)
    b = max(1, min(block, n))
    nb = int(math.ceil(n / b))
    ms = n - b + 1
    means = np.empty(n_boot, dtype=float)
    for k in range(n_boot):
        st = rng.integers(0, ms, size=nb)
        means[k] = float(np.mean(np.concatenate([r_vals[s : s + b] for s in st])[:n]))
    return float(np.percentile(means, 2.5))


def summarize(trades: list[dict[str, Any]], eq_pts: list[tuple[int, float]]) -> dict[str, float]:
    n = len(trades)
    if n == 0:
        return {"n": 0, "wr": 0.0, "avg_r": 0.0, "pf": 0.0, "ret": 0.0, "mdd": 0.0, "ci_lo": 0.0}
    r_arr = np.array([float(t["net_r"]) for t in trades], dtype=float)
    p_arr = np.array([float(t["net_pnl_usd"]) for t in trades], dtype=float)
    gw = float(np.sum(p_arr[p_arr > 0]))
    gl = float(abs(np.sum(p_arr[p_arr < 0])))
    pf = gw / gl if gl > 1e-12 else (99.0 if gw > 0 else 0.0)
    pk = eq_pts[0][1] if eq_pts else 1000.0
    mdd = 0.0
    for _, v in eq_pts:
        if v > pk:
            pk = v
        dd = (v - pk) / pk * 100.0 if pk > 0 else 0.0
        if dd < mdd:
            mdd = dd
    ret = ((eq_pts[-1][1] / eq_pts[0][1]) - 1.0) * 100.0 if len(eq_pts) >= 2 and eq_pts[0][1] > 0 else 0.0
    return {
        "n": n,
        "wr": float(np.mean(p_arr > 0) * 100.0),
        "avg_r": float(np.mean(r_arr)),
        "pf": pf,
        "ret": ret,
        "mdd": mdd,
        "ci_lo": block_boot_ci_lo(r_arr),
    }


def main() -> None:
    t0 = time.time()
    fp_s = build_fingerprint("config/strategy.yaml")
    fp_t = build_fingerprint("config/settings.yaml")
    fp_a = build_fingerprint("config/assets.yaml")
    cfg_bundle = f"strat:{fp_s.config_hash}|set:{fp_t.config_hash}|ast:{fp_a.config_hash}"
    print(f"[FAZ 4A] Baslangic | git={fp_s.git_sha} | {cfg_bundle}", flush=True)

    config = s5.load_config(config_dir=ROOT / "config", env_file=None)
    storage = s5.MarketDataStorage(db_path=DB_MULTI)

    sw_fr, sw_pr, mr_fr, b15, flook, mlev = {}, {}, {}, {}, {}, {}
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

    tl_all = sorted({ts for bm in b15.values() for ts in sorted(bm.keys())[s5.WARMUP_BARS_15M:]})
    tl_dev = [ts for ts in tl_all if ts < SPLIT_MS]
    tl_val = [ts for ts in tl_all if ts >= SPLIT_MS]
    print(f"  [SPLIT] DEV (2020-2024): {len(tl_dev)} bar | VAL (2025-2026): {len(tl_val)} bar", flush=True)

    # 1) Baseline sinyalleri
    print("  [SIGNALS] Baseline sinyalleri hesaplan?yor...", flush=True)
    sw_base, _, mr_base = s5._precompute_causal_signals(config, sw_fr, sw_pr, mr_fr, tl_all)

    # 4A-1 icin MR sadece BTCUSDT
    mr_btc_only = {k: [x for x in v if x.get("symbol") == "BTCUSDT"] for k, v in mr_base.items()}
    mr_btc_only = {k: v for k, v in mr_btc_only.items() if v}

    # 4A-3 icin min_sr_clearance_rr = 0.0 (yalnizca bellek ici kopya, YAML degismez)
    print("  [SIGNALS] 4A-3 (min_sr_clearance_rr=0.0) sinyalleri hesaplan?yor...", flush=True)
    cfg_nosr = copy.deepcopy(config)
    cfg_nosr.strategy.levels.min_sr_clearance_rr = 0.0
    sw_nosr, _, _ = s5._precompute_causal_signals(cfg_nosr, sw_fr, sw_pr, mr_fr, tl_all)

    candidates = [
        ("BASE_UNI_P2", s5.UnifiedScenario("BASE", "BASE", True, "exp_c1", 2.0, 1.5, 3, 2, 1.0, 0.75), sw_base, mr_base),
        ("4A1_MR_BTC_ONLY", s5.UnifiedScenario("4A1", "4A1", True, "exp_c1", 2.0, 1.5, 3, 2, 1.0, 0.75), sw_base, mr_btc_only),
        ("4A2_CORR_HEAT_2R", s5.UnifiedScenario("4A2", "4A2", True, "exp_c1", 2.5, 2.0, 3, 2, 1.0, 0.75), sw_base, mr_base),
        ("4A3_NO_SR_CLEAR", s5.UnifiedScenario("4A3", "4A3", True, "exp_c1", 2.0, 1.5, 3, 2, 1.0, 0.75), sw_nosr, mr_base),
    ]

    lines = [
        "# FAZ 4A ? ON-KAYITLI 3 TEKIL GELISTIRME ADAYI RAPORU",
        f"git_sha={fp_s.git_sha} | {cfg_bundle} | sure={time.time()-t0:.1f}s (sinyal hazirligi)",
        "Bolunme: DEV = 2020-01-03..2024-12-31 | VAL (Kilitli) = 2025-01-01..2026-12-06\n",
    ]

    for cm in (1.0, 1.5):
        lines.append(f"## MALIYET = {cm:.1f}x")
        lines.append(f"{'Aday':18s} | {'Dilim':5s} | {'Islem':>5s} | {'WR %':>6s} | {'Ort R':>7s} | {'PF':>5s} | {'Getiri %':>9s} | {'MaxDD %':>8s} | {'CI95_lo':>8s}")
        lines.append("-" * 92)
        for name, sc, sw_m, mr_m in candidates:
            for split_lbl, tl_s in (("DEV", tl_dev), ("VAL", tl_val), ("FULL", tl_all)):
                res = s5.run_unified_simulation(
                    scenario=sc, bars_15m_by_sym=b15, mr_frames_4h=mr_fr, funding_lookup=flook,
                    max_lev_by_sym=mlev, swing_by_ts=sw_m, mr_by_ts=mr_m, timeline_15m=tl_s,
                    cost_mult=cm, n_trials=69, include_details=True,
                )
                st = summarize(res["closed_trades"], res["equity_points"])
                lines.append(
                    f"{name:18s} | {split_lbl:5s} | {st['n']:5d} | {st['wr']:5.1f}% | {st['avg_r']:+6.3f}R | "
                    f"{st['pf']:5.2f} | {st['ret']:+8.2f}% | {st['mdd']:7.2f}% | {st['ci_lo']:+7.4f}R"
                )
        lines.append("")

    txt = "\n".join(lines) + "\n"
    REPORT_PATH.write_text(txt, encoding="utf-8", newline="\n")
    print("\n" + txt)

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with TRIAL_LOG.open("a", encoding="utf-8", newline="") as f:
        csv.writer(f).writerow([now_iso, "faz4a_3_single_candidates", cfg_bundle, "DEV:2020-2024|VAL:2025-2026", "BASE vs 4A1(MR_BTC) vs 4A2(HEAT_2R) vs 4A3(NO_SR) at 1.0x & 1.5x"])
    print(f"[OK] {REPORT_PATH} ve {TRIAL_LOG} guncellendi (toplam {time.time()-t0:.1f}s).")


if __name__ == "__main__":
    main()
