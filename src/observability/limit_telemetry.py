from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd


@dataclass(frozen=True)
class LimitTelemetrySummary:
    total_placed: int
    filled: int
    expired: int
    pending: int
    fill_rate_pct: float
    avg_wait_bars: float
    avg_adv_sel_15m_bps: float | None
    avg_adv_sel_1h_bps: float | None


class LimitOrderTelemetryStore:
    """Pasif limit emirlerinin dolum orani, bekleme suresi ve 15m/1h adverse-selection telemetrisi."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS limit_order_telemetry (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                placed_ts_ms INTEGER NOT NULL,
                asset TEXT NOT NULL,
                symbol TEXT NOT NULL,
                strategy_id TEXT NOT NULL,
                variant_id TEXT NOT NULL,
                direction TEXT NOT NULL,
                limit_price REAL NOT NULL,
                stop_loss REAL NOT NULL,
                tp1 REAL NOT NULL,
                bars_ttl INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'PENDING',
                filled_ts_ms INTEGER,
                fill_price REAL,
                wait_bars INTEGER,
                adv_sel_15m_bps REAL,
                adv_sel_1h_bps REAL,
                settled_15m INTEGER NOT NULL DEFAULT 0,
                settled_1h INTEGER NOT NULL DEFAULT 0,
                UNIQUE(asset, strategy_id, placed_ts_ms)
            )
            """
        )
        self._conn.commit()

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:  # noqa: BLE001
            pass

    def record_placed(
        self,
        *,
        placed_ts_ms: int,
        asset: str,
        symbol: str,
        strategy_id: str,
        variant_id: str,
        direction: str,
        limit_price: float,
        stop_loss: float,
        tp1: float,
        bars_ttl: int,
    ) -> None:
        self._conn.execute(
            """
            INSERT OR IGNORE INTO limit_order_telemetry (
                placed_ts_ms, asset, symbol, strategy_id, variant_id, direction,
                limit_price, stop_loss, tp1, bars_ttl, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING')
            """,
            (
                int(placed_ts_ms),
                str(asset).upper(),
                str(symbol).upper(),
                str(strategy_id),
                str(variant_id),
                str(direction).upper(),
                float(limit_price),
                float(stop_loss),
                float(tp1),
                int(bars_ttl),
            ),
        )
        self._conn.commit()

    def record_filled(
        self,
        *,
        asset: str,
        fill_price: float,
        filled_ts_ms: int,
        wait_bars: int | None = None,
    ) -> None:
        row = self._conn.execute(
            """
            SELECT id, placed_ts_ms FROM limit_order_telemetry
            WHERE asset = ? AND status = 'PENDING'
            ORDER BY id DESC LIMIT 1
            """,
            (str(asset).upper(),),
        ).fetchone()
        if row is None:
            return
        wb = wait_bars
        if wb is None:
            wb = max(0, int((int(filled_ts_ms) - int(row["placed_ts_ms"])) // (15 * 60 * 1000)))
        self._conn.execute(
            """
            UPDATE limit_order_telemetry
            SET status = 'FILLED', filled_ts_ms = ?, fill_price = ?, wait_bars = ?
            WHERE id = ?
            """,
            (int(filled_ts_ms), float(fill_price), int(wb), int(row["id"])),
        )
        self._conn.commit()

    def record_expired(self, *, asset: str, status: str = "EXPIRED") -> None:
        self._conn.execute(
            """
            UPDATE limit_order_telemetry
            SET status = ?
            WHERE id = (
                SELECT id FROM limit_order_telemetry
                WHERE asset = ? AND status = 'PENDING'
                ORDER BY id DESC LIMIT 1
            )
            """,
            (str(status).upper(), str(asset).upper()),
        )
        self._conn.commit()

    def update_adverse_selection(self, latest_15m_by_asset: dict[str, pd.DataFrame]) -> int:
        """
        Dolan pasif limit emirleri icin dolum sonrasi +15dk ve +60dk kapanis fiyatlarindan
        adverse selection (bps) hesaplar. Pozitif bps = fiyat aleyhimize hareket etti.
        """
        rows = self._conn.execute(
            """
            SELECT id, asset, direction, fill_price, filled_ts_ms, settled_15m, settled_1h
            FROM limit_order_telemetry
            WHERE status = 'FILLED' AND filled_ts_ms IS NOT NULL AND fill_price > 0
              AND (settled_15m = 0 OR settled_1h = 0)
            """
        ).fetchall()
        updated = 0
        for r in rows:
            asset = str(r["asset"]).upper()
            df = latest_15m_by_asset.get(asset)
            if df is None or df.empty or "close_time_ms" not in df.columns:
                continue
            fill_ms = int(r["filled_ts_ms"])
            fill_px = float(r["fill_price"])
            is_long = str(r["direction"]).upper() == "LONG"

            adv_15 = None
            s15 = int(r["settled_15m"])
            if s15 == 0:
                target_15 = fill_ms + 15 * 60 * 1000
                cand = df[df["close_time_ms"] >= target_15]
                if not cand.empty:
                    px_15 = float(cand.iloc[0]["close"])
                    adv_15 = ((fill_px - px_15) / fill_px * 10_000.0) if is_long else ((px_15 - fill_px) / fill_px * 10_000.0)
                    s15 = 1

            adv_60 = None
            s60 = int(r["settled_1h"])
            if s60 == 0:
                target_60 = fill_ms + 60 * 60 * 1000
                cand = df[df["close_time_ms"] >= target_60]
                if not cand.empty:
                    px_60 = float(cand.iloc[0]["close"])
                    adv_60 = ((fill_px - px_60) / fill_px * 10_000.0) if is_long else ((px_60 - fill_px) / fill_px * 10_000.0)
                    s60 = 1

            if (adv_15 is not None) or (adv_60 is not None):
                self._conn.execute(
                    """
                    UPDATE limit_order_telemetry
                    SET adv_sel_15m_bps = COALESCE(?, adv_sel_15m_bps),
                        settled_15m = ?,
                        adv_sel_1h_bps = COALESCE(?, adv_sel_1h_bps),
                        settled_1h = ?
                    WHERE id = ?
                    """,
                    (
                        round(adv_15, 3) if adv_15 is not None else None,
                        s15,
                        round(adv_60, 3) if adv_60 is not None else None,
                        s60,
                        int(r["id"]),
                    ),
                )
                updated += 1
        if updated > 0:
            self._conn.commit()
        return updated

    def get_summary(self) -> LimitTelemetrySummary:
        rows = self._conn.execute(
            "SELECT status, wait_bars, adv_sel_15m_bps, adv_sel_1h_bps FROM limit_order_telemetry"
        ).fetchall()
        total = len(rows)
        filled_rows = [r for r in rows if r["status"] == "FILLED"]
        expired_rows = [r for r in rows if r["status"] in ("EXPIRED", "CANCELLED", "CANCELLED_GAP")]
        pending_rows = [r for r in rows if r["status"] == "PENDING"]
        resolved = len(filled_rows) + len(expired_rows)
        fill_rate = (len(filled_rows) / resolved * 100.0) if resolved > 0 else 0.0
        waits = [int(r["wait_bars"]) for r in filled_rows if r["wait_bars"] is not None]
        adv15 = [float(r["adv_sel_15m_bps"]) for r in filled_rows if r["adv_sel_15m_bps"] is not None]
        adv60 = [float(r["adv_sel_1h_bps"]) for r in filled_rows if r["adv_sel_1h_bps"] is not None]
        return LimitTelemetrySummary(
            total_placed=total,
            filled=len(filled_rows),
            expired=len(expired_rows),
            pending=len(pending_rows),
            fill_rate_pct=round(fill_rate, 2),
            avg_wait_bars=round(sum(waits) / len(waits), 2) if waits else 0.0,
            avg_adv_sel_15m_bps=round(sum(adv15) / len(adv15), 2) if adv15 else None,
            avg_adv_sel_1h_bps=round(sum(adv60) / len(adv60), 2) if adv60 else None,
        )
