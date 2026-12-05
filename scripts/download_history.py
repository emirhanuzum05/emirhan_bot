"""Doğrulanan varlıklar için 4 zaman diliminde geçmiş OHLCV ve türev verilerini indirir.

Özellikler:
- Yalnızca kapanmış mumları indirir (look-ahead bias yok)
- SQLite önbelleğine artımlı (incremental) yazar; tekrar çalıştırmada sadece yeni mumları çeker
- İndirme sonrası her varlık/zaman dilimi için veri kalitesi raporu basar

Çalıştırma:
    python -m scripts.download_history
"""

from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from pathlib import Path

import pandas as pd
from loguru import logger

from src.core.config import load_config
from src.core.exceptions import ConfigError, DataError
from src.core.logger import setup_logger
from src.core.time_utils import get_timeframe_seconds, utc_now
from src.data.binance_client import MAINNET_FAPI_URL, BinanceFuturesClient
from src.data.data_quality import analyze_ohlcv_quality
from src.data.storage import MarketDataStorage

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# İlk indirme için zaman dilimine göre varsayılan geçmiş gün sayısı
DEFAULT_LOOKBACK_DAYS: dict[str, int] = {
    "15m": 45,
    "1h": 120,
    "4h": 365,
    "1d": 730,
}


def main() -> int:
    """Geçmiş veri indirme ve kalite doğrulama sürecini çalıştırır."""
    parser = argparse.ArgumentParser(
        description="Binance Futures geçmiş OHLCV ve kripto türev verisi indirici"
    )
    parser.add_argument(
        "--assets",
        nargs="+",
        default=None,
        help="Sadece belirli varlıkları indir (ör. --assets BTC ETH)",
    )
    parser.add_argument(
        "--days-15m", type=int, default=DEFAULT_LOOKBACK_DAYS["15m"]
    )
    parser.add_argument(
        "--days-1h", type=int, default=DEFAULT_LOOKBACK_DAYS["1h"]
    )
    parser.add_argument(
        "--days-4h", type=int, default=DEFAULT_LOOKBACK_DAYS["4h"]
    )
    parser.add_argument(
        "--days-1d", type=int, default=DEFAULT_LOOKBACK_DAYS["1d"]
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

    lookback_map = {
        "15m": args.days_15m,
        "1h": args.days_1h,
        "4h": args.days_4h,
        "1d": args.days_1d,
    }

    timeframes = [
        *config.settings.timeframes.macro,
        config.settings.timeframes.setup,
        config.settings.timeframes.entry,
    ]

    db_path = PROJECT_ROOT / config.settings.app.data_dir / "market_data.db"
    storage = MarketDataStorage(db_path=db_path)

    selected_assets = (
        {name.upper() for name in args.assets} if args.assets else None
    )

    logger.info("============================================================")
    logger.info("Geçmiş Veri İndirme Başlıyor | Veritabanı: {}", db_path)
    logger.info("Zaman dilimleri: {}", ", ".join(timeframes))
    logger.info("============================================================")

    now_dt = utc_now()

    with BinanceFuturesClient(
        base_url=MAINNET_FAPI_URL,
        candle_close_buffer_seconds=config.settings.app.candle_close_buffer_seconds,
    ) as client:
        try:
            exchange_info = client.get_exchange_info()
            available_symbols = {
                str(item["symbol"]).upper()
                for item in exchange_info.get("symbols", [])
            }
        except DataError as exc:
            logger.error("Binance exchangeInfo alınamadı: {}", exc)
            return 1

        reports_summary: list[str] = []

        for asset_name, profile in config.assets.assets.items():
            if not profile.enabled:
                continue
            if selected_assets and asset_name.upper() not in selected_assets:
                continue

            symbol = profile.symbol.upper()
            if symbol not in available_symbols:
                logger.warning(
                    "ATLANDI: {} ({}) Binance Futures listesinde bulunamadı. "
                    "Önce scripts/check_symbols.py çıktısına göre assets.yaml'ı güncelleyin.",
                    asset_name,
                    symbol,
                )
                continue

            logger.info("--- {} ({}) indiriliyor ---", asset_name, symbol)

            for tf in timeframes:
                interval_ms = get_timeframe_seconds(tf) * 1000
                latest_ms = storage.get_latest_open_time_ms(symbol, tf)

                if latest_ms is not None:
                    # Artımlı güncelleme: kayıtlı son mumun hemen sonrasından devam et
                    start_ms = latest_ms + interval_ms
                    mode_label = "artımlı"
                else:
                    days = lookback_map[tf]
                    start_dt = now_dt - timedelta(days=days)
                    start_ms = int(start_dt.timestamp() * 1000)
                    mode_label = f"ilk indirme ({days} gün)"

                try:
                    fetched = client.fetch_ohlcv_paginated(
                        symbol=symbol,
                        interval=tf,
                        start_time_ms=start_ms,
                        now_utc=now_dt,
                    )
                    inserted = storage.upsert_ohlcv(symbol, tf, fetched)
                    logger.info(
                        "{} {} ({}): {} yeni kapanmış mum kaydedildi.",
                        symbol,
                        tf,
                        mode_label,
                        inserted,
                    )
                except DataError as exc:
                    logger.error("{} {} indirilirken hata: {}", symbol, tf, exc)
                    continue

                # Veritabanındaki toplam seri üzerinde kalite denetimi yap
                stored_df = storage.load_ohlcv(symbol, tf)
                report = analyze_ohlcv_quality(
                    df=stored_df,
                    symbol=symbol,
                    timeframe=tf,
                    gap_tolerance_minutes=profile.gap_tolerance_minutes,
                )
                reports_summary.append(report.summary())

            # Kripto varlıklar için türev verileri (Funding Rate, OI, Long/Short)
            if profile.uses_derivatives_data:
                try:
                    latest_funding = storage.get_latest_funding_time_ms(symbol)
                    funding_start = (
                        latest_funding + 1
                        if latest_funding is not None
                        else int((now_dt - timedelta(days=90)).timestamp() * 1000)
                    )
                    fr_df = client.get_funding_rate_history(
                        symbol, start_time_ms=funding_start
                    )
                    fr_count = storage.upsert_funding_rates(symbol, fr_df)

                    oi_df = client.get_open_interest_history(symbol, period="1h", limit=500)
                    ls_df = client.get_long_short_ratio(symbol, period="1h", limit=500)

                    oi_count = storage.upsert_derivatives_metrics(symbol, "1h", oi_df)
                    ls_count = storage.upsert_derivatives_metrics(symbol, "1h", ls_df)

                    logger.info(
                        "{} türev verileri kaydedildi | funding: {}, OI(1h): {}, L/S(1h): {}",
                        symbol,
                        fr_count,
                        oi_count,
                        ls_count,
                    )
                except DataError as exc:
                    logger.warning(
                        "{} türev verileri alınamadı (OHLCV etkilenmedi): {}",
                        symbol,
                        exc,
                    )

        logger.info("============================================================")
        logger.info("VERİ KALİTESİ ÖZET RAPORU")
        logger.info("============================================================")
        for line in reports_summary:
            if line.startswith("[SORUNLU]"):
                logger.warning(line)
            else:
                logger.info(line)
        logger.info("============================================================")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())