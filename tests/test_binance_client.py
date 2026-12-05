"""Binance Futures istemcisi için çevrimdışı (mock) birim testleri."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from src.core.exceptions import DataError
from src.core.time_utils import utc_to_ms
from src.data.binance_client import BinanceFuturesClient


class FakeResponse:
    """requests.Response yerine geçen basit sahte HTTP yanıtı."""

    def __init__(
        self,
        status_code: int,
        payload: Any = None,
        headers: dict[str, str] | None = None,
        text: str = "",
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text

    def json(self) -> Any:
        return self._payload


class FakeSession:
    """Sırayla önceden tanımlanmış yanıtları döndüren sahte Session."""

    def __init__(self, responses: list[FakeResponse]) -> None:
        self.responses = list(responses)
        self.headers: dict[str, str] = {}
        self.call_count = 0

    def request(self, **kwargs: Any) -> FakeResponse:
        self.call_count += 1
        return self.responses.pop(0)

    def close(self) -> None:
        pass


def test_klines_filters_out_unclosed_candle() -> None:
    """Henüz kapanmamış veya tampon süresi dolmamış mumu elediğini doğrular (look-ahead koruması)."""
    # Şu an 12:15:02 UTC olsun; 3 sn tampon ile:
    # - 11:45 mumu (12:00'da kapandı) -> KAPANMIŞ (dahil edilmeli)
    # - 12:00 mumu (12:15:00'da bitti ama 3 sn tampon henüz dolmadı) -> HARİÇ tutulmalı
    # - 12:15 mumu (henüz aktif) -> HARİÇ tutulmalı
    now_utc = datetime(2026, 12, 1, 12, 15, 2, tzinfo=timezone.utc)

    t1 = utc_to_ms(datetime(2026, 12, 1, 11, 45, 0, tzinfo=timezone.utc))
    t2 = utc_to_ms(datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc))
    t3 = utc_to_ms(datetime(2026, 12, 1, 12, 15, 0, tzinfo=timezone.utc))

    fake_klines = [
        [t1, "100", "105", "99", "104", "50", t1 + 899_999, "0", 10, "0", "0", "0"],
        [t2, "104", "106", "103", "105", "60", t2 + 899_999, "0", 10, "0", "0", "0"],
        [t3, "105", "107", "104", "106", "10", t3 + 899_999, "0", 2, "0", "0", "0"],
    ]

    session = FakeSession([FakeResponse(200, payload=fake_klines)])
    client = BinanceFuturesClient(
        candle_close_buffer_seconds=3,
        session=session,  # type: ignore[arg-type]
    )

    df = client.get_klines_batch("BTCUSDT", "15m", now_utc=now_utc)

    assert len(df) == 1
    assert int(df["open_time_ms"].iloc[0]) == t1
    assert float(df["close"].iloc[0]) == 104.0


def test_retry_on_429_then_succeeds() -> None:
    """HTTP 429 rate-limit hatasında tekrar deneyip başarılı olduğunu doğrular."""
    session = FakeSession(
        [
            FakeResponse(429, headers={"Retry-After": "1"}, text="Too Many Requests"),
            FakeResponse(200, payload={"serverTime": 1700000000000}),
        ]
    )
    client = BinanceFuturesClient(
        max_retries=3,
        backoff_base_seconds=0.0,
        session=session,  # type: ignore[arg-type]
    )
    client._sleep = lambda _: None  # Test hızlı çalışsın diye beklemeyi kapat

    server_time = client.get_server_time_ms()

    assert server_time == 1700000000000
    assert session.call_count == 2


def test_http_451_fails_immediately_without_retry() -> None:
    """HTTP 451 bölge kısıtı geldiğinde boşuna tekrar denemeden DataError fırlatmalıdır."""
    session = FakeSession(
        [FakeResponse(451, text="Service unavailable from a restricted location")]
    )
    client = BinanceFuturesClient(
        max_retries=3,
        session=session,  # type: ignore[arg-type]
    )

    with pytest.raises(DataError, match="451"):
        client.get_exchange_info()

    assert session.call_count == 1


def test_parse_symbol_metadata_and_keyword_discovery() -> None:
    """exchangeInfo filtresi ayrıştırma ve TradFi aday sembol aramasını test eder."""
    sample_exchange_info = {
        "symbols": [
            {
                "symbol": "XAUUSDT",
                "status": "TRADING",
                "contractType": "PERPETUAL",
                "baseAsset": "XAU",
                "quoteAsset": "USDT",
                "onboardDate": 1767225600000,
                "filters": [
                    {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
                    {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
                    {"filterType": "MIN_NOTIONAL", "notional": "5"},
                ],
            },
            {
                "symbol": "BTCUSDT",
                "status": "TRADING",
                "contractType": "PERPETUAL",
                "baseAsset": "BTC",
                "quoteAsset": "USDT",
                "filters": [],
            },
        ]
    }

    matches = BinanceFuturesClient.find_symbols_by_keywords(
        sample_exchange_info, ["XAU", "GOLD"]
    )

    assert len(matches) == 1
    assert matches[0].symbol == "XAUUSDT"
    assert matches[0].tick_size == 0.10
    assert matches[0].step_size == 0.001
    assert matches[0].min_notional == 5.0