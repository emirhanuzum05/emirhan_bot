"""Binance USD-M Futures üzerinden 1 yıllık (365 gün + indikatör ısınma payı)
geçmiş OHLCV ve funding verilerini çekip data/market_data.db veritabanına kaydeder.

Çalıştırma:
    python -m scripts.fetch_historical_1y --days 365 --all-assets
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import requests
from loguru import logger

from src.core.config import load_config
from src.core.exceptions import ConfigError
from src.core.logger import setup_logger
from src.core.time_utils import ms_to_utc, utc_now, utc_to_ms
from src.data.storage import MarketDataStorage
from src.execution.market_sync import _fallback_sqlite_upsert

PROJECT_ROOT = Path(__file__).resolve().parents[1]

BINANCE_FAPI_KLINES = "https://fapi.binance.com/fapi/v1/klines"
BINANCE_FAPI_FUNDING = "https://fapi.binance.com/fapi/v1/fundingRate"

TF_STEP_MS: dict[str, int] = {
    "15m": 15 * 60 * 1000,
    "1h": 60 * 60 * 1000,
    "4h": 4 * 60 * 60 * 1000,
    "1d": 24 * 60 * 60 * 1000,
}


def _request_with_retry(
    session: requests.Session,
    url: str,
    params: dict[str, Any],
    timeout: float = 15.0,
) -> Any:
    for attempt in range(4):
        try:
            resp = session.get(url, params=params, timeout=timeout)
        except requests.RequestException as exc:
            if attempt < 3:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise RuntimeError(f"Ağ hatası ({url}): {exc}") from exc

        if resp.status_code == 451:
            raise RuntimeError("Binance HTTP 451 bölge kısıtlaması!")
        if resp.status_code == 429:
            wait_s = 3.0 * (attempt + 1)
            logger.warning("Binance 429 rate-limit; {} sn bekleniyor...", wait_s)
            time.sleep(wait_s)
            continue
        if resp.status_code != 200:
            raise RuntimeError(f"Binance HTTP {resp.status_code}: {resp.text[:200]}")
        return resp.json()

    raise RuntimeError(f"İstek tamamlanamadı: {url}")


def fetch_paginated_klines(
    session: requests.Session,
    symbol: str,
    timeframe: str,
    start_utc: datetime,
    end_utc: datetime,
    buffer_seconds: int = 3,
) -> pd.DataFrame:
    """Belirtilen tarih aralığındaki TÜM kapanmış mumları 1500'lük sayfalar halinde çeker."""
    step_ms = TF_STEP_MS[timeframe]
    cursor_ms = utc_to_ms(start_utc)
    cutoff_ms = utc_to_ms(end_utc) - (buffer_seconds * 1000)

    records: list[dict[str, Any]] = []
    while cursor_ms < cutoff_ms:
        batch = _request_with_retry(
            session,
            BINANCE_FAPI_KLINES,
            params={
                "symbol": symbol.upper(),
                "interval": timeframe,
                "startTime": cursor_ms,
                "endTime": cutoff_ms,
                "limit": 1500,
            },
        )
        if not isinstance(batch, list) or not batch:
            break

        last_open_ms = cursor_ms
        for item in batch:
            if not isinstance(item, list) or len(item) < 7:
                continue
            o_ms = int(item[0])
            c_ms = int(item[6])
            last_open_ms = max(last_open_ms, o_ms)
            if c_ms > cutoff_ms:
                continue

            o_val = float(item[1])
            h_val = float(item[2])
            l_val = float(item[3])
            c_val = float(item[4])
            v_val = float(item[5])
            if h_val < max(o_val, c_val) or l_val > min(o_val, c_val) or l_val <= 0.0:
                continue

            records.append(
                {
                    "open_time_ms": o_ms,
                    "open_time": ms_to_utc(o_ms),
                    "open": o_val,
                    "high": h_val,
                    "low": l_val,
                    "close": c_val,
                    "volume": v_val,
                    "close_time_ms": c_ms,
                }
            )

        next_cursor = last_open_ms + step_ms
        if next_cursor <= cursor_ms:
            break
        cursor_ms = next_cursor
        time.sleep(0.15)

    if not records:
        return pd.DataFrame()

    df = pd.DataFrame(records).drop_duplicates(subset=["open_time_ms"], keep="last")
    return df.sort_values("open_time_ms").reset_index(drop=True)


def fetch_and_save_funding_1y(
    session: requests.Session,
    storage: MarketDataStorage,
    db_path: Path,
    symbol: str,
    start_utc: datetime,
    end_utc: datetime,
) -> int:
    """Perpetual kontratlar için geçmiş funding rate verisini çeker (varsa kaydeder)."""
    cursor_ms = utc_to_ms(start_utc)
    end_ms = utc_to_ms(end_utc)
    rows: list[dict[str, Any]] = []

    while cursor_ms < end_ms:
        try:
            batch = _request_with_retry(
                session,
                BINANCE_FAPI_FUNDING,
                params={
                    "symbol": symbol.upper(),
                    "startTime": cursor_ms,
                    "endTime": end_ms,
                    "limit": 1000,
                },
            )
        except RuntimeError as exc:
            logger.warning("  {} funding verisi alınamadı (atlanıyor): {}", symbol, exc)
            break

        if not isinstance(batch, list) or not batch:
            break

        max_ft = cursor_ms
        for item in batch:
            if not isinstance(item, dict):
                continue
            ft_ms = int(item.get("fundingTime", 0))
            if ft_ms <= 0 or ft_ms > end_ms:
                continue
            raw_mp = item.get("markPrice")
            try:
                mp_val = float(raw_mp) if raw_mp not in (None, "") else 0.0
            except (TypeError, ValueError):
                mp_val = 0.0
            rows.append(
                {
                    "funding_time_ms": ft_ms,
                    "funding_time": ms_to_utc(ft_ms),
                    "funding_rate": float(item.get("fundingRate", 0.0)),
                    "mark_price": mp_val,
                }
            )

        next_ms = max_ft + 1
        if len(batch) < 1000 or max_ft <= cursor_ms:
            break
        cursor_ms = max_ft + 1
        time.sleep(0.15)

    if not rows:
        return 0

    df_f = pd.DataFrame(rows).drop_duplicates(subset=["funding_time_ms"], keep="last")
    df_f = df_f.sort_values("funding_time_ms").reset_index(drop=True)

    if hasattr(storage, "upsert_funding_rates"):
        try:
            return int(storage.upsert_funding_rates(symbol.upper(), df_f))
        except TypeError:
            pass

    conn = sqlite3.connect(db_path)
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(funding_rates)").fetchall()]
        if "symbol" in cols and "funding_time_ms" in cols and "funding_rate" in cols:
            conn.executemany(
                "INSERT OR REPLACE INTO funding_rates (symbol, funding_time_ms, funding_rate) VALUES (?, ?, ?)",
                [
                    (symbol.upper(), int(r.funding_time_ms), float(r.funding_rate))
                    for r in df_f.itertuples(index=False)
                ],
            )
            conn.commit()
            return len(df_f)
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="1 Yıllık (365 Gün) Tarihsel Piyasa Verisi İndirici"
    )
    parser.add_argument(
        "--days",
        type=int,
        default=365,
        help="İndirilecek ana test penceresi gün sayısı (varsayılan: 365)",
    )
    parser.add_argument(
        "--all-assets",
        action="store_true",
        help="enabled=false olsa dahi 5 varlığın (BTC, ETH, SOL, GOLD, BRENT) tamamını indir",
    )
    parser.add_argument(
        "--assets",
        nargs="+",
        default=None,
        help="Sadece belirli varlıkları indir (ör. --assets SOL)",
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

    data_dir = PROJECT_ROOT / config.settings.app.data_dir
    db_path = data_dir / "market_data.db"
    storage = MarketDataStorage(db_path=db_path)
    session = requests.Session()
    now_dt = utc_now()
    test_days = max(30, int(args.days))

    warmup_days_by_tf = {
        "1d": test_days + 220,
        "4h": test_days + 40,
        "1h": test_days + 12,
        "15m": test_days + 4,
    }

    requested = {a.upper() for a in args.assets} if args.assets else None
    target_assets = [
        (name, prof)
        for name, prof in config.assets.assets.items()
        if (requested is not None and name.upper() in requested)
        or (requested is None and (args.all_assets or prof.enabled))
    ]

    logger.info("============================================================")
    logger.info(
        "1 YILLIK ({} GÜN) VERİ İNDİRME BAŞLADI | Varlıklar: {}",
        test_days,
        [a for a, _ in target_assets],
    )
    logger.info("============================================================")

    for asset_name, profile in target_assets:
        symbol = profile.symbol.upper()
        logger.info("--- {} ({}) verileri çekiliyor ---", asset_name, symbol)

        for tf in ("1d", "4h", "1h", "15m"):
            start_dt = now_dt - timedelta(days=warmup_days_by_tf[tf])
            df = fetch_paginated_klines(
                session=session,
                symbol=symbol,
                timeframe=tf,
                start_utc=start_dt,
                end_utc=now_dt,
                buffer_seconds=config.settings.app.candle_close_buffer_seconds,
            )
            if df.empty:
                logger.warning("  {} {} verisi boş döndü.", symbol, tf)
                continue

            try:
                if hasattr(storage, "upsert_ohlcv"):
                    storage.upsert_ohlcv(symbol, tf, df)
                else:
                    _fallback_sqlite_upsert(db_path, symbol, tf, df)
            except TypeError:
                _fallback_sqlite_upsert(db_path, symbol, tf, df)

            first_d = df["open_time"].iloc[0].strftime("%Y-%m-%d")
            last_d = df["open_time"].iloc[-1].strftime("%Y-%m-%d")
            logger.info(
                "  {:<4} | {:>6} mum kaydedildi ({} -> {})",
                tf,
                len(df),
                first_d,
                last_d,
            )

        # Tüm perpetual kontratlar (kripto + emtia) için gerçek funding geçmişini çekmeyi dene
        f_cnt = fetch_and_save_funding_1y(
            session=session,
            storage=storage,
            db_path=db_path,
            symbol=symbol,
            start_utc=now_dt - timedelta(days=test_days + 15),
            end_utc=now_dt,
        )
        
        logger.info("  FUND | {:>6} funding kaydı güncellendi.", f_cnt)

    logger.info("============================================================")
    logger.info("1 YILLIK VERİ İNDİRME TAMAMLANDI!")
    logger.info("============================================================")
    return 0



if __name__ == "__main__":
    raise SystemExit(main())

