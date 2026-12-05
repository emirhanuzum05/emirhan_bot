"""SQLite tabanlı yerel piyasa verisi önbelleği ve artımlı güncelleme modülü.

Neden SQLite?
- Python'un kendi içinde gelir, ekstra sunucu veya kurulum gerektirmez.
- Hem Windows'ta hem Linux VPS'te tek bir dosya (data/market_data.db) olarak çalışır.
- PRIMARY KEY kısıtları sayesinde aynı mum iki kez yazılsa bile tekrar (duplicate) oluşmaz.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import pandas as pd

from src.core.time_utils import ms_to_utc
from src.data.binance_client import OHLCV_COLUMNS


class MarketDataStorage:
    """OHLCV mumları, funding rate ve türev metriklerini SQLite içinde saklar."""

    def __init__(self, db_path: Path | str = Path("data/market_data.db")) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """SQLite bağlantısını güvenli açar, hata yoksa commit eder ve MUTLAKA kapatır.

        Not: Windows'ta bağlantıyı açık unutmak dosya kilidi (PermissionError) yaratır.
        finally bloğu bu riski sıfırlar.
        """
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        """Gerekli veritabanı tablolarını ve indeksleri oluşturur."""
        with self._connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ohlcv (
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    open_time_ms INTEGER NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    volume REAL NOT NULL,
                    close_time_ms INTEGER NOT NULL,
                    PRIMARY KEY (symbol, timeframe, open_time_ms)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_ohlcv_lookup
                ON ohlcv (symbol, timeframe, open_time_ms)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS funding_rates (
                    symbol TEXT NOT NULL,
                    funding_time_ms INTEGER NOT NULL,
                    funding_rate REAL NOT NULL,
                    mark_price REAL NOT NULL,
                    PRIMARY KEY (symbol, funding_time_ms)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS derivatives_metrics (
                    symbol TEXT NOT NULL,
                    period TEXT NOT NULL,
                    timestamp_ms INTEGER NOT NULL,
                    open_interest REAL,
                    open_interest_value REAL,
                    long_short_ratio REAL,
                    long_account REAL,
                    short_account REAL,
                    PRIMARY KEY (symbol, period, timestamp_ms)
                )
                """
            )

    def upsert_ohlcv(self, symbol: str, timeframe: str, df: pd.DataFrame) -> int:
        """Mum verilerini veritabanına ekler veya mevcutsa günceller (idempotent)."""
        if df.empty:
            return 0

        records = [
            (
                symbol,
                timeframe,
                int(row.open_time_ms),
                float(row.open),
                float(row.high),
                float(row.low),
                float(row.close),
                float(row.volume),
                int(row.close_time_ms),
            )
            for row in df.itertuples(index=False)
        ]

        with self._connection() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO ohlcv (
                    symbol, timeframe, open_time_ms,
                    open, high, low, close, volume, close_time_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                records,
            )

        return len(records)

    def load_ohlcv(
        self,
        symbol: str,
        timeframe: str,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
    ) -> pd.DataFrame:
        """Veritabanından OHLCV mumlarını zaman sırasıyla (UTC) okur."""
        query = (
            "SELECT open_time_ms, open, high, low, close, volume, close_time_ms "
            "FROM ohlcv WHERE symbol = ? AND timeframe = ?"
        )
        params: list[Any] = [symbol, timeframe]

        if start_time_ms is not None:
            query += " AND open_time_ms >= ?"
            params.append(start_time_ms)
        if end_time_ms is not None:
            query += " AND open_time_ms <= ?"
            params.append(end_time_ms)

        query += " ORDER BY open_time_ms ASC"

        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()

        if not rows:
            return pd.DataFrame(columns=OHLCV_COLUMNS)

        df = pd.DataFrame(
            rows,
            columns=[
                "open_time_ms",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "close_time_ms",
            ],
        )
        df.insert(1, "open_time", df["open_time_ms"].map(ms_to_utc))
        return df

    def get_latest_open_time_ms(self, symbol: str, timeframe: str) -> int | None:
        """Artımlı güncelleme için bu sembol/periyottaki en son kayıtlı mum zamanını döndürür."""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT MAX(open_time_ms) FROM ohlcv WHERE symbol = ? AND timeframe = ?",
                (symbol, timeframe),
            ).fetchone()
        if row is None or row[0] is None:
            return None
        return int(row[0])

    def upsert_funding_rates(self, symbol: str, df: pd.DataFrame) -> int:
        """Funding rate verilerini veritabanına ekler/günceller."""
        if df.empty:
            return 0

        records = [
            (
                symbol,
                int(row.funding_time_ms),
                float(row.funding_rate),
                float(row.mark_price),
            )
            for row in df.itertuples(index=False)
        ]

        with self._connection() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO funding_rates (
                    symbol, funding_time_ms, funding_rate, mark_price
                )
                VALUES (?, ?, ?, ?)
                """,
                records,
            )
        return len(records)

    def get_latest_funding_time_ms(self, symbol: str) -> int | None:
        """Kayıtlı en son funding rate zaman damgasını (ms) döndürür."""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT MAX(funding_time_ms) FROM funding_rates WHERE symbol = ?",
                (symbol,),
            ).fetchone()
        if row is None or row[0] is None:
            return None
        return int(row[0])

    def load_funding_rates(
        self, symbol: str, start_time_ms: int | None = None
    ) -> pd.DataFrame:
        """Kayıtlı funding rate geçmişini okur."""
        cols = ["funding_time_ms", "funding_time", "funding_rate", "mark_price"]
        query = (
            "SELECT funding_time_ms, funding_rate, mark_price "
            "FROM funding_rates WHERE symbol = ?"
        )
        params: list[Any] = [symbol]
        if start_time_ms is not None:
            query += " AND funding_time_ms >= ?"
            params.append(start_time_ms)
        query += " ORDER BY funding_time_ms ASC"

        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()

        if not rows:
            return pd.DataFrame(columns=cols)

        df = pd.DataFrame(
            rows, columns=["funding_time_ms", "funding_rate", "mark_price"]
        )
        df.insert(1, "funding_time", df["funding_time_ms"].map(ms_to_utc))
        return df

    def upsert_derivatives_metrics(
        self, symbol: str, period: str, df: pd.DataFrame
    ) -> int:
        """Open Interest ve Long/Short oranı verilerini aynı tabloda birleştirip kaydeder."""
        if df.empty:
            return 0

        records = []
        for row in df.to_dict(orient="records"):
            records.append(
                (
                    symbol,
                    period,
                    int(row["timestamp_ms"]),
                    None if pd.isna(row.get("open_interest")) else float(row["open_interest"]),
                    None
                    if pd.isna(row.get("open_interest_value"))
                    else float(row["open_interest_value"]),
                    None
                    if pd.isna(row.get("long_short_ratio"))
                    else float(row["long_short_ratio"]),
                    None if pd.isna(row.get("long_account")) else float(row["long_account"]),
                    None if pd.isna(row.get("short_account")) else float(row["short_account"]),
                )
            )

        with self._connection() as conn:
            conn.executemany(
                """
                INSERT INTO derivatives_metrics (
                    symbol, period, timestamp_ms,
                    open_interest, open_interest_value,
                    long_short_ratio, long_account, short_account
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, period, timestamp_ms) DO UPDATE SET
                    open_interest = COALESCE(excluded.open_interest, derivatives_metrics.open_interest),
                    open_interest_value = COALESCE(excluded.open_interest_value, derivatives_metrics.open_interest_value),
                    long_short_ratio = COALESCE(excluded.long_short_ratio, derivatives_metrics.long_short_ratio),
                    long_account = COALESCE(excluded.long_account, derivatives_metrics.long_account),
                    short_account = COALESCE(excluded.short_account, derivatives_metrics.short_account)
                """,
                records,
            )
        return len(records)

    def load_derivatives_metrics(self, symbol: str, period: str = "1h") -> pd.DataFrame:
        """Kayıtlı Open Interest ve Long/Short metriklerini okur."""
        cols = [
            "timestamp_ms",
            "timestamp",
            "open_interest",
            "open_interest_value",
            "long_short_ratio",
            "long_account",
            "short_account",
        ]
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT timestamp_ms, open_interest, open_interest_value,
                       long_short_ratio, long_account, short_account
                FROM derivatives_metrics
                WHERE symbol = ? AND period = ?
                ORDER BY timestamp_ms ASC
                """,
                (symbol, period),
            ).fetchall()

        if not rows:
            return pd.DataFrame(columns=cols)

        df = pd.DataFrame(
            rows,
            columns=[
                "timestamp_ms",
                "open_interest",
                "open_interest_value",
                "long_short_ratio",
                "long_account",
                "short_account",
            ],
        )
        df.insert(1, "timestamp", df["timestamp_ms"].map(ms_to_utc))
        return df