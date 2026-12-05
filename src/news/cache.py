"""Haber makaleleri ve Gemini analiz sonuçları için SQLite önbellek ve tekilleştirme modülü.

Neden önbellek kullanıyoruz?
1. Aynı haber başlığı farklı kaynaklardan veya 15 dakikalık döngülerde tekrar geldiğinde
   tekrarları ayıklar.
2. Aynı haber kümesi için Gemini API'ye gereksiz yere tekrar tekrar istek atıp
   ücretsiz kotayı tüketmeyi engeller.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from src.core.time_utils import ensure_utc, ms_to_utc, utc_now, utc_to_ms
from src.news.models import GeminiSentimentAssessment, NewsArticle


class NewsCacheStorage:
    """Haberleri ve Gemini sentiment özetlerini SQLite içinde saklar."""

    def __init__(self, db_path: Path | str = Path("data/news_cache.db")) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS articles (
                    article_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    source TEXT NOT NULL,
                    url TEXT NOT NULL,
                    published_at_ms INTEGER NOT NULL,
                    fetched_at_ms INTEGER NOT NULL,
                    matched_assets_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_articles_published
                ON articles (published_at_ms DESC)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sentiment_cache (
                    cache_key TEXT PRIMARY KEY,
                    asset TEXT NOT NULL,
                    sentiment TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    veto_trade INTEGER NOT NULL,
                    veto_reason TEXT NOT NULL,
                    summary_tr TEXT NOT NULL,
                    analyzed_headlines_count INTEGER NOT NULL,
                    evaluated_at_ms INTEGER NOT NULL
                )
                """
            )

    def save_articles(self, articles: list[NewsArticle]) -> int:
        """Yeni haberleri ekler; daha önce kaydedilmiş article_id'leri tekrar yazmaz."""
        if not articles:
            return 0

        records = [
            (
                art.article_id,
                art.title,
                art.summary,
                art.source,
                art.url,
                utc_to_ms(art.published_at_utc),
                utc_to_ms(art.fetched_at_utc),
                json.dumps(list(art.matched_assets)),
            )
            for art in articles
        ]

        with self._connection() as conn:
            before = conn.total_changes
            conn.executemany(
                """
                INSERT OR IGNORE INTO articles (
                    article_id, title, summary, source, url,
                    published_at_ms, fetched_at_ms, matched_assets_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                records,
            )
            inserted = conn.total_changes - before

        return inserted

    def get_recent_articles(
        self,
        asset: str,
        now_utc: datetime | None = None,
        lookback_hours: int = 12,
        limit: int = 15,
    ) -> list[NewsArticle]:
        """Belirli bir varlıkla eşleşen ve look-ahead bias içermeyen (published <= now) haberleri getirir."""
        ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
        min_ms = utc_to_ms(ref_utc - timedelta(hours=max(1, lookback_hours)))
        max_ms = utc_to_ms(ref_utc)
        target_asset = asset.upper()

        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT article_id, title, summary, source, url,
                       published_at_ms, fetched_at_ms, matched_assets_json
                FROM articles
                WHERE published_at_ms >= ? AND published_at_ms <= ?
                ORDER BY published_at_ms DESC
                """,
                (min_ms, max_ms),
            ).fetchall()

        matched: list[NewsArticle] = []
        for row in rows:
            assets_list = [str(a).upper() for a in json.loads(row[7])]
            if target_asset not in assets_list and "ALL" not in assets_list:
                continue
            matched.append(
                NewsArticle(
                    article_id=row[0],
                    title=row[1],
                    summary=row[2],
                    source=row[3],
                    url=row[4],
                    published_at_utc=ms_to_utc(int(row[5])),
                    fetched_at_utc=ms_to_utc(int(row[6])),
                    matched_assets=tuple(assets_list),
                )
            )
            if len(matched) >= limit:
                break

        return matched

    def get_cached_sentiment(
        self,
        cache_key: str,
        ttl_minutes: int,
        now_utc: datetime | None = None,
    ) -> GeminiSentimentAssessment | None:
        """Süresi dolmamış önbellek Gemini değerlendirmesi varsa döndürür."""
        ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
        min_valid_ms = utc_to_ms(ref_utc - timedelta(minutes=max(1, ttl_minutes)))

        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT asset, sentiment, confidence, veto_trade, veto_reason,
                       summary_tr, analyzed_headlines_count, evaluated_at_ms
                FROM sentiment_cache
                WHERE cache_key = ? AND evaluated_at_ms >= ?
                """,
                (cache_key, min_valid_ms),
            ).fetchone()

        if row is None:
            return None

        return GeminiSentimentAssessment(
            asset=row[0],
            sentiment=row[1],  # type: ignore[arg-type]
            confidence=float(row[2]),
            veto_trade=bool(row[3]),
            veto_reason=row[4],
            summary_tr=row[5],
            analyzed_headlines_count=int(row[6]),
            evaluated_at_utc=ms_to_utc(int(row[7])),
            from_cache=True,
        )

    def save_sentiment(self, cache_key: str, assessment: GeminiSentimentAssessment) -> None:
        """Gemini değerlendirmesini önbelleğe yazar."""
        with self._connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO sentiment_cache (
                    cache_key, asset, sentiment, confidence, veto_trade,
                    veto_reason, summary_tr, analyzed_headlines_count, evaluated_at_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cache_key,
                    assessment.asset,
                    assessment.sentiment,
                    assessment.confidence,
                    int(assessment.veto_trade),
                    assessment.veto_reason,
                    assessment.summary_tr,
                    assessment.analyzed_headlines_count,
                    utc_to_ms(assessment.evaluated_at_utc),
                ),
            )