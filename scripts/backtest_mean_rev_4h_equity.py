from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src.data.storage import MarketDataStorage
from src.observability.shadow_ledger import evaluate_triple_barrier_path
from src.risk.portfolio_coordinator import (
    CoordinatorConfig,
    OpenPositionSnapshot,
    PortfolioCoordinator,
    PortfolioRiskState,
)
from src.strategy.base import StrategyIntent
from src.strategy.regime_hysteresis import classify_regime_series

DB_PATH = Path("data/market_data.db")
CRYPTO_SYMBOLS = [("BTC", "BTCUSDT"), ("ETH", "ETHUSDT"), ("SOL", "SOLUSDT")]

INITIAL_EQUITY = 1000.0
RISK_PCT_PER_1R = 0.01       # 1R = sermayenin %1'i
STRATEGY_RISK_R = 0.75       # MeanRev4hConfig.risk_r
COST_BPS = 6.0               # Kripto maker limit + kayma
SL_MULT = 2.0
TP_MULT = 2.0
MAX_BARS = 24
COOLDOWN_BARS = 4


def _prepare(df: pd.DataFrame) -> pd.DataFrame:
    out = classify_regime_series(df)
    close = out["close"].astype(float)
    mean20 = close.rolling(20, min_periods=20).mean()
    std20 = close.rolling(20, min_periods=20).std(ddof=0)
    out["zscore20"] = np.where(std20 > 0, (close - mean20) / std20, np.nan)
    return out


def run_backtest() -> None:
    storage = MarketDataStorage(db_path=DB_PATH)
    frames: dict[str, pd.DataFrame] = {}
    all_ts: set[int] = set()

    for asset, sym in CRYPTO_SYMBOLS:
        raw = storage.load_ohlcv(sym, "4h")
        if raw is None or len(raw) < 200:
            continue
        df = _prepare(raw)
        frames[sym] = df
        all_ts.update(int(x) for x in df["open_time_ms"].iloc[130:-2])

    timeline = sorted(all_ts)
    if not timeline:
        print("Yeterli 4h veri bulunamadi.")
        return

    # Hizli erisim icin open_time_ms -> satir indeksi
    idx_maps = {
        sym: {int(ts): i for i, ts in enumerate(df["open_time_ms"])}
        for sym, df in frames.items()
    }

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
    peak_equity = INITIAL_EQUITY
    max_dd_pct = 0.0

    # Aktif acik islemler: {sym: {exit_open_ms, net_r, pnl_usd, direction, ...}}
    active_trades: list[dict[str, Any]] = []
    closed_trades: list[dict[str, Any]] = []
    last_entry_idx: dict[str, int] = {}

    for ts_ms in timeline:
        # 1) Zamani gelen acik islemleri kapat ve sermayeye yansit
        still_open = []
        for tr in active_trades:
            if ts_ms >= tr["exit_ts_ms"]:
                risk_usd = equity * RISK_PCT_PER_1R * STRATEGY_RISK_R
                pnl_usd = risk_usd * tr["net_r"]
                equity += pnl_usd
                peak_equity = max(peak_equity, equity)
                dd = ((peak_equity - equity) / peak_equity) * 100.0 if peak_equity > 0 else 0.0
                max_dd_pct = max(max_dd_pct, dd)
                tr["pnl_usd"] = pnl_usd
                tr["equity_after"] = equity
                closed_trades.append(tr)
            else:
                still_open.append(tr)
        active_trades = still_open

        # 2) Bu 4h kapanisinda aday niyetleri topla
        intents: list[StrategyIntent] = []
        cand_meta: dict[str, tuple[int, float, str]] = {}

        for asset, sym in CRYPTO_SYMBOLS:
            if sym not in frames:
                continue
            pos = idx_maps[sym].get(ts_ms)
            if pos is None or pos < 130 or pos >= len(frames[sym]) - 2:
                continue
            if pos - last_entry_idx.get(sym, -9999) < COOLDOWN_BARS:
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
                direction = "LONG"
                sl = entry - SL_MULT * atr
                tp = entry + TP_MULT * atr
            elif z >= 2.0:
                direction = "SHORT"
                sl = entry + SL_MULT * atr
                tp = entry - TP_MULT * atr
            else:
                continue

            if sl <= 0 or tp <= 0:
                continue

            score = round(min(95.0, 70.0 + (abs(float(z)) - 2.0) * 15.0), 2)
            intents.append(
                StrategyIntent(
                    strategy_id="mean_rev_4h_v1",
                    variant_id="crypto_v1",
                    asset=asset,
                    symbol=sym,
                    timeframe="4h",
                    direction=direction,  # type: ignore[arg-type]
                    entry_price=entry,
                    stop_loss=sl,
                    tp1=tp,
                    score=score,
                    risk_r=STRATEGY_RISK_R,
                    order_type="LIMIT",
                    regime_label="RANGING",
                    candle_open_ms=ts_ms,
                    max_hold_bars=MAX_BARS,
                    metadata={"asset_class": "crypto"},
                )
            )
            cand_meta[sym] = (pos, atr, direction)

        if not intents:
            continue

        # 3) PortfolioCoordinator onayindan gecir
        open_snaps = tuple(
            OpenPositionSnapshot(
                asset=t["asset"],
                symbol=t["symbol"],
                asset_class="crypto",
                direction=t["direction"],
                strategy_id="mean_rev_4h_v1",
                risk_r=STRATEGY_RISK_R,
            )
            for t in active_trades
        )
        decisions = coord.coordinate(intents, PortfolioRiskState(open_positions=open_snaps))

        for dec in decisions:
            if not dec.approved:
                continue
            it = dec.intent
            pos, atr, direction = cand_meta[it.symbol]
            df = frames[it.symbol]
            future = df.iloc[pos + 1 : pos + 1 + MAX_BARS]
            res = evaluate_triple_barrier_path(
                direction=direction,
                entry_price=it.entry_price,
                sl_price=it.stop_loss,
                tp_price=it.tp1,
                max_bars=MAX_BARS,
                atr_at_entry=atr,
                cost_bps=COST_BPS,
                future_bars=future,
            )
            if res is None:
                continue
            status, _exit_px, _exit_iso, _gross_r, net_r, _c_to_atr, bars_held = res
            exit_idx = min(len(df) - 1, pos + max(1, int(bars_held)))
            exit_ts_ms = int(df.iloc[exit_idx]["open_time_ms"])
            last_entry_idx[it.symbol] = pos
            active_trades.append(
                {
                    "asset": it.asset,
                    "symbol": it.symbol,
                    "direction": direction,
                    "entry_ts_ms": ts_ms,
                    "exit_ts_ms": exit_ts_ms,
                    "status": status,
                    "net_r": float(net_r),
                    "bars_held": int(bars_held),
                }
            )

    # Kalan acik islemleri kapat
    for tr in active_trades:
        risk_usd = equity * RISK_PCT_PER_1R * STRATEGY_RISK_R
        pnl_usd = risk_usd * tr["net_r"]
        equity += pnl_usd
        peak_equity = max(peak_equity, equity)
        dd = ((peak_equity - equity) / peak_equity) * 100.0 if peak_equity > 0 else 0.0
        max_dd_pct = max(max_dd_pct, dd)
        tr["pnl_usd"] = pnl_usd
        tr["equity_after"] = equity
        closed_trades.append(tr)

    if not closed_trades:
        print("Hic kapanan islem olusmadi.")
        return

    t_start = datetime.fromtimestamp(timeline[0] / 1000.0, tz=timezone.utc)
    t_end = datetime.fromtimestamp(timeline[-1] / 1000.0, tz=timezone.utc)
    months = max(1.0, (t_end - t_start).days / 30.44)

    rs = np.array([t["net_r"] for t in closed_trades], dtype=float)
    wins = rs[rs > 0]
    losses = -rs[rs < 0]
    pf = float(wins.sum() / losses.sum()) if losses.sum() > 0 else 99.0
    ret_pct = ((equity - INITIAL_EQUITY) / INITIAL_EQUITY) * 100.0

    print("\n======================================================================")
    print("  YENI MOTOR: 4h KRIPTO MEAN-REVERSION + PORTFOLIO COORDINATOR")
    print(f"  Donem: {t_start.strftime('%Y-%m-%d')} -> {t_end.strftime('%Y-%m-%d')} ({months:.1f} ay)")
    print("======================================================================")
    print(f"  Baslangic Sermaye : ${INITIAL_EQUITY:,.2f}")
    print(f"  Bitis Sermaye     : ${equity:,.2f}  ({ret_pct:+.2f}%)")
    print(f"  Toplam Islem      : {len(closed_trades)}  (Aylik ort. {len(closed_trades)/months:.1f} islem)")
    print(f"  Win Rate          : {(rs > 0).mean()*100:.1f}%  |  Profit Factor : {pf:.2f}")
    print(f"  Toplam Net R      : {rs.sum():+.2f}R  |  Ort. Net R    : {rs.mean():+.4f}R")
    print(f"  Max Drawdown      : -{max_dd_pct:.2f}%")
    print("----------------------------------------------------------------------")
    print(f"  {'SEMBOL':<10} {'ISLEM':>6} {'WR':>7} {'TOT_R':>8} {'NET_USD':>10}")
    for _, sym in CRYPTO_SYMBOLS:
        sub = [t for t in closed_trades if t["symbol"] == sym]
        if not sub:
            continue
        s_r = np.array([t["net_r"] for t in sub], dtype=float)
        s_usd = sum(t["pnl_usd"] for t in sub)
        print(f"  {sym:<10} {len(sub):>6} {(s_r > 0).mean()*100:>6.1f}% {s_r.sum():>+8.2f} ${s_usd:>+9.2f}")
    print("======================================================================\n")


if __name__ == "__main__":
    run_backtest()
