"""Gemini API tabanlı haber özeti, sentiment sınıflandırması ve VETO filtresi.

Mimari kural:
- Gemini'ye ASLA fiyat tahmini yaptırılmaz ("BTC yükselir mi?" sorulmaz).
- Yalnızca son haber başlıkları özetlenir ve olağandışı bir şok/kriz varsa
  "işlem açma (veto_trade=True)" filtresi olarak kullanılır.
- API anahtarı x-goog-api-key HTTP başlığında gönderilir (URL'de geçmez).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

import requests
from loguru import logger

from src.core.time_utils import ensure_utc, utc_now
from src.news.cache import NewsCacheStorage
from src.news.models import GeminiSentimentAssessment, NewsArticle, SentimentLabel
from src.strategy.models import SignalDirection

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


def _build_cache_key(asset: str, articles: list[NewsArticle]) -> str:
    """Varlık ve haber kimliklerinden deterministik önbellek anahtarı üretir."""
    ids_joined = ",".join(sorted(a.article_id for a in articles))
    digest = hashlib.sha256(f"{asset.upper()}|{ids_joined}".encode("utf-8")).hexdigest()[:24]
    return f"{asset.upper()}_{digest}"


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Gemini metin yanıtından temiz JSON sözlüğü ayrıştırır."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = [line for line in cleaned.splitlines() if not line.strip().startswith("```")]
        cleaned = "\n".join(lines).strip()
    return json.loads(cleaned)


class GeminiNewsAnalyzer:
    """Haber başlıklarını Gemini REST API ile özetleyen ve veto kararı üreten sınıf."""

    def __init__(
        self,
        api_key: str | None,
        cache: NewsCacheStorage,
        model_name: str = "gemini-2.5-flash",
        cache_ttl_minutes: int = 20,
        veto_confidence_threshold: float = 0.75,
        timeout_seconds: float = 15.0,
        session: requests.Session | None = None,
    ) -> None:
        self.api_key = api_key.strip() if api_key else None
        self.cache = cache
        self.model_name = model_name
        self.cache_ttl_minutes = cache_ttl_minutes
        self.veto_confidence_threshold = veto_confidence_threshold
        self.timeout_seconds = timeout_seconds
        self._session = session or requests.Session()

    def analyze_asset_news(
        self,
        asset: str,
        articles: list[NewsArticle],
        now_utc: datetime | None = None,
    ) -> GeminiSentimentAssessment:
        """Verilen varlığın son haberlerini analiz eder; anahtar yoksa güvenli nötr döner."""
        ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
        asset_upper = asset.upper()

        if not articles:
            return GeminiSentimentAssessment(
                asset=asset_upper,
                sentiment="NEUTRAL",
                confidence=0.0,
                veto_trade=False,
                veto_reason="",
                summary_tr="Son saatlerde bu varlıkla eşleşen önemli haber bulunamadı.",
                analyzed_headlines_count=0,
                evaluated_at_utc=ref_utc,
            )

        cache_key = _build_cache_key(asset_upper, articles)
        cached = self.cache.get_cached_sentiment(
            cache_key=cache_key,
            ttl_minutes=self.cache_ttl_minutes,
            now_utc=ref_utc,
        )
        if cached is not None:
            return cached

        if not self.api_key:
            return GeminiSentimentAssessment(
                asset=asset_upper,
                sentiment="NEUTRAL",
                confidence=0.0,
                veto_trade=False,
                veto_reason="",
                summary_tr="GEMINI_API_KEY tanımlı olmadığı için haber sentiment analizi atlandı.",
                analyzed_headlines_count=len(articles),
                evaluated_at_utc=ref_utc,
                warnings=["GEMINI_API_KEY eksik -> haber vetosu devre dışı (teknik kurallar aktif)."],
            )

        headlines_block = "\n".join(
            f"- [{art.published_at_utc.strftime('%H:%M UTC')}] ({art.source}) {art.title}"
            for art in articles[:12]
        )

        system_instruction = (
            "Sen kurumsal bir risk masası haber analistisin. Görevin YALNIZCA verilen "
            "haber başlıklarını özetlemek ve olağandışı bir makro/jeopolitik/borsa krizi "
            "varsa yeni işlem açmayı veto etmektir. ASLA fiyat tahmini yapma. "
            "Sadece geçerli JSON döndür."
        )
        user_prompt = (
            f"Varlık: {asset_upper}\n"
            f"Son Haber Başlıkları:\n{headlines_block}\n\n"
            "Şu JSON şemasıyla yanıt ver:\n"
            "{\n"
            '  "sentiment": "BULLISH" | "BEARISH" | "NEUTRAL" | "HIGH_RISK_SHOCK",\n'
            '  "confidence": 0.0 ile 1.0 arası sayı,\n'
            '  "veto_trade": true veya false (sadece olağandışı şok/kriz varsa true),\n'
            '  "veto_reason": "veto_trade true ise kısa Türkçe sebep, yoksa boş metin",\n'
            '  "summary_tr": "haberlerin 1-2 cümlelik net Türkçe özeti"\n'
            "}"
        )

        url = f"{GEMINI_API_BASE}/{self.model_name}:generateContent"
        payload = {
            "systemInstruction": {"parts": [{"text": system_instruction}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }

        try:
            resp = self._session.post(
                url,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": self.api_key,
                },
                json=payload,
                timeout=self.timeout_seconds,
            )
            if resp.status_code != 200:
                logger.warning(
                    "Gemini API HTTP {} döndü ({}); teknik kurallarla devam ediliyor.",
                    resp.status_code,
                    asset_upper,
                )
                return GeminiSentimentAssessment(
                    asset=asset_upper,
                    sentiment="NEUTRAL",
                    confidence=0.0,
                    veto_trade=False,
                    veto_reason="",
                    summary_tr="Gemini API geçici yanıt vermedi.",
                    analyzed_headlines_count=len(articles),
                    evaluated_at_utc=ref_utc,
                    warnings=[f"Gemini HTTP {resp.status_code}"],
                )

            data = resp.json()
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = _extract_json_object(raw_text)
        except (requests.RequestException, KeyError, IndexError, ValueError, TypeError) as exc:
            logger.warning("Gemini yanıtı ayrıştırılamadı ({}): {}", asset_upper, exc)
            return GeminiSentimentAssessment(
                asset=asset_upper,
                sentiment="NEUTRAL",
                confidence=0.0,
                veto_trade=False,
                veto_reason="",
                summary_tr="Gemini yanıtı okunamadı; teknik kurallarla devam ediliyor.",
                analyzed_headlines_count=len(articles),
                evaluated_at_utc=ref_utc,
                warnings=[f"Gemini parse hatası: {exc}"],
            )

        raw_sent = str(parsed.get("sentiment", "NEUTRAL")).upper()
        valid_sentiments: set[str] = {"BULLISH", "BEARISH", "NEUTRAL", "HIGH_RISK_SHOCK"}
        sentiment: SentimentLabel = (
            raw_sent if raw_sent in valid_sentiments else "NEUTRAL"  # type: ignore[assignment]
        )
        confidence = float(max(0.0, min(1.0, float(parsed.get("confidence", 0.0)))))
        raw_veto = bool(parsed.get("veto_trade", False))
        veto_reason = str(parsed.get("veto_reason", "")).strip()
        summary_tr = str(parsed.get("summary_tr", "")).strip() or "Özet üretilmedi."

        # Yalnızca güven eşiği aşıldığında veto aktif edilir (yanlış alarm koruması)
        effective_veto = (
            raw_veto or sentiment == "HIGH_RISK_SHOCK"
        ) and confidence >= self.veto_confidence_threshold

        if effective_veto and not veto_reason:
            veto_reason = f"Gemini yüksek riskli haber şoku tespit etti (güven: {confidence:.2f})."

        assessment = GeminiSentimentAssessment(
            asset=asset_upper,
            sentiment=sentiment,
            confidence=confidence,
            veto_trade=effective_veto,
            veto_reason=veto_reason if effective_veto else "",
            summary_tr=summary_tr,
            analyzed_headlines_count=len(articles),
            evaluated_at_utc=ref_utc,
            from_cache=False,
        )
        self.cache.save_sentiment(cache_key, assessment)
        return assessment


def build_external_veto_reasons(
    assessment: GeminiSentimentAssessment,
    candidate_direction: SignalDirection | None = None,
    veto_confidence_threshold: float = 0.75,
) -> list[str]:
    """Gemini değerlendirmesini SignalEngine.evaluate_snapshot'ın beklediği veto listesine çevirir."""
    reasons: list[str] = []

    if assessment.veto_trade:
        reasons.append(f"Gemini Haber Vetosu: {assessment.veto_reason}")
        return reasons

    # Çok güçlü karşıt haber akışı varsa (ör. LONG adayı varken >=0.85 güvenle BEARISH şok) uyar/vetola
    if (
        candidate_direction == SignalDirection.LONG
        and assessment.sentiment == "BEARISH"
        and assessment.confidence >= max(veto_confidence_threshold, 0.85)
    ):
        reasons.append(
            f"Gemini Güçlü Karşıt Haber Vetosu (BEARISH, güven={assessment.confidence:.2f}): "
            f"{assessment.summary_tr}"
        )
    elif (
        candidate_direction == SignalDirection.SHORT
        and assessment.sentiment == "BULLISH"
        and assessment.confidence >= max(veto_confidence_threshold, 0.85)
    ):
        reasons.append(
            f"Gemini Güçlü Karşıt Haber Vetosu (BULLISH, güven={assessment.confidence:.2f}): "
            f"{assessment.summary_tr}"
        )

    return reasons