from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

COMMODITY_HINTS = ("GOLD", "XAU", "BRENT", "OIL", "WTI", "PAXG", "BZ")
HORIZONS = {
    "15m": 1,
    "1h": 4,
    "4h": 16,
}


def _ms_to_utc_str(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")


def _cost_bps_for_symbol(symbol: str, crypto_bps: float, commodity_bps: float) -> float:
    upper = symbol.upper()
    return commodity_bps if any(h in upper for h in COMMODITY_HINTS) else crypto_bps


def load_db_inventory(db_path: Path) -> pd.DataFrame:
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        q = """
        SELECT symbol, timeframe, COUNT(*) AS rows,
               MIN(open_time_ms) AS min_ms, MAX(open_time_ms) AS max_ms
        FROM ohlcv
        GROUP BY symbol, timeframe
        ORDER BY timeframe, symbol
        """
        df = pd.read_sql_query(q, con)
    finally:
        con.close()
    if not df.empty:
        df["start_utc"] = df["min_ms"].map(_ms_to_utc_str)
        df["end_utc"] = df["max_ms"].map(_ms_to_utc_str)
    return df


def load_ohlcv(db_path: Path, symbol: str, timeframe: str) -> pd.DataFrame:
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        q = """
        SELECT open_time_ms, open, high, low, close, volume, close_time_ms
        FROM ohlcv
        WHERE symbol = ? AND timeframe = ?
        ORDER BY open_time_ms ASC
        """
        df = pd.read_sql_query(q, con, params=(symbol, timeframe))
    finally:
        con.close()
    return df


def add_causal_features(df: pd.DataFrame) -> pd.DataFrame:
    """Sadece bar t ve Ã¶ncesini kullanan (sÄ±fÄ±r look-ahead) temel Ã¶zellikler."""
    out = df.copy()
    prev_close = out["close"].shift(1)

    tr = pd.concat(
        [
            (out["high"] - out["low"]).abs(),
            (out["high"] - prev_close).abs(),
            (out["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    # Wilder ATR(14); ÅŸok Ã¶lÃ§Ã¼mÃ¼nde ÅŸok mumunun kendi ATR'sini ÅŸiÅŸirmemesi iÃ§in shift(1)
    out["atr14"] = tr.ewm(alpha=1.0 / 14.0, adjust=False, min_periods=14).mean()
    out["atr14_pre"] = out["atr14"].shift(1)

    # 24 saatlik (96 bar) geÃ§miÅŸ hacim medyanÄ± (bar t hariÃ§)
    out["vol_med_96"] = out["volume"].shift(1).rolling(96, min_periods=96).median()

    candle_range = out["high"] - out["low"]
    out["body_ratio"] = np.where(candle_range > 0, (out["close"] - out["open"]).abs() / candle_range, 0.0)
    out["candle_dir"] = np.where(out["close"] > out["open"], 1, np.where(out["close"] < out["open"], -1, 0))

    # Basit nedensel rejim: 20 barlÄ±k Kaufman Verimlilik OranÄ± (ER)
    net_move_20 = (out["close"] - out["close"].shift(20)).abs()
    path_20 = out["close"].diff().abs().rolling(20, min_periods=20).sum()
    out["er20"] = np.where(path_20 > 0, net_move_20 / path_20, 0.0)
    out["regime"] = np.where(out["er20"] >= 0.35, "TRENDING", "RANGING")
    return out


def extract_events_for_symbol(
    df: pd.DataFrame,
    symbol: str,
    cost_bps: float,
    holdout_ratio: float,
    cooldown_bars: int = 4,
) -> list[dict[str, Any]]:
    """IS (ilk 1 - holdout_ratio) diliminden tÃ¼m aday olaylarÄ± ve ileri getirileri Ã§Ä±karÄ±r."""
    n_total = len(df)
    is_end = int(n_total * (1.0 - holdout_ratio))
    max_h = max(HORIZONS.values())
    if is_end <= 120 + max_h:
        return []

    work = add_causal_features(df.iloc[:is_end].copy()).reset_index(drop=True)
    cost_dec = cost_bps / 10_000.0
    events: list[dict[str, Any]] = []

    def _collect(variant: str, mask: np.ndarray, directions: np.ndarray, cd: int) -> None:
        idxs = np.flatnonzero(mask)
        last_idx = -10_000
        for t in idxs:
            if t < 100 or t + max_h >= len(work):
                continue
            if t - last_idx < cd:
                continue
            direction = int(directions[t])
            if direction == 0:
                continue
            atr_val = float(work.at[t, "atr14_pre"])
            entry_px = float(work.at[t + 1, "open"])
            if not np.isfinite(atr_val) or atr_val <= 0 or not np.isfinite(entry_px) or entry_px <= 0:
                continue

            atr_pct = atr_val / entry_px
            if atr_pct <= 0:
                continue

            row: dict[str, Any] = {
                "variant": variant,
                "symbol": symbol,
                "open_time_ms": int(work.at[t, "open_time_ms"]),
                "cluster_1h": int(work.at[t, "open_time_ms"]) // 3_600_000,
                "direction": direction,
                "regime": str(work.at[t, "regime"]),
                "cost_to_atr_pct": (cost_dec / atr_pct) * 100.0,
            }
            for h_name, h_bars in HORIZONS.items():
                exit_px = float(work.at[t + h_bars, "close"])
                gross_ret = direction * ((exit_px - entry_px) / entry_px)
                net_ret = gross_ret - cost_dec
                row[f"gross_ret_{h_name}"] = gross_ret
                row[f"net_ret_{h_name}"] = net_ret
                row[f"net_r_{h_name}"] = net_ret / atr_pct

            events.append(row)
            last_idx = t

    # Aday 1: Hacim PatlamasÄ± + YÃ¶n (Momentum)
    vol_med = work["vol_med_96"].to_numpy()
    vol = work["volume"].to_numpy()
    body = work["body_ratio"].to_numpy()
    cdir = work["candle_dir"].to_numpy()
    for k in (2.5, 3.0, 4.0):
        mask = np.isfinite(vol_med) & (vol_med > 0) & (vol > k * vol_med) & (body >= 0.60) & (cdir != 0)
        _collect(f"vol_spike_mom_k{k:.1f}", mask, cdir, cd=cooldown_bars)

    # Aday 2: Ani Sert Hareket SonrasÄ± Fade (Mean Reversion)
    close_arr = work["close"].to_numpy()
    atr_pre = work["atr14_pre"].to_numpy()
    for n_bars, mult in ((1, 3.0), (2, 3.0), (4, 3.0), (4, 3.5), (4, 4.0)):
        prev_c = work["close"].shift(n_bars).to_numpy()
        move = close_arr - prev_c
        mask = np.isfinite(move) & np.isfinite(atr_pre) & (atr_pre > 0) & (np.abs(move) > mult * atr_pre)
        fade_dir = np.where(move > 0, -1, np.where(move < 0, 1, 0))
        _collect(f"shock_fade_N{n_bars}_m{mult:.1f}", mask, fade_dir, cd=max(cooldown_bars, n_bars))

    return events


def cluster_bootstrap_ci(
    values: np.ndarray,
    clusters: np.ndarray,
    n_boot: int = 2000,
    seed: int = 42,
) -> tuple[float, float, int]:
    """Korelasyonlu varlÄ±klarÄ± (BTC/ETH/SOL) aynÄ± 1h kÃ¼mede tutarak %95 gÃ¼ven aralÄ±ÄŸÄ± hesaplar."""
    uniq = np.unique(clusters)
    n_eff = len(uniq)
    if n_eff < 2:
        mean_v = float(np.mean(values)) if len(values) else 0.0
        return mean_v, mean_v, n_eff

    # Her 1h kÃ¼menin ortalama net R'si Ã¼zerinden Ã¶rnekleme (eÅŸit kÃ¼me aÄŸÄ±rlÄ±ÄŸÄ±)
    cluster_means = np.array([values[clusters == c].mean() for c in uniq], dtype=float)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, n_eff, size=(n_boot, n_eff))
    boot_means = cluster_means[idx].mean(axis=1)
    lo, hi = np.percentile(boot_means, [2.5, 97.5])
    return float(lo), float(hi), n_eff


def evaluate_slice(
    sub: pd.DataFrame,
    variant: str,
    regime_name: str,
    min_eff_n: int,
    max_cost_to_atr_pct: float,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    if sub.empty:
        return results

    med_cost_atr = float(sub["cost_to_atr_pct"].median())
    clusters = sub["cluster_1h"].to_numpy()

    for h_name in HORIZONS:
        net_r = sub[f"net_r_{h_name}"].to_numpy()
        gross_bps = float(sub[f"gross_ret_{h_name}"].mean() * 10_000.0)
        net_bps = float(sub[f"net_ret_{h_name}"].mean() * 10_000.0)
        mean_r = float(np.mean(net_r))
        win_rate = float((net_r > 0).mean() * 100.0)
        ci_lo, ci_hi, n_eff = cluster_bootstrap_ci(net_r, clusters)

        if n_eff < min_eff_n:
            verdict = "YETERSIZ_VERI"
        elif med_cost_atr > max_cost_to_atr_pct:
            verdict = "ELENDI_MALIYET"
        elif ci_lo > 0.0:
            verdict = "GO_GOLGE_ADAYI"
        else:
            verdict = "ELENDI_EDGE_YOK"

        results.append(
            {
                "variant": variant,
                "regime": regime_name,
                "horizon": h_name,
                "n_raw": int(len(sub)),
                "n_eff": int(n_eff),
                "win_rate_pct": round(win_rate, 2),
                "gross_bps": round(gross_bps, 2),
                "net_bps": round(net_bps, 2),
                "mean_net_r": round(mean_r, 4),
                "ci95_lo_r": round(ci_lo, 4),
                "ci95_hi_r": round(ci_hi, 4),
                "med_cost_atr_pct": round(med_cost_atr, 2),
                "verdict": verdict,
            }
        )
    return results


def append_experiment_log(log_path: Path, summary_rows: list[dict[str, Any]], meta: dict[str, Any]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "ts_utc": datetime.now(timezone.utc).isoformat(),
        "study": "part0_event_study",
        "meta": meta,
        "tested_combinations": len(summary_rows),
        "go_candidates": [r for r in summary_rows if r["verdict"] == "GO_GOLGE_ADAYI"],
        "rows": summary_rows,
    }
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Part 0: Salt-okunur Event Study (Hacim Patlamasi & Sert Hareket Fade)")
    parser.add_argument("--db", default="data/market_data.db", help="OHLCV SQLite yolu")
    parser.add_argument("--timeframe", default="15m", help="Test edilecek mum periyodu (varsayilan: 15m)")
    parser.add_argument("--holdout-ratio", type=float, default=0.20, help="Dokunulmayacak son tarih dilimi (varsayilan: 0.20)")
    parser.add_argument("--crypto-cost-bps", type=float, default=12.0, help="Kripto round-trip komisyon+kayma (bps)")
    parser.add_argument("--commodity-cost-bps", type=float, default=20.0, help="Emtia round-trip komisyon+kayma (bps)")
    parser.add_argument("--min-eff-n", type=int, default=30, help="Minimum efektif (1h kume) olay sayisi")
    parser.add_argument("--max-cost-atr-pct", type=float, default=15.0, help="Maksimum kabul edilebilir maliyet/ATR yuzdesi")
    parser.add_argument("--log-file", default="data/experiment_log.jsonl", help="Coklu test deney defteri")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        raise SystemExit(f"DB bulunamadi: {db_path}")

    inv = load_db_inventory(db_path)
    print("\n=== OHLCV VERI ENVANTERI ===")
    print(inv[["symbol", "timeframe", "rows", "start_utc", "end_utc"]].to_string(index=False))

    tf_inv = inv[inv["timeframe"] == args.timeframe]
    if tf_inv.empty:
        raise SystemExit(f"Timeframe bulunamadi: {args.timeframe}")

    all_events: list[dict[str, Any]] = []
    for sym in tf_inv["symbol"].tolist():
        df = load_ohlcv(db_path, sym, args.timeframe)
        cost_bps = _cost_bps_for_symbol(sym, args.crypto_cost_bps, args.commodity_cost_bps)
        ev = extract_events_for_symbol(df, sym, cost_bps=cost_bps, holdout_ratio=args.holdout_ratio)
        all_events.extend(ev)

    if not all_events:
        raise SystemExit("IS diliminde hic olay bulunamadi (veri cok kisa olabilir).")

    ev_df = pd.DataFrame(all_events)
    summary_rows: list[dict[str, Any]] = []

    for variant in sorted(ev_df["variant"].unique()):
        v_df = ev_df[ev_df["variant"] == variant]
        for reg in ("ALL", "TRENDING", "RANGING"):
            sub = v_df if reg == "ALL" else v_df[v_df["regime"] == reg]
            summary_rows.extend(
                evaluate_slice(
                    sub,
                    variant=variant,
                    regime_name=reg,
                    min_eff_n=args.min_eff_n,
                    max_cost_to_atr_pct=args.max_cost_atr_pct,
                )
            )

    res_df = pd.DataFrame(summary_rows)

    print(
        f"\n=== PART 0 EVENT STUDY SONUCLARI (TF={args.timeframe} | IS=%{int((1-args.holdout_ratio)*100)} "
        f"| Holdout=%{int(args.holdout_ratio*100)} KORUNDU) ==="
    )
    print(res_df.to_string(index=False))

    go_df = res_df[res_df["verdict"] == "GO_GOLGE_ADAYI"].sort_values("ci95_lo_r", ascending=False)
    print("\n=== GO / NO-GO OZETI ===")
    print(f"Toplam test edilen kombinasyon (coklu test sayaci): {len(res_df)}")
    print(f"Kapidan gecen (GO_GOLGE_ADAYI): {len(go_df)}")
    if not go_df.empty:
        print(go_df.to_string(index=False))
    else:
        print("Hicbir aday net R %95 CI > 0 kapÄ±sÄ±nÄ± gecemedi -> Strateji YAZILMAYACAK.")

    append_experiment_log(
        Path(args.log_file),
        summary_rows,
        meta={
            "db": str(db_path),
            "timeframe": args.timeframe,
            "holdout_ratio": args.holdout_ratio,
            "crypto_cost_bps": args.crypto_cost_bps,
            "commodity_cost_bps": args.commodity_cost_bps,
            "symbols": tf_inv["symbol"].tolist(),
        },
    )
    print(f"\nDeney defterine kaydedildi: {args.log_file}")


if __name__ == "__main__":
    main()
