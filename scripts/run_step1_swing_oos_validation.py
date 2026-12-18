from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from src.backtest.costs import CostModelConfig
from src.backtest.engine import BacktestConfig, BacktestEngine, BacktestResult
from src.backtest.quant_stats import compute_quant_report_metrics
from src.core.config import load_config
from src.data.storage import MarketDataStorage
from src.strategy.signal_engine import prepare_timeframe_frame

ROOT = Path.cwd()
DB_PATH = ROOT / "data/market_data.db"
REPORT_PATH = ROOT / "reports/swing_oos_validation.md"
EXP_LOG_PATH = ROOT / "data/experiment_log.jsonl"

INITIAL_EQUITY = 1000.0
WARMUP_BARS_15M = 210
EMBARGO_BARS_15M = 384  # 4 gun = 384 x 15m bar (>= 2 gunluk max_holding_bars_15m=192)


def _cost_cfg(mult: float) -> CostModelConfig:
    return CostModelConfig(
        taker_fee_rate=0.0005 * mult,
        maker_fee_rate=0.0002 * mult,
        slippage_bps=3.0 * mult,
        use_maker_for_tp=True,
    )


def _bt_result_to_quant_stats(res: BacktestResult, n_trials: int) -> dict[str, Any]:
    trades_dicts = [
        {
            "net_r": float(t.r_multiple),
            "net_pnl_usd": float(t.net_pnl_usd),
            "gross_pnl_usd": float(t.gross_pnl_usd),
            "commission_usd": float(t.commission_usd),
            "slippage_usd": float(t.slippage_usd),
            "funding_usd": float(t.funding_usd),
            "notional_usd": float(t.notional_usd),
            "entry_ts_ms": int(t.entry_time_utc.timestamp() * 1000),
            "bars_held": int(t.bars_held),
        }
        for t in res.trades
    ]
    eq_pts = [
        (int(pt.timestamp_utc.timestamp() * 1000), float(pt.equity_usd))
        for pt in res.equity_curve
    ]
    stats = compute_quant_report_metrics(
        trades_dicts,
        eq_pts,
        initial_equity=float(res.initial_equity_usd),
        n_trials=n_trials,
        bar_hours=0.25,
    )
    stats["signals_generated"] = int(res.signals_generated)
    stats["signals_approved"] = int(res.signals_approved)
    stats["signals_skipped_gap"] = int(res.signals_skipped_gap)
    stats["fill_rate_pct"] = (
        (res.signals_approved / res.signals_generated) * 100.0
        if res.signals_generated > 0
        else 0.0
    )
    return stats


def _run_slice(
    config,
    all_frames: dict[str, dict[str, pd.DataFrame]],
    all_profiles: dict[str, Any],
    all_funding: dict[str, pd.DataFrame],
    assets: list[str],
    bt_cfg: BacktestConfig,
    *,
    start_ms: int | None = None,
    end_ms: int | None = None,
    n_trials: int = 4,
) -> dict[str, Any]:
    sub_f = {a: all_frames[a] for a in assets if a in all_frames}
    sub_p = {a: all_profiles[a] for a in assets if a in all_profiles}
    sub_fn = {a: all_funding[a] for a in assets if a in all_funding}
    eng = BacktestEngine(
        strategy_cfg=config.strategy,
        risk_cfg=config.settings.risk,
        safety_cfg=config.settings.safety,
        backtest_cfg=bt_cfg,
    )
    res = eng.run(
        assets_frames=sub_f,
        asset_profiles=sub_p,
        funding_by_asset=sub_fn,
        start_time_ms=start_ms,
        end_time_ms=end_ms,
    )
    return _bt_result_to_quant_stats(res, n_trials=n_trials)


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

    # Ortak 15m zaman cizelgesi (warmup sonrasi)
    timeline = sorted(
        {
            int(ts)
            for frames in all_frames.values()
            for ts in frames["15m"]["open_time_ms"].iloc[WARMUP_BARS_15M:]
        }
    )
    n_ts = len(timeline)
    is_end_idx = int(n_ts * 0.80) - 1
    oos_start_idx = min(n_ts - 1, is_end_idx + EMBARGO_BARS_15M + 1)

    is_s, is_e = timeline[0], timeline[is_end_idx]
    oos_s, oos_e = timeline[oos_start_idx], timeline[-1]

    # IS icinde 3 expanding walk-forward penceresi (4 gun embargolu)
    wf_bounds: list[tuple[int, int]] = []
    q = (is_end_idx + 1) // 4
    for k in (1, 2, 3):
        ws = min(is_end_idx, k * q + EMBARGO_BARS_15M)
        we = min(is_end_idx, (k + 1) * q - 1) if k < 3 else is_end_idx
        if we > ws + 500:
            wf_bounds.append((timeline[ws], timeline[we]))

    ALL5 = ["BTC", "ETH", "SOL", "GOLD", "BRENT"]
    PRUNED3 = ["ETH", "SOL", "GOLD"]
    CRYPTO2 = ["ETH", "SOL"]

    cfg_market = BacktestConfig(
        initial_equity_usd=INITIAL_EQUITY,
        entry_order_type="market",
        move_sl_to_tp1_after_tp2=False,
        warmup_bars_15m=WARMUP_BARS_15M,
        costs=_cost_cfg(1.0),
    )
    cfg_limit_tt_1 = BacktestConfig(
        initial_equity_usd=INITIAL_EQUITY,
        entry_order_type="limit",
        limit_expiry_bars_15m=4,
        move_sl_to_tp1_after_tp2=True,
        require_limit_trade_through=True,
        limit_trade_through_bps=1.0,
        allow_limit_gap_taker_fill=False,
        warmup_bars_15m=WARMUP_BARS_15M,
        costs=_cost_cfg(1.0),
    )

    specs = [
        ("SWING_S0_ALL5_MARKET", "5 Varlik | Market (Eski Referans)", ALL5, cfg_market),
        ("SWING_S1_ALL5_LIMIT_TT1", "5 Varlik | Limit TT (1 bps, No-Gap-Taker)", ALL5, cfg_limit_tt_1),
        ("SWING_S2_PRUNED3_LIMIT_TT1", "ETH+SOL+GOLD | Limit TT (1 bps)", PRUNED3, cfg_limit_tt_1),
        ("SWING_S3_CRYPTO2_LIMIT_TT1", "ETH+SOL | Limit TT (1 bps)", CRYPTO2, cfg_limit_tt_1),
    ]
    n_trials = len(specs)

    def _d(ms: int) -> str:
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")

    md = [
        "# Ad?m 1/4 ? `swing_v1` Kilitli %20 OOS Holdout, Bootstrap/DSR & Trade-Through Hassasiyet Raporu",
        f"- **Tarih (UTC):** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"- **Veri Aral???:** `{_d(timeline[0])} -> {_d(timeline[-1])}` ({n_ts:,} adet 15m zaman ad?m?)",
        f"- **Kronolojik B?l?nme:** IS (`{_d(is_s)} -> {_d(is_e)}`) | **Purge + 4 G?n Embargo (`384 x 15m` bar)** | **Kilitli %20 Holdout OOS** (`{_d(oos_s)} -> {_d(oos_e)}`)",
        f"- **?oklu Deneme Say?s? (`N_trials` for DSR):** `{n_trials}`\n",
        "## 1. Tam D?nem Performans & ?statistiksel G?ven (G?nl?k Mark-to-Market)",
        "| Senaryo | ??lem (Eff.N) | Fill % | Net Getiri | CAGR % | Daily Sharpe | Sortino | Calmar | MaxDD % | PF | WR % | Avg R | Ort. S?re (s) | %95 Boot Sharpe CI | DSR |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|",
    ]

    full_map, is_map, oos_map, stress_map, wf_map, verdict_map = {}, {}, {}, {}, {}, {}

    for sid, sdesc, assets, bcfg in specs:
        rf = _run_slice(config, all_frames, all_profiles, all_funding, assets, bcfg, n_trials=n_trials)
        ri = _run_slice(config, all_frames, all_profiles, all_funding, assets, bcfg, start_ms=is_s, end_ms=is_e, n_trials=n_trials)
        ro1 = _run_slice(config, all_frames, all_profiles, all_funding, assets, bcfg, start_ms=oos_s, end_ms=oos_e, n_trials=n_trials)
        ro15 = _run_slice(config, all_frames, all_profiles, all_funding, assets, replace(bcfg, costs=_cost_cfg(1.5)), start_ms=oos_s, end_ms=oos_e, n_trials=n_trials)
        ro20 = _run_slice(config, all_frames, all_profiles, all_funding, assets, replace(bcfg, costs=_cost_cfg(2.0)), start_ms=oos_s, end_ms=oos_e, n_trials=n_trials)

        wf_rs = [
            _run_slice(config, all_frames, all_profiles, all_funding, assets, bcfg, start_ms=ws, end_ms=we, n_trials=n_trials)["avg_r"]
            for ws, we in wf_bounds
        ]

        full_map[sid], is_map[sid], oos_map[sid], wf_map[sid] = rf, ri, ro1, wf_rs
        stress_map[sid] = {1.0: ro1, 1.5: ro15, 2.0: ro20}

        if ro1["effective_n"] < 10 or ro1["raw_trades"] < 12:
            verdict_map[sid] = ("INCONCLUSIVE", f"Kilitli OOS orneklemi dusuk (raw={ro1['raw_trades']}, eff_N={ro1['effective_n']}).")
        elif ro1["avg_r"] <= 0.0 or ro15["avg_r"] <= 0.0:
            verdict_map[sid] = ("NO-GO", f"OOS net beklenti ({ro1['avg_r']:+.3f}R) veya 1.5x stresi ({ro15['avg_r']:+.3f}R) pozitif degil.")
        elif sum(1 for x in wf_rs if x > 0.0) < 2:
            verdict_map[sid] = ("NO-GO", f"IS Walk-Forward tutarliligi yetersiz ({[round(x,3) for x in wf_rs]}).")
        elif rf["boot_sharpe_ci95"][0] <= 0.0:
            verdict_map[sid] = ("INCONCLUSIVE", f"OOS pozitif ancak %95 Bootstrap Sharpe alt siniri ({rf['boot_sharpe_ci95'][0]:+.2f}) <= 0.")
        else:
            verdict_map[sid] = ("GO_CANDIDATE", "Pozitif OOS + 1.5x/2.0x stres dayanikli + WF tutarli + Bootstrap CI > 0.")

        ci = rf["boot_sharpe_ci95"]
        md.append(
            f"| `{sid}` | {rf['raw_trades']} ({rf['effective_n']}) | {rf['fill_rate_pct']:.1f}% | "
            f"{rf['total_return_pct']:+.2f}% | {rf['cagr_pct']:+.1f}% | {rf['daily_sharpe']:.2f} | "
            f"{rf['daily_sortino']:.2f} | {rf['calmar']:.2f} | -{rf['max_dd_pct']:.2f}% | "
            f"{rf['profit_factor']:.2f} | {rf['win_rate_pct']:.1f}% | {rf['avg_r']:+.3f}R | "
            f"{rf['avg_hold_h']:.1f} | [{ci[0]:+.2f}, {ci[1]:+.2f}] | {rf['dsr_prob']:.2f} |"
        )

    md.append("\n## 2. Kronolojik IS (%80) vs Kilitli Holdout OOS (%20, 4 G?n Embargolu) & Walk-Forward")
    md.append("| Senaryo | IS ??lem (Eff.N) | IS Getiri | IS Avg R | OOS ??lem (Eff.N) | OOS Getiri | OOS Avg R | OOS PF | OOS Sharpe | OOS MaxDD % | IS WF 3-Pencere Avg R | Karar |")
    md.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|")
    for sid, _sdesc, _assets, _bcfg in specs:
        ri, ro = is_map[sid], oos_map[sid]
        wfs = ", ".join(f"{x:+.2f}R" for x in wf_map[sid])
        vc, _vm = verdict_map[sid]
        md.append(
            f"| `{sid}` | {ri['raw_trades']} ({ri['effective_n']}) | {ri['total_return_pct']:+.2f}% | {ri['avg_r']:+.3f}R | "
            f"{ro['raw_trades']} ({ro['effective_n']}) | {ro['total_return_pct']:+.2f}% | {ro['avg_r']:+.3f}R | "
            f"{ro['profit_factor']:.2f} | {ro['daily_sharpe']:.2f} | -{ro['max_dd_pct']:.2f}% | `{wfs}` | **{vc}** |"
        )

    md.append("\n## 3. Kilitli OOS Maliyet Stres Testi (1.0x / 1.5x / 2.0x)")
    md.append("| Senaryo | OOS 1.0x Getiri (Avg R) | OOS 1.5x Getiri (Avg R) | OOS 2.0x Getiri (Avg R) | Karar Gerek?esi |")
    md.append("|---|---|---|---|---|")
    log_entries = []
    for sid, sdesc, _assets, _bcfg in specs:
        s1, s15, s20 = stress_map[sid][1.0], stress_map[sid][1.5], stress_map[sid][2.0]
        rf = full_map[sid]
        vc, vm = verdict_map[sid]
        md.append(
            f"| `{sid}` | {s1['total_return_pct']:+.2f}% ({s1['avg_r']:+.3f}R) | "
            f"{s15['total_return_pct']:+.2f}% ({s15['avg_r']:+.3f}R) | "
            f"{s20['total_return_pct']:+.2f}% ({s20['avg_r']:+.3f}R) | {vm} |"
        )
        log_entries.append(
            {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "phase": "STEP1_SWING_OOS",
                "experiment_id": sid,
                "description": sdesc,
                "full_trades": rf["raw_trades"],
                "full_effective_n": rf["effective_n"],
                "full_return_pct": round(rf["total_return_pct"], 4),
                "full_daily_sharpe": round(rf["daily_sharpe"], 4),
                "full_dsr_prob": round(rf["dsr_prob"], 4),
                "oos_trades": s1["raw_trades"],
                "oos_effective_n": s1["effective_n"],
                "oos_return_pct_1x": round(s1["total_return_pct"], 4),
                "oos_return_pct_15x": round(s15["total_return_pct"], 4),
                "oos_return_pct_20x": round(s20["total_return_pct"], 4),
                "oos_avg_r_1x": round(s1["avg_r"], 4),
                "verdict": vc,
            }
        )

    # 4. Trade-Through Hassasiyet Testi (ETH+SOL+GOLD: 1 bps vs 3 bps vs 5 bps vs 10 bps)
    md.append("\n## 4. Limit Dolum Ger?ek?ilik / Trade-Through Hassasiyet Testi (`ETH+SOL+GOLD`)")
    md.append("| Trade-Through ?art? | Tam ??lem | Fill % | Tam Getiri | Tam Sharpe | Tam MaxDD % | OOS ??lem | OOS Getiri (1.0x) | OOS Avg R |")
    md.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for tt_bps in (1.0, 3.0, 5.0, 10.0):
        tcfg = replace(cfg_limit_tt_1, limit_trade_through_bps=tt_bps)
        tf_res = _run_slice(config, all_frames, all_profiles, all_funding, PRUNED3, tcfg, n_trials=n_trials)
        to_res = _run_slice(config, all_frames, all_profiles, all_funding, PRUNED3, tcfg, start_ms=oos_s, end_ms=oos_e, n_trials=n_trials)
        md.append(
            f"| **{tt_bps:.1f} bps ge?i?** | {tf_res['raw_trades']} | {tf_res['fill_rate_pct']:.1f}% | "
            f"{tf_res['total_return_pct']:+.2f}% | {tf_res['daily_sharpe']:.2f} | -{tf_res['max_dd_pct']:.2f}% | "
            f"{to_res['raw_trades']} | {to_res['total_return_pct']:+.2f}% | {to_res['avg_r']:+.3f}R |"
        )

    text = "\n".join(md) + "\n"
    REPORT_PATH.write_text(text, encoding="utf-8", newline="\n")
    with EXP_LOG_PATH.open("a", encoding="utf-8", newline="\n") as fh:
        for row in log_entries:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    print(text)
    print(f"[OK] Rapor kaydedildi: {REPORT_PATH}")
    print(f"[OK] {len(log_entries)} Adim-1 deneyi append-only eklendi: {EXP_LOG_PATH}")


if __name__ == "__main__":
    main()
