from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src.data.storage import MarketDataStorage
from src.observability.shadow_ledger import evaluate_triple_barrier_path
from src.strategy.regime_hysteresis import classify_regime_series

DB_PATH = Path("data/market_data.db")
LOG_PATH = Path("data/experiment_log.jsonl")
SYMBOLS = [
    ("BTCUSDT", "crypto", 6.0),
    ("ETHUSDT", "crypto", 6.0),
    ("SOLUSDT", "crypto", 6.0),
    ("XAUUSDT", "commodity", 14.0),
    ("BZUSDT", "commodity", 14.0),
]


def _prepare_df(df: pd.DataFrame) -> pd.DataFrame:
    out = classify_regime_series(df)
    close = out["close"].astype(float)
    mean20 = close.rolling(20, min_periods=20).mean()
    std20 = close.rolling(20, min_periods=20).std(ddof=0)
    out["zscore20"] = np.where(std20 > 0, (close - mean20) / std20, np.nan)
    out["donch_hi20"] = out["high"].astype(float).rolling(20, min_periods=20).max().shift(1)
    out["donch_lo20"] = out["low"].astype(float).rolling(20, min_periods=20).min().shift(1)
    out["squeeze_recent3"] = out["hyst_squeeze_active"].rolling(3, min_periods=1).max().astype(bool)
    return out


def _eval_signals(
    df: pd.DataFrame,
    indices: list[tuple[int, str]],
    *,
    sl_mult: float,
    tp_mult: float,
    max_bars: int,
    cost_bps: float,
    cooldown_bars: int = 4,
) -> dict[str, Any]:
    net_rs: list[float] = []
    cost_ratios: list[float] = []
    last_taken = -999999

    for idx, direction in indices:
        if idx - last_taken < cooldown_bars:
            continue
        row = df.iloc[idx]
        entry = float(row["close"])
        atr = float(row["atr"]) if pd.notna(row.get("atr")) else 0.0
        if entry <= 0 or atr <= 0:
            continue

        sl = entry - sl_mult * atr if direction == "LONG" else entry + sl_mult * atr
        tp = entry + tp_mult * atr if direction == "LONG" else entry - tp_mult * atr
        if sl <= 0 or tp <= 0:
            continue

        future = df.iloc[idx + 1 : idx + 1 + max_bars]
        res = evaluate_triple_barrier_path(
            direction=direction,
            entry_price=entry,
            sl_price=sl,
            tp_price=tp,
            max_bars=max_bars,
            atr_at_entry=atr,
            cost_bps=cost_bps,
            future_bars=future,
        )
        if res is None:
            continue
        _status, _exit_px, _exit_iso, _gross_r, net_r, c_to_atr, _bars = res
        net_rs.append(float(net_r))
        cost_ratios.append(float(c_to_atr))
        last_taken = idx

    n = len(net_rs)
    if n == 0:
        return {"n": 0, "wr": 0.0, "avg_r": 0.0, "tot_r": 0.0, "pf": 0.0, "cost_atr": 0.0}

    arr = np.array(net_rs, dtype=float)
    wins = arr[arr > 0]
    losses = -arr[arr < 0]
    pf = float(wins.sum() / losses.sum()) if losses.sum() > 0 else float("inf")
    return {
        "n": n,
        "wr": round(float((arr > 0).mean() * 100.0), 1),
        "avg_r": round(float(arr.mean()), 4),
        "tot_r": round(float(arr.sum()), 2),
        "pf": round(pf, 2) if np.isfinite(pf) else 99.0,
        "cost_atr": round(float(np.mean(cost_ratios)) * 100.0, 1),
    }


def run_study() -> None:
    if not DB_PATH.exists():
        raise FileNotFoundError(f"Veritabani yok: {DB_PATH}")

    storage = MarketDataStorage(db_path=DB_PATH)
    summary_rows: list[dict[str, Any]] = []

    for tf in ("1h", "4h"):
        for strategy_name in ("MEAN_REV_RANGING", "SQUEEZE_BREAKOUT"):
            param_grid = (
                [(1.5, 1.5, 16), (2.0, 2.0, 24)]
                if strategy_name == "MEAN_REV_RANGING"
                else [(1.5, 3.0, 24), (2.0, 3.5, 32)]
            )
            for sl_m, tp_m, max_b in param_grid:
                is_rs: list[float] = []
                oos_rs: list[float] = []
                is_c: list[float] = []

                for sym, _cls, cost_bps in SYMBOLS:
                    raw = storage.load_ohlcv(sym, tf)
                    if raw is None or len(raw) < 250:
                        continue
                    df = _prepare_df(raw)
                    split = int(len(df) * 0.80)

                    def _collect(start: int, end: int) -> list[tuple[int, str]]:
                        cands: list[tuple[int, str]] = []
                        for i in range(max(130, start), end - 2):
                            r = df.iloc[i]
                            if strategy_name == "MEAN_REV_RANGING":
                                if r["hyst_regime"] != "RANGING":
                                    continue
                                z = r["zscore20"]
                                if pd.isna(z):
                                    continue
                                if z <= -2.0:
                                    cands.append((i, "LONG"))
                                elif z >= 2.0:
                                    cands.append((i, "SHORT"))
                            else:
                                if not bool(r["squeeze_recent3"]):
                                    continue
                                if r["hyst_regime"] == "HIGH_VOL_SHOCK":
                                    continue
                                hi = r["donch_hi20"]
                                lo = r["donch_lo20"]
                                cl = float(r["close"])
                                if pd.notna(hi) and cl > float(hi):
                                    cands.append((i, "LONG"))
                                elif pd.notna(lo) and cl < float(lo):
                                    cands.append((i, "SHORT"))
                        return cands

                    is_m = _eval_signals(
                        df.iloc[:split].reset_index(drop=True),
                        _collect(130, split),
                        sl_mult=sl_m,
                        tp_mult=tp_m,
                        max_bars=max_b,
                        cost_bps=cost_bps,
                    )
                    oos_m = _eval_signals(
                        df.iloc[split:].reset_index(drop=True),
                        [(idx - split, d) for idx, d in _collect(split, len(df))],
                        sl_mult=sl_m,
                        tp_mult=tp_m,
                        max_bars=max_b,
                        cost_bps=cost_bps,
                    )
                    if is_m["n"] > 0:
                        is_rs.extend([is_m["avg_r"]] * is_m["n"])
                        is_c.append(is_m["cost_atr"])
                    if oos_m["n"] > 0:
                        oos_rs.extend([oos_m["avg_r"]] * oos_m["n"])

                is_n = len(is_rs)
                oos_n = len(oos_rs)
                is_avg = round(float(np.mean(is_rs)), 4) if is_n else 0.0
                oos_avg = round(float(np.mean(oos_rs)), 4) if oos_n else 0.0
                is_tot = round(float(np.sum(is_rs)), 2) if is_n else 0.0
                oos_tot = round(float(np.sum(oos_rs)), 2) if oos_n else 0.0
                avg_cost = round(float(np.mean(is_c)), 1) if is_c else 0.0

                go = is_n >= 20 and is_avg > 0.05 and avg_cost < 15.0
                summary_rows.append(
                    {
                        "strategy": strategy_name,
                        "tf": tf,
                        "params": f"SL={sl_m}/TP={tp_m}/B={max_b}",
                        "is_n": is_n,
                        "is_avg_r": is_avg,
                        "is_tot_r": is_tot,
                        "oos_n": oos_n,
                        "oos_avg_r": oos_avg,
                        "oos_tot_r": oos_tot,
                        "cost_atr_pct": avg_cost,
                        "verdict": "GO" if go else "NO_GO",
                    }
                )

    print("\n=== P3 EVENT STUDY SONUCLARI (1h & 4h | Maker Maliyet | 80/20 IS-OOS) ===")
    header = f"{'STRATEJI':<18} {'TF':<3} {'PARAM':<16} {'IS_N':>5} {'IS_AVG':>8} {'IS_TOT':>8} {'OOS_N':>5} {'OOS_AVG':>8} {'COST/ATR':>8} {'KARAR':<6}"
    print(header)
    print("-" * len(header))
    for r in summary_rows:
        print(
            f"{r['strategy']:<18} {r['tf']:<3} {r['params']:<16} "
            f"{r['is_n']:>5} {r['is_avg_r']:>+8.4f} {r['is_tot_r']:>+8.2f} "
            f"{r['oos_n']:>5} {r['oos_avg_r']:>+8.4f} {r['cost_atr_pct']:>7.1f}% {r['verdict']:<6}"
        )

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {
                    "ts_utc": datetime.now(timezone.utc).isoformat(),
                    "experiment": "p3_part1_event_study_1h_4h",
                    "results": summary_rows,
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    print(f"\n[OK] Sonuclar kaydedildi: {LOG_PATH}")


if __name__ == "__main__":
    run_study()
