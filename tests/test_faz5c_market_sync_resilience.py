"""Faz 5C: LiveMarketSyncer Baglanti Kopmasi, Ustel Backoff, Gap Backfill ve Funding Sync Testleri (6 Senaryo)."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import requests

from src.core.config import load_config
from src.core.time_utils import ms_to_utc
from src.data.storage import MarketDataStorage
from src.execution.market_sync import (
    TIMEFRAME_MS,
    LiveMarketSyncer,
    fetch_closed_klines_backfill_df,
    fetch_closed_klines_df,
    fetch_funding_rates_df,
)


class _FakeResp:
    def __init__(self, status_code: int, payload: Any, headers: dict[str, str] | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text or str(payload)

    def json(self) -> Any:
        return self._payload


class _SequencedSession:
    def __init__(self, steps: list[Any]) -> None:
        self._steps = list(steps)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get(self, url: str, params: dict[str, Any] | None = None, timeout: float = 10.0) -> _FakeResp:
        self.calls.append((url, dict(params or {})))
        assert self._steps, f"Beklenmeyen GET cagrisi: {url} {params}"
        nxt = self._steps.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def _kline(open_ms: int, tf_ms: int, price: float = 100.0) -> list[Any]:
    return [
        open_ms,
        f"{price:.2f}",
        f"{price + 1.0:.2f}",
        f"{price - 1.0:.2f}",
        f"{price + 0.5:.2f}",
        "123.4",
        open_ms + tf_ms - 1,
    ]


def test_faz5c_1_exponential_backoff_recovers_503_429_and_connection_drop():
    """Senaryo 1: ConnectionError -> HTTP 503 -> HTTP 429 (Retry-After) -> 200 OK ustel backoff ile toparlanmali."""
    tf_ms = TIMEFRAME_MS["15m"]
    t0 = 1_766_000_000_000
    now_utc = ms_to_utc(t0 + 2 * tf_ms)
    sleeps: list[float] = []

    sess = _SequencedSession([
        requests.ConnectionError("DNS ge?ici hata"),
        _FakeResp(503, {"msg": "Service Unavailable"}),
        _FakeResp(429, {"msg": "Too many requests"}, headers={"Retry-After": "7"}),
        _FakeResp(200, [_kline(t0, tf_ms, 3000.0)]),
    ])
    df = fetch_closed_klines_df(
        "ETHUSDT",
        "15m",
        now_utc=now_utc,
        session=sess,  # type: ignore[arg-type]
        max_retries=4,
        backoff_base_seconds=1.0,
        sleep_fn=sleeps.append,
    )
    assert len(df) == 1
    assert sleeps == [1.0, 2.0, 7.0]


def test_faz5c_2_http_451_fails_immediately_without_retry():
    """Senaryo 2: HTTP 451 bolge kisitinda tekrar denenmeden aninda hata verilmeli."""
    sleeps: list[float] = []
    sess = _SequencedSession([_FakeResp(451, {"msg": "Restricted location"})])

    with pytest.raises(RuntimeError, match="HTTP 451"):
        fetch_closed_klines_df(
            "BTCUSDT",
            "15m",
            now_utc=datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc),
            session=sess,  # type: ignore[arg-type]
            max_retries=4,
            sleep_fn=sleeps.append,
        )
    assert len(sess.calls) == 1
    assert sleeps == []


def test_faz5c_3_paginated_backfill_closes_multi_page_outage_gap():
    """Senaryo 3: Uzun kesinti boslugu 2 sayfali startTime backfill ile sifir kopya ve kapanmamis bar filtresiyle kapanmali."""
    tf_ms = TIMEFRAME_MS["15m"]
    t0 = 1_766_000_000_000
    now_utc = ms_to_utc(t0 + 8 * tf_ms + 5000)

    page1 = [_kline(t0 + i * tf_ms, tf_ms, 100.0 + i) for i in range(5)]
    # Son bar (i=8) henuz kapanmamis -> filtrelenmeli
    page2 = [_kline(t0 + i * tf_ms, tf_ms, 100.0 + i) for i in range(5, 9)]

    sess = _SequencedSession([_FakeResp(200, page1), _FakeResp(200, page2)])
    df = fetch_closed_klines_backfill_df(
        "ETHUSDT",
        "15m",
        start_time_ms=t0,
        now_utc=now_utc,
        page_limit=5,
        max_pages=5,
        session=sess,  # type: ignore[arg-type]
        sleep_fn=lambda _: None,
    )
    assert len(sess.calls) == 2
    assert sess.calls[0][1]["startTime"] == t0
    assert sess.calls[1][1]["startTime"] == t0 + 5 * tf_ms
    assert len(df) == 8
    assert int(df["open_time_ms"].iloc[-1]) == t0 + 7 * tf_ms


def test_faz5c_4_sync_all_enabled_triggers_auto_backfill_after_48h_downtime(tmp_path: Path):
    """Senaryo 4: Bot 48 saat kapali kalip acildiginda LiveMarketSyncer 15m icin otomatik gap backfill tetiklemeli."""
    cfg = load_config()
    for k, prof in cfg.assets.assets.items():
        prof.enabled = (k == "ETH")

    db_path = tmp_path / "market_5c.db"
    storage = MarketDataStorage(db_path=db_path)

    tf15 = TIMEFRAME_MS["15m"]
    t_old = 1_766_000_000_000
    # SQLite'a 48 saat (192 bar) onceki son 15m barini yaz
    seed_df = pd.DataFrame([{
        "open_time_ms": t_old,
        "open_time": ms_to_utc(t_old),
        "open": 3000.0, "high": 3010.0, "low": 2990.0, "close": 3005.0, "volume": 50.0,
        "close_time_ms": t_old + tf15 - 1,
    }])
    storage.upsert_ohlcv("ETHUSDT", "15m", seed_df)

    now_utc = ms_to_utc(t_old + 195 * tf15)
    backfill_rows = [_kline(t_old + i * tf15, tf15, 3000.0 + i * 0.1) for i in range(1, 194)]

    # 1d, 4h, 1h normal fetch (bos), 15m -> backfill (startTime == t_old + tf15)
    sess = _SequencedSession([
        _FakeResp(200, []),
        _FakeResp(200, []),
        _FakeResp(200, []),
        _FakeResp(200, backfill_rows),
    ])
    syncer = LiveMarketSyncer(
        config=cfg,
        storage=storage,
        db_path=db_path,
        session=sess,  # type: ignore[arg-type]
        sync_funding=False,
        sleep_fn=lambda _: None,
    )
    counts = syncer.sync_all_enabled(now_utc=now_utc)
    assert counts["ETH"] == 193
    assert any(tag.startswith("ETH:15m") for tag in syncer.last_sync_report.backfilled_timeframes)
    assert sess.calls[3][1]["startTime"] == t_old + tf15
    assert len(storage.load_ohlcv("ETHUSDT", "15m")) == 194


def test_faz5c_5_symbol_isolation_continues_when_one_asset_fails(tmp_path: Path):
    """Senaryo 5: Bir varlikta ag hatasi olsa bile diger varliklar kesintisiz senkronize edilmeli."""
    cfg = load_config()
    for k, prof in cfg.assets.assets.items():
        prof.enabled = k in ("BTC", "ETH")

    db_path = tmp_path / "market_iso.db"
    storage = MarketDataStorage(db_path=db_path)
    tf15 = TIMEFRAME_MS["15m"]
    t0 = 1_766_000_000_000
    now_utc = ms_to_utc(t0 + 2 * tf15)

    # BTC'nin 4 TF'si basarisiz (max_retries=1), ETH'nin 15m'si basarili
    sess = _SequencedSession([
        requests.ConnectionError("BTC 1d down"),
        requests.ConnectionError("BTC 4h down"),
        requests.ConnectionError("BTC 1h down"),
        requests.ConnectionError("BTC 15m down"),
        _FakeResp(200, []),
        _FakeResp(200, []),
        _FakeResp(200, []),
        _FakeResp(200, [_kline(t0, tf15, 3100.0)]),
    ])
    syncer = LiveMarketSyncer(
        config=cfg,
        storage=storage,
        db_path=db_path,
        session=sess,  # type: ignore[arg-type]
        sync_funding=False,
        max_retries=1,
        sleep_fn=lambda _: None,
    )
    counts = syncer.sync_all_enabled(now_utc=now_utc)
    assert counts["BTC"] == 0
    assert counts["ETH"] == 1
    assert len(syncer.last_sync_report.errors) == 4


def test_faz5c_6_incremental_funding_sync_for_btc_4a1_parity(tmp_path: Path):
    """Senaryo 6: 4A-1 BTC MR canli paritesi icin fundingRate artimli olarak cekilip SQLite'a yazilmali."""
    cfg = load_config()
    for k, prof in cfg.assets.assets.items():
        prof.enabled = (k == "BTC")

    db_path = tmp_path / "market_funding.db"
    storage = MarketDataStorage(db_path=db_path)

    step_8h = 8 * 3600 * 1000
    f0 = 1_766_000_000_000
    storage.upsert_funding_rates("BTCUSDT", pd.DataFrame([{
        "funding_time_ms": f0,
        "funding_time": ms_to_utc(f0),
        "funding_rate": 0.0001,
        "mark_price": 90000.0,
    }]))
    now_utc = ms_to_utc(f0 + 3 * step_8h)

    sess = _SequencedSession([
        _FakeResp(200, []),  # 1d
        _FakeResp(200, []),  # 4h
        _FakeResp(200, []),  # 1h
        _FakeResp(200, []),  # 15m
        _FakeResp(200, [
            {"symbol": "BTCUSDT", "fundingTime": f0 + step_8h, "fundingRate": "-0.0012", "markPrice": "89500.0"},
            {"symbol": "BTCUSDT", "fundingTime": f0 + 2 * step_8h, "fundingRate": "-0.0018", "markPrice": "88900.0"},
        ]),
    ])
    syncer = LiveMarketSyncer(
        config=cfg,
        storage=storage,
        db_path=db_path,
        session=sess,  # type: ignore[arg-type]
        sync_funding=True,
        sleep_fn=lambda _: None,
    )
    syncer.sync_all_enabled(now_utc=now_utc)
    assert sess.calls[-1][1]["startTime"] == f0 + 1
    assert syncer.last_sync_report.funding_written_by_asset["BTC"] == 2
    loaded = storage.load_funding_rates("BTCUSDT")
    assert len(loaded) == 3
    assert abs(float(loaded["funding_rate"].iloc[-1]) - (-0.0018)) < 1e-9
