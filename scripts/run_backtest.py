"""Faz 6 Portföy Backtest ve Walk-Forward doğrulama çalıştırıcı betiği.

Çalıştırma:
    python -m scripts.run_backtest
    python -m scripts.run_backtest --equity 500
    python -m scripts.run_backtest --equity 1000 --no-walk-forward
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from loguru import logger

from src.backtest.costs import CostModelConfig
from src.backtest.engine import BacktestConfig, BacktestEngine
from src.backtest.metrics import compute_performance_metrics
from src.backtest.report import (
    export_trades_csv,
    format_backtest_report,
    save_equity_curve_chart,
)
from src.backtest.walk_forward import run_walk_forward_validation
from src.core.config import load_config
from src.core.exceptions import ConfigError
from src.core.logger import setup_logger
from src.data.storage import MarketDataStorage
from src.strategy.signal_engine import prepare_timeframe_frame

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    """Yerel SQLite verisi üzerinde tam portföy backtestini ve walk-forward testini çalıştırır."""
    parser = argparse.ArgumentParser(
        description="Faz 6 Maliyetli Portföy Backtest ve Walk-Forward Rapor Aracı"
    )
    parser.add_argument(
        "--equity",
        type=float,
        default=1000.0,
        help="Başlangıç sermayesi USD (varsayılan: 1000)",
    )
    parser.add_argument(
        "--slippage-bps",
        type=float,
        default=3.0,
        help="Piyasa emirleri için slippage baz puan (varsayılan: 3.0 = %0.03)",
    )
    parser.add_argument(
        "--no-walk-forward",
        action="store_true",
        help="Walk-forward doğrulamasını atla (daha hızlı tek koşu)",
    )
    parser.add_argument(
        "--no-chart",
        action="store_true",
        help="PNG equity curve grafiği üretimini kapat",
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
        logger.error(
            "Veritabanı bulunamadı ({}). Önce 'python -m scripts.download_history' çalıştırın.",
            db_path,
        )
        return 1

    storage = MarketDataStorage(db_path=db_path)

    logger.info("Veriler yükleniyor ve indikatör/yapı/rejim boru hattı hazırlanıyor...")
    assets_frames = {}
    asset_profiles = {}
    funding_by_asset = {}

    for asset_name, profile in config.assets.assets.items():
        if not profile.enabled:
            continue
        symbol = profile.symbol.upper()
        funding_df = (
            storage.load_funding_rates(symbol) if profile.uses_derivatives_data else None
        )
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
                logger.warning("{} ({}) için {} verisi eksik, atlanıyor.", asset_name, symbol, tf)
                missing = True
                break
            frames[tf] = prepare_timeframe_frame(
                ohlcv_df=raw,
                strategy_cfg=config.strategy,
                funding_df=funding_df if tf == "1h" else None,
                derivatives_df=deriv_df if tf == "1h" else None,
                include_derivatives=(tf == "1h" and profile.uses_derivatives_data),
            )
        if missing:
            continue

        assets_frames[asset_name] = frames
        asset_profiles[asset_name] = profile
        if funding_df is not None and not funding_df.empty:
            funding_by_asset[asset_name] = funding_df

    if not assets_frames:
        logger.error("Backtest için geçerli varlık verisi yüklenemedi.")
        return 1

    bt_cfg = BacktestConfig(
        initial_equity_usd=args.equity,
        costs=CostModelConfig(slippage_bps=args.slippage_bps),
    )

    logger.info(
        "Ana portföy backtesti başlıyor ({} varlık | Başlangıç: ${:.2f})...",
        len(assets_frames),
        args.equity,
    )
    engine = BacktestEngine(
        strategy_cfg=config.strategy,
        risk_cfg=config.settings.risk,
        safety_cfg=config.settings.safety,
        backtest_cfg=bt_cfg,
    )
    result = engine.run(
        assets_frames=assets_frames,
        asset_profiles=asset_profiles,
        funding_by_asset=funding_by_asset,
    )
    metrics = compute_performance_metrics(result)

    wf_report = None
    if not args.no_walk_forward:
        logger.info("Walk-forward (3 katmanlı OOS) doğrulaması çalıştırılıyor...")
        wf_report = run_walk_forward_validation(
            assets_frames=assets_frames,
            asset_profiles=asset_profiles,
            strategy_cfg=config.strategy,
            risk_cfg=config.settings.risk,
            safety_cfg=config.settings.safety,
            backtest_cfg=bt_cfg,
            funding_by_asset=funding_by_asset,
            n_folds=3,
        )

    report_text = format_backtest_report(result, metrics, wf_report=wf_report)
    print("\n" + report_text + "\n")

    reports_dir = PROJECT_ROOT / config.settings.app.data_dir / "reports"
    csv_path = export_trades_csv(result.trades, reports_dir / "backtest_trades.csv")
    logger.info("İşlem listesi CSV kaydedildi: {}", csv_path)

    if not args.no_chart:
        chart_path = save_equity_curve_chart(
            result, metrics, reports_dir / "equity_curve.png"
        )
        if chart_path is not None:
            logger.info("Equity curve grafiği kaydedildi: {}", chart_path)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())