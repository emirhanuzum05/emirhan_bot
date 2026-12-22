"""Faz 2.1-2.5: Filtre Hunisi, Kurulum Epizodu, Veto Karsi-Olgusu, Slot Dolulugu ve Saat Permutasyon Testi."""
from __future__ import annotations

import csv
import math
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

import scripts.run_step5_unified_portfolio_backtest as s5
from src.observability.fingerprint import build_fingerprint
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
from src.strategy.signal_engine import SignalFunnelTracker

ROOT = Path.cwd()
DB_1Y = ROOT / "data/market_data.db"
DB_MULTI = ROOT / "data/market_data_multiyear.db"
REPORT_PATH = ROOT / "reports/faz2_funnel_report.md"
TRIAL_LOG = ROOT / "reports/trial_log.csv"

EPISODE_GAP_MS = 4 * 3600 * 1000  # On-kayitli kural: <= 4 saat (16 x 15m bar) ayni kurulum epizodu


def load_dataset(config: Any, db_path: Path):
    storage = s5.MarketDataStorage(db_path=db_path)
    swing_frames, swing_profiles, mr_frames_4h = {}, {}, {}
    bars_15m_by_sym, funding_lookup, max_lev_by_sym = {}, {}, {}

    for asset, sym in s5.CRYPTO_SYMBOLS:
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

        if asset in ("ETH", "SOL"):
            fr_map = {}
            for tf in ("1d", "4h", "1h", "15m"):
                raw_tf = raw_15m if tf == "15m" else (raw_4h if tf == "4h" else storage.load_ohlcv(sym, tf).sort_values("open_time_ms").reset_index(drop=True))
                fr_map[tf] = s5.prepare_timeframe_frame(
                    raw_tf, config.strategy,
                    funding_df=f_df if tf == "1h" else None,
                    derivatives_df=None,
                    include_derivatives=(tf == "1h"),
                )
            swing_frames[asset] = fr_map
            swing_profiles[asset] = prof

    timeline_15m = sorted({ts for bm in bars_15m_by_sym.values() for ts in sorted(bm.keys())[s5.WARMUP_BARS_15M:]})
    return swing_frames, swing_profiles, mr_frames_4h, bars_15m_by_sym, funding_lookup, max_lev_by_sym, timeline_15m


def measure_swing_funnel(config: Any, swing_frames: dict, swing_profiles: dict) -> SignalFunnelTracker:
    engine = s5._build_signal_engine(config)
    tracker = SignalFunnelTracker()
    for asset in ("ETH", "SOL"):
        fr = swing_frames[asset]
        prof = swing_profiles[asset]
        df_15m = fr["15m"]
        close_1d = fr["1d"]["close_time_ms"].to_numpy(dtype=np.int64)
        close_4h = fr["4h"]["close_time_ms"].to_numpy(dtype=np.int64)
        close_1h = fr["1h"]["close_time_ms"].to_numpy(dtype=np.int64)
        last_sig_by_dir: dict[SignalDirection, datetime] = {}

        for pos in range(s5.WARMUP_BARS_15M, len(df_15m)):
            row_15m = df_15m.iloc[pos]
            entry_close_ms = int(row_15m["close_time_ms"])
            p1d = get_latest_closed_row_pos(close_1d, entry_close_ms)
            p4h = get_latest_closed_row_pos(close_4h, entry_close_ms)
            p1h = get_latest_closed_row_pos(close_1h, entry_close_ms)
            if p1d is None or p4h is None or p1h is None:
                continue
            sig = engine.evaluate_snapshot(
                asset=asset,
                profile=prof,
                row_1d=fr["1d"].iloc[p1d],
                row_4h=fr["4h"].iloc[p4h],
                row_1h=fr["1h"].iloc[p1h],
                row_15m=row_15m,
                prev_15m=df_15m.iloc[pos - 1],
                last_signal_time_by_dir=last_sig_by_dir,
                funnel_tracker=tracker,
            )
            if sig.is_actionable and sig.generated_at_utc is not None:
                last_sig_by_dir[sig.direction] = sig.generated_at_utc
    return tracker


def group_episodes(signals_by_ts: dict[int, list[dict[str, Any]]], strategy_id: str) -> list[dict[str, Any]]:
    """Ayni (strategy_id, symbol, direction) icinde <= 4h aralikli sinyalleri tek epizoda indirir."""
    flat = []
    for ts_ms, lst in sorted(signals_by_ts.items()):
        for s in lst:
            flat.append((ts_ms, s))
    last_ts: dict[tuple[str, str, str], int] = {}
    episodes = []
    for ts_ms, s in flat:
        key = (strategy_id, str(s["symbol"]).upper(), str(s["direction"]).upper())
        if key not in last_ts or (ts_ms - last_ts[key]) > EPISODE_GAP_MS:
            episodes.append({"ts_ms": ts_ms, "strategy_id": strategy_id, **s})
        last_ts[key] = ts_ms
    return episodes


def sim_single_signal_shadow(
    sig: dict[str, Any],
    sig_ts_ms: int,
    bars_sorted_ts: list[int],
    bars_map: dict[int, tuple[float, float, float, float, int]],
    funding_lookup: dict[str, tuple[np.ndarray, np.ndarray]],
) -> dict[str, Any] | None:
    """Portfoy limitlerinden bagimsiz, UNI_P2 broker kurallariyla tekil golge islem simulasyonu (1.0x maliyet)."""
    sym = str(sig["symbol"]).upper()
    is_long = str(sig["direction"]).upper() == "LONG"
    is_swing = sig["strategy_id"] == "swing_v1"
    def _pick(d: dict, *keys: str, default: float | None = None) -> float:
        for k in keys:
            if k in d and d[k] is not None:
                return float(d[k])
        if default is not None:
            return float(default)
        raise KeyError(f"Beklenen anahtarlar {keys} bulunamadi; mevcut={list(d.keys())}")

    lim_px = _pick(sig, "limit_px", "limit_price", "lim_px", "entry_price", "entry")
    sl_px = _pick(sig, "stop_loss", "sl_px", "sl")
    tp1_px = _pick(sig, "tp1", "tp1_px")
    tp2_px = _pick(sig, "tp2", "tp2_px", default=tp1_px)
    tp3_px = _pick(sig, "tp3", "tp3_px", default=tp1_px)
    expiry_bars = 4 if is_swing else 16
    max_hold = 192 if is_swing else 96  # 48h swing, 96h MR (24 x 4h = 96 x 15m -> 384 x 15m)
    if not is_swing:
        max_hold = 384

    start_i = int(np.searchsorted(bars_sorted_ts, sig_ts_ms, side="right"))
    tt_frac = 0.0001  # 1.0 bps trade-through
    maker_fee = 0.0002
    taker_fee = 0.0005
    slip_frac = 0.0003

    # 1) Pasif limit dolum beklemesi
    fill_i = None
    for k in range(expiry_bars):
        idx = start_i + k
        if idx >= len(bars_sorted_ts):
            return None
        b_open, b_high, b_low, b_close, _ = bars_map[bars_sorted_ts[idx]]
        if is_long:
            if b_open <= lim_px or b_open >= tp1_px or b_open <= sl_px:
                return None  # gap-cancel veya kacirma
            if b_low < lim_px * (1.0 - tt_frac):
                fill_i = idx
                break
        else:
            if b_open >= lim_px or b_open <= tp1_px or b_open >= sl_px:
                return None
            if b_high > lim_px * (1.0 + tt_frac):
                fill_i = idx
                break
    if fill_i is None:
        return None

    entry_ms = bars_sorted_ts[fill_i]
    entry_px = lim_px
    stop_dist = abs(entry_px - sl_px)
    if stop_dist <= 1e-12:
        return None

    # 2) Pozisyon yasam dongusu (1R biriminde net sonuc)
    rem = 1.0
    cur_sl = sl_px
    tp1_hit, tp2_hit = False, False
    realized_r = -(entry_px / stop_dist) * maker_fee  # giris maker komisyonu
    exit_ms = entry_ms

    for step in range(max_hold + 1):
        idx = fill_i + step
        if idx >= len(bars_sorted_ts):
            break
        b_open, b_high, b_low, b_close, b_close_ms = bars_map[bars_sorted_ts[idx]]
        exit_ms = b_close_ms

        # SL kontrolu (once SL)
        sl_hit = (b_low <= cur_sl) if is_long else (b_high >= cur_sl)
        if sl_hit:
            raw_sl = min(b_open, cur_sl) if is_long else max(b_open, cur_sl)
            exec_sl = raw_sl * (1.0 - slip_frac) if is_long else raw_sl * (1.0 + slip_frac)
            leg_r = ((exec_sl - entry_px) if is_long else (entry_px - exec_sl)) / stop_dist
            fee_r = (exec_sl / stop_dist) * taker_fee
            realized_r += rem * (leg_r - fee_r)
            rem = 0.0
            break

        if step == 0:
            continue  # dolum mumunda TP sayma

        if is_swing:
            tp1_now, tp2_now = False, False
            if (not tp1_hit) and ((b_high >= tp1_px) if is_long else (b_low <= tp1_px)):
                leg_r = abs(tp1_px - entry_px) / stop_dist
                realized_r += 0.40 * (leg_r - (tp1_px / stop_dist) * maker_fee)
                rem -= 0.40
                tp1_hit, tp1_now = True, True
            if tp1_hit and (not tp2_hit) and rem > 1e-9 and ((b_high >= tp2_px) if is_long else (b_low <= tp2_px)):
                leg_r = abs(tp2_px - entry_px) / stop_dist
                realized_r += 0.30 * (leg_r - (tp2_px / stop_dist) * maker_fee)
                rem -= 0.30
                tp2_hit, tp2_now = True, True
            if tp2_hit and rem > 1e-9 and ((b_high >= tp3_px) if is_long else (b_low <= tp3_px)):
                leg_r = abs(tp3_px - entry_px) / stop_dist
                realized_r += rem * (leg_r - (tp3_px / stop_dist) * maker_fee)
                rem = 0.0
                break
            if tp2_now:
                cur_sl = max(cur_sl, tp1_px) if is_long else min(cur_sl, tp1_px)
            elif tp1_now:
                cur_sl = max(cur_sl, entry_px) if is_long else min(cur_sl, entry_px)
        else:
            if (b_high >= tp1_px) if is_long else (b_low <= tp1_px):
                leg_r = abs(tp1_px - entry_px) / stop_dist
                realized_r += rem * (leg_r - (tp1_px / stop_dist) * maker_fee)
                rem = 0.0
                break

        if step == max_hold and rem > 1e-9:
            exec_ex = b_close * (1.0 - slip_frac) if is_long else b_close * (1.0 + slip_frac)
            leg_r = ((exec_ex - entry_px) if is_long else (entry_px - exec_ex)) / stop_dist
            realized_r += rem * (leg_r - (exec_ex / stop_dist) * taker_fee)
            rem = 0.0
            break

    # 8h funding
    if sym in funding_lookup:
        ft, fr = funding_lookup[sym]
        j0 = int(np.searchsorted(ft, entry_ms, side="right"))
        j1 = int(np.searchsorted(ft, exit_ms, side="right"))
        if j1 > j0:
            tot_f = float(np.sum(fr[j0:j1]))
            realized_r += (-1.0 if is_long else 1.0) * (entry_px / stop_dist) * tot_f

    return {"symbol": sym, "strategy_id": sig["strategy_id"], "entry_ms": entry_ms, "exit_ms": exit_ms, "net_r": realized_r}


def run_hour_permutation_test(trades: list[dict[str, Any]], n_perm: int = 10_000, seed: int = 42) -> dict[str, Any]:
    r_vals = np.array([float(t["net_r"]) for t in trades], dtype=float)
    blocks = np.array([
        (datetime.fromtimestamp(int(t["entry_ts_ms"]) / 1000.0, tz=timezone.utc).hour // 4)
        for t in trades
    ], dtype=int)
    rng = np.random.default_rng(seed)

    obs_means = {}
    obs_counts = {}
    for b in range(6):
        m = r_vals[blocks == b]
        obs_counts[b] = len(m)
        obs_means[b] = float(np.mean(m)) if len(m) > 0 else 0.0

    obs_20 = obs_means[5]  # 20:00-23:59 UTC
    obs_min = min(obs_means.values())
    cnt_20_le = 0
    cnt_min_le = 0
    for _ in range(n_perm):
        perm_r = rng.permutation(r_vals)
        p_means = [float(np.mean(perm_r[blocks == b])) if obs_counts[b] > 0 else 0.0 for b in range(6)]
        if p_means[5] <= obs_20:
            cnt_20_le += 1
        if min(p_means) <= obs_min:
            cnt_min_le += 1

    raw_p_20 = (cnt_20_le + 1) / (n_perm + 1)
    bonf_p_20 = min(1.0, raw_p_20 * 6.0)
    fwer_p_min = (cnt_min_le + 1) / (n_perm + 1)
    return {
        "obs_counts": obs_counts,
        "obs_means": obs_means,
        "raw_p_20": raw_p_20,
        "bonf_p_20": bonf_p_20,
        "fwer_p_min": fwer_p_min,
    }


def analyze_dataset(label: str, config: Any, db_path: Path) -> list[str]:
    t0 = time.time()
    print(f"\n[FAZ 2] {label} yukleniyor ({db_path.name})...", flush=True)
    sw_fr, sw_pr, mr_fr, b15, flook, mlev, tl = load_dataset(config, db_path)
    d0 = datetime.fromtimestamp(tl[0] / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
    d1 = datetime.fromtimestamp(tl[-1] / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")

    # 2.1 Filtre Hunisi (SignalEngine)
    print(f"  [2.1] SignalEngine filtre hunisi olculuyor...", flush=True)
    funnel = measure_swing_funnel(config, sw_fr, sw_pr)

    # 2.2 Ham sinyal & Kurulum Epizodlari + UNI_P2 simulasyonu
    sw_ts, _, mr_ts = s5._precompute_causal_signals(config, sw_fr, sw_pr, mr_fr, tl)
    ep_sw = group_episodes(sw_ts, "swing_v1")
    ep_mr = group_episodes(mr_ts, "mean_rev_4h_v1")
    all_eps = sorted(ep_sw + ep_mr, key=lambda x: x["ts_ms"])

    scen = s5.UnifiedScenario("UNI_P2", "UNI_P2", True, "exp_c1", 2.0, 1.5, 3, 2, 1.0, 0.75)
    sim_res = s5.run_unified_simulation(
        scenario=scen, bars_15m_by_sym=b15, mr_frames_4h=mr_fr, funding_lookup=flook,
        max_lev_by_sym=mlev, swing_by_ts=sw_ts, mr_by_ts=mr_ts, timeline_15m=tl,
        cost_mult=1.0, n_trials=65, include_details=True,
    )
    closed_tr = sim_res["closed_trades"]
    app_cnt = sim_res.get("approved_counts", {})
    veto_cnt = sim_res.get("veto_counts", {})

    # 2.3 & 2.4 Slot dolulugu & Veto karsi-olgusu (kapanan islemlerin araliklarindan gercek slot durumu)
    # Her 15m barda kac acik pozisyon ve toplam kripto heat var?
    # Kapanan islemler uzerinden acik pozisyon heat zaman serisi (hizli ve deterministik)
    tl_arr = np.array(tl, dtype=np.int64)
    open_cnt_arr = np.zeros(len(tl), dtype=np.int16)
    heat_arr = np.zeros(len(tl), dtype=np.float32)
    sym_busy: dict[str, np.ndarray] = {s: np.zeros(len(tl), dtype=bool) for _, s in s5.CRYPTO_SYMBOLS}

    for tr in closed_tr:
        i0 = int(np.searchsorted(tl_arr, int(tr["entry_ts_ms"]), side="left"))
        i1 = int(np.searchsorted(tl_arr, int(tr["exit_ts_ms"]), side="right"))
        r_val = 1.0 if tr["strategy_id"] == "swing_v1" else 0.75
        open_cnt_arr[i0:i1] += 1
        heat_arr[i0:i1] += r_val
        sym_busy[str(tr["symbol"]).upper()][i0:i1] = True

    slot_full_mask = (heat_arr >= 1.50 - 1e-6) | (open_cnt_arr >= 3)
    slot_full_pct = float(np.mean(slot_full_mask) * 100.0)

    # Epizodlari slot dolu / bos ve veto nedenine gore sinifla + golge simule et
    ep_when_full = 0
    ep_when_free = 0
    vetoed_eps_by_reason: dict[str, list[dict[str, Any]]] = defaultdict(list)

    # Onaylanan islem giris zamanlari (epizod eslestirme icin: epizod ts'den sonraki 4h icinde ayni sym+strat girdiyse onayli)
    tr_by_key: dict[tuple[str, str], list[int]] = defaultdict(list)
    for tr in closed_tr:
        tr_by_key[(tr["strategy_id"], str(tr["symbol"]).upper())].append(int(tr["entry_ts_ms"]))

    sorted_ts_by_sym = {s: sorted(bm.keys()) for s, bm in b15.items()}

    for ep in all_eps:
        t_idx = int(np.searchsorted(tl_arr, ep["ts_ms"], side="left"))
        if t_idx >= len(tl_arr):
            continue
        is_full = bool(slot_full_mask[t_idx])
        if is_full:
            ep_when_full += 1
        else:
            ep_when_free += 1

        # Bu epizod gercek portfoyde isleme donustu mu?
        key = (ep["strategy_id"], str(ep["symbol"]).upper())
        matched = any(0 <= (ent - ep["ts_ms"]) <= 4 * 3600 * 1000 for ent in tr_by_key.get(key, []))
        if matched:
            continue

        # Neden veto edildi (yaklasik siniflama: MAX_PER_ASSET vs HEAT/SLOT vs LIMIT_UNFILLED)
        if sym_busy[str(ep["symbol"]).upper()][t_idx]:
            reason = "MAX_PER_ASSET"
        elif is_full or (heat_arr[t_idx] + (1.0 if ep["strategy_id"] == "swing_v1" else 0.75) > 1.50 + 1e-6):
            reason = "CORR_HEAT_OR_SLOT_CAP"
        else:
            reason = "LIMIT_UNFILLED_OR_OTHER"

        sh = sim_single_signal_shadow(ep, ep["ts_ms"], sorted_ts_by_sym[str(ep["symbol"]).upper()], b15[str(ep["symbol"]).upper()], flook)
        if sh is not None:
            vetoed_eps_by_reason[reason].append(sh)

    # 2.5 Saat dilimi permutasyon testi
    perm_res = run_hour_permutation_test(closed_tr, n_perm=10_000, seed=42)

    out = []
    out.append(f"\n{'='*76}\n## {label} ({d0} -> {d1} | {len(tl)} x 15m bar | {time.time()-t0:.1f}s)\n{'='*76}")

    out.append("\n### 2.1 SignalEngine Filtre Hunisi (ETH + SOL | Shadow Tek Engel)")
    out.append(f"{'Kapi':24s} | {'Ulasan':>9s} | {'Elenen':>9s} | {'Eleme %':>7s} | {'Tek Engel':>9s}")
    out.append("-" * 68)
    for g in SignalFunnelTracker.GATES:
        rch = funnel.reached[g]
        vet = funnel.vetoed[g]
        pct = (vet / rch * 100.0) if rch > 0 else 0.0
        out.append(f"{g:24s} | {rch:9d} | {vet:9d} | {pct:6.2f}% | {funnel.sole_blocker[g]:9d}")
    out.append(f"Toplam Bar: {funnel.total_bars} | Tum Kapilari Gecen (Actionable): {funnel.passed_all}")

    out.append("\n### 2.2 Ham Sinyal -> Kurulum Epizodu (<=4h) -> Coordinator -> Dolum")
    out.append(f"  Swing (ETH+SOL)   | Ham: {sum(len(v) for v in sw_ts.values()):4d} -> Epizod: {len(ep_sw):4d} -> Coordinator Onay: {app_cnt.get('swing_v1', 0):4d} -> Dolum: {sum(1 for t in closed_tr if t['strategy_id']=='swing_v1'):4d}")
    out.append(f"  MR EXP-C1 (3 coin)| Ham: {sum(len(v) for v in mr_ts.values()):4d} -> Epizod: {len(ep_mr):4d} -> Coordinator Onay: {app_cnt.get('mean_rev_4h_v1', 0):4d} -> Dolum: {sum(1 for t in closed_tr if t['strategy_id']=='mean_rev_4h_v1'):4d}")
    out.append(f"  Coordinator Ham Vetolari: {dict(veto_cnt)}")

    out.append("\n### 2.3 Veto Karsi-Olgusu (Shadow, Portfoy Limiti Olmadan | 1.0x Maliyet)")
    out.append(f"{'Veto Grubu':26s} | {'Dolan':>5s} | {'WR %':>6s} | {'Ort R':>8s} | {'Toplam R':>9s}")
    out.append("-" * 64)
    for rsn in ("CORR_HEAT_OR_SLOT_CAP", "MAX_PER_ASSET", "LIMIT_UNFILLED_OR_OTHER"):
        g = vetoed_eps_by_reason.get(rsn, [])
        if not g:
            out.append(f"{rsn:26s} | {0:5d} |   0.0% |  +0.000R |    +0.00R")
            continue
        rv = np.array([x["net_r"] for x in g], dtype=float)
        wr = float(np.mean(rv > 0.0) * 100.0)
        out.append(f"{rsn:26s} | {len(g):5d} | {wr:5.1f}% | {float(np.mean(rv)):+7.3f}R | {float(np.sum(rv)):+8.2f}R")

    out.append("\n### 2.4 Slot Dolulugu (Kripto Defteri)")
    out.append(f"  Slot Dolu (heat>=1.5R veya open>=3) Zaman Orani : %{slot_full_pct:.2f}")
    out.append(f"  Slot Doluyken Gelen Epizod                      : {ep_when_full} / {len(all_eps)} (%{ep_when_full/max(1,len(all_eps))*100:.1f})")
    out.append(f"  Slot Bosken Gelen Epizod                        : {ep_when_free} / {len(all_eps)} (%{ep_when_free/max(1,len(all_eps))*100:.1f})")

    out.append("\n### 2.5 Saat Dilimi Permutasyon Testi (10,000 Tekrar | 6 UTC Blogu)")
    for b in range(6):
        out.append(f"  {b*4:02d}:00-{b*4+3:02d}:59 UTC | Islem: {perm_res['obs_counts'][b]:3d} | Ort R: {perm_res['obs_means'][b]:+.3f}R")
    out.append(f"  20:00-23:59 UTC Ham p-degeri                    : {perm_res['raw_p_20']:.4f}")
    out.append(f"  20:00-23:59 UTC Bonferroni (x6) p-degeri        : {perm_res['bonf_p_20']:.4f}")
    out.append(f"  6 Dilim En Kotu Blok FWER p-degeri              : {perm_res['fwer_p_min']:.4f}")
    return out


def main() -> None:
    fp_s = build_fingerprint("config/strategy.yaml")
    fp_t = build_fingerprint("config/settings.yaml")
    fp_a = build_fingerprint("config/assets.yaml")
    cfg_bundle = f"strat:{fp_s.config_hash}|set:{fp_t.config_hash}|ast:{fp_a.config_hash}"
    config = s5.load_config(config_dir=ROOT / "config", env_file=None)

    lines = [
        "# FAZ 2 ? FILTRE HUNISI, EPIZOD, VETO KARSI-OLGUSU & SAAT TESTI",
        f"git_sha={fp_s.git_sha} | {cfg_bundle}",
    ]
    lines.extend(analyze_dataset("SON 1 YIL (market_data.db)", config, DB_1Y))
    lines.extend(analyze_dataset("7 YIL COK YILLI (market_data_multiyear.db)", config, DB_MULTI))

    txt = "\n".join(lines) + "\n"
    REPORT_PATH.write_text(txt, encoding="utf-8", newline="\n")
    print(txt)

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with TRIAL_LOG.open("a", encoding="utf-8", newline="") as f:
        csv.writer(f).writerow([now_iso, "faz2_funnel_and_counterfactual", cfg_bundle, "1y+7y", "Davranis degismedi; 2.1-2.5 huni, epizod, veto shadow, slot, saat permutasyon"])
    print(f"[OK] {REPORT_PATH} ve {TRIAL_LOG} guncellendi.")


if __name__ == "__main__":
    main()
