"""Canlı döngüde Binance USD-M Futures son kapanmış mumlarını çekip SQLite'a yazan senkronizasyon modülü.

Kurallar:
- Yalnızca kapanmış mumlar kabul edilir: close_time_ms <= now_ms - (buffer_seconds * 1000).
- HTTP 429 rate-limit durumunda üstel bekleme ile tekrar dener; HTTP 451'de anında durur.
- Hem MarketDataStorage.upsert_ohlcv hem de doğrudan SQLite tablo yazımıyla tam uyumludur.
"""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import requests
from loguru import logger

from src.core.config import AppConfig
from src.core.time_utils import ensure_utc, ms_to_utc, utc_now, utc_to_ms
from src.data.storage import MarketDataStorage

BINANCE_FAPI_KLINES_URL = "https://fapi.binance.com/fapi/v1/klines"
REQUIRED_TIMEFRAMES = ("1d", "4h", "1h", "15m")


def fetch_closed_klines_df(
    symbol: str,
    timeframe: str,
    now_utc: datetime,
    buffer_seconds: int = 3,
    limit: int = 120,
    timeout_seconds: float = 10.0,
    session: requests.Session | None = None,
) -> pd.DataFrame:
    """Binance Futures'tan yalnızca kapanmış mumları çekip standart DataFrame'e dönüştürür."""
    sess = session or requests.Session()
    cutoff_ms = utc_to_ms(ensure_utc(now_utc)) - (max(0, buffer_seconds) * 1000)

    params = {
        "symbol": symbol.upper(),
        "interval": timeframe,
        "limit": max(5, min(int(limit), 1000)),
    }

    raw_rows: Any = None
    for attempt in range(3):
        try:
            resp = sess.get(BINANCE_FAPI_KLINES_URL, params=params, timeout=timeout_seconds)
        except requests.RequestException as exc:
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise RuntimeError(f"{symbol} {timeframe} klines ağ hatası: {exc}") from exc

        if resp.status_code == 451:
            raise RuntimeError(
                f"Binance HTTP 451 bölge kısıtlaması ({symbol} {timeframe})."
            )
        if resp.status_code == 429 and attempt < 2:
            time.sleep(2.0 * (attempt + 1))
            continue
        if resp.status_code != 200:
            raise RuntimeError(
                f"Binance HTTP {resp.status_code} ({symbol} {timeframe}): {resp.text[:200]}"
            )

        raw_rows = resp.json()
        break

    if not isinstance(raw_rows, list):
        return pd.DataFrame()

    records: list[dict[str, Any]] = []
    for item in raw_rows:
        if not isinstance(item, list) or len(item) < 7:
            continue
        open_ms = int(item[0])
        close_ms = int(item[6])
        # Kapanmamış aktif mumu kesinlikle dışarıda bırak (look-ahead koruması)
        if close_ms > cutoff_ms:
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
                "open_time_ms": open_ms,
                "open_time": ms_to_utc(open_ms),
                "open": o_val,
                "high": h_val,
                "low": l_val,
                "close": c_val,
                "volume": v_val,
                "close_time_ms": close_ms,
            }
        )

    if not records:
        return pd.DataFrame()

    df = pd.DataFrame(records).drop_duplicates(subset=["open_time_ms"], keep="last")
    return df.sort_values("open_time_ms").reset_index(drop=True)


def _fallback_sqlite_upsert(
    db_path: Path,
    symbol: str,
    timeframe: str,
    df: pd.DataFrame,
) -> int:
    """MarketDataStorage metod imzası farklıysa SQLite tablo şemasını otomatik algılayıp yazar."""
    if df.empty:
        return 0

    conn = sqlite3.connect(db_path)
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        ]
        target_table = None
        table_cols: list[str] = []
        for tbl in tables:
            cols = [
                r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()
            ]
            if "open_time_ms" in cols and "close" in cols:
                target_table = tbl
                table_cols = cols
                break

        if target_table is None:
            return 0

        tf_col = "timeframe" if "timeframe" in table_cols else ("interval" if "interval" in table_cols else None)
        if tf_col is None or "symbol" not in table_cols:
            return 0

        insert_cols = ["symbol", tf_col, "open_time_ms", "open", "high", "low", "close", "volume", "close_time_ms"]
        insert_cols = [c for c in insert_cols if c in table_cols]
        placeholders = ", ".join(["?"] * len(insert_cols))
        sql = f"INSERT OR REPLACE INTO {target_table} ({', '.join(insert_cols)}) VALUES ({placeholders})"

        rows_to_write = []
        for row in df.itertuples(index=False):
            row_map = {
                "symbol": symbol.upper(),
                tf_col: timeframe,
                "open_time_ms": int(row.open_time_ms),
                "open": float(row.open),
                "high": float(row.high),
                "low": float(row.low),
                "close": float(row.close),
                "volume": float(row.volume),
                "close_time_ms": int(row.close_time_ms),
            }
            rows_to_write.append(tuple(row_map[c] for c in insert_cols))

        conn.executemany(sql, rows_to_write)
        conn.commit()
        return len(rows_to_write)
    finally:
        conn.close()


class LiveMarketSyncer:
    """Aktif varlıkların son mumlarını çekip yerel MarketDataStorage veritabanını günceller."""

    def __init__(
        self,
        config: AppConfig,
        storage: MarketDataStorage,
        db_path: Path,
        session: requests.Session | None = None,
    ) -> None:
        self.config = config
        self.storage = storage
        self.db_path = db_path
        self._session = session or requests.Session()

    def sync_all_enabled(self, now_utc: datetime | None = None) -> dict[str, int]:
        """Aktif tüm varlıkların 4 zaman dilimindeki son mumlarını günceller."""
        ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
        buffer_sec = self.config.settings.app.candle_close_buffer_seconds
        updated_counts: dict[str, int] = {}

        limits_by_tf = {"1d": 15, "4h": 30, "1h": 60, "15m": 120}

        for asset_name, profile in self.config.assets.assets.items():
            if not profile.enabled:
                continue

            symbol = profile.symbol.upper()
            total_written = 0

            for tf in REQUIRED_TIMEFRAMES:
                try:
                    df_new = fetch_closed_klines_df(
                        symbol=symbol,
                        timeframe=tf,
                        now_utc=ref_utc,
                        buffer_seconds=buffer_sec,
                        limit=limits_by_tf[tf],
                        session=self._session,
                    )
                except RuntimeError as exc:
                    logger.warning("Veri senkronizasyon uyarısı ({} {}): {}", asset_name, tf, exc)
                    continue

                if df_new.empty:
                    continue

                try:
                    if hasattr(self.storage, "upsert_ohlcv"):
                        written = int(self.storage.upsert_ohlcv(symbol, tf, df_new))
                    else:
                        written = _fallback_sqlite_upsert(self.db_path, symbol, tf, df_new)
                except TypeError:
                    written = _fallback_sqlite_upsert(self.db_path, symbol, tf, df_new)

                total_written += written

            updated_counts[asset_name] = total_written

        return updated_counts