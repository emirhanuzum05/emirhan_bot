"""Kripto ve emtia haberlerini toplayan, eşleştiren ve tekilleştiren haber istemcisi.

Desteklenen kaynaklar (hiçbiri zorunlu değildir; hangisi açıksa onu kullanır):
1. Finnhub API (FINNHUB_API_KEY varsa - genel makro/emtia + kripto)
2. CryptoPanic API (CRYPTOPANIC_API_KEY varsa - kripto)
3. Anahtarsız RSS Yedeği (standart kütüphane xml.etree.ElementTree ile)
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import requests
from loguru import logger

from src.core.time_utils import ensure_utc, utc_now
from src.news.cache import NewsCacheStorage
from src.news.models import NewsArticle, compute_article_id

ASSET_KEYWORDS: dict[str, tuple[str, ...]] = {
    "BTC": ("bitcoin", "btc", "crypto", "sec ", "etf", "fomc", "fed ", "inflation", "cpi"),
    "ETH": ("ethereum", "eth", "ether", "crypto", "etf", "fomc", "fed ", "cpi"),
    "SOL": ("solana", "sol ", "crypto", "fomc", "fed "),
    "GOLD": ("gold", "xau", "bullion", "federal reserve", "fomc", "cpi", "inflation", "treasury", "powell", "rate cut", "rate hike"),
    "BRENT": ("oil", "brent", "wti", "opec", "crude", "petroleum", "eia ", "strait of hormuz", "middle east", "energy"),
}

DEFAULT_RSS_FEEDS: tuple[tuple[str, str], ...] = (
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("YahooFinance", "https://finance.yahoo.com/news/rssindex"),
)


def match_assets_from_text(title: str, summary: str = "") -> tuple[str, ...]:
    """Haber başlığı ve özetindeki anahtar kelimelerden etkilenen bot varlıklarını çıkarır."""
    blob = f" {title} {summary} ".lower()
    matched: list[str] = []
    for asset, keywords in ASSET_KEYWORDS.items():
        if any(kw in blob for kw in keywords):
            matched.append(asset)
    return tuple(matched)


def _parse_rss_xml(
    xml_text: str,
    source_name: str,
    fetched_at_utc: datetime,
) -> list[NewsArticle]:
    """Standart kütüphane ElementTree ile RSS 2.0 / Atom XML metnini ayrıştırır."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    articles: list[NewsArticle] = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        desc = (item.findtext("description") or "").strip()
        pub_raw = (item.findtext("pubDate") or "").strip()

        if not title:
            continue

        published_dt = fetched_at_utc
        if pub_raw:
            try:
                parsed = parsedate_to_datetime(pub_raw)
                published_dt = (
                    parsed.replace(tzinfo=timezone.utc)
                    if parsed.tzinfo is None
                    else parsed.astimezone(timezone.utc)
                )
            except (TypeError, ValueError):
                published_dt = fetched_at_utc

        # Gelecek tarihli hatalı RSS damgalarını şu anki zamana sabitle (look-ahead koruması)
        if published_dt > fetched_at_utc:
            published_dt = fetched_at_utc

        matched = match_assets_from_text(title, desc)
        if not matched:
            continue

        articles.append(
            NewsArticle(
                article_id=compute_article_id(title, link),
                title=title,
                summary=desc[:500],
                source=source_name,
                url=link,
                published_at_utc=published_dt,
                fetched_at_utc=fetched_at_utc,
                matched_assets=matched,
            )
        )

    return articles


class NewsFetcher:
    """Çoklu haber kaynağından veri toplayıp SQLite önbelleğine yazan sınıf."""

    def __init__(
        self,
        cache: NewsCacheStorage,
        finnhub_api_key: str | None = None,
        cryptopanic_api_key: str | None = None,
        enable_rss_fallback: bool = True,
        timeout_seconds: float = 10.0,
        session: requests.Session | None = None,
    ) -> None:
        self.cache = cache
        self.finnhub_api_key = finnhub_api_key.strip() if finnhub_api_key else None
        self.cryptopanic_api_key = (
            cryptopanic_api_key.strip() if cryptopanic_api_key else None
        )
        self.enable_rss_fallback = enable_rss_fallback
        self.timeout_seconds = timeout_seconds
        self._session = session or requests.Session()

    def _fetch_finnhub(self, now_utc: datetime) -> list[NewsArticle]:
        """Finnhub genel ve kripto haberlerini çeker (anahtar header ile gönderilir)."""
        if not self.finnhub_api_key:
            return []

        articles: list[NewsArticle] = []
        for category in ("general", "crypto"):
            try:
                resp = self._session.get(
                    "https://finnhub.io/api/v1/news",
                    params={"category": category},
                    headers={"X-Finnhub-Token": self.finnhub_api_key},
                    timeout=self.timeout_seconds,
                )
                if resp.status_code != 200:
                    logger.warning("Finnhub ({}) HTTP {} döndü.", category, resp.status_code)
                    continue
                items: Any = resp.json()
            except (requests.RequestException, ValueError) as exc:
                logger.warning("Finnhub ({}) haber hatası: {}", category, exc)
                continue

            if not isinstance(items, list):
                continue

            for item in items[:40]:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("headline", "")).strip()
                summary = str(item.get("summary", "")).strip()
                url = str(item.get("url", "")).strip()
                ts_sec = item.get("datetime")
                if not title:
                    continue

                pub_dt = (
                    datetime.fromtimestamp(int(ts_sec), tz=timezone.utc)
                    if isinstance(ts_sec, (int, float)) and ts_sec > 0
                    else now_utc
                )
                if pub_dt > now_utc:
                    pub_dt = now_utc

                matched = match_assets_from_text(title, summary)
                if not matched:
                    continue

                articles.append(
                    NewsArticle(
                        article_id=compute_article_id(title, url),
                        title=title,
                        summary=summary[:500],
                        source=f"Finnhub:{item.get('source', category)}",
                        url=url,
                        published_at_utc=pub_dt,
                        fetched_at_utc=now_utc,
                        matched_assets=matched,
                    )
                )

        return articles

    def _fetch_cryptopanic(self, now_utc: datetime) -> list[NewsArticle]:
        """CryptoPanic API'den kripto haberlerini çeker."""
        if not self.cryptopanic_api_key:
            return []

        try:
            resp = self._session.get(
                "https://cryptopanic.com/api/free/v1/posts/",
                params={
                    "auth_token": self.cryptopanic_api_key,
                    "currencies": "BTC,ETH,SOL",
                    "public": "true",
                },
                timeout=self.timeout_seconds,
            )
            if resp.status_code != 200:
                logger.warning("CryptoPanic HTTP {} döndü.", resp.status_code)
                return []
            payload: Any = resp.json()
        except (requests.RequestException, ValueError) as exc:
            logger.warning("CryptoPanic haber hatası: {}", exc)
            return []

        results = payload.get("results", []) if isinstance(payload, dict) else []
        articles: list[NewsArticle] = []

        for item in results[:30]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title", "")).strip()
            url = str(item.get("url", "")).strip()
            pub_raw = str(item.get("published_at", "")).strip()
            if not title:
                continue

            try:
                pub_dt = datetime.fromisoformat(pub_raw.replace("Z", "+00:00")).astimezone(
                    timezone.utc
                )
            except ValueError:
                pub_dt = now_utc

            if pub_dt > now_utc:
                pub_dt = now_utc

            matched = match_assets_from_text(title, "") or ("BTC", "ETH", "SOL")
            articles.append(
                NewsArticle(
                    article_id=compute_article_id(title, url),
                    title=title,
                    summary="",
                    source="CryptoPanic",
                    url=url,
                    published_at_utc=pub_dt,
                    fetched_at_utc=now_utc,
                    matched_assets=matched,
                )
            )

        return articles

    def _fetch_rss_feeds(self, now_utc: datetime) -> list[NewsArticle]:
        """Anahtarsız ücretsiz RSS beslemelerinden haber çeker."""
        if not self.enable_rss_fallback:
            return []

        articles: list[NewsArticle] = []
        for source_name, feed_url in DEFAULT_RSS_FEEDS:
            try:
                resp = self._session.get(
                    feed_url,
                    headers={"User-Agent": "QuantSignalBot/1.0"},
                    timeout=self.timeout_seconds,
                )
                if resp.status_code != 200:
                    continue
                articles.extend(_parse_rss_xml(resp.text, source_name, now_utc))
            except requests.RequestException as exc:
                logger.debug("RSS beslemesi atlandı ({}): {}", source_name, exc)

        return articles

    def refresh_news(self, now_utc: datetime | None = None) -> int:
        """Tüm aktif kaynaklardan haberleri çeker, tekilleştirir ve SQLite önbelleğine yazar."""
        ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
        collected: list[NewsArticle] = []

        collected.extend(self._fetch_finnhub(ref_utc))
        collected.extend(self._fetch_cryptopanic(ref_utc))

        # API anahtarları yoksa veya hiç haber dönmediyse RSS yedeğini çalıştır
        if not collected and self.enable_rss_fallback:
            collected.extend(self._fetch_rss_feeds(ref_utc))

        return self.cache.save_articles(collected)