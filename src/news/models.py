"""Haber makalesi, Gemini sentiment özeti ve veto kararı veri modelleri."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

SentimentLabel = Literal["BULLISH", "BEARISH", "NEUTRAL", "HIGH_RISK_SHOCK"]


def compute_article_id(title: str, url: str) -> str:
    """Başlık ve URL üzerinden deterministik, tekil makale kimliği (SHA-256) üretir."""
    normalized = f"{title.strip().lower()}|{url.strip().lower()}"
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]


@dataclass(frozen=True)
class NewsArticle:
    """Tekilleştirilmiş, zaman damgalı (UTC) haber kaydı."""

    article_id: str
    title: str
    summary: str
    source: str
    url: str
    published_at_utc: datetime
    fetched_at_utc: datetime
    matched_assets: tuple[str, ...] = ()


@dataclass(frozen=True)
class GeminiSentimentAssessment:
    """Gemini API'nin bir varlığın son haberleri için ürettiği yapısal özet ve veto değerlendirmesi.

    Not: Bu çıktı ASLA fiyat tahmini değildir; yalnızca haber özeti ve risk vetosu içindir.
    """

    asset: str
    sentiment: SentimentLabel
    confidence: float
    veto_trade: bool
    veto_reason: str
    summary_tr: str
    analyzed_headlines_count: int
    evaluated_at_utc: datetime
    from_cache: bool = False
    warnings: list[str] = field(default_factory=list)