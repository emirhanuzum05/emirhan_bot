from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src.backtest.costs import CostModelConfig
from src.backtest.engine import BacktestConfig, BacktestEngine, BacktestResult, CompletedTrade
from src.backtest.metrics import compute_performance_metrics
from src.core.config import load_config
from src.data.storage import MarketDataStorage
from src.strategy.signal_engine import prepare_timeframe_frame

ROOT = Path.cwd()
DB_PATH = ROOT / "data/market_data.db"
REPORT_PATH = ROOT / "reports/cost_execution_audit.md"
EXP_LOG_PATH = ROOT / "data/experiment_log.jsonl"


def _trade_slice_stats(trades: list[CompletedTrade]) -> dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {
            "trades": 0, "gross": 0.0, "net": 0.0, "comm": 0.0, "slip": 0.0, "fund": 0.0,
            "avg_hold_h": 0.0, "maker_pct": 0.0, "taker_pct": 0.0,
            "wr": 0.0, "pf": 0.0, "exp_r": 0.0, "max_dd_usd": 0.0,
        }
    gross = sum(t.gross_pnl_usd for t in trades)
    net = sum(t.net_pnl_usd for t in trades)
    comm = sum(t.commission_usd for t in trades)
    slip = sum(t.slippage_usd for t in trades)
    fund = sum(t.funding_usd for t in trades)
    avg_hold_h = float(np.mean([t.bars_held * 0.25 for t in trades]))
    maker_cnt = sum(1 for t in trades if abs(t.entry_price - t.ideal_entry_price) < 1e-12)
    maker_pct = (maker_cnt / n) * 100.0
    taker_pct = 100.0 - maker_pct
    wins = [t.net_pnl_usd for t in trades if t.net_pnl_usd > 0]
    losses = [-t.net_pnl_usd for t in trades if t.net_pnl_usd < 0]
    pf = (sum(wins) / sum(losses)) if sum(losses) > 0 else (99.0 if wins else 0.0)
    wr = (len(wins) / n) * 100.0
    exp_r = float(np.mean([t.r_multiple for t in trades]))

    # Slice bazli realized peak-to-trough DD ($)
    eq = 0.0
    pk = 0.0
    mdd = 0.0
    for t in sorted(trades, key=lambda x: x.exit_time_utc):
        eq += t.net_pnl_usd
        pk = max(pk, eq)
        mdd = max(mdd, pk - eq)

    return {
        "trades": n,
        "gross": gross,
        "net": net,
        "comm": comm,
        "slip": slip,
        "fund": fund,
        "avg_hold_h": avg_hold_h,
        "maker_pct": maker_pct,
        "taker_pct": taker_pct,
        "wr": wr,
        "pf": pf,
        "exp_r": exp_r,
        "max_dd_usd": mdd,
    }


def _cost_cfg(mult: float) -> CostModelConfig:
    return CostModelConfig(
        taker_fee_rate=0.0005 * mult,
        maker_fee_rate=0.0002 * mult,
        slippage_bps=3.0 * mult,
        use_maker_for_tp=True,
    )


def _run_scenario(
    config,
    all_frames: dict[str, dict[str, pd.DataFrame]],
    all_profiles: dict[str, Any],
    all_funding: dict[str, pd.DataFrame],
    asset_subset: list[str],
    bt_cfg: BacktestConfig,
) -> tuple[BacktestResult, Any]:
    sub_frames = {a: all_frames[a] for a in asset_subset if a in all_frames}
    sub_profiles = {a: all_profiles[a] for a in asset_subset if a in all_profiles}
    sub_funding = {a: all_funding[a] for a in asset_subset if a in all_funding}
    engine = BacktestEngine(
        strategy_cfg=config.strategy,
        risk_cfg=config.settings.risk,
        safety_cfg=config.settings.safety,
        backtest_cfg=bt_cfg,
    )
    res = engine.run(
        assets_frames=sub_frames,
        asset_profiles=sub_profiles,
        funding_by_asset=sub_funding,
    )
    return res, compute_performance_metrics(res)


def main() -> None:
    config = load_config(config_dir=ROOT / "config", env_file=None)
    storage = MarketDataStorage(db_path=DB_PATH)

    all_frames: dict[str, dict[str, pd.DataFrame]] = {}
    all_profiles: dict[str, Any] = {}
    all_funding: dict[str, pd.DataFrame] = {}

    for asset_name, profile in config.assets.assets.items():
        if not profile.enabled:
            continue
        sym = profile.symbol.upper()
        f_df = storage.load_funding_rates(sym) if profile.uses_derivatives_data else None
        d_df = storage.load_derivatives_metrics(sym, period="1h") if profile.uses_derivatives_data else None
        frames = {}
        ok = True
        for tf in ("1d", "4h", "1h", "15m"):
            raw = storage.load_ohlcv(sym, tf)
            if raw.empty:
                ok = False
                break
            frames[tf] = prepare_timeframe_frame(
                ohlcv_df=raw,
                strategy_cfg=config.strategy,
                funding_df=f_df if tf == "1h" else None,
                derivatives_df=d_df if tf == "1h" else None,
                include_derivatives=(tf == "1h" and profile.uses_derivatives_data),
            )
        if ok:
            all_frames[asset_name] = frames
            all_profiles[asset_name] = profile
            if f_df is not None and not f_df.empty:
                all_funding[asset_name] = f_df

    ALL5 = ["BTC", "ETH", "SOL", "GOLD", "BRENT"]
    PRUNED3 = ["ETH", "SOL", "GOLD"]
    CRYPTO2 = ["ETH", "SOL"]
    GOLD1 = ["GOLD"]

    cfg_market = BacktestConfig(
        initial_equity_usd=1000.0,
        entry_order_type="market",
        move_sl_to_tp1_after_tp2=False,
        costs=_cost_cfg(1.0),
    )
    cfg_yaml_touch = BacktestConfig(
        initial_equity_usd=1000.0,
        entry_order_type="limit",
        limit_expiry_bars_15m=4,
        move_sl_to_tp1_after_tp2=True,
        require_limit_trade_through=False,
        allow_limit_gap_taker_fill=True,
        costs=_cost_cfg(1.0),
    )
    cfg_real_tt = BacktestConfig(
        initial_equity_usd=1000.0,
        entry_order_type="limit",
        limit_expiry_bars_15m=4,
        move_sl_to_tp1_after_tp2=True,
        require_limit_trade_through=True,
        limit_trade_through_bps=1.0,
        allow_limit_gap_taker_fill=False,
        costs=_cost_cfg(1.0),
    )

    matrix_specs = [
        ("P0_M0_BASE_MARKET_5A", "5 Varlik | Market (run_backtest ref)", ALL5, cfg_market),
        ("P0_M1_YAML_LIMIT_TOUCH_5A", "5 Varlik | Limit Touch + Gap-Taker", ALL5, cfg_yaml_touch),
        ("P0_M2_REAL_LIMIT_TT_5A", "5 Varlik | Gercekci Limit (1bps TT, No-Market-Conv)", ALL5, cfg_real_tt),
        ("P0_M3_PRUNED_MARKET_3A", "ETH+SOL+GOLD (BTC/BRENT Pasif) | Market", PRUNED3, cfg_market),
        ("P0_M4_PRUNED_LIMIT_TT_3A", "ETH+SOL+GOLD (BTC/BRENT Pasif) | Gercekci Limit TT", PRUNED3, cfg_real_tt),
        ("P0_M5_PRUNED_LIMIT_TT_2C", "ETH+SOL (GOLD Ayri) | Gercekci Limit TT", CRYPTO2, cfg_real_tt),
        ("P0_M6_GOLD_ONLY_LIMIT_TT", "Sadece GOLD (Ayri Degerlendirme) | Gercekci Limit TT", GOLD1, cfg_real_tt),
    ]

    results_map: dict[str, tuple[BacktestResult, Any]] = {}
    for exp_id, _desc, assets, bcfg in matrix_specs:
        results_map[exp_id] = _run_scenario(config, all_frames, all_profiles, all_funding, assets, bcfg)

    # 4.3 Cost Stress Testing (1.0x, 1.5x, 2.0x)
    stress_specs = [
        ("P0_M0_BASE_MARKET_5A", ALL5, cfg_market),
        ("P0_M2_REAL_LIMIT_TT_5A", ALL5, cfg_real_tt),
        ("P0_M4_PRUNED_LIMIT_TT_3A", PRUNED3, cfg_real_tt),
        ("P0_M5_PRUNED_LIMIT_TT_2C", CRYPTO2, cfg_real_tt),
    ]
    stress_rows = []
    for base_id, assets, bcfg in stress_specs:
        for mult in (1.0, 1.5, 2.0):
            sc_cfg = replace(bcfg, costs=_cost_cfg(mult))
            res, m = _run_scenario(config, all_frames, all_profiles, all_funding, assets, sc_cfg)
            st = _trade_slice_stats(res.trades)
            stress_rows.append((base_id, mult, m, st))

    # Rapor olustur (reports/cost_execution_audit.md)
    md: list[str] = [
        "# P0 ? Swing Execution & Cost Optimization Audit",
        f"- **Tarih (UTC):** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        "- **Kapsam:** `swing_v1` sembol-strateji ayr?m? (BTC & BRENT pasif; mean-rev BTC etkilenmez), ger?ek?i trade-through limit fill modeli (1 bps ge?i? + gap-taker iptali), LONG/SHORT k?r?l?m? ve `1.0x / 1.5x / 2.0x` maliyet stres testi.",
        "- **Not:** BTC/BRENT ??kar?ld?ktan sonraki t?m sonu?lar eski PnL toplam? de?il, portf?y risk/korelasyon slotlar? yeniden ?al??t?r?larak s?f?rdan sim?le edilmi?tir.\n",
        "## 1. Ana Deney Matrisi (1.0x Base Cost | $1,000 Ba?lang??)",
        "| Deney ID | Senaryo | ??lem | Net Getiri | Biti? ($) | Br?t ($) | Komisyon ($) | Slippage ($) | Funding ($) | Maker % | WR % | PF | Exp R | Sharpe | MaxDD % |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]

    log_entries = []
    for exp_id, desc, _assets, _bcfg in matrix_specs:
        res, m = results_map[exp_id]
        st = _trade_slice_stats(res.trades)
        md.append(
            f"| `{exp_id}` | {desc} | {m.total_trades} | {m.total_return_pct:+.2f}% | "
            f"${res.final_equity_usd:,.2f} | ${m.gross_pnl_usd:+.2f} | -${m.total_commission_usd:.2f} | "
            f"-${m.total_slippage_usd:.2f} | ${-m.total_funding_usd:+.2f} | {st['maker_pct']:.1f}% | "
            f"{m.win_rate_pct:.1f}% | {m.profit_factor:.2f} | {m.expectancy_r:+.3f}R | "
            f"{m.sharpe_ratio:.2f} | -{m.max_drawdown_pct:.2f}% |"
        )
        log_entries.append(
            {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "phase": "P0_COST_AUDIT",
                "experiment_id": exp_id,
                "description": desc,
                "trades": m.total_trades,
                "return_pct": round(m.total_return_pct, 4),
                "profit_factor": round(m.profit_factor, 4),
                "expectancy_r": round(m.expectancy_r, 4),
                "sharpe_daily": round(m.sharpe_ratio, 4),
                "max_dd_pct": round(m.max_drawdown_pct, 4),
                "maker_fill_pct": round(st["maker_pct"], 2),
                "commission_usd": round(m.total_commission_usd, 2),
                "slippage_usd": round(m.total_slippage_usd, 2),
            }
        )

    # 2. Varlik & Yon (LONG/SHORT) Detay Kirilimi (Benchmark Market vs Gercekci Limit TT 5A vs Pruned 3A)
    for focus_id, title in (
        ("P0_M0_BASE_MARKET_5A", "2A. Varl?k & Y?n K?r?l?m? ? Baseline Market (5 Varl?k)"),
        ("P0_M2_REAL_LIMIT_TT_5A", "2B. Varl?k & Y?n K?r?l?m? ? Ger?ek?i Limit TT (5 Varl?k)"),
        ("P0_M4_PRUNED_LIMIT_TT_3A", "2C. Varl?k & Y?n K?r?l?m? ? Pruned ETH+SOL+GOLD Ger?ek?i Limit TT"),
    ):
        res, _m = results_map[focus_id]
        md.append(f"\n## {title}")
        md.append("| Varl?k / Y?n | ??lem | Br?t ($) | Net ($) | Komisyon ($) | Slippage ($) | Funding ($) | Ort. S?re (s) | Maker % | Taker % | PF | Exp R | Slice MaxDD ($) |")
        md.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        assets_in = sorted({t.asset for t in res.trades})
        for a in assets_in:
            a_tr = [t for t in res.trades if t.asset == a]
            s = _trade_slice_stats(a_tr)
            md.append(
                f"| **{a} (T?M?)** | {s['trades']} | ${s['gross']:+.2f} | ${s['net']:+.2f} | "
                f"-${s['comm']:.2f} | -${s['slip']:.2f} | ${-s['fund']:+.2f} | {s['avg_hold_h']:.1f} | "
                f"{s['maker_pct']:.1f}% | {s['taker_pct']:.1f}% | {s['pf']:.2f} | {s['exp_r']:+.3f}R | -${s['max_dd_usd']:.2f} |"
            )
            for d_name in ("LONG", "SHORT"):
                d_tr = [t for t in a_tr if str(getattr(t.direction, "value", t.direction)).upper() == d_name]
                if not d_tr:
                    continue
                ds = _trade_slice_stats(d_tr)
                md.append(
                    f"| ?? {a} {d_name} | {ds['trades']} | ${ds['gross']:+.2f} | ${ds['net']:+.2f} | "
                    f"-${ds['comm']:.2f} | -${ds['slip']:.2f} | ${-ds['fund']:+.2f} | {ds['avg_hold_h']:.1f} | "
                    f"{ds['maker_pct']:.1f}% | {ds['taker_pct']:.1f}% | {ds['pf']:.2f} | {ds['exp_r']:+.3f}R | -${ds['max_dd_usd']:.2f} |"
                )

    # 3. Cost Stress Test Tablosu (1.0x / 1.5x / 2.0x)
    md.append("\n## 3. Maliyet Stres Testi (1.0x / 1.5x / 2.0x Base Cost)")
    md.append("| Strateji Senaryosu | Maliyet ?arpan? | ??lem | Net Getiri | Net PnL ($) | Komisyon+Slippage ($) | PF | Exp R | Daily Sharpe | MaxDD % |")
    md.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for base_id, mult, m, st in stress_rows:
        md.append(
            f"| `{base_id}` | **{mult:.1f}x** | {m.total_trades} | {m.total_return_pct:+.2f}% | "
            f"${m.net_pnl_usd:+.2f} | -${m.total_commission_usd + m.total_slippage_usd:.2f} | "
            f"{m.profit_factor:.2f} | {m.expectancy_r:+.3f}R | {m.sharpe_ratio:.2f} | -{m.max_drawdown_pct:.2f}% |"
        )

    md.append("\n## 4. Ger?ek?i Spread & Veri Notu")
    md.append("- Binance OHLCV barlar?nda tarihsel L1 bid-ask spread kaydedilmedi?i i?in `average_spread` do?rudan ?l??lemez (varsay?lan slippage `3.0 bps` efektif half-spread + piyasa etkisi vekili olarak stres testinde `3.0 / 4.5 / 6.0 bps` ?l?eklenmi?tir).")
    md.append("- Ger?ek?i Limit TT modunda pasif dolum i?in fiyat?n limit seviyesini en az `1.0 bps` ge?mesi ?art ko?ulmu?, a??l?? bo?lu?unda ka?an emirler markete ?evrilmeyip iptal edilmi?tir.")

    report_text = "\n".join(md) + "\n"
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(report_text, encoding="utf-8", newline="\n")

    # Append-only data/experiment_log.jsonl
    with EXP_LOG_PATH.open("a", encoding="utf-8", newline="\n") as fh:
        for row in log_entries:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    print(report_text)
    print(f"[OK] Rapor kaydedildi: {REPORT_PATH}")
    print(f"[OK] {len(log_entries)} P0 deneyi append-only eklendi: {EXP_LOG_PATH}")


if __name__ == "__main__":
    main()
