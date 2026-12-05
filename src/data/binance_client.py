"""Binance USD-M Futures REST API istemcisi (yalnızca okuma / veri çekme).

Öne çıkan özellikler:
- Retry + exponential backoff (429 rate-limit, 5xx ve ağ kesintilerine dayanıklı)
- X-MBX-USED-WEIGHT-1M başlığı ile proaktif rate-limit koruması
- Borsa sunucu saati ile yerel saat farkı (clock drift) ölçümü
- Look-ahead bias koruması: henüz kapanmamış aktif mumları otomatik eler
- Bölge kısıtı (HTTP 451) ve sembol arama desteği (TradFi doğrulaması için)
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

import pandas as pd
import requests
from loguru import logger

from src.core.exceptions import DataError
from src.core.time_utils import (
    get_timeframe_seconds,
    is_candle_closed,
    ms_to_utc,
    utc_now,
)

MAINNET_FAPI_URL = "https://fapi.binance.com"
TESTNET_FAPI_URL = "https://testnet.binancefuture.com"

OHLCV_COLUMNS = [
    "open_time_ms",
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time_ms",
]


@dataclass(frozen=True)
class SymbolMetadata:
    """Binance exchangeInfo'dan çıkarılan kontrat teknik kuralları."""

    symbol: str
    status: str
    contract_type: str
    base_asset: str
    quote_asset: str
    tick_size: float
    step_size: float
    min_qty: float
    min_notional: float
    onboard_date_utc: datetime | None


@dataclass(frozen=True)
class BookTicker:
    """Anlık en iyi alış/satış fiyatı ve spread yüzdesi."""

    symbol: str
    bid_price: float
    ask_price: float
    spread_pct: float


class BinanceFuturesClient:
    """Binance USD-M Futures piyasasından güvenli ve dayanıklı veri çeken istemci."""

    def __init__(
        self,
        base_url: str = MAINNET_FAPI_URL,
        api_key: str | None = None,
        api_secret: str | None = None,
        timeout_seconds: float = 15.0,
        max_retries: int = 3,
        backoff_base_seconds: float = 1.0,
        candle_close_buffer_seconds: int = 3,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key.strip() if api_key else None
        self.api_secret = api_secret.strip() if api_secret else None
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds
        self.candle_close_buffer_seconds = candle_close_buffer_seconds

        self._owns_session = session is None
        self._session = session or requests.Session()
        self._session.headers.update({"Accept": "application/json"})
        self.last_used_weight_1m: int = 0

    def __enter__(self) -> BinanceFuturesClient:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Açık HTTP oturumunu temiz şekilde kapatır."""
        if self._owns_session:
            self._session.close()

    def _sleep(self, seconds: float) -> None:
        """Bekleme fonksiyonu (testlerde kolayca mocklanabilmesi için ayrı metot)."""
        if seconds > 0:
            time.sleep(seconds)

    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        signed: bool = False,
    ) -> Any:
        """Binance API'ye retry ve rate-limit korumalı HTTP isteği atar."""
        url = f"{self.base_url}{path}"
        request_params: dict[str, Any] = {
            k: v for k, v in (params or {}).items() if v is not None
        }
        headers: dict[str, str] = {}

        if signed:
            if not self.api_key or not self.api_secret:
                raise DataError(
                    "İmzalı (signed) uç nokta için BINANCE_API_KEY ve BINANCE_API_SECRET gereklidir."
                )
            request_params["timestamp"] = int(utc_now().timestamp() * 1000)
            request_params.setdefault("recvWindow", 5000)
            query_string = urlencode(request_params)
            signature = hmac.new(
                self.api_secret.encode("utf-8"),
                query_string.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
            request_params["signature"] = signature
            headers["X-MBX-APIKEY"] = self.api_key

        last_error: Exception | None = None

        for attempt in range(1, self.max_retries + 1):
            try:
                response = self._session.request(
                    method=method,
                    url=url,
                    params=request_params,
                    headers=headers,
                    timeout=self.timeout_seconds,
                )
            except requests.RequestException as exc:
                last_error = exc
                if attempt < self.max_retries:
                    wait_sec = self.backoff_base_seconds * (2 ** (attempt - 1))
                    logger.warning(
                        "Ağ hatası ({} - deneme {}/{}): {}. {:.1f} sn bekleniyor.",
                        path,
                        attempt,
                        self.max_retries,
                        exc,
                        wait_sec,
                    )
                    self._sleep(wait_sec)
                    continue
                raise DataError(
                    f"Binance API bağlantı hatası ({path}): {exc}"
                ) from exc

            # Rate-limit ağırlık başlığını oku (Binance dakikada 2400 ağırlık tanır)
            used_weight = response.headers.get("X-MBX-USED-WEIGHT-1M")
            if used_weight and used_weight.isdigit():
                self.last_used_weight_1m = int(used_weight)
                if self.last_used_weight_1m >= 1800:
                    logger.warning(
                        "Binance rate-limit ağırlığı yüksek ({}/2400), 2 sn yavaşlatılıyor.",
                        self.last_used_weight_1m,
                    )
                    self._sleep(2.0)

            if response.status_code == 200:
                try:
                    return response.json()
                except ValueError as exc:
                    raise DataError(f"Geçersiz JSON yanıtı ({path}): {exc}") from exc

            # HTTP 451: Bölge/yasal kısıtlama — tekrar denemek anlamlı değildir
            if response.status_code == 451:
                raise DataError(
                    f"Bölge erişim kısıtı (HTTP 451) alındı ({path}). "
                    "Bu uç nokta veya kontrat mevcut bölgeden kısıtlı olabilir."
                )

            # HTTP 429 (Rate limit) veya 418 (IP geçici ban uyarısı) veya 5xx sunucu hatası
            if response.status_code in {429, 500, 502, 503, 504}:
                retry_after_header = response.headers.get("Retry-After")
                if retry_after_header and retry_after_header.isdigit():
                    wait_sec = float(retry_after_header)
                else:
                    wait_sec = self.backoff_base_seconds * (2 ** (attempt - 1))

                if attempt < self.max_retries:
                    logger.warning(
                        "Geçici API hatası HTTP {} ({} - deneme {}/{}). {:.1f} sn bekleniyor.",
                        response.status_code,
                        path,
                        attempt,
                        self.max_retries,
                        wait_sec,
                    )
                    self._sleep(wait_sec)
                    continue

            # Diğer 4xx hatalar (ör. geçersiz sembol -1121) hemen anlaşılır biçimde fırlatılır
            error_detail = response.text[:300]
            raise DataError(
                f"Binance API hatası HTTP {response.status_code} ({path}): {error_detail}"
            )

        raise DataError(f"Binance API isteği başarısız oldu ({path}): {last_error}")

    def get_server_time_ms(self) -> int:
        """Binance sunucusunun anlık UTC zamanını milisaniye cinsinden döndürür."""
        data = self._request("GET", "/fapi/v1/time")
        return int(data["serverTime"])

    def check_clock_drift_ms(self) -> int:
        """Yerel saat ile Binance sunucu saati arasındaki farkı (milisaniye) ölçer.

        Pozitif değer yerel saatin borsadan ileride, negatif değer geride olduğunu gösterir.
        """
        local_before = int(utc_now().timestamp() * 1000)
        server_ms = self.get_server_time_ms()
        local_after = int(utc_now().timestamp() * 1000)
        # Ağ gecikmesini dengelemek için orta nokta alınır
        local_mid = (local_before + local_after) // 2
        return local_mid - server_ms

    def get_exchange_info(self) -> dict[str, Any]:
        """Tüm USD-M Futures kontratlarının borsa kurallarını (exchangeInfo) çeker."""
        return self._request("GET", "/fapi/v1/exchangeInfo")

    @staticmethod
    def parse_symbol_metadata(symbol_info: dict[str, Any]) -> SymbolMetadata:
        """Tek bir exchangeInfo sembol sözlüğünü yapısal SymbolMetadata nesnesine çevirir."""
        tick_size = 0.0
        step_size = 0.0
        min_qty = 0.0
        min_notional = 0.0

        for flt in symbol_info.get("filters", []):
            flt_type = flt.get("filterType")
            if flt_type == "PRICE_FILTER":
                tick_size = float(flt.get("tickSize", 0.0))
            elif flt_type == "LOT_SIZE":
                step_size = float(flt.get("stepSize", 0.0))
                min_qty = float(flt.get("minQty", 0.0))
            elif flt_type == "MIN_NOTIONAL":
                min_notional = float(flt.get("notional", 0.0))
            elif flt_type == "NOTIONAL" and min_notional == 0.0:
                min_notional = float(flt.get("minNotional", 0.0))

        onboard_raw = symbol_info.get("onboardDate")
        onboard_dt = ms_to_utc(int(onboard_raw)) if onboard_raw else None

        return SymbolMetadata(
            symbol=str(symbol_info["symbol"]),
            status=str(symbol_info.get("status", "UNKNOWN")),
            contract_type=str(symbol_info.get("contractType", "UNKNOWN")),
            base_asset=str(symbol_info.get("baseAsset", "")),
            quote_asset=str(symbol_info.get("quoteAsset", "")),
            tick_size=tick_size,
            step_size=step_size,
            min_qty=min_qty,
            min_notional=min_notional,
            onboard_date_utc=onboard_dt,
        )

    @staticmethod
    def find_symbols_by_keywords(
        exchange_info: dict[str, Any], keywords: list[str]
    ) -> list[SymbolMetadata]:
        """exchangeInfo içinde belirli anahtar kelimeleri içeren sembolleri bulur."""
        upper_keywords = [kw.upper() for kw in keywords]
        matches: list[SymbolMetadata] = []

        for item in exchange_info.get("symbols", []):
            sym = str(item.get("symbol", "")).upper()
            base = str(item.get("baseAsset", "")).upper()
            if any(kw in sym or kw == base for kw in upper_keywords):
                matches.append(BinanceFuturesClient.parse_symbol_metadata(item))

        return matches

    def get_book_ticker(self, symbol: str) -> BookTicker:
        """Sembolün anlık en iyi bid/ask fiyatını ve spread yüzdesini döndürür."""
        data = self._request("GET", "/fapi/v1/ticker/bookTicker", params={"symbol": symbol})
        bid = float(data["bidPrice"])
        ask = float(data["askPrice"])
        mid = (bid + ask) / 2.0
        spread_pct = ((ask - bid) / mid * 100.0) if mid > 0 else 0.0
        return BookTicker(
            symbol=symbol,
            bid_price=bid,
            ask_price=ask,
            spread_pct=spread_pct,
        )

    def get_max_leverage_bracket(self, symbol: str) -> int | None:
        """Sembol için borsa maksimum kaldıraç sınırını sorgular (API anahtarı gerektirir).

        API anahtarı tanımlı değilse hata vermez, None döndürür.
        """
        if not self.api_key or not self.api_secret:
            return None

        data = self._request(
            "GET",
            "/fapi/v1/leverageBracket",
            params={"symbol": symbol},
            signed=True,
        )
        items = data if isinstance(data, list) else [data]
        for entry in items:
            if entry.get("symbol") == symbol:
                brackets = entry.get("brackets", [])
                if brackets:
                    return max(int(b["initialLeverage"]) for b in brackets)
        return None

    def get_oldest_candle_utc(self, symbol: str, interval: str = "1d") -> datetime | None:
        """Borsada bu sembol için erişilebilen en eski mumun açılış tarihini (UTC) döndürür."""
        raw = self._request(
            "GET",
            "/fapi/v1/klines",
            params={"symbol": symbol, "interval": interval, "startTime": 0, "limit": 1},
        )
        if not raw:
            return None
        return ms_to_utc(int(raw[0][0]))

    def get_klines_batch(
        self,
        symbol: str,
        interval: str,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
        limit: int = 1000,
        now_utc: datetime | None = None,
    ) -> pd.DataFrame:
        """Tek bir istekte en fazla 1000 mum çeker ve KAPANMAMIŞ mumları eler.

        Look-ahead bias koruması: Yalnızca kapanış zamanı + tampon süresi geçmiş
        kesinleşmiş mumları döndürür.
        """
        get_timeframe_seconds(interval)  # Desteklenen zaman dilimi doğrulaması

        raw = self._request(
            "GET",
            "/fapi/v1/klines",
            params={
                "symbol": symbol,
                "interval": interval,
                "startTime": start_time_ms,
                "endTime": end_time_ms,
                "limit": min(limit, 1000),
            },
        )

        if not raw:
            return pd.DataFrame(columns=OHLCV_COLUMNS)

        ref_now = utc_now() if now_utc is None else now_utc
        rows: list[dict[str, Any]] = []

        for candle in raw:
            open_ms = int(candle[0])
            open_dt = ms_to_utc(open_ms)

            # Henüz kapanmamış veya tampon süresi dolmamış mumu kesinlikle dışarıda bırak
            if not is_candle_closed(
                candle_open_utc=open_dt,
                timeframe=interval,
                now_utc=ref_now,
                buffer_seconds=self.candle_close_buffer_seconds,
            ):
                continue

            rows.append(
                {
                    "open_time_ms": open_ms,
                    "open_time": open_dt,
                    "open": float(candle[1]),
                    "high": float(candle[2]),
                    "low": float(candle[3]),
                    "close": float(candle[4]),
                    "volume": float(candle[5]),
                    "close_time_ms": int(candle[6]),
                }
            )

        if not rows:
            return pd.DataFrame(columns=OHLCV_COLUMNS)

        df = pd.DataFrame(rows, columns=OHLCV_COLUMNS)
        df = df.drop_duplicates(subset=["open_time_ms"]).sort_values("open_time_ms")
        return df.reset_index(drop=True)

    def fetch_ohlcv_paginated(
        self,
        symbol: str,
        interval: str,
        start_time_ms: int,
        end_time_ms: int | None = None,
        now_utc: datetime | None = None,
    ) -> pd.DataFrame:
        """Belirtilen başlangıç tarihinden itibaren tüm kapanmış mumları sayfalayarak çeker."""
        interval_ms = get_timeframe_seconds(interval) * 1000
        ref_now = utc_now() if now_utc is None else now_utc
        effective_end_ms = (
            int(ref_now.timestamp() * 1000) if end_time_ms is None else end_time_ms
        )

        cursor_ms = start_time_ms
        chunks: list[pd.DataFrame] = []

        while cursor_ms < effective_end_ms:
            batch = self.get_klines_batch(
                symbol=symbol,
                interval=interval,
                start_time_ms=cursor_ms,
                end_time_ms=effective_end_ms,
                limit=1000,
                now_utc=ref_now,
            )

            if batch.empty:
                break

            chunks.append(batch)
            last_open_ms = int(batch["open_time_ms"].iloc[-1])

            # Sonsuz döngü koruması: imleç mutlaka ileri gitmeli
            next_cursor = last_open_ms + interval_ms
            if next_cursor <= cursor_ms:
                break
            cursor_ms = next_cursor

            # 1000'den az kapanmış mum geldiyse son sayfaya ulaşılmış demektir
            if len(batch) < 1000:
                break

        if not chunks:
            return pd.DataFrame(columns=OHLCV_COLUMNS)

        combined = pd.concat(chunks, ignore_index=True)
        combined = combined.drop_duplicates(subset=["open_time_ms"]).sort_values(
            "open_time_ms"
        )
        return combined.reset_index(drop=True)

    def get_funding_rate_history(
        self,
        symbol: str,
        start_time_ms: int | None = None,
        limit: int = 1000,
    ) -> pd.DataFrame:
        """Kripto perpetual kontratlar için geçmiş funding rate verisini çeker."""
        raw = self._request(
            "GET",
            "/fapi/v1/fundingRate",
            params={
                "symbol": symbol,
                "startTime": start_time_ms,
                "limit": min(limit, 1000),
            },
        )
        cols = ["funding_time_ms", "funding_time", "funding_rate", "mark_price"]
        if not raw:
            return pd.DataFrame(columns=cols)

        rows = []
        for item in raw:
            ts_ms = int(item["fundingTime"])
            mark_raw = item.get("markPrice")
            rows.append(
                {
                    "funding_time_ms": ts_ms,
                    "funding_time": ms_to_utc(ts_ms),
                    "funding_rate": float(item["fundingRate"]),
                    "mark_price": float(mark_raw) if mark_raw not in (None, "") else 0.0,
                }
            )
        return (
            pd.DataFrame(rows, columns=cols)
            .drop_duplicates(subset=["funding_time_ms"])
            .sort_values("funding_time_ms")
            .reset_index(drop=True)
        )

    def get_open_interest_history(
        self,
        symbol: str,
        period: str = "1h",
        limit: int = 500,
    ) -> pd.DataFrame:
        """Kripto açık pozisyon (Open Interest) geçmişini çeker (Binance genelde ~30 gün verir)."""
        raw = self._request(
            "GET",
            "/futures/data/openInterestHist",
            params={"symbol": symbol, "period": period, "limit": min(limit, 500)},
        )
        cols = ["timestamp_ms", "timestamp", "open_interest", "open_interest_value"]
        if not raw:
            return pd.DataFrame(columns=cols)

        rows = [
            {
                "timestamp_ms": int(item["timestamp"]),
                "timestamp": ms_to_utc(int(item["timestamp"])),
                "open_interest": float(item["sumOpenInterest"]),
                "open_interest_value": float(item["sumOpenInterestValue"]),
            }
            for item in raw
        ]
        return (
            pd.DataFrame(rows, columns=cols)
            .drop_duplicates(subset=["timestamp_ms"])
            .sort_values("timestamp_ms")
            .reset_index(drop=True)
        )

    def get_long_short_ratio(
        self,
        symbol: str,
        period: str = "1h",
        limit: int = 500,
    ) -> pd.DataFrame:
        """Kripto global hesap Long/Short oranını çeker (Binance genelde ~30 gün verir)."""
        raw = self._request(
            "GET",
            "/futures/data/globalLongShortAccountRatio",
            params={"symbol": symbol, "period": period, "limit": min(limit, 500)},
        )
        cols = [
            "timestamp_ms",
            "timestamp",
            "long_short_ratio",
            "long_account",
            "short_account",
        ]
        if not raw:
            return pd.DataFrame(columns=cols)

        rows = [
            {
                "timestamp_ms": int(item["timestamp"]),
                "timestamp": ms_to_utc(int(item["timestamp"])),
                "long_short_ratio": float(item["longShortRatio"]),
                "long_account": float(item["longAccount"]),
                "short_account": float(item["shortAccount"]),
            }
            for item in raw
        ]
        return (
            pd.DataFrame(rows, columns=cols)
            .drop_duplicates(subset=["timestamp_ms"])
            .sort_values("timestamp_ms")
            .reset_index(drop=True)
        )