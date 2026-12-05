"""Faz 1'de indirilen gerçek SQLite verisi üzerinde tüm indikatörleri hesaplayıp özetler.

Çalıştırma:
    python -m scripts.check_indicators
    python -m scripts.check_indicators --timeframe 4h
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
from loguru import logger

from src.core.config import load_config
from src.core.exceptions import ConfigError
from src.core.logger import setup_logger
from src.data.storage import MarketDataStorage
from src.indicators.pipeline import compute_ohlcv_indicators

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _fmt(val: float, decimals: int = 2) -> str:
    """Sayısal değeri güvenli biçimde formatlar (NaN ise 'N/A' yazar)."""
    if pd.isna(val):
        return "N/A"
    return f"{float(val):.{decimals}f}"


def main() -> int:
    """Tüm aktif varlıkların son kapanmış mumu için indikatör özetini basar."""
    parser = argparse.ArgumentParser(
        description="Yerel SQLite verisi üzerinde Faz 2 indikatör doğrulama aracı"
    )
    parser.add_argument(
        "--timeframe",
        default="1h",
        choices=["15m", "1h", "4h", "1d"],
        help="İncelenecek mum zaman dilimi (varsayılan: 1h)",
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

    logger.info("============================================================")
    logger.info("İndikatör Özeti | Zaman Dilimi: {} (Son Kapanmış Mum)", args.timeframe)
    logger.info("============================================================")

    for asset_name, profile in config.assets.assets.items():
        if not profile.enabled:
            continue

        symbol = profile.symbol.upper()
        ohlcv_df = storage.load_ohlcv(symbol, args.timeframe)
        if ohlcv_df.empty:
            logger.warning("{} ({}) için {} verisi bulunamadı.", asset_name, symbol, args.timeframe)
            continue

        funding_df = (
            storage.load_funding_rates(symbol) if profile.uses_derivatives_data else None
        )
        deriv_df = (
            storage.load_derivatives_metrics(symbol, period="1h")
            if profile.uses_derivatives_data
            else None
        )

        enriched = compute_ohlcv_indicators(
            df=ohlcv_df,
            params=config.strategy.indicators,
            funding_df=funding_df,
            derivatives_df=deriv_df,
            include_derivatives=True,
        )

        last = enriched.iloc[-1]
        st_dir = "YÜKSELİŞ(+1)" if last["supertrend_direction"] == 1.0 else "DÜŞÜŞ(-1)"
        candle_time = last["open_time"].strftime("%Y-%m-%d %H:%M UTC")

        deriv_text = ""
        if profile.uses_derivatives_data:
            deriv_text = (
                f" | FR_z={_fmt(last['funding_zscore'])}"
                f" | OI_24h%={_fmt(last['oi_change_pct'])}"
                f" | L/S={_fmt(last['long_short_ratio'])}"
            )

        logger.info(
            "{:<5} ({:<7}) @ {} | Close={} | EMA20={} EMA50={} EMA200={} | "
            "ADX={} | ST={} | RSI={} | ATR%={}% | VWAP={} | RelVol={}x{}",
            asset_name,
            symbol,
            candle_time,
            _fmt(last["close"]),
            _fmt(last["ema_20"]),
            _fmt(last["ema_50"]),
            _fmt(last["ema_200"]),
            _fmt(last["adx"]),
            st_dir,
            _fmt(last["rsi"]),
            _fmt(last["atr_pct"]),
            _fmt(last["vwap"]),
            _fmt(last["rel_volume"]),
            deriv_text,
        )

    logger.info("============================================================")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())