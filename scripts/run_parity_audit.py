from __future__ import annotations

import argparse
from pathlib import Path

from src.core.config import load_config
from src.observability.parity import (
    check_indicator_causality,
    freeze_golden_sample,
    load_raw_asset_data,
    run_live_vs_backtest_parity,
    verify_golden_sample,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Part 2B: Look-Ahead, Canli/Backtest Parity ve Altin Ornek Denetimi")
    parser.add_argument("--db", default="data/market_data.db", help="OHLCV SQLite yolu")
    parser.add_argument("--assets", default="BTC,ETH,GOLD", help="Virgul ayri varlik listesi")
    parser.add_argument("--bars", type=int, default=96, help="Parity icin son N 15m mumu (96 = 24 saat)")
    parser.add_argument("--live-window-15m", type=int, default=800, help="Canli 15m pencere uzunlugu")
    parser.add_argument("--live-window-htf", type=int, default=500, help="Canli 1h/4h/1d pencere uzunlugu")
    parser.add_argument("--freeze-golden", action="store_true", help="IS diliminden yeni altin ornek dondur")
    parser.add_argument("--golden-path", default="tests/fixtures/golden_sample.json.gz", help="Altin ornek dosya yolu")
    parser.add_argument("--skip-causality", action="store_true", help="Look-ahead denetimini atla")
    args = parser.parse_args()

    config = load_config()
    db_path = Path(args.db)
    golden_path = Path(args.golden_path)
    assets = [a.strip().upper() for a in args.assets.split(",") if a.strip()]

    if args.freeze_golden:
        payload = freeze_golden_sample(db_path=db_path, config=config, output_path=golden_path)
        meta = payload["meta"]
        exp = payload["expected"]
        size_kb = golden_path.stat().st_size / 1024.0
        print(
            f"[GOLDEN FROZEN] {meta['asset']} ({meta['symbol']}) | close_ms={meta['candle_close_ms']} "
            f"| {exp['direction']} score={exp['score']:.2f} entry={exp['entry_price']} | {size_kb:.1f} KB"
        )

    failures = 0

    if not args.skip_causality:
        print("\n=== 1. LOOK-AHEAD (ON-EK DEGISMEZLIGI) DENETIMI ===")
        for asset in assets:
            profile = config.assets.assets[asset]
            raw_frames, funding_df, deriv_df = load_raw_asset_data(
                db_path=db_path,
                symbol=profile.symbol,
                include_derivatives=bool(profile.uses_derivatives_data),
            )
            for tf in ("15m", "1h", "4h", "1d"):
                use_d = tf == "1h" and bool(profile.uses_derivatives_data)
                rep = check_indicator_causality(
                    ohlcv_df=raw_frames[tf],
                    strategy_cfg=config.strategy,
                    symbol=profile.symbol,
                    timeframe=tf,
                    funding_df=funding_df if use_d else None,
                    derivatives_df=deriv_df if use_d else None,
                    include_derivatives=use_d,
                )
                status = "PASS" if rep.passed else "FAIL"
                print(
                    f"  {asset:<5} {tf:<3} | {status} | cuts={rep.checked_cuts} "
                    f"| leaks={len(rep.leaking_columns)} | nan_issues={rep.nan_issues}"
                )
                if not rep.passed:
                    failures += 1
                    for col, detail in list(rep.leaking_columns.items())[:10]:
                        print(f"    -> LEAK [{col}]: {detail}")

    print(f"\n=== 2. CANLI vs BACKTEST PARITY DENETIMI (Son {args.bars} bar) ===")
    for asset in assets:
        prep = run_live_vs_backtest_parity(
            db_path=db_path,
            config=config,
            asset_name=asset,
            n_bars=args.bars,
            live_window_15m=args.live_window_15m,
            live_window_htf=args.live_window_htf,
        )
        status = "PASS" if prep.passed else "FAIL"
        print(
            f"  {asset:<5} | {status} | bars={prep.bars_checked} "
            f"| bt_act={prep.actionable_backtest} live_act={prep.actionable_live} "
            f"| mismatches={len(prep.mismatches)}"
        )
        if not prep.passed:
            failures += 1
            for mm in prep.mismatches[:8]:
                print(
                    f"    -> bar={mm.bar_index} field={mm.field} "
                    f"bt={mm.backtest_val!r} live={mm.live_val!r}"
                )

    if golden_path.exists():
        print("\n=== 3. ALTIN ORNEK (GOLDEN SAMPLE) DOGRULAMASI ===")
        gres = verify_golden_sample(fixture_path=golden_path, config=config)
        status = "PASS" if gres.passed else "FAIL"
        print(
            f"  {gres.asset:<5} ({gres.symbol}) | {status} "
            f"| {gres.actual_direction} score={gres.actual_score:.2f} "
            f"| config_changed={gres.config_changed}"
        )
        if not gres.passed:
            failures += 1
            for d in gres.diffs:
                print(f"    -> DIFF: {d}")
    else:
        print(f"\n[UYARI] Altin ornek henuz yok: {golden_path} (--freeze-golden ile olustur)")

    if failures > 0:
        raise SystemExit(1)


if __name__ == "__main__":
    main()