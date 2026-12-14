from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from src.observability.fingerprint import RunFingerprint
from src.observability.schemas import (
    Direction,
    NearMissRecord,
    RegimeLabel,
    ShadowSource,
    ShadowStatus,
    ShadowTrade,
)
from src.observability.store import ObservabilityStore
from src.strategy.models import SignalDirection, TradeSignal

COMMODITY_HINTS = ("XAU", "GOLD", "XAG", "BZ", "BRENT", "WTI", "OIL")


@dataclass(frozen=True)
class ShadowSettlement:
    trade_id: int
    symbol: str
    strategy_id: str
    variant_id: str
    source_type: str
    direction: str
    status: ShadowStatus
    exit_price: float
    exit_ts_utc: str
    gross_r: float
    net_r: float
    bars_held: int


def default_cost_bps(symbol: str, crypto_bps: float = 12.0, commodity_bps: float = 20.0) -> float:
    upper = symbol.upper().strip()
    return commodity_bps if any(h in upper for h in COMMODITY_HINTS) else crypto_bps


def _parse_iso_ms(iso_str: str) -> int:
    dt = datetime.fromisoformat(iso_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.astimezone(timezone.utc).timestamp() * 1000)


def _ms_to_iso(ms: int) -> str:
    return datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc).isoformat()


def _dir_str(d: Any) -> Direction | None:
    if d == SignalDirection.LONG or str(d).upper().endswith("LONG"):
        return "LONG"
    if d == SignalDirection.SHORT or str(d).upper().endswith("SHORT"):
        return "SHORT"
    return None


def build_shadow_from_near_miss(
    nm: NearMissRecord,
    *,
    sl_atr_mult: float = 2.0,
    tp_atr_mult: float = 3.0,
    max_bars: int = 32,
    variant_id: str = "near_miss_default",
    regime_label: RegimeLabel = "UNKNOWN",
    cost_bps: float | None = None,
    fingerprint: RunFingerprint | None = None,
) -> ShadowTrade | None:
    """Engellenen bir near-miss adayindan sermayesiz uclu bariyer golge islemi uretir."""
    entry = float(nm.close_price)
    atr = float(nm.atr)
    if not (math.isfinite(entry) and entry > 0 and math.isfinite(atr) and atr > 0):
        return None

    sl_dist = float(sl_atr_mult) * atr
    tp_dist = float(tp_atr_mult) * atr
    if nm.direction == "LONG":
        sl_price = entry - sl_dist
        tp_price = entry + tp_dist
    else:
        sl_price = entry + sl_dist
        tp_price = entry - tp_dist

    if sl_price <= 0.0 or tp_price <= 0.0:
        return None

    eff_cost = default_cost_bps(nm.symbol) if cost_bps is None else float(cost_bps)
    cost_to_atr = round((entry * (eff_cost / 10_000.0)) / atr, 6)
    git_sha = fingerprint.git_sha if fingerprint else nm.git_sha
    cfg_hash = fingerprint.config_hash if fingerprint else nm.config_hash

    return ShadowTrade(
        candle_ts_utc=nm.candle_ts_utc,
        symbol=nm.symbol,
        timeframe=nm.timeframe,
        strategy_id=nm.strategy_id,
        variant_id=variant_id,
        source_type="near_miss",
        direction=nm.direction,
        entry_price=entry,
        sl_price=sl_price,
        tp_price=tp_price,
        max_bars=max_bars,
        atr_at_entry=atr,
        cost_bps=eff_cost,
        status="OPEN",
        cost_to_atr=cost_to_atr,
        regime_label=regime_label,
        git_sha=git_sha,
        config_hash=cfg_hash,
    )


def build_shadow_from_signal(
    sig: TradeSignal,
    *,
    atr_at_entry: float,
    strategy_id: str = "swing_v1",
    variant_id: str = "champion",
    source_type: ShadowSource = "signal",
    timeframe: str = "15m",
    max_bars: int = 48,
    use_tp_level: str = "tp1",
    regime_label: RegimeLabel = "UNKNOWN",
    cost_bps: float | None = None,
    fingerprint: RunFingerprint | None = None,
) -> ShadowTrade | None:
    """Aksiyon sinyalinden veya meydan okuyucu (challenger) varyantindan golge islem uretir."""
    direction = _dir_str(sig.direction)
    if direction is None or sig.entry_price is None or sig.stop_loss is None:
        return None

    tp_val = getattr(sig, use_tp_level, None) or sig.tp1
    if tp_val is None or atr_at_entry <= 0:
        return None

    entry = float(sig.entry_price)
    sl = float(sig.stop_loss)
    tp = float(tp_val)
    if direction == "LONG" and not (0 < sl < entry < tp):
        return None
    if direction == "SHORT" and not (0 < tp < entry < sl):
        return None

    candle_ts = sig.candle_time_utc or datetime.now(timezone.utc)
    eff_cost = default_cost_bps(sig.symbol) if cost_bps is None else float(cost_bps)
    cost_to_atr = round((entry * (eff_cost / 10_000.0)) / float(atr_at_entry), 6)
    fp = fingerprint or RunFingerprint(git_sha="unknown", config_hash="unknown")

    return ShadowTrade(
        candle_ts_utc=candle_ts,
        symbol=sig.symbol,
        timeframe=timeframe,
        strategy_id=strategy_id,
        variant_id=variant_id,
        source_type=source_type,
        direction=direction,
        entry_price=entry,
        sl_price=sl,
        tp_price=tp,
        max_bars=max_bars,
        atr_at_entry=float(atr_at_entry),
        cost_bps=eff_cost,
        status="OPEN",
        cost_to_atr=cost_to_atr,
        regime_label=regime_label,
        git_sha=fp.git_sha,
        config_hash=fp.config_hash,
    )


def evaluate_triple_barrier_path(
    *,
    direction: str,
    entry_price: float,
    sl_price: float,
    tp_price: float,
    max_bars: int,
    atr_at_entry: float,
    cost_bps: float,
    future_bars: pd.DataFrame,
) -> tuple[ShadowStatus, float, str, float, float, float, int] | None:
    """Sadece sinyal barindan sonraki kapanmis mumlar uzerinde uclu bariyer degerlendirmesi yapar.

    Kotumser (gercekci) kurallar:
    1. Acilis fiyati SL otesinde gap yaparsa cikis fiyati 'open' olur.
    2. Ayni mumda hem SL hem TP degiyorsa SL once vurdu kabul edilir.
    3. max_bars sonunda bariyer vurulmazsa CLOSED_TIME ile kapanis fiyatindan cikilir.
    """
    if future_bars.empty:
        return None

    risk_dist = abs(entry_price - sl_price)
    if risk_dist <= 0.0:
        return None

    sign = 1.0 if direction == "LONG" else -1.0
    cost_px = entry_price * (cost_bps / 10_000.0)
    cost_r = cost_px / risk_dist
    cost_to_atr = round(cost_px / atr_at_entry, 6) if atr_at_entry > 0 else 0.0

    opens = future_bars["open"].to_numpy(dtype=float)
    highs = future_bars["high"].to_numpy(dtype=float)
    lows = future_bars["low"].to_numpy(dtype=float)
    closes = future_bars["close"].to_numpy(dtype=float)
    close_ms_arr = future_bars["close_time_ms"].to_numpy(dtype="int64")

    limit = min(len(future_bars), int(max_bars))
    for i in range(limit):
        op = float(opens[i])
        hi = float(highs[i])
        lo = float(lows[i])
        cl = float(closes[i])
        bar_num = i + 1

        status: ShadowStatus | None = None
        exit_px: float | None = None

        if direction == "LONG":
            if op <= sl_price:
                status, exit_px = "CLOSED_SL", op
            elif lo <= sl_price:
                status, exit_px = "CLOSED_SL", sl_price
            elif hi >= tp_price:
                status, exit_px = "CLOSED_TP", tp_price
        else:
            if op >= sl_price:
                status, exit_px = "CLOSED_SL", op
            elif hi >= sl_price:
                status, exit_px = "CLOSED_SL", sl_price
            elif lo <= tp_price:
                status, exit_px = "CLOSED_TP", tp_price

        if status is None and bar_num >= int(max_bars):
            status, exit_px = "CLOSED_TIME", cl

        if status is not None and exit_px is not None:
            gross_r = round(sign * (exit_px - entry_price) / risk_dist, 6)
            net_r = round(gross_r - cost_r, 6)
            return status, float(exit_px), _ms_to_iso(int(close_ms_arr[i])), gross_r, net_r, cost_to_atr, bar_num

    return None


class ShadowLedger:
    """Sermayesiz golge defteri: acik golge islemleri sonuclandirir, filtre ve rejim analitigi uretir."""

    def __init__(self, store: ObservabilityStore | str | Path) -> None:
        if isinstance(store, ObservabilityStore):
            self.store = store
            self._owns_store = False
        else:
            self.store = ObservabilityStore(db_path=store)
            self._owns_store = True

    def register(self, trade: ShadowTrade) -> int:
        return self.store.record_shadow_trade(trade)

    def get_open_trades(self, timeframe: str | None = None, symbol: str | None = None) -> list[dict[str, Any]]:
        where = ["status = 'OPEN'"]
        params: list[Any] = []
        if timeframe:
            where.append("timeframe = ?")
            params.append(timeframe)
        if symbol:
            where.append("symbol = ?")
            params.append(symbol.upper())

        sql = f"SELECT * FROM shadow_trades WHERE {' AND '.join(where)} ORDER BY candle_ts_utc ASC"
        rows = self.store._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def settle_open_trades(
        self,
        ohlcv_by_symbol: dict[str, pd.DataFrame],
        timeframe: str = "15m",
    ) -> list[ShadowSettlement]:
        """Tum acik golge islemleri yeni kapanmis mumlarla tek SQLite transaction icinde sonuclandirir."""
        open_rows = self.get_open_trades(timeframe=timeframe)
        if not open_rows:
            return []

        norm_ohlcv: dict[str, pd.DataFrame] = {}
        for sym, df in ohlcv_by_symbol.items():
            if df is not None and not df.empty:
                norm_ohlcv[sym.upper()] = df.sort_values("open_time_ms", ascending=True)

        updates: list[tuple[Any, ...]] = []
        settled: list[ShadowSettlement] = []

        for row in open_rows:
            sym = str(row["symbol"]).upper()
            df = norm_ohlcv.get(sym)
            if df is None or df.empty:
                continue

            candle_open_ms = _parse_iso_ms(str(row["candle_ts_utc"]))
            future_bars = df[df["open_time_ms"] > candle_open_ms]
            if future_bars.empty:
                continue

            outcome = evaluate_triple_barrier_path(
                direction=str(row["direction"]),
                entry_price=float(row["entry_price"]),
                sl_price=float(row["sl_price"]),
                tp_price=float(row["tp_price"]),
                max_bars=int(row["max_bars"]),
                atr_at_entry=float(row["atr_at_entry"]),
                cost_bps=float(row["cost_bps"]),
                future_bars=future_bars,
            )
            if outcome is None:
                continue

            status, exit_px, exit_iso, gross_r, net_r, cost_to_atr, bars_held = outcome
            updates.append((status, exit_iso, exit_px, gross_r, net_r, cost_to_atr, int(row["id"])))
            settled.append(
                ShadowSettlement(
                    trade_id=int(row["id"]),
                    symbol=sym,
                    strategy_id=str(row["strategy_id"]),
                    variant_id=str(row["variant_id"]),
                    source_type=str(row["source_type"]),
                    direction=str(row["direction"]),
                    status=status,
                    exit_price=exit_px,
                    exit_ts_utc=exit_iso,
                    gross_r=gross_r,
                    net_r=net_r,
                    bars_held=bars_held,
                )
            )

        if updates:
            with self.store.batch():
                self.store._conn.executemany(
                    """
                    UPDATE shadow_trades
                    SET status = ?,
                        exit_ts_utc = ?,
                        exit_price = ?,
                        gross_r = ?,
                        net_r = ?,
                        cost_to_atr = ?
                    WHERE id = ? AND status = 'OPEN'
                    """,
                    updates,
                )

        return settled

    def get_performance_summary(self) -> list[dict[str, Any]]:
        """Strateji, varyant (champion/challenger) ve kaynak turune gore kapali golge ozeti."""
        rows = self.store._conn.execute(
            """
            SELECT strategy_id,
                   variant_id,
                   source_type,
                   COUNT(*) AS n_closed,
                   SUM(CASE WHEN net_r > 0 THEN 1 ELSE 0 END) AS wins,
                   ROUND(100.0 * SUM(CASE WHEN net_r > 0 THEN 1 ELSE 0 END) / COUNT(*), 2) AS win_rate_pct,
                   ROUND(AVG(gross_r), 4) AS avg_gross_r,
                   ROUND(AVG(net_r), 4) AS avg_net_r,
                   ROUND(SUM(net_r), 4) AS total_net_r,
                   SUM(CASE WHEN net_r > 0 THEN net_r ELSE 0.0 END) AS gross_win_r,
                   SUM(CASE WHEN net_r < 0 THEN -net_r ELSE 0.0 END) AS gross_loss_r
            FROM shadow_trades
            WHERE status != 'OPEN' AND net_r IS NOT NULL
            GROUP BY strategy_id, variant_id, source_type
            ORDER BY total_net_r DESC
            """
        ).fetchall()

        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            gl = float(d.pop("gross_loss_r") or 0.0)
            gw = float(d.pop("gross_win_r") or 0.0)
            d["profit_factor"] = round(gw / gl, 3) if gl > 0 else None
            out.append(d)
        return out

    def get_filter_attribution(self, min_samples: int = 5) -> list[dict[str, Any]]:
        """Her engelleyici kapinin (blocking_gate) durdurdugu near-miss'lerin gercek net R katkisi."""
        rows = self.store._conn.execute(
            """
            SELECT n.blocking_gate,
                   COUNT(*) AS n_closed,
                   ROUND(100.0 * SUM(CASE WHEN s.net_r > 0 THEN 1 ELSE 0 END) / COUNT(*), 2) AS win_rate_pct,
                   ROUND(AVG(s.net_r), 4) AS avg_net_r,
                   ROUND(SUM(s.net_r), 4) AS total_net_r
            FROM shadow_trades s
            INNER JOIN near_miss n
                ON s.candle_ts_utc = n.candle_ts_utc
               AND s.symbol = n.symbol
               AND s.timeframe = n.timeframe
               AND s.strategy_id = n.strategy_id
               AND s.direction = n.direction
            WHERE s.source_type = 'near_miss'
              AND s.status != 'OPEN'
              AND s.net_r IS NOT NULL
            GROUP BY n.blocking_gate
            ORDER BY avg_net_r DESC
            """
        ).fetchall()

        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            n = int(d["n_closed"])
            avg_r = float(d["avg_net_r"])
            if n < min_samples:
                verdict = "YETERSIZ_ORNEKLEM"
            elif avg_r < -0.05:
                verdict = "KORUYUCU_FILTRE"
            elif avg_r > 0.10:
                verdict = "ASIRI_SIKI_INCELE"
            else:
                verdict = "NOTR"
            d["filter_verdict"] = verdict
            out.append(d)
        return out

    def get_regime_strategy_matrix(self) -> list[dict[str, Any]]:
        """Rejim x Strateji performans matrisi (P2/P3 rejim kapisi kararlari icin)."""
        rows = self.store._conn.execute(
            """
            SELECT strategy_id,
                   variant_id,
                   regime_label,
                   COUNT(*) AS n_closed,
                   ROUND(100.0 * SUM(CASE WHEN net_r > 0 THEN 1 ELSE 0 END) / COUNT(*), 2) AS win_rate_pct,
                   ROUND(AVG(net_r), 4) AS avg_net_r,
                   ROUND(SUM(net_r), 4) AS total_net_r
            FROM shadow_trades
            WHERE status != 'OPEN' AND net_r IS NOT NULL
            GROUP BY strategy_id, variant_id, regime_label
            ORDER BY strategy_id, variant_id, regime_label
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        if self._owns_store:
            self.store.close()
