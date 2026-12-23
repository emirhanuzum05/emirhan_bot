"""Canl? d?ng?de Binance USD-M Futures son kapanm?? mumlar?n? ve funding verisini ?ekip SQLite'a yazan dayan?kl? senkronizasyon mod?l?.

Kurallar (Faz 5C):
- Yaln?zca kapanm?? mumlar kabul edilir: close_time_ms <= now_ms - (buffer_seconds * 1000).
- HTTP 429/418/5xx ve a? hatalar?nda ?stel backoff (+ Retry-After) ile tekrar dener; HTTP 451'de an?nda durur.
- Uzun kesinti sonras? (SQLite'taki son bar ile ?imdi aras?ndaki bo?luk normal pencereyi a?arsa)
  startTime ?zerinden sayfal? (paginated) gap backfill yaparak bo?lu?u tamamen kapat?r.
- T?rev verisi kullanan kripto varl?klarda (BTC/ETH/SOL) /fapi/v1/fundingRate art?ml? senkronize edilir.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import pandas as pd
import requests
from loguru import logger

from src.core.config import AppConfig
from src.core.time_utils import ensure_utc, ms_to_utc, utc_now, utc_to_ms
from src.data.storage import MarketDataStorage

BINANCE_FAPI_KLINES_URL = "https://fapi.binance.com/fapi/v1/klines"
BINANCE_FAPI_FUNDING_URL = "https://fapi.binance.com/fapi/v1/fundingRate"
REQUIRED_TIMEFRAMES = ("1d", "4h", "1h", "15m")
TIMEFRAME_MS: dict[str, int] = {
    "15m": 15 * 60 * 1000,
    "1h": 60 * 60 * 1000,
    "4h": 4 * 60 * 60 * 1000,
    "1d": 24 * 60 * 60 * 1000,
}
_RETRYABLE_STATUS_CODES = {418, 429, 500, 502, 503, 504}


@dataclass
class SyncReport:
    """Son sync_all_enabled d?ng?s?n?n ?zet dayan?kl?l?k raporu."""

    ohlcv_written_by_asset: dict[str, int] = field(default_factory=dict)
    backfilled_timeframes: list[str] = field(default_factory=list)
    funding_written_by_asset: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def _request_json_with_backoff(
    *,
    sess: requests.Session,
    url: str,
    params: dict[str, Any],
    context_label: str,
    timeout_seconds: float = 10.0,
    max_retries: int = 4,
    backoff_base_seconds: float = 1.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Any:
    """Binance public endpoint'ine ?stel backoff, Retry-After ve weight korumal? GET iste?i atar."""
    attempts = max(1, int(max_retries))
    last_err = ""

    for attempt in range(attempts):
        try:
            resp = sess.get(url, params=params, timeout=timeout_seconds)
        except requests.RequestException as exc:
            last_err = str(exc)
            if attempt < attempts - 1:
                wait_sec = min(30.0, backoff_base_seconds * (2 ** attempt))
                logger.warning(
                    "A? hatas? ({} - deneme {}/{}): {}. {:.1f} sn bekleniyor.",
                    context_label,
                    attempt + 1,
                    attempts,
                    exc,
                    wait_sec,
                )
                sleep_fn(wait_sec)
                continue
            raise RuntimeError(f"{context_label} a? hatas?: {exc}") from exc

        headers = getattr(resp, "headers", None) or {}
        used_weight = headers.get("X-MBX-USED-WEIGHT-1M")
        if used_weight and str(used_weight).isdigit() and int(used_weight) >= 1800:
            logger.warning("Binance rate-limit a??rl??? y?ksek ({}/2400), 2.0 sn yava?lat?l?yor.", used_weight)
            sleep_fn(2.0)

        if resp.status_code == 451:
            raise RuntimeError(f"Binance HTTP 451 b?lge k?s?tlamas? ({context_label}).")

        if resp.status_code in _RETRYABLE_STATUS_CODES:
            last_err = f"HTTP {resp.status_code}"
            if attempt < attempts - 1:
                retry_after = headers.get("Retry-After")
                if retry_after and str(retry_after).isdigit():
                    wait_sec = min(60.0, float(retry_after))
                else:
                    wait_sec = min(30.0, backoff_base_seconds * (2 ** attempt))
                logger.warning(
                    "Ge?ici Binance HTTP {} ({} - deneme {}/{}). {:.1f} sn bekleniyor.",
                    resp.status_code,
                    context_label,
                    attempt + 1,
                    attempts,
                    wait_sec,
                )
                sleep_fn(wait_sec)
                continue
            raise RuntimeError(f"Binance HTTP {resp.status_code} ({context_label}): {resp.text[:200]}")

        if resp.status_code != 200:
            raise RuntimeError(
                f"Binance HTTP {resp.status_code} ({context_label}): {resp.text[:200]}"
            )

        try:
            return resp.json()
        except ValueError as exc:
            raise RuntimeError(f"Ge?ersiz JSON yan?t? ({context_label}): {exc}") from exc

    raise RuntimeError(f"{context_label} iste?i ba?ar?s?z oldu: {last_err}")


def _parse_closed_klines_rows(raw_rows: Any, cutoff_ms: int) -> pd.DataFrame:
    if not isinstance(raw_rows, list):
        return pd.DataFrame()

    records: list[dict[str, Any]] = []
    for item in raw_rows:
        if not isinstance(item, list) or len(item) < 7:
            continue
        open_ms = int(item[0])
        close_ms = int(item[6])
        # Kapanmam?? aktif mumu kesinlikle d??ar?da b?rak (look-ahead korumas?)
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


def fetch_closed_klines_df(
    symbol: str,
    timeframe: str,
    now_utc: datetime,
    buffer_seconds: int = 3,
    limit: int = 120,
    timeout_seconds: float = 10.0,
    session: requests.Session | None = None,
    *,
    start_time_ms: int | None = None,
    end_time_ms: int | None = None,
    max_retries: int = 4,
    backoff_base_seconds: float = 1.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> pd.DataFrame:
    """Binance Futures'tan yaln?zca kapanm?? mumlar? ?ekip standart DataFrame'e d?n??t?r?r."""
    sess = session or requests.Session()
    cutoff_ms = utc_to_ms(ensure_utc(now_utc)) - (max(0, buffer_seconds) * 1000)

    params: dict[str, Any] = {
        "symbol": symbol.upper(),
        "interval": timeframe,
        "limit": max(5, min(int(limit), 1000)),
    }
    if start_time_ms is not None:
        params["startTime"] = int(start_time_ms)
    if end_time_ms is not None:
        params["endTime"] = int(end_time_ms)

    raw_rows = _request_json_with_backoff(
        sess=sess,
        url=BINANCE_FAPI_KLINES_URL,
        params=params,
        context_label=f"{symbol.upper()} {timeframe} klines",
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        backoff_base_seconds=backoff_base_seconds,
        sleep_fn=sleep_fn,
    )
    return _parse_closed_klines_rows(raw_rows, cutoff_ms=cutoff_ms)


def fetch_closed_klines_backfill_df(
    symbol: str,
    timeframe: str,
    start_time_ms: int,
    now_utc: datetime,
    buffer_seconds: int = 3,
    page_limit: int = 1000,
    max_pages: int = 10,
    timeout_seconds: float = 10.0,
    session: requests.Session | None = None,
    *,
    max_retries: int = 4,
    backoff_base_seconds: float = 1.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> pd.DataFrame:
    """Kesinti sonras? start_time_ms'den cutoff_ms'ye kadar ka??r?lan kapanm?? mumlar? sayfal? olarak tamamlar."""
    sess = session or requests.Session()
    cutoff_ms = utc_to_ms(ensure_utc(now_utc)) - (max(0, buffer_seconds) * 1000)
    tf_ms = TIMEFRAME_MS.get(timeframe, 15 * 60 * 1000)
    limit = max(5, min(int(page_limit), 1000))

    cur_start = int(start_time_ms)
    frames: list[pd.DataFrame] = []

    for _page in range(max(1, int(max_pages))):
        if cur_start > cutoff_ms:
            break
        raw_rows = _request_json_with_backoff(
            sess=sess,
            url=BINANCE_FAPI_KLINES_URL,
            params={
                "symbol": symbol.upper(),
                "interval": timeframe,
                "startTime": cur_start,
                "endTime": cutoff_ms,
                "limit": limit,
            },
            context_label=f"{symbol.upper()} {timeframe} backfill",
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            backoff_base_seconds=backoff_base_seconds,
            sleep_fn=sleep_fn,
        )
        if not isinstance(raw_rows, list) or not raw_rows:
            break

        page_df = _parse_closed_klines_rows(raw_rows, cutoff_ms=cutoff_ms)
        if not page_df.empty:
            frames.append(page_df)

        last_open_ms = int(raw_rows[-1][0])
        next_start = last_open_ms + tf_ms
        if next_start <= cur_start or len(raw_rows) < limit:
            break
        cur_start = next_start

    if not frames:
        return pd.DataFrame()

    merged = pd.concat(frames, ignore_index=True)
    merged = merged.drop_duplicates(subset=["open_time_ms"], keep="last")
    return merged.sort_values("open_time_ms").reset_index(drop=True)


def fetch_funding_rates_df(
    symbol: str,
    now_utc: datetime,
    start_time_ms: int | None = None,
    limit: int = 150,
    timeout_seconds: float = 10.0,
    session: requests.Session | None = None,
    *,
    max_retries: int = 4,
    backoff_base_seconds: float = 1.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> pd.DataFrame:
    """Binance Futures funding rate ge?mi?ini ?eker (4A-1 BTC MR canl? paritesi i?in)."""
    sess = session or requests.Session()
    now_ms = utc_to_ms(ensure_utc(now_utc))
    params: dict[str, Any] = {
        "symbol": symbol.upper(),
        "limit": max(5, min(int(limit), 1000)),
    }
    if start_time_ms is not None:
        params["startTime"] = int(start_time_ms)
        params["endTime"] = now_ms

    raw_rows = _request_json_with_backoff(
        sess=sess,
        url=BINANCE_FAPI_FUNDING_URL,
        params=params,
        context_label=f"{symbol.upper()} fundingRate",
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        backoff_base_seconds=backoff_base_seconds,
        sleep_fn=sleep_fn,
    )
    if not isinstance(raw_rows, list) or not raw_rows:
        return pd.DataFrame()

    records: list[dict[str, Any]] = []
    for item in raw_rows:
        if not isinstance(item, dict) or "fundingTime" not in item or "fundingRate" not in item:
            continue
        ft_ms = int(item["fundingTime"])
        if ft_ms > now_ms:
            continue
        mark_raw = item.get("markPrice")
        mark_val = float(mark_raw) if mark_raw not in (None, "") else 0.0
        records.append(
            {
                "funding_time_ms": ft_ms,
                "funding_time": ms_to_utc(ft_ms),
                "funding_rate": float(item["fundingRate"]),
                "mark_price": mark_val,
            }
        )

    if not records:
        return pd.DataFrame()

    df = pd.DataFrame(records).drop_duplicates(subset=["funding_time_ms"], keep="last")
    return df.sort_values("funding_time_ms").reset_index(drop=True)


def _fallback_sqlite_upsert(
    db_path: Path,
    symbol: str,
    timeframe: str,
    df: pd.DataFrame,
) -> int:
    """MarketDataStorage metod imzas? farkl?ysa SQLite tablo ?emas?n? otomatik alg?lay?p yazar."""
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
    """Aktif varl?klar?n son mumlar?n? (gerekti?inde gap backfill ile) ve funding verisini g?nceller."""

    def __init__(
        self,
        config: AppConfig,
        storage: MarketDataStorage,
        db_path: Path,
        session: requests.Session | None = None,
        *,
        sync_funding: bool | None = None,
        max_retries: int = 4,
        backoff_base_seconds: float = 1.0,
        backfill_max_pages: int = 10,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.storage = storage
        self.db_path = db_path
        self._session = session or requests.Session()
        # ?retimde (session=None) funding senkronizasyonu otomatik aktiftir; eski mock session testlerini bozmaz
        self.sync_funding = (session is None) if sync_funding is None else bool(sync_funding)
        self.max_retries = max(1, int(max_retries))
        self.backoff_base_seconds = float(backoff_base_seconds)
        self.backfill_max_pages = max(1, int(backfill_max_pages))
        self._sleep_fn = sleep_fn
        self.last_sync_report = SyncReport()

    def _get_latest_open_ms(self, symbol: str, tf: str) -> int | None:
        if not hasattr(self.storage, "get_latest_open_time_ms"):
            return None
        try:
            val = self.storage.get_latest_open_time_ms(symbol, tf)
            return int(val) if val is not None else None
        except Exception:  # noqa: BLE001
            return None

    def _sync_funding_for_asset(self, asset_name: str, symbol: str, ref_utc: datetime, report: SyncReport) -> None:
        if not hasattr(self.storage, "upsert_funding_rates"):
            return
        latest_f_ms: int | None = None
        if hasattr(self.storage, "get_latest_funding_time_ms"):
            try:
                val = self.storage.get_latest_funding_time_ms(symbol)
                latest_f_ms = int(val) if val is not None else None
            except Exception:  # noqa: BLE001
                latest_f_ms = None

        start_ms = (latest_f_ms + 1) if latest_f_ms is not None else None
        try:
            f_df = fetch_funding_rates_df(
                symbol=symbol,
                now_utc=ref_utc,
                start_time_ms=start_ms,
                limit=150,
                session=self._session,
                max_retries=self.max_retries,
                backoff_base_seconds=self.backoff_base_seconds,
                sleep_fn=self._sleep_fn,
            )
            if not f_df.empty:
                written = int(self.storage.upsert_funding_rates(symbol, f_df))
                report.funding_written_by_asset[asset_name] = written
        except RuntimeError as exc:
            msg = f"{asset_name} funding sync hatas?: {exc}"
            report.errors.append(msg)
            logger.warning("Veri senkronizasyon uyar?s? ({}): {}", asset_name, exc)

    def sync_all_enabled(self, now_utc: datetime | None = None) -> dict[str, int]:
        """Aktif t?m varl?klar?n 4 zaman dilimindeki mumlar?n? (gap backfill dahil) ve funding verisini g?nceller."""
        ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
        buffer_sec = self.config.settings.app.candle_close_buffer_seconds
        cutoff_ms = utc_to_ms(ref_utc) - (max(0, buffer_sec) * 1000)
        updated_counts: dict[str, int] = {}
        report = SyncReport()

        limits_by_tf = {"1d": 15, "4h": 30, "1h": 60, "15m": 120}

        for asset_name, profile in self.config.assets.assets.items():
            if not profile.enabled:
                continue

            symbol = profile.symbol.upper()
            total_written = 0

            for tf in REQUIRED_TIMEFRAMES:
                tf_ms = TIMEFRAME_MS[tf]
                normal_limit = limits_by_tf[tf]
                latest_open_ms = self._get_latest_open_ms(symbol, tf)
                needs_backfill = (
                    latest_open_ms is not None
                    and (cutoff_ms - latest_open_ms) > int(normal_limit * tf_ms * 0.9)
                )

                try:
                    if needs_backfill and latest_open_ms is not None:
                        df_new = fetch_closed_klines_backfill_df(
                            symbol=symbol,
                            timeframe=tf,
                            start_time_ms=latest_open_ms + tf_ms,
                            now_utc=ref_utc,
                            buffer_seconds=buffer_sec,
                            max_pages=self.backfill_max_pages,
                            session=self._session,
                            max_retries=self.max_retries,
                            backoff_base_seconds=self.backoff_base_seconds,
                            sleep_fn=self._sleep_fn,
                        )
                        if not df_new.empty:
                            report.backfilled_timeframes.append(f"{asset_name}:{tf} (+{len(df_new)})")
                            logger.info(
                                "GAP BACKFILL TAMAMLANDI | {} {} | +{} eksik kapanm?? bar kurtar?ld?.",
                                asset_name,
                                tf,
                                len(df_new),
                            )
                    else:
                        df_new = fetch_closed_klines_df(
                            symbol=symbol,
                            timeframe=tf,
                            now_utc=ref_utc,
                            buffer_seconds=buffer_sec,
                            limit=normal_limit,
                            session=self._session,
                            max_retries=self.max_retries,
                            backoff_base_seconds=self.backoff_base_seconds,
                            sleep_fn=self._sleep_fn,
                        )
                except RuntimeError as exc:
                    report.errors.append(f"{asset_name}:{tf} -> {exc}")
                    logger.warning("Veri senkronizasyon uyar?s? ({} {}): {}", asset_name, tf, exc)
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

            if self.sync_funding and getattr(profile, "uses_derivatives_data", False):
                self._sync_funding_for_asset(asset_name, symbol, ref_utc, report)

            updated_counts[asset_name] = total_written
            report.ohlcv_written_by_asset[asset_name] = total_written

        self.last_sync_report = report
        return updated_counts
