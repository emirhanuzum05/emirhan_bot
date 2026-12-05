# """Telegram bildirim tekrarı engelleme (idempotency) ve update_id durum deposu.

# Neden gerekli?
# Bot 15 dakikada bir çalıştığında veya beklenmedik şekilde yeniden başladığında
# aynı muma ait sinyali tekrar tekrar Telegram'a göndermemelidir.
# """

# from __future__ import annotations

# import sqlite3
# from contextlib import contextmanager
# from dataclasses import dataclass
# from datetime import datetime
# from pathlib import Path
# from typing import Iterator

# from src.core.time_utils import ensure_utc, ms_to_utc, utc_now, utc_to_ms
# from src.strategy.models import TradeSignal


# @dataclass(frozen=True)
# class SentSignalRecord:
#     """Daha önce Telegram'a iletilmiş bir sinyalin özet kaydı."""

#     signal_key: str
#     asset: str
#     symbol: str
#     direction: str
#     score: float
#     entry_price: float
#     stop_loss: float
#     tp1: float
#     sent_at_utc: datetime
#     telegram_message_id: int | None = None


# def build_signal_idempotency_key(signal: TradeSignal) -> str:
#     """Bir sinyal için deterministik benzersiz anahtar üretir."""
#     candle_ms = (
#         utc_to_ms(signal.candle_time_utc)
#         if signal.candle_time_utc is not None
#         else 0
#     )
#     return f"{signal.asset.upper()}|{signal.direction.value}|{candle_ms}"


# class TelegramStateStore:
#     """Gönderilen sinyalleri ve Telegram bot polling offset bilgisini SQLite'da saklar."""

#     def __init__(self, db_path: Path | str = Path("data/telegram_state.db")) -> None:
#         self.db_path = Path(db_path)
#         self.db_path.parent.mkdir(parents=True, exist_ok=True)
#         self._init_schema()

#     @contextmanager
#     def _connection(self) -> Iterator[sqlite3.Connection]:
#         conn = sqlite3.connect(self.db_path)
#         try:
#             conn.execute("PRAGMA journal_mode=WAL;")
#             yield conn
#             conn.commit()
#         except Exception:
#             conn.rollback()
#             raise
#         finally:
#             conn.close()

#     def _init_schema(self) -> None:
#         with self._connection() as conn:
#             conn.execute(
#                 """
#                 CREATE TABLE IF NOT EXISTS sent_signals (
#                     signal_key TEXT PRIMARY KEY,
#                     asset TEXT NOT NULL,
#                     symbol TEXT NOT NULL,
#                     direction TEXT NOT NULL,
#                     score REAL NOT NULL,
#                     entry_price REAL NOT NULL,
#                     stop_loss REAL NOT NULL,
#                     tp1 REAL NOT NULL,
#                     sent_at_ms INTEGER NOT NULL,
#                     telegram_message_id INTEGER
#                 )
#                 """
#             )
#             conn.execute(
#                 """
#                 CREATE INDEX IF NOT EXISTS idx_sent_signals_time
#                 ON sent_signals (sent_at_ms DESC)
#                 """
#             )
#             conn.execute(
#                 """
#                 CREATE TABLE IF NOT EXISTS bot_kv (
#                     key TEXT PRIMARY KEY,
#                     value TEXT NOT NULL
#                 )
#                 """
#             )

#     def was_signal_sent(self, signal: TradeSignal) -> bool:
#         """Bu sinyal daha önce Telegram'a gönderilmişse True döndürür."""
#         key = build_signal_idempotency_key(signal)
#         with self._connection() as conn:
#             row = conn.execute(
#                 "SELECT 1 FROM sent_signals WHERE signal_key = ?",
#                 (key,),
#             ).fetchone()
#         return row is not None

#     def record_sent_signal(
#         self,
#         signal: TradeSignal,
#         telegram_message_id: int | None = None,
#         sent_at_utc: datetime | None = None,
#     ) -> str:
#         """Gönderilen sinyali kaydeder ve üretilen signal_key değerini döndürür."""
#         key = build_signal_idempotency_key(signal)
#         ts_utc = utc_now() if sent_at_utc is None else ensure_utc(sent_at_utc)

#         with self._connection() as conn:
#             conn.execute(
#                 """
#                 INSERT OR IGNORE INTO sent_signals (
#                     signal_key, asset, symbol, direction, score,
#                     entry_price, stop_loss, tp1, sent_at_ms, telegram_message_id
#                 )
#                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
#                 """,
#                 (
#                     key,
#                     signal.asset.upper(),
#                     signal.symbol.upper(),
#                     signal.direction.value,
#                     float(signal.score),
#                     float(signal.entry_price or 0.0),
#                     float(signal.stop_loss or 0.0),
#                     float(signal.tp1 or 0.0),
#                     utc_to_ms(ts_utc),
#                     telegram_message_id,
#                 ),
#             )
#         return key

#     def get_recent_sent_signals(self, limit: int = 5) -> list[SentSignalRecord]:
#         """Son gönderilen sinyalleri en yeniden en eskiye döndürür."""
#         with self._connection() as conn:
#             rows = conn.execute(
#                 """
#                 SELECT signal_key, asset, symbol, direction, score,
#                        entry_price, stop_loss, tp1, sent_at_ms, telegram_message_id
#                 FROM sent_signals
#                 ORDER BY sent_at_ms DESC
#                 LIMIT ?
#                 """,
#                 (max(1, limit),),
#             ).fetchall()

#         return [
#             SentSignalRecord(
#                 signal_key=row[0],
#                 asset=row[1],
#                 symbol=row[2],
#                 direction=row[3],
#                 score=float(row[4]),
#                 entry_price=float(row[5]),
#                 stop_loss=float(row[6]),
#                 tp1=float(row[7]),
#                 sent_at_utc=ms_to_utc(int(row[8])),
#                 telegram_message_id=int(row[9]) if row[9] is not None else None,
#             )
#             for row in rows
#         ]

#     def get_last_update_id(self) -> int | None:
#         """Telegram getUpdates için en son işlenen update_id değerini döndürür."""
#         with self._connection() as conn:
#             row = conn.execute(
#                 "SELECT value FROM bot_kv WHERE key = 'last_update_id'"
#             ).fetchone()
#         if row is None:
#             return None
#         try:
#             return int(row[0])
#         except ValueError:
#             return None

#     def set_last_update_id(self, update_id: int) -> None:
#         """En son işlenen Telegram update_id değerini günceller."""
#         with self._connection() as conn:
#             conn.execute(
#                 """
#                 INSERT OR REPLACE INTO bot_kv (key, value)
#                 VALUES ('last_update_id', ?)
#                 """,
#                 (str(int(update_id)),),
#             )

















"""Telegram bildirim tekrarı engelleme (idempotency) ve update_id durum deposu.

Neden gerekli?
Bot 15 dakikada bir çalıştığında veya beklenmedik şekilde yeniden başladığında
aynı muma ait sinyali tekrar tekrar Telegram'a göndermemelidir.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator

from src.core.time_utils import ensure_utc, ms_to_utc, utc_now, utc_to_ms
from src.strategy.models import TradeSignal


@dataclass(frozen=True)
class SentSignalRecord:
    """Daha önce Telegram'a iletilmiş bir sinyalin özet kaydı."""

    signal_key: str
    asset: str
    symbol: str
    direction: str
    score: float
    entry_price: float
    stop_loss: float
    tp1: float
    sent_at_utc: datetime
    telegram_message_id: int | None = None


def build_signal_idempotency_key(signal: TradeSignal) -> str:
    """Bir sinyal için deterministik benzersiz anahtar üretir."""
    candle_ms = (
        utc_to_ms(signal.candle_time_utc)
        if signal.candle_time_utc is not None
        else 0
    )
    return f"{signal.asset.upper()}|{signal.direction.value}|{candle_ms}"


class TelegramStateStore:
    """Gönderilen sinyalleri, polling offset'ini ve günlük rapor durumunu SQLite'da saklar."""

    def __init__(self, db_path: Path | str = Path("data/telegram_state.db")) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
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
        with self._connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sent_signals (
                    signal_key TEXT PRIMARY KEY,
                    asset TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    score REAL NOT NULL,
                    entry_price REAL NOT NULL,
                    stop_loss REAL NOT NULL,
                    tp1 REAL NOT NULL,
                    sent_at_ms INTEGER NOT NULL,
                    telegram_message_id INTEGER
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_sent_signals_time
                ON sent_signals (sent_at_ms DESC)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_kv (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )

    def get_kv(self, key: str) -> str | None:
        """bot_kv tablosundan anahtar değeri okur."""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT value FROM bot_kv WHERE key = ?",
                (key,),
            ).fetchone()
        return str(row[0]) if row is not None else None

    def set_kv(self, key: str, value: str) -> None:
        """bot_kv tablosuna anahtar-değer yazar."""
        with self._connection() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO bot_kv (key, value) VALUES (?, ?)",
                (key, str(value)),
            )

    def was_signal_sent(self, signal: TradeSignal) -> bool:
        """Bu sinyal daha önce Telegram'a gönderilmişse True döndürür."""
        key = build_signal_idempotency_key(signal)
        with self._connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM sent_signals WHERE signal_key = ?",
                (key,),
            ).fetchone()
        return row is not None

    def record_sent_signal(
        self,
        signal: TradeSignal,
        telegram_message_id: int | None = None,
        sent_at_utc: datetime | None = None,
    ) -> str:
        """Gönderilen sinyali kaydeder ve üretilen signal_key değerini döndürür."""
        key = build_signal_idempotency_key(signal)
        ts_utc = utc_now() if sent_at_utc is None else ensure_utc(sent_at_utc)

        with self._connection() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO sent_signals (
                    signal_key, asset, symbol, direction, score,
                    entry_price, stop_loss, tp1, sent_at_ms, telegram_message_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    signal.asset.upper(),
                    signal.symbol.upper(),
                    signal.direction.value,
                    float(signal.score),
                    float(signal.entry_price or 0.0),
                    float(signal.stop_loss or 0.0),
                    float(signal.tp1 or 0.0),
                    utc_to_ms(ts_utc),
                    telegram_message_id,
                ),
            )
        return key

    def get_recent_sent_signals(self, limit: int = 5) -> list[SentSignalRecord]:
        """Son gönderilen sinyalleri en yeniden en eskiye döndürür."""
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT signal_key, asset, symbol, direction, score,
                       entry_price, stop_loss, tp1, sent_at_ms, telegram_message_id
                FROM sent_signals
                ORDER BY sent_at_ms DESC
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()

        return [
            SentSignalRecord(
                signal_key=row[0],
                asset=row[1],
                symbol=row[2],
                direction=row[3],
                score=float(row[4]),
                entry_price=float(row[5]),
                stop_loss=float(row[6]),
                tp1=float(row[7]),
                sent_at_utc=ms_to_utc(int(row[8])),
                telegram_message_id=int(row[9]) if row[9] is not None else None,
            )
            for row in rows
        ]

    def get_last_update_id(self) -> int | None:
        """Telegram getUpdates için en son işlenen update_id değerini döndürür."""
        raw = self.get_kv("last_update_id")
        if raw is None:
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    def set_last_update_id(self, update_id: int) -> None:
        """En son işlenen Telegram update_id değerini günceller."""
        self.set_kv("last_update_id", str(int(update_id)))