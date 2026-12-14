from __future__ import annotations

import numpy as np
import pandas as pd

from scripts.event_study_p3 import DB_PATH, SYMBOLS, _eval_signals, _prepare_df
from src.data.storage import MarketDataStorage


def run_diag() -> None:
    storage = MarketDataStorage(db_path=DB_PATH)

    print("\n=== 1) 4h MEAN_REV_RANGING SEMBOL KIRILIMI (SL=2.0 / TP=2.0 / B=24) ===")
    print(f"{'SEMBOL':<10} {'IS_N':>5} {'IS_WR':>7} {'IS_AVG':>8} {'IS_PF':>6} {'OOS_N':>6} {'OOS_AVG':>8} {'COST/ATR':>8}")
    print("-" * 66)

    for sym, _cls, cost_bps in SYMBOLS:
        raw = storage.load_ohlcv(sym, "4h")
        if raw is None or len(raw) < 250:
            continue
        df = _prepare_df(raw)
        split = int(len(df) * 0.80)

        def _mr(start: int, end: int) -> list[tuple[int, str]]:
            out = []
            for i in range(max(130, start), end - 2):
                r = df.iloc[i]
                if r["hyst_regime"] != "RANGING":
                    continue
                z = r["zscore20"]
                if pd.isna(z):
                    continue
                if z <= -2.0:
                    out.append((i, "LONG"))
                elif z >= 2.0:
                    out.append((i, "SHORT"))
            return out

        is_m = _eval_signals(df.iloc[:split].reset_index(drop=True), _mr(130, split), sl_mult=2.0, tp_mult=2.0, max_bars=24, cost_bps=cost_bps)
        oos_m = _eval_signals(df.iloc[split:].reset_index(drop=True), [(i - split, d) for i, d in _mr(split, len(df))], sl_mult=2.0, tp_mult=2.0, max_bars=24, cost_bps=cost_bps)
        print(f"{sym:<10} {is_m['n']:>5} {is_m['wr']:>6.1f}% {is_m['avg_r']:>+8.4f} {is_m['pf']:>6.2f} {oos_m['n']:>6} {oos_m['avg_r']:>+8.4f} {is_m['cost_atr']:>7.1f}%")

    print("\n=== 2) 4h TREND_PULLBACK (TRENDING_UP/DOWN + EMA20 GERI CEKILME + DONUS MUMU) ===")
    print(f"{'SEMBOL':<10} {'IS_N':>5} {'IS_WR':>7} {'IS_AVG':>8} {'IS_PF':>6} {'OOS_N':>6} {'OOS_AVG':>8} {'COST/ATR':>8}")
    print("-" * 66)

    is_pool: list[float] = []
    oos_pool: list[float] = []

    for sym, _cls, cost_bps in SYMBOLS:
        raw = storage.load_ohlcv(sym, "4h")
        if raw is None or len(raw) < 250:
            continue
        df = _prepare_df(raw)
        df["ema20"] = df["close"].astype(float).ewm(span=20, adjust=False).mean()
        df["ema50"] = df["close"].astype(float).ewm(span=50, adjust=False).mean()
        split = int(len(df) * 0.80)

        def _pb(start: int, end: int) -> list[tuple[int, str]]:
            out = []
            for i in range(max(130, start), end - 2):
                r = df.iloc[i]
                reg = r["hyst_regime"]
                op, hi, lo, cl = float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])
                e20, e50 = float(r["ema20"]), float(r["ema50"])
                if reg == "TRENDING_UP" and e20 > e50:
                    # Fiyat EMA20'ye dokunup ustunde yesil kapatti
                    if lo <= e20 * 1.002 and cl > e20 and cl > op:
                        out.append((i, "LONG"))
                elif reg == "TRENDING_DOWN" and e20 < e50:
                    # Fiyat EMA20'ye dokunup altinda kirmizi kapatti
                    if hi >= e20 * 0.998 and cl < e20 and cl < op:
                        out.append((i, "SHORT"))
            return out

        is_m = _eval_signals(df.iloc[:split].reset_index(drop=True), _pb(130, split), sl_mult=1.5, tp_mult=2.5, max_bars=24, cost_bps=cost_bps)
        oos_m = _eval_signals(df.iloc[split:].reset_index(drop=True), [(i - split, d) for i, d in _pb(split, len(df))], sl_mult=1.5, tp_mult=2.5, max_bars=24, cost_bps=cost_bps)
        if is_m["n"] > 0:
            is_pool.extend([is_m["avg_r"]] * is_m["n"])
        if oos_m["n"] > 0:
            oos_pool.extend([oos_m["avg_r"]] * oos_m["n"])
        print(f"{sym:<10} {is_m['n']:>5} {is_m['wr']:>6.1f}% {is_m['avg_r']:>+8.4f} {is_m['pf']:>6.2f} {oos_m['n']:>6} {oos_m['avg_r']:>+8.4f} {is_m['cost_atr']:>7.1f}%")

    if is_pool or oos_pool:
        print("-" * 66)
        print(
            f"{'TOPLAM':<10} {len(is_pool):>5} {'-':>7} "
            f"{(np.mean(is_pool) if is_pool else 0.0):>+8.4f} {'-':>6} "
            f"{len(oos_pool):>6} {(np.mean(oos_pool) if oos_pool else 0.0):>+8.4f}"
        )


if __name__ == "__main__":
    run_diag()
