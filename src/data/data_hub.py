from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd


@dataclass(frozen=True)
class HubStats:
    cache_hits: int
    cache_misses: int
    cached_series: int


class DataHub:
    """Process ici veri merkezi: veriyi bir kez yukler, stratejilere yalnizca kapanmis mumlari sunar."""

    def __init__(
        self,
        storage: Any | None = None,
        *,
        max_ohlcv_bars: int | None = None,
        max_funding_rows: int | None = None,
        max_deriv_rows: int | None = None,
    ) -> None:
        self._storage = storage
        self._max_ohlcv_bars = max_ohlcv_bars
        self._max_funding_rows = max_funding_rows
        self._max_deriv_rows = max_deriv_rows
        self._ohlcv_cache: dict[tuple[str, str], pd.DataFrame] = {}
        self._funding_cache: dict[str, pd.DataFrame | None] = {}
        self._deriv_cache: dict[tuple[str, str], pd.DataFrame | None] = {}
        self._hits: int = 0
        self._misses: int = 0

    def put_ohlcv(self, symbol: str, timeframe: str, df: pd.DataFrame) -> None:
        """Hazir DataFrame'i (test veya on-yukleme icin) zaman sirali olarak onbellege alir."""
        key = (symbol.upper(), timeframe)
        if df.empty:
            self._ohlcv_cache[key] = df.copy()
            return
        clean = df.sort_values("open_time_ms", ascending=True).reset_index(drop=True)
        self._ohlcv_cache[key] = clean

    def put_funding(self, symbol: str, df: pd.DataFrame | None) -> None:
        """Hazir funding DataFrame'ini (test/on-yukleme) zaman sirali onbellege alir."""
        sym = symbol.upper()
        if df is None or df.empty:
            self._funding_cache[sym] = None
            return
        self._funding_cache[sym] = df.sort_values("funding_time_ms", ascending=True).reset_index(drop=True)

    def put_derivatives(self, symbol: str, period: str, df: pd.DataFrame | None) -> None:
        """Hazir OI/derivatives DataFrame'ini zaman sirali onbellege alir."""
        key = (symbol.upper(), period)
        if df is None or df.empty:
            self._deriv_cache[key] = None
            return
        self._deriv_cache[key] = df.sort_values("timestamp_ms", ascending=True).reset_index(drop=True)

    def _load_ohlcv_raw(self, symbol: str, timeframe: str) -> pd.DataFrame:
        key = (symbol.upper(), timeframe)
        if key in self._ohlcv_cache:
            self._hits += 1
            return self._ohlcv_cache[key]

        self._misses += 1
        if self._storage is None:
            return pd.DataFrame()

        df = self._storage.load_ohlcv(key[0], timeframe)
        if df is None or df.empty:
            self._ohlcv_cache[key] = pd.DataFrame()
            return self._ohlcv_cache[key]

        clean = df.sort_values("open_time_ms", ascending=True)
        if self._max_ohlcv_bars is not None and len(clean) > self._max_ohlcv_bars:
            clean = clean.tail(self._max_ohlcv_bars)
        clean = clean.reset_index(drop=True)
        self._ohlcv_cache[key] = clean
        return clean

    def get_closed(
        self,
        symbol: str,
        timeframe: str,
        as_of_ms: int,
        limit: int | None = None,
    ) -> pd.DataFrame:
        """Yalnizca close_time_ms <= as_of_ms olan kapanmis mumlari dondurur (sifir look-ahead)."""
        df = self._load_ohlcv_raw(symbol, timeframe)
        if df.empty:
            return df.copy()

        closed = df[df["close_time_ms"] <= int(as_of_ms)]
        if limit is not None and limit > 0:
            closed = closed.tail(int(limit))
        return closed.reset_index(drop=True).copy()

    def get_latest_closed_row(
        self,
        symbol: str,
        timeframe: str,
        as_of_ms: int,
    ) -> pd.Series | None:
        closed = self.get_closed(symbol, timeframe, as_of_ms=as_of_ms, limit=1)
        if closed.empty:
            return None
        return closed.iloc[-1]

    def get_funding(self, symbol: str, as_of_ms: int | None = None) -> pd.DataFrame | None:
        sym = symbol.upper()
        if sym not in self._funding_cache:
            if self._storage is None:
                self._funding_cache[sym] = None
            else:
                fdf = self._storage.load_funding_rates(sym)
                if fdf is not None and self._max_funding_rows is not None and len(fdf) > self._max_funding_rows:
                    fdf = fdf.sort_values("funding_time_ms").tail(self._max_funding_rows).reset_index(drop=True)
                self._funding_cache[sym] = fdf
        df = self._funding_cache[sym]
        if df is None or df.empty:
            return None
        if as_of_ms is not None and "funding_time_ms" in df.columns:
            df = df[df["funding_time_ms"] <= int(as_of_ms)]
        return df.reset_index(drop=True).copy() if not df.empty else None

    def get_derivatives(
        self,
        symbol: str,
        period: str = "1h",
        as_of_ms: int | None = None,
    ) -> pd.DataFrame | None:
        key = (symbol.upper(), period)
        if key not in self._deriv_cache:
            if self._storage is None:
                self._deriv_cache[key] = None
            else:
                ddf = self._storage.load_derivatives_metrics(key[0], period=period)
                if ddf is not None and self._max_deriv_rows is not None and len(ddf) > self._max_deriv_rows:
                    ddf = ddf.sort_values("timestamp_ms").tail(self._max_deriv_rows).reset_index(drop=True)
                self._deriv_cache[key] = ddf
        df = self._deriv_cache[key]
        if df is None or df.empty:
            return None
        if as_of_ms is not None and "timestamp_ms" in df.columns:
            df = df[df["timestamp_ms"] <= int(as_of_ms)]
        return df.reset_index(drop=True).copy() if not df.empty else None

    def clear(self) -> None:
        """Yeni 15m dongusu basinda onbellegi temizler."""
        self._ohlcv_cache.clear()
        self._funding_cache.clear()
        self._deriv_cache.clear()

    def stats(self) -> HubStats:
        return HubStats(
            cache_hits=self._hits,
            cache_misses=self._misses,
            cached_series=len(self._ohlcv_cache),
        )
