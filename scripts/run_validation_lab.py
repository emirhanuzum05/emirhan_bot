# """Faz A Kantitatif Doğrulama Laboratuvarı CLI aracı.

# Çalıştırma:
#     python -m scripts.run_validation_lab --equity 1000 --order-type limit
#     python -m scripts.run_validation_lab --equity 1000 --order-type market --all-assets
# """

# from __future__ import annotations

# import argparse
# import json
# import sys
# from pathlib import Path

# from loguru import logger

# from src.backtest.costs import CostModelConfig
# from src.backtest.engine import BacktestConfig, BacktestEngine
# from src.backtest.validation import (
#     compute_buy_and_hold_benchmark,
#     compute_extended_metrics,
#     format_validation_lab_report,
#     run_chronological_tvt_split,
#     run_cost_and_slippage_stress_test,
#     run_monte_carlo_simulation,
#     serialize_validation_snapshot,
# )
# from src.backtest.walk_forward import run_walk_forward_validation
# from src.core.config import load_config
# from src.core.exceptions import ConfigError
# from src.core.logger import setup_logger
# from src.data.storage import MarketDataStorage
# from src.strategy.signal_engine import prepare_timeframe_frame

# PROJECT_ROOT = Path(__file__).resolve().parents[1]


# def main() -> int:
#     parser = argparse.ArgumentParser(
#         description="Kantitatif Doğrulama Laboratuvarı (TVT + WF + Monte Carlo + Stres Testi)"
#     )
#     parser.add_argument("--equity", type=float, default=1000.0, help="Başlangıç sermayesi (USD)")
#     parser.add_argument(
#         "--ema200",
#         choices=["none", "4h", "1d"],
#         default=None,
#         help="Makro EMA200 filtresini gecici olarak ez (varsayilan: strategy.yaml)",
#     )
#     parser.add_argument(
#         "--order-type",
#         choices=["limit", "market"],
#         default=None,
#         help="Giriş emir türü (boş bırakılırsa strategy.yaml levels.entry_order_type kullanılır)",
#     )
#     parser.add_argument(
#         "--all-assets",
#         action="store_true",
#         help="Yalnızca aktif varlıkları değil 5 varlığın tamamını (BTC, ETH, SOL, GOLD, BRENT) teste dahil et",
#     )
#     parser.add_argument("--mc-runs", type=int, default=1000, help="Monte Carlo simülasyon sayısı")
#     parser.add_argument("--skip-stress", action="store_true", help="Maliyet stres testini atla")
#     parser.add_argument("--skip-wf", action="store_true", help="Walk-forward doğrulamasını atla")
#     parser.add_argument(
#         "--tag",
#         type=str,
#         default="baseline",
#         help="JSON rapor dosya etiketi (data/reports/validation_<tag>.json)",
#     )
#     args = parser.parse_args()

#     try:
#         config = load_config(
#             config_dir=PROJECT_ROOT / "config",
#             env_file=PROJECT_ROOT / ".env",
#         )
#     except ConfigError as exc:
#         print(f"[HATA] Konfigürasyon yüklenemedi:\n{exc}", file=sys.stderr)
#         return 1

#     setup_logger(
#         log_level=config.settings.app.log_level,
#         log_dir=PROJECT_ROOT / config.settings.app.log_dir,
#         secrets=config.get_secret_values(),
#     )

#     db_path = PROJECT_ROOT / config.settings.app.data_dir / "market_data.db"
#     if not db_path.exists():
#         logger.error("Veritabanı bulunamadı: {}", db_path)
#         return 1

#     storage = MarketDataStorage(db_path=db_path)

#     logger.info("5 varlık için piyasa verileri ve indikatörler hazırlanıyor...")
#     all_frames = {}
#     all_profiles = {}
#     all_funding = {}

#     for asset_name, profile in config.assets.assets.items():
#         symbol = profile.symbol.upper()
#         funding_df = storage.load_funding_rates(symbol)
#         deriv_df = (
#             storage.load_derivatives_metrics(symbol, period="1h")
#             if profile.uses_derivatives_data
#             else None
#         )

#         frames = {}
#         missing = False
#         for tf in ("1d", "4h", "1h", "15m"):
#             raw = storage.load_ohlcv(symbol, tf)
#             if raw.empty:
#                 logger.warning("{} ({}) için {} verisi boş, atlanıyor.", asset_name, symbol, tf)
#                 missing = True
#                 break
#             frames[tf] = prepare_timeframe_frame(
#                 ohlcv_df=raw,
#                 strategy_cfg=config.strategy,
#                 funding_df=funding_df if (tf == "1h" and profile.uses_derivatives_data) else None,
#                 derivatives_df=deriv_df if tf == "1h" else None,
#                 include_derivatives=(tf == "1h" and profile.uses_derivatives_data),
#             )
#         if missing:
#             continue

#         all_frames[asset_name] = frames
#         all_profiles[asset_name] = profile
#         if funding_df is not None and not funding_df.empty:
#             all_funding[asset_name] = funding_df

#     # Benchmark her zaman veritabanındaki TÜM mevcut varlıklar (5 varlık) için hesaplanır
#     benchmarks = compute_buy_and_hold_benchmark(all_frames, all_profiles)

#     selected_assets = [
#         a for a in all_frames if args.all_assets or all_profiles[a].enabled
#     ]
#     if not selected_assets:
#         logger.error("Test edilecek geçerli varlık bulunamadı.")
#         return 1

#     eval_frames = {a: all_frames[a] for a in selected_assets}
#     eval_profiles = {a: all_profiles[a] for a in selected_assets}
#     eval_funding = {a: all_funding[a] for a in selected_assets if a in all_funding}
    
#     eval_strategy = config.strategy
#     if args.ema200 is not None:
#         eval_strategy = config.strategy.model_copy(
#             update={
#                 "thresholds": config.strategy.thresholds.model_copy(
#                     update={"macro_ema200_filter": args.ema200}
#                 )
#             }
#         )
#     eff_ema200 = eval_strategy.thresholds.macro_ema200_filter

#     lv = config.strategy.levels
#     eff_order_type = args.order_type or lv.entry_order_type
#     bt_cfg = BacktestConfig(
#         initial_equity_usd=args.equity,
#         entry_order_type=eff_order_type,
#         limit_expiry_bars_15m=lv.limit_expiry_bars_15m,
#         move_sl_to_tp1_after_tp2=lv.move_sl_to_tp1_after_tp2,
#         costs=CostModelConfig(slippage_bps=3.0),
#     )

#     scope_label = f"{len(selected_assets)} Varlık ({', '.join(selected_assets)}) | {eff_order_type.upper()} | EMA200={eff_ema200}"

#     base_engine = BacktestEngine(
#         strategy_cfg=config.strategy,
#         risk_cfg=config.settings.risk,
#         safety_cfg=config.settings.safety,
#         backtest_cfg=bt_cfg,
#     )
#     base_res = base_engine.run(
#         assets_frames=eval_frames,
#         asset_profiles=eval_profiles,
#         funding_by_asset=eval_funding,
#     )
#     base_metrics = compute_extended_metrics(base_res)

#     logger.info("Kronolojik Train (50%) / Validation (25%) / Test (25%) çalıştırılıyor...")
#     tvt_segments = run_chronological_tvt_split(
#         assets_frames=eval_frames,
#         asset_profiles=eval_profiles,
#         strategy_cfg=config.strategy,
#         risk_cfg=config.settings.risk,
#         safety_cfg=config.settings.safety,
#         backtest_cfg=bt_cfg,
#         funding_by_asset=eval_funding,
#     )

#     wf_lines: list[str] = []
#     if not args.skip_wf:
#         logger.info("Düzeltilmiş Walk-Forward (3 katmanlı OOS) çalıştırılıyor...")
#         wf_rep = run_walk_forward_validation(
#             assets_frames=eval_frames,
#             asset_profiles=eval_profiles,
#             strategy_cfg=config.strategy,
#             risk_cfg=config.settings.risk,
#             safety_cfg=config.settings.safety,
#             backtest_cfg=bt_cfg,
#             funding_by_asset=eval_funding,
#             n_folds=3,
#         )
#         for f in wf_rep.folds:
#             wf_lines.append(
#                 f"  Katman {f.fold_index} | min_score={f.selected_min_score:.0f} | "
#                 f"IS: N={f.is_metrics.total_trades} ({f.is_metrics.expectancy_r:+.2f}R, PF={f.is_metrics.profit_factor:.2f}) | "
#                 f"OOS ({f.oos_start_utc.strftime('%m-%d')}..{f.oos_end_utc.strftime('%m-%d')}): "
#                 f"N={f.oos_metrics.total_trades} ({f.oos_metrics.expectancy_r:+.2f}R, Net=${f.oos_metrics.net_pnl_usd:+.2f}, PF={f.oos_metrics.profit_factor:.2f})"
#             )
#         cm = wf_rep.combined_oos_metrics
#         wf_lines.append(
#             f"  BİRLEŞİK OOS         : N={cm.total_trades} | WR=%{cm.win_rate_pct:.1f} | "
#             f"PF={cm.profit_factor:.2f} | Ort={cm.expectancy_r:+.3f}R | Net=${cm.net_pnl_usd:+.2f} | DD=%{cm.max_drawdown_pct:.2f}"
#         )
#         for w in wf_rep.overfitting_warnings:
#             wf_lines.append(f"  [UYARI] {w}")

#     logger.info("Monte Carlo simülasyonu ({} koşu) çalıştırılıyor...", args.mc_runs)
#     mc_res = run_monte_carlo_simulation(
#         trades=base_res.trades,
#         initial_equity_usd=args.equity,
#         n_simulations=args.mc_runs,
#         seed=42,
#     )

#     stress_res = []
#     if not args.skip_stress:
#         logger.info("Maliyet ve slippage stres testleri (4 senaryo) çalıştırılıyor...")
#         stress_res = run_cost_and_slippage_stress_test(
#             assets_frames=eval_frames,
#             asset_profiles=eval_profiles,
#             strategy_cfg=config.strategy,
#             risk_cfg=config.settings.risk,
#             safety_cfg=config.settings.safety,
#             base_cfg=bt_cfg,
#             funding_by_asset=eval_funding,
#         )

#     report_text = format_validation_lab_report(
#         title=scope_label,
#         metrics=base_metrics,
#         benchmarks=benchmarks,
#         tvt_segments=tvt_segments,
#         monte_carlo=mc_res,
#         stress_results=stress_res,
#         wf_summary_lines=wf_lines or None,
#     )
#     print("\n" + report_text + "\n")

#     reports_dir = PROJECT_ROOT / config.settings.app.data_dir / "reports"
#     reports_dir.mkdir(parents=True, exist_ok=True)
#     out_json = reports_dir / f"validation_{args.tag}.json"
#     snapshot = serialize_validation_snapshot(
#         title=scope_label,
#         metrics=base_metrics,
#         monte_carlo=mc_res,
#         tvt_segments=tvt_segments,
#         stress_results=stress_res,
#     )
#     out_json.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")
#     logger.info("Doğrulama özeti kaydedildi: {}", out_json)
#     return 0


# if __name__ == "__main__":
#     raise SystemExit(main())
































"""Faz A/B Kantitatif Doğrulama Laboratuvarı CLI aracı.

Çalıştırma:
    python -m scripts.run_validation_lab --equity 1000 --order-type limit --ema200 1d --all-assets --tag fazB_h1b_5assets
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from loguru import logger

from src.backtest.costs import CostModelConfig
from src.backtest.engine import BacktestConfig, BacktestEngine
from src.backtest.validation import (
    compute_buy_and_hold_benchmark,
    compute_extended_metrics,
    format_validation_lab_report,
    run_chronological_tvt_split,
    run_cost_and_slippage_stress_test,
    run_monte_carlo_simulation,
    serialize_validation_snapshot,
)
from src.backtest.walk_forward import run_walk_forward_validation
from src.core.config import AssetProfile, load_config
from src.core.exceptions import ConfigError
from src.core.logger import setup_logger
from src.data.storage import MarketDataStorage
from src.strategy.signal_engine import prepare_timeframe_frame

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def parse_asset_overrides(
    raw_overrides: list[str],
    target_profiles: dict[str, AssetProfile],
) -> dict[str, AssetProfile]:
    """AssetProfile sözlüğünü geçici CLI override argümanlarına göre günceller.

    Format: 'ASSET:key=val,key=val' (Örn: 'GOLD:min_stop_pct_override=1.20,sl_atr_mult_override=2.10')
    """
    updated = dict(target_profiles)
    for item in raw_overrides:
        if not item or ":" not in item:
            continue
        asset_key, pairs_str = item.split(":", 1)
        asset_key = asset_key.strip().upper()
        if asset_key not in updated:
            logger.warning("Override edilmek istenen varlık hedef kümede bulunamadı: {}", asset_key)
            continue
        upd: dict[str, Any] = {}
        for pair in pairs_str.split(","):
            if "=" not in pair:
                continue
            k, v = pair.split("=", 1)
            k = k.strip()
            v = v.strip()
            if v.lower() in ("null", "none"):
                val = None
            elif v.lower() == "true":
                val = True
            elif v.lower() == "false":
                val = False
            else:
                try:
                    val = float(v) if ("." in v or "e" in v.lower()) else int(v)
                except ValueError:
                    val = v
            upd[k] = val
        updated[asset_key] = updated[asset_key].model_copy(update=upd)
        logger.info("Geçici profil override uygulandı -> {}: {}", asset_key, upd)
    return updated


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Kantitatif Doğrulama Laboratuvarı (TVT + WF + Monte Carlo + Stres Testi)"
    )
    parser.add_argument("--equity", type=float, default=1000.0, help="Başlangıç sermayesi (USD)")
    parser.add_argument(
        "--order-type",
        choices=["limit", "market"],
        default=None,
        help="Giriş emir türü (boş bırakılırsa strategy.yaml levels.entry_order_type kullanılır)",
    )
    parser.add_argument(
        "--ema200",
        choices=["none", "4h", "1d"],
        default=None,
        help="Makro EMA200 filtresini geçici olarak ez (varsayılan: strategy.yaml)",
    )
    parser.add_argument(
        "--all-assets",
        action="store_true",
        help="Yalnızca aktif varlıkları değil 5 varlığın tamamını (BTC, ETH, SOL, GOLD, BRENT) teste dahil et",
    )
    parser.add_argument(
        "--asset-override",
        action="append",
        default=[],
        help="Geçici varlık parametresi ezme. Format: ASSET:k=v,k=v (Örn: GOLD:min_stop_pct_override=1.20,sl_atr_mult_override=2.10)",
    )
    parser.add_argument("--mc-runs", type=int, default=1000, help="Monte Carlo simülasyon sayısı")
    parser.add_argument("--skip-stress", action="store_true", help="Maliyet stres testini atla")
    parser.add_argument("--skip-wf", action="store_true", help="Walk-forward doğrulamasını atla")
    parser.add_argument(
        "--tag",
        type=str,
        default="baseline",
        help="JSON rapor dosya etiketi (data/reports/validation_<tag>.json)",
    )
    args = parser.parse_args()

    try:
        config = load_config(
            config_dir=PROJECT_ROOT / "config",
            env_file=PROJECT_ROOT / ".env",
        )
    except ConfigError as exc:
        print(f"[HATA] Konfigürasyon yüklenemedi:\n{exc}", file=sys.stderr)
        return 1

    setup_logger(
        log_level=config.settings.app.log_level,
        log_dir=PROJECT_ROOT / config.settings.app.log_dir,
        secrets=config.get_secret_values(),
    )

    db_path = PROJECT_ROOT / config.settings.app.data_dir / "market_data.db"
    if not db_path.exists():
        logger.error("Veritabanı bulunamadı: {}", db_path)
        return 1

    storage = MarketDataStorage(db_path=db_path)

    logger.info("5 varlık için piyasa verileri ve indikatörler hazırlanıyor...")
    all_frames = {}
    all_profiles = {}
    all_funding = {}

    for asset_name, profile in config.assets.assets.items():
        symbol = profile.symbol.upper()
        funding_df = storage.load_funding_rates(symbol)
        deriv_df = (
            storage.load_derivatives_metrics(symbol, period="1h")
            if profile.uses_derivatives_data
            else None
        )

        frames = {}
        missing = False
        for tf in ("1d", "4h", "1h", "15m"):
            raw = storage.load_ohlcv(symbol, tf)
            if raw.empty:
                logger.warning("{} ({}) için {} verisi boş, atlanıyor.", asset_name, symbol, tf)
                missing = True
                break
            frames[tf] = prepare_timeframe_frame(
                ohlcv_df=raw,
                strategy_cfg=config.strategy,
                funding_df=funding_df if (tf == "1h" and profile.uses_derivatives_data) else None,
                derivatives_df=deriv_df if tf == "1h" else None,
                include_derivatives=(tf == "1h" and profile.uses_derivatives_data),
            )
        if missing:
            continue

        all_frames[asset_name] = frames
        all_profiles[asset_name] = profile
        if funding_df is not None and not funding_df.empty:
            all_funding[asset_name] = funding_df

    benchmarks = compute_buy_and_hold_benchmark(all_frames, all_profiles)

    selected_assets = [
        a for a in all_frames if args.all_assets or all_profiles[a].enabled
    ]
    if not selected_assets:
        logger.error("Test edilecek geçerli varlık bulunamadı.")
        return 1

    eval_frames = {a: all_frames[a] for a in selected_assets}
    eval_profiles = {a: all_profiles[a] for a in selected_assets}
    eval_funding = {a: all_funding[a] for a in selected_assets if a in all_funding}

    if args.asset_override:
        eval_profiles = parse_asset_overrides(args.asset_override, eval_profiles)

    eval_strategy = config.strategy
    if args.ema200 is not None:
        eval_strategy = config.strategy.model_copy(
            update={
                "thresholds": config.strategy.thresholds.model_copy(
                    update={"macro_ema200_filter": args.ema200}
                )
            }
        )
    eff_ema200 = eval_strategy.thresholds.macro_ema200_filter

    lv = eval_strategy.levels
    eff_order_type = args.order_type or lv.entry_order_type
    bt_cfg = BacktestConfig(
        initial_equity_usd=args.equity,
        entry_order_type=eff_order_type,
        limit_expiry_bars_15m=lv.limit_expiry_bars_15m,
        move_sl_to_tp1_after_tp2=lv.move_sl_to_tp1_after_tp2,
        costs=CostModelConfig(slippage_bps=3.0),
    )

    scope_label = f"{len(selected_assets)} Varlık ({', '.join(selected_assets)}) | {eff_order_type.upper()} | EMA200={eff_ema200}"
    logger.info("Referans backtest başlıyor: {}", scope_label)

    base_engine = BacktestEngine(
        strategy_cfg=eval_strategy,
        risk_cfg=config.settings.risk,
        safety_cfg=config.settings.safety,
        backtest_cfg=bt_cfg,
    )
    base_res = base_engine.run(
        assets_frames=eval_frames,
        asset_profiles=eval_profiles,
        funding_by_asset=eval_funding,
    )
    base_metrics = compute_extended_metrics(base_res)

    logger.info("Kronolojik Train (50%) / Validation (25%) / Test (25%) çalıştırılıyor...")
    tvt_segments = run_chronological_tvt_split(
        assets_frames=eval_frames,
        asset_profiles=eval_profiles,
        strategy_cfg=eval_strategy,
        risk_cfg=config.settings.risk,
        safety_cfg=config.settings.safety,
        backtest_cfg=bt_cfg,
        funding_by_asset=eval_funding,
    )

    wf_lines: list[str] = []
    if not args.skip_wf:
        logger.info("Düzeltilmiş Walk-Forward (3 katmanlı OOS) çalıştırılıyor...")
        wf_rep = run_walk_forward_validation(
            assets_frames=eval_frames,
            asset_profiles=eval_profiles,
            strategy_cfg=eval_strategy,
            risk_cfg=config.settings.risk,
            safety_cfg=config.settings.safety,
            backtest_cfg=bt_cfg,
            funding_by_asset=eval_funding,
            n_folds=3,
        )
        for f in wf_rep.folds:
            wf_lines.append(
                f"  Katman {f.fold_index} | min_score={f.selected_min_score:.0f} | "
                f"IS: N={f.is_metrics.total_trades} ({f.is_metrics.expectancy_r:+.2f}R, PF={f.is_metrics.profit_factor:.2f}) | "
                f"OOS ({f.oos_start_utc.strftime('%m-%d')}..{f.oos_end_utc.strftime('%m-%d')}): "
                f"N={f.oos_metrics.total_trades} ({f.oos_metrics.expectancy_r:+.2f}R, Net=${f.oos_metrics.net_pnl_usd:+.2f}, PF={f.oos_metrics.profit_factor:.2f})"
            )
        cm = wf_rep.combined_oos_metrics
        wf_lines.append(
            f"  BİRLEŞİK OOS         : N={cm.total_trades} | WR=%{cm.win_rate_pct:.1f} | "
            f"PF={cm.profit_factor:.2f} | Ort={cm.expectancy_r:+.3f}R | Net=${cm.net_pnl_usd:+.2f} | DD=%{cm.max_drawdown_pct:.2f}"
        )
        for w in wf_rep.overfitting_warnings:
            wf_lines.append(f"  [UYARI] {w}")

    logger.info("Monte Carlo simülasyonu ({} koşu) çalıştırılıyor...", args.mc_runs)
    mc_res = run_monte_carlo_simulation(
        trades=base_res.trades,
        initial_equity_usd=args.equity,
        n_simulations=args.mc_runs,
        seed=42,
    )

    stress_res = []
    if not args.skip_stress:
        logger.info("Maliyet ve slippage stres testleri (4 senaryo) çalıştırılıyor...")
        stress_res = run_cost_and_slippage_stress_test(
            assets_frames=eval_frames,
            asset_profiles=eval_profiles,
            strategy_cfg=eval_strategy,
            risk_cfg=config.settings.risk,
            safety_cfg=config.settings.safety,
            base_cfg=bt_cfg,
            funding_by_asset=eval_funding,
        )

    report_text = format_validation_lab_report(
        title=scope_label,
        metrics=base_metrics,
        benchmarks=benchmarks,
        tvt_segments=tvt_segments,
        monte_carlo=mc_res,
        stress_results=stress_res,
        wf_summary_lines=wf_lines or None,
    )
    print("\n" + report_text + "\n")

    reports_dir = PROJECT_ROOT / config.settings.app.data_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    out_json = reports_dir / f"validation_{args.tag}.json"
    snapshot = serialize_validation_snapshot(
        title=scope_label,
        metrics=base_metrics,
        monte_carlo=mc_res,
        tvt_segments=tvt_segments,
        stress_results=stress_res,
    )
    out_json.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info("Doğrulama özeti kaydedildi: {}", out_json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())