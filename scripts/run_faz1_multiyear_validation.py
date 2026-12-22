"""Faz 1.3-1.5: Dondurulmus UNI_P2 Cok Yilli (2020-2026) Kanit Testi."""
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
REPORT_PATH = ROOT / "reports/faz1_multiyear_report.md"
TRIAL_LOG = ROOT / "reports/trial_log.csv"


def block_bootstrap_mean_r(r_vals: np.ndarray, block_size: int = 5, n_boot: int = 2000, seed: int = 42) -> tuple[float, float]:
    n = len(r_vals)
    if n < 5:
        return (0.0, 0.0)
    rng = np.random.default_rng(seed)
    b = max(1, min(block_size, n))
    n_blocks = int(math.ceil(n / b))
    max_start = n - b + 1
    means = np.empty(n_boot, dtype=float)
    for k in range(n_boot):
        starts = rng.integers(0, max_start, size=n_blocks)
        sample = np.concatenate([r_vals[s : s + b] for s in starts])[:n]
        means[k] = float(np.mean(sample))
    return (float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5)))


def trade_stats(trades: list[dict[str, Any]]) -> dict[str, float]:
    n = len(trades)
    if n == 0:
        return {"n": 0, "wr": 0.0, "avg_r": 0.0, "pf": 0.0, "net_usd": 0.0, "t_stat": 0.0}
    r_arr = np.array([float(t["net_r"]) for t in trades], dtype=float)
    p_arr = np.array([float(t["net_pnl_usd"]) for t in trades], dtype=float)
    wins = int(np.sum(p_arr > 0.0))
    gw = float(np.sum(p_arr[p_arr > 0.0]))
    gl = float(abs(np.sum(p_arr[p_arr < 0.0])))
    pf = gw / gl if gl > 1e-12 else (99.0 if gw > 0 else 0.0)
    mean_r = float(np.mean(r_arr))
    std_r = float(np.std(r_arr, ddof=1)) if n > 1 else 0.0
    t_stat = (mean_r / (std_r / math.sqrt(n))) if std_r > 1e-12 else 0.0
    return {
        "n": n,
        "wr": wins / n * 100.0,
        "avg_r": mean_r,
        "pf": pf,
        "net_usd": float(np.sum(p_arr)),
        "t_stat": t_stat,
    }


def main() -> None:
    t0 = time.time()
    fp_s = build_fingerprint("config/strategy.yaml")
    fp_t = build_fingerprint("config/settings.yaml")
    fp_a = build_fingerprint("config/assets.yaml")
    cfg_bundle = f"strat:{fp_s.config_hash}|set:{fp_t.config_hash}|ast:{fp_a.config_hash}"

    print(f"[FAZ 1] Baslangic | git={fp_s.git_sha} | {cfg_bundle}", flush=True)
    config = s5.load_config(config_dir=ROOT / "config", env_file=None)
    storage = s5.MarketDataStorage(db_path=DB_MULTI)

    # 1) Veri ve indikat?r hazirligi (OI/L-S olmadan, Faz 1.2 elmayla-elma uyumlu)
    swing_frames, swing_profiles, mr_frames_4h = {}, {}, {}
    bars_15m_by_sym, funding_lookup, max_lev_by_sym = {}, {}, {}
    btc_1d_close_ts = None
    btc_1d_is_bull = None

    for asset, sym in s5.CRYPTO_SYMBOLS:
        print(f"  [LOAD] {asset} ({sym}) verisi ve indikatorleri hazirlaniyor...", flush=True)
        prof = config.assets.assets[asset]
        max_lev_by_sym[sym] = float(getattr(prof, "max_leverage", 5.0) or 5.0)
        f_df = storage.load_funding_rates(sym)
        if f_df is not None and not f_df.empty:
            fs = f_df.sort_values("funding_time_ms")
            funding_lookup[sym] = (
                fs["funding_time_ms"].to_numpy(dtype=np.int64),
                fs["funding_rate"].to_numpy(dtype=float),
            )
        raw_15m = storage.load_ohlcv(sym, "15m").sort_values("open_time_ms").reset_index(drop=True)
        bars_15m_by_sym[sym] = {
            int(r.open_time_ms): (float(r.open), float(r.high), float(r.low), float(r.close), int(r.close_time_ms))
            for r in raw_15m.itertuples(index=False)
        }
        raw_4h = storage.load_ohlcv(sym, "4h").sort_values("open_time_ms").reset_index(drop=True)
        mr_frames_4h[sym] = s5._prepare_4h_frame(raw_4h, f_df, None)

        if sym == "BTCUSDT":
            raw_1d_btc = storage.load_ohlcv(sym, "1d").sort_values("open_time_ms").reset_index(drop=True)
            ema200 = raw_1d_btc["close"].astype(float).ewm(span=200, adjust=False).mean()
            btc_1d_close_ts = raw_1d_btc["close_time_ms"].to_numpy(dtype=np.int64)
            btc_1d_is_bull = (raw_1d_btc["close"].astype(float) > ema200).to_numpy(dtype=bool)

        if asset in ("ETH", "SOL"):
            fr_map = {}
            for tf in ("1d", "4h", "1h", "15m"):
                raw_tf = raw_15m if tf == "15m" else (raw_4h if tf == "4h" else storage.load_ohlcv(sym, tf).sort_values("open_time_ms").reset_index(drop=True))
                fr_map[tf] = s5.prepare_timeframe_frame(
                    raw_tf,
                    config.strategy,
                    funding_df=f_df if tf == "1h" else None,
                    derivatives_df=None,
                    include_derivatives=(tf == "1h"),
                )
            swing_frames[asset] = fr_map
            swing_profiles[asset] = prof

    timeline_15m = sorted({
        ts
        for bmap in bars_15m_by_sym.values()
        for ts in sorted(bmap.keys())[s5.WARMUP_BARS_15M:]
    })
    d_start = datetime.fromtimestamp(timeline_15m[0] / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
    d_end = datetime.fromtimestamp(timeline_15m[-1] / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
    print(f"  [TIMELINE] {len(timeline_15m)} adet 15m bar ({d_start} -> {d_end}). Sinyaller on-hesaplaniyor...", flush=True)

    sw_by_ts, _, mr_by_ts = s5._precompute_causal_signals(
        config, swing_frames, swing_profiles, mr_frames_4h, timeline_15m
    )
    print(
        f"  [SIGNALS] Ham Swing={sum(len(v) for v in sw_by_ts.values())} | "
        f"Ham MR EXP-C1={sum(len(v) for v in mr_by_ts.values())} ({time.time() - t0:.1f}s)",
        flush=True,
    )

    # 2) Dondurulmus UNI_P2: 1.0x, 1.5x, 2.0x maliyet
    base_scen = s5.UnifiedScenario("UNI_P2", "UNI_P2", True, "exp_c1", 2.0, 1.5, 3, 2, 1.0, 0.75)
    cost_runs: dict[str, dict[str, Any]] = {}
    for cm in (1.0, 1.5, 2.0):
        print(f"  [SIM] UNI_P2 cost_mult={cm:.1f}x kosuluyor...", flush=True)
        cost_runs[f"{cm:.1f}x"] = s5.run_unified_simulation(
            scenario=base_scen,
            bars_15m_by_sym=bars_15m_by_sym,
            mr_frames_4h=mr_frames_4h,
            funding_lookup=funding_lookup,
            max_lev_by_sym=max_lev_by_sym,
            swing_by_ts=sw_by_ts,
            mr_by_ts=mr_by_ts,
            timeline_15m=timeline_15m,
            cost_mult=cm,
            n_trials=65,
            include_details=True,
        )

    # 3) Teshis ayristirmasi (1.0x): Sadece Swing, Sadece MR, ve Sembol bazli
    print("  [DIAG] Strateji ve sembol ayristirmalari (1.0x) kosuluyor...", flush=True)
    diag_runs: list[tuple[str, dict[str, Any]]] = []
    empty_ts: dict[int, list[dict[str, Any]]] = {}

    def _filter_sym(ts_map: dict[int, list[dict[str, Any]]], sym_keep: str) -> dict[int, list[dict[str, Any]]]:
        out_m = {}
        for k, v in ts_map.items():
            fv = [x for x in v if x.get("symbol") == sym_keep]
            if fv:
                out_m[k] = fv
        return out_m

    diag_specs = [
        ("ONLY_SWING (ETH+SOL)", s5.UnifiedScenario("SW_ONLY", "SW", True, "none", 2.0, 1.5, 3, 2, 1.0, 0.0), sw_by_ts, empty_ts),
        ("ONLY_SWING_ETH",       s5.UnifiedScenario("SW_ETH", "SW", True, "none", 2.0, 1.5, 3, 2, 1.0, 0.0), _filter_sym(sw_by_ts, "ETHUSDT"), empty_ts),
        ("ONLY_SWING_SOL",       s5.UnifiedScenario("SW_SOL", "SW", True, "none", 2.0, 1.5, 3, 2, 1.0, 0.0), _filter_sym(sw_by_ts, "SOLUSDT"), empty_ts),
        ("ONLY_MR_C1 (BTC+ETH+SOL)", s5.UnifiedScenario("MR_ONLY", "MR", False, "exp_c1", 2.0, 1.5, 3, 2, 0.0, 0.75), empty_ts, mr_by_ts),
        ("ONLY_MR_BTC",          s5.UnifiedScenario("MR_BTC", "MR", False, "exp_c1", 2.0, 1.5, 3, 2, 0.0, 0.75), empty_ts, _filter_sym(mr_by_ts, "BTCUSDT")),
        ("ONLY_MR_ETH",          s5.UnifiedScenario("MR_ETH", "MR", False, "exp_c1", 2.0, 1.5, 3, 2, 0.0, 0.75), empty_ts, _filter_sym(mr_by_ts, "ETHUSDT")),
        ("ONLY_MR_SOL",          s5.UnifiedScenario("MR_SOL", "MR", False, "exp_c1", 2.0, 1.5, 3, 2, 0.0, 0.75), empty_ts, _filter_sym(mr_by_ts, "SOLUSDT")),
    ]
    for lbl, sc, sw_m, mr_m in diag_specs:
        r = s5.run_unified_simulation(
            scenario=sc,
            bars_15m_by_sym=bars_15m_by_sym,
            mr_frames_4h=mr_frames_4h,
            funding_lookup=funding_lookup,
            max_lev_by_sym=max_lev_by_sym,
            swing_by_ts=sw_m,
            mr_by_ts=mr_m,
            timeline_15m=timeline_15m,
            cost_mult=1.0,
            n_trials=65,
            include_details=True,
        )
        diag_runs.append((lbl, r))

    # 4) Ana analiz (1.0x ve 1.5x)
    r10 = cost_runs["1.0x"]
    r15 = cost_runs["1.5x"]
    tr10 = r10["closed_trades"]
    tr15 = r15["closed_trades"]
    eq10 = r10["equity_points"]

    # Gunluk getiri serisi -> Durust-N DSR
    eq_df = pd.DataFrame(eq10, columns=["ts_ms", "eq"])
    eq_df["day"] = pd.to_datetime(eq_df["ts_ms"], unit="ms", utc=True).dt.floor("D")
    daily_eq = eq_df.groupby("day")["eq"].last()
    daily_rets = daily_eq.pct_change().dropna().to_numpy(dtype=float)

    dsr_65 = deflated_sharpe_ratio(daily_rets, n_trials=65)
    dsr_135 = deflated_sharpe_ratio(daily_rets, n_trials=135)

    r_arr_10 = np.array([float(t["net_r"]) for t in tr10], dtype=float)
    r_arr_15 = np.array([float(t["net_r"]) for t in tr15], dtype=float)
    ci10_lo, ci10_hi = block_bootstrap_mean_r(r_arr_10, block_size=5, n_boot=2000, seed=42)
    ci15_lo, ci15_hi = block_bootstrap_mean_r(r_arr_15, block_size=5, n_boot=2000, seed=42)
    st10 = trade_stats(tr10)
    st15 = trade_stats(tr15)

    # Takvim yili kirilimi (1.0x)
    by_year_tr = defaultdict(list)
    for t in tr10:
        yr = datetime.fromtimestamp(int(t["exit_ts_ms"]) / 1000.0, tz=timezone.utc).year
        by_year_tr[yr].append(t)
    by_year_eq = defaultdict(list)
    for ts_ms, eqv in eq10:
        yr = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).year
        by_year_eq[yr].append(eqv)

    years_sorted = sorted(by_year_eq.keys())
    year_rows = []
    pos_years = 0
    worst_yr_mdd = 0.0
    prev_eq = s5.INITIAL_EQUITY
    for yr in years_sorted:
        yeq = by_year_eq[yr]
        ytr = by_year_tr.get(yr, [])
        ys = trade_stats(ytr)
        end_eq = yeq[-1]
        y_ret = (end_eq / prev_eq - 1.0) * 100.0 if prev_eq > 0 else 0.0
        if y_ret > 0.0:
            pos_years += 1
        pk = prev_eq
        ymdd = 0.0
        for v in yeq:
            if v > pk:
                pk = v
            dd = (v - pk) / pk * 100.0 if pk > 0 else 0.0
            if dd < ymdd:
                ymdd = dd
        worst_yr_mdd = min(worst_yr_mdd, ymdd)
        year_rows.append((yr, ys["n"], ys["wr"], ys["avg_r"], ys["pf"], y_ret, ymdd, ys["net_usd"]))
        prev_eq = end_eq

    # Aylik kar konsantrasyonu (en iyi 2 ayin payi)
    by_month_pnl = defaultdict(float)
    for t in tr10:
        ym = datetime.fromtimestamp(int(t["exit_ts_ms"]) / 1000.0, tz=timezone.utc).strftime("%Y-%m")
        by_month_pnl[ym] += float(t["net_pnl_usd"])
    total_net_10 = sum(by_month_pnl.values())
    top2_months = sorted(by_month_pnl.items(), key=lambda x: x[1], reverse=True)[:2]
    top2_sum = sum(v for _, v in top2_months)
    top2_share_pct = (top2_sum / total_net_10 * 100.0) if total_net_10 > 0 else 999.0

    # LONG vs SHORT (1.0x)
    long_tr = [t for t in tr10 if str(t["direction"]).upper() == "LONG"]
    short_tr = [t for t in tr10 if str(t["direction"]).upper() == "SHORT"]
    st_long = trade_stats(long_tr)
    st_short = trade_stats(short_tr)

    # Rejim kirilimi: BTCUSDT 1d close > EMA200 (giris aninda kapanmis 1d bar)
    bull_tr, bear_tr = [], []
    for t in tr10:
        ent_ms = int(t["entry_ts_ms"])
        idx = int(np.searchsorted(btc_1d_close_ts, ent_ms, side="right")) - 1
        if idx >= 0 and bool(btc_1d_is_bull[idx]):
            bull_tr.append(t)
        else:
            bear_tr.append(t)
    st_bull = trade_stats(bull_tr)
    st_bear = trade_stats(bear_tr)

    # 1.5 Gecis Kriterleri
    crit_a = st10["n"] >= 300
    crit_b = (st15["avg_r"] >= 0.10) and (st15["pf"] >= 1.20)
    crit_c = ci10_lo > 0.0
    crit_d = (total_net_10 > 0) and (top2_share_pct <= 40.0)
    crit_e = (st_long["avg_r"] >= 0.0) and (st_short["avg_r"] >= 0.0)
    pos_yr_ratio = (pos_years / len(years_sorted) * 100.0) if years_sorted else 0.0
    crit_f = (pos_yr_ratio >= 60.0) and (worst_yr_mdd >= -15.0)
    all_pass = all([crit_a, crit_b, crit_c, crit_d, crit_e, crit_f])

    lines = []
    lines.append(f"# FAZ 1.3-1.5 DONDURULMUS COK YILLI KANIT RAPORU ({d_start} -> {d_end})")
    lines.append(f"git_sha={fp_s.git_sha} | {cfg_bundle} | sure={time.time() - t0:.1f}s\n")

    lines.append("## 1. MALIYET STRESI (DONDURULMUS UNI_P2 | 2020-2026)")
    lines.append(f"{'Maliyet':8s} | {'Islem':>5s} | {'WR %':>6s} | {'Ort R':>7s} | {'PF':>5s} | {'Getiri %':>9s} | {'Sharpe':>6s} | {'MaxDD %':>8s} | {'t-stat':>6s}")
    lines.append("-" * 86)
    for cm_lbl in ("1.0x", "1.5x", "2.0x"):
        rr = cost_runs[cm_lbl]
        st = trade_stats(rr["closed_trades"])
        ret = float(rr.get("total_return_pct", rr.get("net_return_pct", 0.0)))
        sh = float(rr.get("daily_sharpe", rr.get("sharpe", 0.0)))
        mdd = float(rr.get("max_drawdown_pct", rr.get("max_dd_pct", 0.0)))
        lines.append(f"{cm_lbl:8s} | {st['n']:5d} | {st['wr']:5.1f}% | {st['avg_r']:+6.3f}R | {st['pf']:5.2f} | {ret:+8.2f}% | {sh:6.2f} | {mdd:7.2f}% | {st['t_stat']:+6.2f}")

    lines.append("\n## 2. ISTATISTIKSEL GUVENILIRLIK (1.0x & 1.5x)")
    lines.append(f"  Blok Bootstrap %95 CI (Ort R, 1.0x): [{ci10_lo:+.4f}R, {ci10_hi:+.4f}R] | t-stat={st10['t_stat']:+.2f}")
    lines.append(f"  Blok Bootstrap %95 CI (Ort R, 1.5x): [{ci15_lo:+.4f}R, {ci15_hi:+.4f}R] | t-stat={st15['t_stat']:+.2f}")
    lines.append(f"  Durust-N DSR (1.0x gunluk getiri)  : N=65 -> {dsr_65:.4f} | N=135 -> {dsr_135:.4f}")
    lines.append(f"  Aylik Kar Konsantrasyonu (Top 2 Ay): {top2_months} -> Toplam Pay: {top2_share_pct:.1f}% (Toplam Net: {total_net_10:+.2f} USD)")

    lines.append("\n## 3. TAKVIM YILI KIRILIMI (1.0x)")
    lines.append(f"{'Yil':6s} | {'Islem':>5s} | {'WR %':>6s} | {'Ort R':>7s} | {'PF':>5s} | {'Yil %':>8s} | {'MaxDD %':>8s} | {'Net USD':>9s}")
    lines.append("-" * 74)
    for yr, n, wr, ar, pf, yret, ymdd, netu in year_rows:
        lines.append(f"{yr:6d} | {n:5d} | {wr:5.1f}% | {ar:+6.3f}R | {pf:5.2f} | {yret:+7.2f}% | {ymdd:7.2f}% | {netu:+9.2f}")

    lines.append("\n## 4. YON (LONG/SHORT) & MAKRO REJIM (BTC 1d EMA200) KIRILIMI (1.0x)")
    lines.append(f"{'Dilim':18s} | {'Islem':>5s} | {'WR %':>6s} | {'Ort R':>7s} | {'PF':>5s} | {'Net USD':>9s}")
    lines.append("-" * 64)
    for lbl, st in (("LONG", st_long), ("SHORT", st_short), ("BULL_MACRO (>EMA)", st_bull), ("BEAR_MACRO (<=EMA)", st_bear)):
        lines.append(f"{lbl:18s} | {st['n']:5d} | {st['wr']:5.1f}% | {st['avg_r']:+6.3f}R | {st['pf']:5.2f} | {st['net_usd']:+9.2f}")

    lines.append("\n## 5. STRATEJI & SEMBOL AYRISTIRMASI (TESHIS | 1.0x)")
    lines.append(f"{'Alt-Motor':26s} | {'Islem':>5s} | {'WR %':>6s} | {'Ort R':>7s} | {'PF':>5s} | {'Getiri %':>9s} | {'MaxDD %':>8s}")
    lines.append("-" * 82)
    for lbl, rr in diag_runs:
        st = trade_stats(rr["closed_trades"])
        ret = float(rr.get("total_return_pct", rr.get("net_return_pct", 0.0)))
        mdd = float(rr.get("max_drawdown_pct", rr.get("max_dd_pct", 0.0)))
        lines.append(f"{lbl:26s} | {st['n']:5d} | {st['wr']:5.1f}% | {st['avg_r']:+6.3f}R | {st['pf']:5.2f} | {ret:+8.2f}% | {mdd:7.2f}%")

    lines.append("\n## 6. ON-KAYITLI GECIS KRITERLERI (FAZ 1.5)")
    crits = [
        ("a) Toplam islem >= 300", f"{st10['n']}", crit_a),
        ("b) 1.5x maliyette AvgR>=+0.10R ve PF>=1.20", f"AvgR={st15['avg_r']:+.3f}R, PF={st15['pf']:.2f}", crit_b),
        ("c) Blok bootstrap %95 CI alt sinir (Ort R) > 0", f"CI_lo={ci10_lo:+.4f}R", crit_c),
        ("d) En iyi 2 ayin payi <= %40", f"{top2_share_pct:.1f}%", crit_d),
        ("e) LONG ve SHORT her birinde AvgR >= 0", f"LONG={st_long['avg_r']:+.3f}R, SHORT={st_short['avg_r']:+.3f}R", crit_e),
        ("f) Pozitif yil >= %60 ve yillik MaxDD >= -%15", f"PozYil={pos_years}/{len(years_sorted)} ({pos_yr_ratio:.1f}%), EnKotuDD={worst_yr_mdd:.2f}%", crit_f),
    ]
    for desc, val, ok in crits:
        lines.append(f"  [{'PASS' if ok else 'FAIL'}] {desc:48s} | Olculen: {val}")
    lines.append(f"\nGENEL FAZ 1 KARARI: {'PASS' if all_pass else 'FAIL'}")

    out_txt = "\n".join(lines)
    REPORT_PATH.write_text(out_txt + "\n", encoding="utf-8", newline="\n")
    print("\n" + out_txt)

    # K3: trial_log.csv guncelle
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with TRIAL_LOG.open("a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            now_iso,
            "faz1_frozen_multiyear_uni_p2",
            cfg_bundle,
            f"{d_start}..{d_end}",
            f"1.0x: n={st10['n']}, AvgR={st10['avg_r']:+.3f}R, PF={st10['pf']:.2f}; 1.5x: AvgR={st15['avg_r']:+.3f}R, PF={st15['pf']:.2f}; PASS={all_pass}",
        ])
    print(f"\n[OK] {REPORT_PATH} ve {TRIAL_LOG} guncellendi.")


if __name__ == "__main__":
    main()
