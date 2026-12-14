from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Iterator

from .schemas import (
    DecisionJournalEntry,
    GateEvent,
    NearMissRecord,
    RegimeSnapshot,
    ShadowTrade,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS gate_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc TEXT NOT NULL,
    candle_ts_utc TEXT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    gate_name TEXT NOT NULL,
    passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
    metric_value REAL,
    threshold_value REAL,
    reason TEXT NOT NULL DEFAULT '',
    git_sha TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    UNIQUE(candle_ts_utc, symbol, timeframe, strategy_id, gate_name)
);
CREATE INDEX IF NOT EXISTS idx_gate_log_lookup
    ON gate_log (strategy_id, symbol, candle_ts_utc DESC);
CREATE INDEX IF NOT EXISTS idx_gate_log_ts
    ON gate_log (candle_ts_utc);

CREATE TABLE IF NOT EXISTS near_miss (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc TEXT NOT NULL,
    candle_ts_utc TEXT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    direction TEXT NOT NULL,
    passed_gates INTEGER NOT NULL,
    total_gates INTEGER NOT NULL,
    near_miss_score REAL NOT NULL,
    blocking_gate TEXT NOT NULL,
    close_price REAL NOT NULL,
    atr REAL NOT NULL,
    details_json TEXT NOT NULL,
    git_sha TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    UNIQUE(candle_ts_utc, symbol, timeframe, strategy_id, direction)
);
CREATE INDEX IF NOT EXISTS idx_near_miss_score
    ON near_miss (candle_ts_utc DESC, near_miss_score DESC);

CREATE TABLE IF NOT EXISTS shadow_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_ts_utc TEXT NOT NULL,
    candle_ts_utc TEXT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    variant_id TEXT NOT NULL,
    source_type TEXT NOT NULL,
    direction TEXT NOT NULL,
    entry_price REAL NOT NULL,
    sl_price REAL NOT NULL,
    tp_price REAL NOT NULL,
    max_bars INTEGER NOT NULL,
    atr_at_entry REAL NOT NULL,
    cost_bps REAL NOT NULL,
    status TEXT NOT NULL,
    exit_ts_utc TEXT,
    exit_price REAL,
    gross_r REAL,
    net_r REAL,
    cost_to_atr REAL,
    regime_label TEXT NOT NULL,
    git_sha TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    UNIQUE(candle_ts_utc, symbol, timeframe, strategy_id, variant_id, source_type, direction)
);
CREATE INDEX IF NOT EXISTS idx_shadow_status
    ON shadow_trades (status, symbol, timeframe);

CREATE TABLE IF NOT EXISTS regime_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc TEXT NOT NULL,
    candle_ts_utc TEXT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    regime_label TEXT NOT NULL,
    prev_regime_label TEXT NOT NULL,
    bars_in_regime INTEGER NOT NULL,
    adx_or_er REAL,
    vol_pct REAL,
    bb_width_pct REAL,
    htf_slope REAL,
    raw_metrics_json TEXT NOT NULL,
    UNIQUE(candle_ts_utc, symbol, timeframe)
);
CREATE INDEX IF NOT EXISTS idx_regime_lookup
    ON regime_log (symbol, timeframe, candle_ts_utc DESC);

CREATE TABLE IF NOT EXISTS decision_journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc TEXT NOT NULL,
    candle_ts_utc TEXT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    action TEXT NOT NULL,
    intent_size_r REAL NOT NULL,
    fill_price REAL,
    cost_bps REAL,
    cost_to_atr REAL,
    regime_label TEXT NOT NULL,
    reason TEXT NOT NULL,
    git_sha TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    UNIQUE(candle_ts_utc, symbol, timeframe, strategy_id, action)
);
CREATE INDEX IF NOT EXISTS idx_decision_lookup
    ON decision_journal (strategy_id, candle_ts_utc DESC);
"""


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _json_dump(obj: dict) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)


class ObservabilityStore:
    """Samsung A24 flash-dostu, WAL + busy_timeout'lu izole gözlemlenebilirlik deposu."""

    def __init__(self, db_path: str | Path = "data/observability.db", busy_timeout_ms: int = 5000) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.busy_timeout_ms = busy_timeout_ms
        self._conn = self._connect()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=self.busy_timeout_ms / 1000.0,
            isolation_level=None,  # Manuel transaction kontrolü (batch commit için)
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute(f"PRAGMA busy_timeout={int(self.busy_timeout_ms)};")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self.batch():
            for stmt in SCHEMA_SQL.strip().split(";"):
                sql = stmt.strip()
                if sql:
                    self._conn.execute(sql)

    @contextmanager
    def batch(self) -> Iterator[sqlite3.Connection]:
        """Tek 15m döngüsündeki tüm kayıtları tek bir SQLite fsync işleminde toplar."""
        already_in_tx = self._conn.in_transaction
        if not already_in_tx:
            self._conn.execute("BEGIN IMMEDIATE;")
        try:
            yield self._conn
            if not already_in_tx:
                self._conn.execute("COMMIT;")
        except Exception:
            if not already_in_tx and self._conn.in_transaction:
                self._conn.execute("ROLLBACK;")
            raise

    def record_gates(self, events: Iterable[GateEvent]) -> int:
        rows = [
            (
                _iso(e.ts_utc),
                _iso(e.candle_ts_utc),
                e.symbol,
                e.timeframe,
                e.strategy_id,
                e.gate_name,
                1 if e.passed else 0,
                e.metric_value,
                e.threshold_value,
                e.reason,
                e.git_sha,
                e.config_hash,
            )
            for e in events
        ]
        if not rows:
            return 0
        with self.batch():
            cur = self._conn.executemany(
                """
                INSERT OR IGNORE INTO gate_log (
                    ts_utc, candle_ts_utc, symbol, timeframe, strategy_id,
                    gate_name, passed, metric_value, threshold_value, reason,
                    git_sha, config_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            return cur.rowcount

    def record_near_miss(self, record: NearMissRecord) -> int:
        with self.batch():
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO near_miss (
                    ts_utc, candle_ts_utc, symbol, timeframe, strategy_id,
                    direction, passed_gates, total_gates, near_miss_score,
                    blocking_gate, close_price, atr, details_json,
                    git_sha, config_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _iso(record.ts_utc),
                    _iso(record.candle_ts_utc),
                    record.symbol,
                    record.timeframe,
                    record.strategy_id,
                    record.direction,
                    record.passed_gates,
                    record.total_gates,
                    record.near_miss_score,
                    record.blocking_gate,
                    record.close_price,
                    record.atr,
                    _json_dump(record.details),
                    record.git_sha,
                    record.config_hash,
                ),
            )
            return cur.rowcount

    def record_shadow_trade(self, trade: ShadowTrade) -> int:
        with self.batch():
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO shadow_trades (
                    created_ts_utc, candle_ts_utc, symbol, timeframe, strategy_id,
                    variant_id, source_type, direction, entry_price, sl_price,
                    tp_price, max_bars, atr_at_entry, cost_bps, status,
                    exit_ts_utc, exit_price, gross_r, net_r, cost_to_atr,
                    regime_label, git_sha, config_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _iso(trade.created_ts_utc),
                    _iso(trade.candle_ts_utc),
                    trade.symbol,
                    trade.timeframe,
                    trade.strategy_id,
                    trade.variant_id,
                    trade.source_type,
                    trade.direction,
                    trade.entry_price,
                    trade.sl_price,
                    trade.tp_price,
                    trade.max_bars,
                    trade.atr_at_entry,
                    trade.cost_bps,
                    trade.status,
                    _iso(trade.exit_ts_utc),
                    trade.exit_price,
                    trade.gross_r,
                    trade.net_r,
                    trade.cost_to_atr,
                    trade.regime_label,
                    trade.git_sha,
                    trade.config_hash,
                ),
            )
            return cur.rowcount

    def record_regime(self, snap: RegimeSnapshot) -> int:
        with self.batch():
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO regime_log (
                    ts_utc, candle_ts_utc, symbol, timeframe, regime_label,
                    prev_regime_label, bars_in_regime, adx_or_er, vol_pct,
                    bb_width_pct, htf_slope, raw_metrics_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _iso(snap.ts_utc),
                    _iso(snap.candle_ts_utc),
                    snap.symbol,
                    snap.timeframe,
                    snap.regime_label,
                    snap.prev_regime_label,
                    snap.bars_in_regime,
                    snap.adx_or_er,
                    snap.vol_pct,
                    snap.bb_width_pct,
                    snap.htf_slope,
                    _json_dump(snap.raw_metrics),
                ),
            )
            return cur.rowcount

    def record_decision(self, entry: DecisionJournalEntry) -> int:
        with self.batch():
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO decision_journal (
                    ts_utc, candle_ts_utc, symbol, timeframe, strategy_id,
                    action, intent_size_r, fill_price, cost_bps, cost_to_atr,
                    regime_label, reason, git_sha, config_hash, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _iso(entry.ts_utc),
                    _iso(entry.candle_ts_utc),
                    entry.symbol,
                    entry.timeframe,
                    entry.strategy_id,
                    entry.action,
                    entry.intent_size_r,
                    entry.fill_price,
                    entry.cost_bps,
                    entry.cost_to_atr,
                    entry.regime_label,
                    entry.reason,
                    entry.git_sha,
                    entry.config_hash,
                    _json_dump(entry.payload),
                ),
            )
            return cur.rowcount

    def get_gate_funnel_summary(self, since_utc: datetime, strategy_id: str | None = None) -> list[dict]:
        """Günlük Nabız kartı için her kapının geçiş oranını hesaplar."""
        params: list[object] = [_iso(since_utc)]
        where = "WHERE candle_ts_utc >= ?"
        if strategy_id:
            where += " AND strategy_id = ?"
            params.append(strategy_id)

        rows = self._conn.execute(
            f"""
            SELECT gate_name,
                   COUNT(*) AS total,
                   SUM(passed) AS passed_count,
                   ROUND(100.0 * SUM(passed) / COUNT(*), 2) AS pass_rate_pct
            FROM gate_log
            {where}
            GROUP BY gate_name
            ORDER BY pass_rate_pct ASC
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def prune_old_records(
        self,
        gate_days: int = 30,
        near_miss_days: int = 90,
        regime_days: int = 180,
        now_utc: datetime | None = None,
    ) -> dict[str, int]:
        """Disk ve flash büyümesini sınırlamak için yalnızca yüksek hacimli ham logları budar.
        decision_journal ve shadow_trades denetim/istatistik amaçlı kalıcı tutulur.
        """
        now = now_utc or datetime.now(timezone.utc)
        cut_gate = _iso(now - timedelta(days=gate_days))
        cut_nm = _iso(now - timedelta(days=near_miss_days))
        cut_reg = _iso(now - timedelta(days=regime_days))

        with self.batch():
            d_gate = self._conn.execute("DELETE FROM gate_log WHERE candle_ts_utc < ?", (cut_gate,)).rowcount
            d_nm = self._conn.execute("DELETE FROM near_miss WHERE candle_ts_utc < ?", (cut_nm,)).rowcount
            d_reg = self._conn.execute("DELETE FROM regime_log WHERE candle_ts_utc < ?", (cut_reg,)).rowcount

        return {"gate_log": d_gate, "near_miss": d_nm, "regime_log": d_reg}

    def get_pragmas(self) -> dict[str, object]:
        return {
            "journal_mode": self._conn.execute("PRAGMA journal_mode;").fetchone()[0],
            "synchronous": self._conn.execute("PRAGMA synchronous;").fetchone()[0],
            "busy_timeout": self._conn.execute("PRAGMA busy_timeout;").fetchone()[0],
        }

    def table_counts(self) -> dict[str, int]:
        tables = ("gate_log", "near_miss", "shadow_trades", "regime_log", "decision_journal")
        return {t: int(self._conn.execute(f"SELECT COUNT(*) FROM {t};").fetchone()[0]) for t in tables}

    def close(self) -> None:
        self._conn.close()