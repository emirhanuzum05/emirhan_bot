from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import requests

CURSOR_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS cycle_cursor (
    asset TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    last_candle_open_ms INTEGER NOT NULL,
    updated_at_utc TEXT NOT NULL,
    PRIMARY KEY (asset, timeframe)
);
"""


def _utc_iso(dt: datetime | None = None) -> str:
    cur = dt or datetime.now(timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=timezone.utc)
    return cur.astimezone(timezone.utc).isoformat()


def read_env_value(key: str, env_file: str | Path | None = None) -> str:
    """Reads key from os.environ first, then optionally falls back to an .env file."""
    val = os.environ.get(key, "").strip()
    if val:
        return val
    if env_file is None:
        return ""
    p = Path(env_file)
    if not p.exists():
        return ""
    try:
        for raw_line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key:
                return v.strip().strip('"').strip("'")
    except OSError:
        return ""
    return ""


class CandleCursorStore:
    """Kalici mum isaretcisi (cursor): yeniden baslatmalarda ayni 15m mumunun tekrar islenmesini engeller."""

    def __init__(self, db_path: str | Path = "data/observability.db", busy_timeout_ms: int = 5000) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.busy_timeout_ms = busy_timeout_ms
        self._conn = sqlite3.connect(
            str(self.db_path),
            timeout=busy_timeout_ms / 1000.0,
            isolation_level=None,
        )
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)};")
        self._conn.execute("BEGIN IMMEDIATE;")
        try:
            self._conn.execute(CURSOR_SCHEMA_SQL)
            self._conn.execute("COMMIT;")
        except Exception:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK;")
            raise

    def get_last_candle_ms(self, asset: str, timeframe: str = "15m") -> int | None:
        row = self._conn.execute(
            "SELECT last_candle_open_ms FROM cycle_cursor WHERE asset = ? AND timeframe = ?",
            (asset.upper(), timeframe),
        ).fetchone()
        return int(row[0]) if row is not None else None

    def is_already_processed(self, asset: str, candle_open_ms: int, timeframe: str = "15m") -> bool:
        last_ms = self.get_last_candle_ms(asset, timeframe=timeframe)
        return last_ms is not None and int(candle_open_ms) <= last_ms

    def mark_processed(
        self,
        asset: str,
        candle_open_ms: int,
        timeframe: str = "15m",
        now_utc: datetime | None = None,
    ) -> None:
        self.mark_many_processed([(asset, timeframe, int(candle_open_ms))], now_utc=now_utc)

    def mark_many_processed(
        self,
        entries: list[tuple[str, str, int]],
        now_utc: datetime | None = None,
    ) -> int:
        if not entries:
            return 0
        ts_iso = _utc_iso(now_utc)
        rows = [(a.upper(), tf, int(ms), ts_iso) for a, tf, ms in entries]
        self._conn.execute("BEGIN IMMEDIATE;")
        try:
            cur = self._conn.executemany(
                """
                INSERT INTO cycle_cursor (asset, timeframe, last_candle_open_ms, updated_at_utc)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(asset, timeframe) DO UPDATE SET
                    last_candle_open_ms = CASE
                        WHEN excluded.last_candle_open_ms > cycle_cursor.last_candle_open_ms
                        THEN excluded.last_candle_open_ms
                        ELSE cycle_cursor.last_candle_open_ms
                    END,
                    updated_at_utc = excluded.updated_at_utc
                """,
                rows,
            )
            self._conn.execute("COMMIT;")
            return cur.rowcount
        except Exception:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK;")
            raise

    def get_all(self) -> dict[tuple[str, str], int]:
        rows = self._conn.execute(
            "SELECT asset, timeframe, last_candle_open_ms FROM cycle_cursor"
        ).fetchall()
        return {(str(r[0]), str(r[1])): int(r[2]) for r in rows}

    def close(self) -> None:
        self._conn.close()


class HealthcheckPinger:
    """Harici olu adam anahtari (Healthchecks.io): ag hatalarinda botu asla cokertmez."""

    def __init__(
        self,
        ping_url: str | None = None,
        timeout_seconds: float = 5.0,
        http_post: Callable[..., object] | None = None,
    ) -> None:
        raw = (ping_url or "").strip().rstrip("/")
        self.ping_url = raw
        self.timeout_seconds = float(timeout_seconds)
        self._http_post = http_post or requests.post
        self.last_error: str | None = None

    @classmethod
    def from_env(
        cls,
        env_file: str | Path | None = None,
        timeout_seconds: float = 5.0,
    ) -> HealthcheckPinger:
        url = read_env_value("HEALTHCHECKS_PING_URL", env_file=env_file)
        return cls(ping_url=url, timeout_seconds=timeout_seconds)

    @property
    def enabled(self) -> bool:
        return bool(self.ping_url)

    def _send(self, suffix: str = "", body: str = "") -> bool:
        if not self.enabled:
            return False
        target = f"{self.ping_url}/{suffix.lstrip('/')}" if suffix else self.ping_url
        try:
            resp = self._http_post(
                target,
                data=body.encode("utf-8")[:1000] if body else b"",
                timeout=self.timeout_seconds,
            )
            status = getattr(resp, "status_code", 200)
            if int(status) >= 400:
                self.last_error = f"HTTP {status}"
                return False
            self.last_error = None
            return True
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)[:200]
            return False

    def ping_start(self) -> bool:
        return self._send("start")

    def ping_ok(self, message: str = "") -> bool:
        return self._send("", body=message)

    def ping_fail(self, message: str = "") -> bool:
        return self._send("fail", body=message)
