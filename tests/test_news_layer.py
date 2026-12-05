# """Faz 7 Ekonomik Takvim, Haber Önbelleği ve Gemini Sentiment/Veto birim testleri."""

# from __future__ import annotations

# from datetime import datetime, timedelta, timezone
# from pathlib import Path
# from typing import Any

# import pytest

# from src.core.config import load_config
# from src.news.cache import NewsCacheStorage
# from src.news.calendar import (
#     EconomicCalendarProvider,
#     generate_weekly_eia_events,
#     load_manual_macro_events,
# )
# from src.news.models import NewsArticle, compute_article_id
# from src.news.news_fetcher import NewsFetcher, match_assets_from_text
# from src.news.sentiment_gemini import GeminiNewsAnalyzer, build_external_veto_reasons
# from src.risk.news_lock import check_news_lock
# from src.strategy.models import SignalDirection

# PROJECT_ROOT = Path(__file__).resolve().parents[1]


# class FakeHTTPResponse:
#     def __init__(self, status_code: int, payload: Any = None, text: str = "") -> None:
#         self.status_code = status_code
#         self._payload = payload
#         self.text = text

#     def json(self) -> Any:
#         return self._payload


# class FakeHTTPSession:
#     def __init__(self, responses: list[FakeHTTPResponse]) -> None:
#         self.responses = list(responses)
#         self.calls: list[dict[str, Any]] = []

#     def get(self, url: str, **kwargs: Any) -> FakeHTTPResponse:
#         self.calls.append({"method": "GET", "url": url, **kwargs})
#         return self.responses.pop(0)

#     def post(self, url: str, **kwargs: Any) -> FakeHTTPResponse:
#         self.calls.append({"method": "POST", "url": url, **kwargs})
#         return self.responses.pop(0)


# def test_eia_schedule_handles_ny_dst_and_locks_brent_only() -> None:
#     """EIA petrol stok takvimi Çarşamba 10:30 NY saatini doğru hesaplayıp Brent'i kilitlemelidir."""
#     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)

#     # Kış saati (EST = UTC-5): 2 Aralık 2026 Çarşamba 10:30 NY = 15:30 UTC
#     wed_winter = datetime(2026, 12, 2, 15, 15, tzinfo=timezone.utc)
#     events = generate_weekly_eia_events(wed_winter, weeks_ahead=1)

#     brent_clear, brent_reasons = check_news_lock(
#         asset="BRENT",
#         profile=cfg.assets.assets["BRENT"],
#         now_utc=wed_winter,
#         events=events,
#         minutes_before=30,
#         minutes_after=30,
#     )
#     btc_clear, _ = check_news_lock(
#         asset="BTC",
#         profile=cfg.assets.assets["BTC"],
#         now_utc=wed_winter,
#         events=events,
#         minutes_before=30,
#         minutes_after=30,
#     )

#     assert brent_clear is False
#     assert any("EIA_CRUDE" in r for r in brent_reasons)
#     assert btc_clear is True


# def test_calendar_provider_merges_public_feed_and_manual_json(tmp_path: Path) -> None:
#     """Ücretsiz takvim JSON beslemesi ve manuel JSON dosyasının birleştiğini doğrular."""
#     manual_file = tmp_path / "macro_events.json"
#     manual_file.write_text(
#         '[{"event_type": "OPEC", "title": "OPEC+ Bakanlar Toplantısı", '
#         '"event_time_utc": "2026-12-03T13:00:00+00:00", "impact": "HIGH"}]',
#         encoding="utf-8",
#     )

#     fake_feed = [
#         {
#             "title": "FOMC Statement",
#             "country": "USD",
#             "date": "2026-12-02T19:00:00+00:00",
#             "impact": "High",
#         },
#         {
#             "title": "Low Impact Speech",
#             "country": "USD",
#             "date": "2026-12-02T14:00:00+00:00",
#             "impact": "Low",
#         },
#     ]
#     session = FakeHTTPSession([FakeHTTPResponse(200, payload=fake_feed)])
#     provider = EconomicCalendarProvider(
#         enable_auto_eia=False,
#         enable_public_feed=True,
#         manual_events_path=manual_file,
#         session=session,  # type: ignore[arg-type]
#     )

#     now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
#     events = provider.get_upcoming_and_recent_events(now_utc=now)
#     types = {e.event_type for e in events}

#     assert types == {"FOMC", "OPEC"}
#     assert len(load_manual_macro_events(manual_file)) == 1


# def test_news_fetcher_deduplicates_and_prevents_future_leak(tmp_path: Path) -> None:
#     """Aynı haber tekrar kaydedilmemeli ve gelecek tarihli haberler aramada sızmamalıdır."""
#     cache = NewsCacheStorage(db_path=tmp_path / "news.db")
#     now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)

#     rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
#     <rss><channel>
#       <item>
#         <title>OPEC announces surprise oil production cut</title>
#         <link>https://example.com/oil-1</link>
#         <description>Brent crude jumps on OPEC news.</description>
#         <pubDate>Wed, 02 Dec 2026 11:30:00 GMT</pubDate>
#       </item>
#       <item>
#         <title>OPEC announces surprise oil production cut</title>
#         <link>https://example.com/oil-1</link>
#         <description>Duplicate item.</description>
#         <pubDate>Wed, 02 Dec 2026 11:30:00 GMT</pubDate>
#       </item>
#     </channel></rss>
#     """
#     session = FakeHTTPSession([FakeHTTPResponse(200, text=rss_xml)])
#     fetcher = NewsFetcher(
#         cache=cache,
#         finnhub_api_key=None,
#         cryptopanic_api_key=None,
#         enable_rss_fallback=True,
#         session=session,  # type: ignore[arg-type]
#     )

#     inserted = fetcher.refresh_news(now_utc=now)
#     assert inserted == 1

#     # Gelecek saatte (13:00 UTC) manuel eklenen bir haber 12:00 UTC sorgusunda görünmemeli
#     future_art = NewsArticle(
#         article_id=compute_article_id("Future Gold Spike", "https://example.com/future"),
#         title="Future Gold Spike",
#         summary="Gold rallies",
#         source="Test",
#         url="https://example.com/future",
#         published_at_utc=now + timedelta(hours=1),
#         fetched_at_utc=now + timedelta(hours=1),
#         matched_assets=("GOLD",),
#     )
#     cache.save_articles([future_art])

#     assert len(cache.get_recent_articles("BRENT", now_utc=now, lookback_hours=6)) == 1
#     assert len(cache.get_recent_articles("GOLD", now_utc=now, lookback_hours=6)) == 0
#     assert "BRENT" in match_assets_from_text("Brent crude surges after OPEC meeting")


# def test_gemini_analyzer_triggers_veto_and_uses_cache(tmp_path: Path) -> None:
#     """Gemini yüksek riskli şok döndürdüğünde veto tetiklenmeli ve ikinci çağrıda önbellekten gelmelidir."""
#     cache = NewsCacheStorage(db_path=tmp_path / "gemini_cache.db")
#     now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
#     article = NewsArticle(
#         article_id=compute_article_id("Emergency Fed Rate Hike", "https://example.com/fed"),
#         title="Emergency Fed Rate Hike",
#         summary="Unexpected inter-meeting rate move",
#         source="TestWire",
#         url="https://example.com/fed",
#         published_at_utc=now - timedelta(minutes=10),
#         fetched_at_utc=now,
#         matched_assets=("GOLD", "BTC"),
#     )

#     gemini_payload = {
#         "candidates": [
#             {
#                 "content": {
#                     "parts": [
#                         {
#                             "text": (
#                                 '{"sentiment": "HIGH_RISK_SHOCK", "confidence": 0.92, '
#                                 '"veto_trade": true, "veto_reason": "Olağanüstü FED faiz şoku", '
#                                 '"summary_tr": "FED olağanüstü toplantı ile faiz artırdı."}'
#                             )
#                         }
#                     ]
#                 }
#             }
#         ]
#     }
#     session = FakeHTTPSession([FakeHTTPResponse(200, payload=gemini_payload)])
#     analyzer = GeminiNewsAnalyzer(
#         api_key="fake_gemini_key_123",
#         cache=cache,
#         veto_confidence_threshold=0.75,
#         session=session,  # type: ignore[arg-type]
#     )

#     res1 = analyzer.analyze_asset_news("GOLD", [article], now_utc=now)
#     assert res1.veto_trade is True
#     assert res1.sentiment == "HIGH_RISK_SHOCK"
#     assert res1.from_cache is False
#     assert len(session.calls) == 1
#     # API anahtarı URL'de değil header'da gönderilmeli
#     assert "fake_gemini_key_123" not in session.calls[0]["url"]
#     assert session.calls[0]["headers"]["x-goog-api-key"] == "fake_gemini_key_123"

#     veto_list = build_external_veto_reasons(res1, candidate_direction=SignalDirection.LONG)
#     assert len(veto_list) == 1
#     assert "Gemini Haber Vetosu" in veto_list[0]

#     # İkinci çağrı önbellekten gelmeli (yeni HTTP isteği atılmamalı)
#     res2 = analyzer.analyze_asset_news("GOLD", [article], now_utc=now + timedelta(minutes=5))
#     assert res2.from_cache is True
#     assert res2.veto_trade is True
#     assert len(session.calls) == 1


# def test_gemini_analyzer_graceful_fallback_without_api_key(tmp_path: Path) -> None:
#     """GEMINI_API_KEY boşken sistem çökmeden veto_trade=False dönmelidir."""
#     cache = NewsCacheStorage(db_path=tmp_path / "no_key.db")
#     now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
#     article = NewsArticle(
#         article_id="art_1",
#         title="Bitcoin holds steady",
#         summary="",
#         source="RSS",
#         url="https://example.com/1",
#         published_at_utc=now,
#         fetched_at_utc=now,
#         matched_assets=("BTC",),
#     )

#     analyzer = GeminiNewsAnalyzer(api_key=None, cache=cache)
#     res = analyzer.analyze_asset_news("BTC", [article], now_utc=now)

#     assert res.veto_trade is False
#     assert res.sentiment == "NEUTRAL"
#     assert len(res.warnings) > 0








"""Faz 7 Ekonomik Takvim, Haber Önbelleği ve Gemini Sentiment/Veto birim testleri."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.core.config import load_config
from src.news.cache import NewsCacheStorage
from src.news.calendar import (
    EconomicCalendarProvider,
    generate_weekly_eia_events,
    load_manual_macro_events,
)
from src.news.models import NewsArticle, compute_article_id
from src.news.news_fetcher import NewsFetcher, match_assets_from_text
from src.news.sentiment_gemini import GeminiNewsAnalyzer, build_external_veto_reasons
from src.risk.news_lock import check_news_lock
from src.strategy.models import SignalDirection

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class FakeHTTPResponse:
    def __init__(self, status_code: int, payload: Any = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self) -> Any:
        return self._payload


class FakeHTTPSession:
    def __init__(self, responses: list[FakeHTTPResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, **kwargs: Any) -> FakeHTTPResponse:
        self.calls.append({"method": "GET", "url": url, **kwargs})
        return self.responses.pop(0)

    def post(self, url: str, **kwargs: Any) -> FakeHTTPResponse:
        self.calls.append({"method": "POST", "url": url, **kwargs})
        return self.responses.pop(0)


def test_eia_schedule_handles_ny_dst_and_locks_brent_only() -> None:
    """EIA petrol stok takvimi Çarşamba 10:30 NY saatini doğru hesaplayıp Brent'i kilitlemelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)

    # Kış saati (EST = UTC-5): 2 Aralık 2026 Çarşamba 10:30 NY = 15:30 UTC
    wed_winter = datetime(2026, 12, 2, 15, 15, tzinfo=timezone.utc)
    events = generate_weekly_eia_events(wed_winter, weeks_ahead=1)

    brent_clear, brent_reasons = check_news_lock(
        asset="BRENT",
        profile=cfg.assets.assets["BRENT"],
        now_utc=wed_winter,
        events=events,
        minutes_before=30,
        minutes_after=30,
    )
    btc_clear, _ = check_news_lock(
        asset="BTC",
        profile=cfg.assets.assets["BTC"],
        now_utc=wed_winter,
        events=events,
        minutes_before=30,
        minutes_after=30,
    )

    assert brent_clear is False
    assert any("EIA_CRUDE" in r for r in brent_reasons)
    assert btc_clear is True


def test_calendar_provider_merges_public_feed_and_manual_json(tmp_path: Path) -> None:
    """Ücretsiz takvim JSON beslemesi ve manuel JSON dosyasının birleştiğini doğrular."""
    manual_file = tmp_path / "macro_events.json"
    manual_file.write_text(
        '[{"event_type": "OPEC", "title": "OPEC+ Bakanlar Toplantısı", '
        '"event_time_utc": "2026-12-03T13:00:00+00:00", "impact": "HIGH"}]',
        encoding="utf-8",
    )

    fake_feed = [
        {
            "title": "FOMC Statement",
            "country": "USD",
            "date": "2026-12-02T19:00:00+00:00",
            "impact": "High",
        },
        {
            "title": "Low Impact Speech",
            "country": "USD",
            "date": "2026-12-02T14:00:00+00:00",
            "impact": "Low",
        },
    ]
    session = FakeHTTPSession([FakeHTTPResponse(200, payload=fake_feed)])
    provider = EconomicCalendarProvider(
        enable_auto_eia=False,
        enable_public_feed=True,
        manual_events_path=manual_file,
        session=session,  # type: ignore[arg-type]
    )

    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    events = provider.get_upcoming_and_recent_events(now_utc=now)
    types = {e.event_type for e in events}

    assert types == {"FOMC", "OPEC"}
    assert len(load_manual_macro_events(manual_file)) == 1


def test_news_fetcher_deduplicates_and_prevents_future_leak(tmp_path: Path) -> None:
    """Aynı haber tekrar kaydedilmemeli ve gelecek tarihli haberler aramada sızmamalıdır."""
    cache = NewsCacheStorage(db_path=tmp_path / "news.db")
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)

    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss><channel>
      <item>
        <title>OPEC announces surprise oil production cut</title>
        <link>https://example.com/oil-1</link>
        <description>Brent crude jumps on OPEC news.</description>
        <pubDate>Wed, 02 Dec 2026 11:30:00 GMT</pubDate>
      </item>
      <item>
        <title>OPEC announces surprise oil production cut</title>
        <link>https://example.com/oil-1</link>
        <description>Duplicate item.</description>
        <pubDate>Wed, 02 Dec 2026 11:30:00 GMT</pubDate>
      </item>
    </channel></rss>
    """
    empty_rss = """<?xml version="1.0" encoding="UTF-8"?><rss><channel></channel></rss>"""

    # DEFAULT_RSS_FEEDS 2 kaynak içerdiği için 2 sahte yanıt veriyoruz
    session = FakeHTTPSession(
        [
            FakeHTTPResponse(200, text=rss_xml),
            FakeHTTPResponse(200, text=empty_rss),
        ]
    )
    fetcher = NewsFetcher(
        cache=cache,
        finnhub_api_key=None,
        cryptopanic_api_key=None,
        enable_rss_fallback=True,
        session=session,  # type: ignore[arg-type]
    )

    inserted = fetcher.refresh_news(now_utc=now)
    assert inserted == 1

    # Gelecek saatte (13:00 UTC) manuel eklenen bir haber 12:00 UTC sorgusunda görünmemeli
    future_art = NewsArticle(
        article_id=compute_article_id("Future Gold Spike", "https://example.com/future"),
        title="Future Gold Spike",
        summary="Gold rallies",
        source="Test",
        url="https://example.com/future",
        published_at_utc=now + timedelta(hours=1),
        fetched_at_utc=now + timedelta(hours=1),
        matched_assets=("GOLD",),
    )
    cache.save_articles([future_art])

    assert len(cache.get_recent_articles("BRENT", now_utc=now, lookback_hours=6)) == 1
    assert len(cache.get_recent_articles("GOLD", now_utc=now, lookback_hours=6)) == 0
    assert "BRENT" in match_assets_from_text("Brent crude surges after OPEC meeting")


def test_gemini_analyzer_triggers_veto_and_uses_cache(tmp_path: Path) -> None:
    """Gemini yüksek riskli şok döndürdüğünde veto tetiklenmeli ve ikinci çağrıda önbellekten gelmelidir."""
    cache = NewsCacheStorage(db_path=tmp_path / "gemini_cache.db")
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    article = NewsArticle(
        article_id=compute_article_id("Emergency Fed Rate Hike", "https://example.com/fed"),
        title="Emergency Fed Rate Hike",
        summary="Unexpected inter-meeting rate move",
        source="TestWire",
        url="https://example.com/fed",
        published_at_utc=now - timedelta(minutes=10),
        fetched_at_utc=now,
        matched_assets=("GOLD", "BTC"),
    )

    gemini_payload = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": (
                                '{"sentiment": "HIGH_RISK_SHOCK", "confidence": 0.92, '
                                '"veto_trade": true, "veto_reason": "Olağanüstü FED faiz şoku", '
                                '"summary_tr": "FED olağanüstü toplantı ile faiz artırdı."}'
                            )
                        }
                    ]
                }
            }
        ]
    }
    session = FakeHTTPSession([FakeHTTPResponse(200, payload=gemini_payload)])
    analyzer = GeminiNewsAnalyzer(
        api_key="fake_gemini_key_123",
        cache=cache,
        veto_confidence_threshold=0.75,
        session=session,  # type: ignore[arg-type]
    )

    res1 = analyzer.analyze_asset_news("GOLD", [article], now_utc=now)
    assert res1.veto_trade is True
    assert res1.sentiment == "HIGH_RISK_SHOCK"
    assert res1.from_cache is False
    assert len(session.calls) == 1
    # API anahtarı URL'de değil header'da gönderilmeli
    assert "fake_gemini_key_123" not in session.calls[0]["url"]
    assert session.calls[0]["headers"]["x-goog-api-key"] == "fake_gemini_key_123"

    veto_list = build_external_veto_reasons(res1, candidate_direction=SignalDirection.LONG)
    assert len(veto_list) == 1
    assert "Gemini Haber Vetosu" in veto_list[0]

    # İkinci çağrı önbellekten gelmeli (yeni HTTP isteği atılmamalı)
    res2 = analyzer.analyze_asset_news("GOLD", [article], now_utc=now + timedelta(minutes=5))
    assert res2.from_cache is True
    assert res2.veto_trade is True
    assert len(session.calls) == 1


def test_gemini_analyzer_graceful_fallback_without_api_key(tmp_path: Path) -> None:
    """GEMINI_API_KEY boşken sistem çökmeden veto_trade=False dönmelidir."""
    cache = NewsCacheStorage(db_path=tmp_path / "no_key.db")
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    article = NewsArticle(
        article_id="art_1",
        title="Bitcoin holds steady",
        summary="",
        source="RSS",
        url="https://example.com/1",
        published_at_utc=now,
        fetched_at_utc=now,
        matched_assets=("BTC",),
    )

    analyzer = GeminiNewsAnalyzer(api_key=None, cache=cache)
    res = analyzer.analyze_asset_news("BTC", [article], now_utc=now)

    assert res.veto_trade is False
    assert res.sentiment == "NEUTRAL"
    assert len(res.warnings) > 0