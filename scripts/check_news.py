"""Faz 7 Ekonomik Takvim, Haber Toplayıcı ve Gemini Sentiment doğrulama aracı.

Çalıştırma:
    python -m scripts.check_news
"""

from __future__ import annotations

import sys
from pathlib import Path

from loguru import logger

from src.core.config import load_config
from src.core.exceptions import ConfigError
from src.core.logger import setup_logger
from src.core.time_utils import format_for_display, utc_now
from src.news.cache import NewsCacheStorage
from src.news.calendar import EconomicCalendarProvider
from src.news.news_fetcher import NewsFetcher
from src.news.sentiment_gemini import GeminiNewsAnalyzer
from src.risk.news_lock import check_news_lock

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    """Takvim olaylarını, canlı haberleri ve Gemini sentiment/veto analizini test eder."""
    try:
        config = load_config(
            config_dir=PROJECT_ROOT / "config",
            env_file=PROJECT_ROOT / ".env",
        )
    except ConfigError as exc:
        print(f"[HATA] Konfigürasyon yüklenemedi:\n{exc}", file=sys.stderr)
        return 1

    setup_logger(
        log_level=config.settings.app.log_level,
        log_dir=PROJECT_ROOT / config.settings.app.log_dir,
        secrets=config.get_secret_values(),
    )

    now_dt = utc_now()
    display_tz = config.settings.app.display_timezone
    data_dir = PROJECT_ROOT / config.settings.app.data_dir

    logger.info("============================================================")
    logger.info("FAZ 7 HABER, TAKVİM VE GEMİNİ SENTİMENT KONTROLÜ")
    logger.info("============================================================")

    # 1. Ekonomik Takvim kontrolü
    calendar_provider = EconomicCalendarProvider(
        enable_auto_eia=config.settings.news.enable_auto_eia_schedule,
        enable_public_feed=config.settings.news.enable_public_calendar_feed,
        manual_events_path=data_dir / "macro_events.json",
    )
    events = calendar_provider.get_upcoming_and_recent_events(now_utc=now_dt)
    logger.info("Yaklaşan/güncel HIGH etkili makro takvim olayı sayısı: {}", len(events))
    for ev in events[:8]:
        logger.info(
            "  * [{}] {} -> {} (TR: {})",
            ev.event_type,
            ev.title,
            ev.event_time_utc.strftime("%Y-%m-%d %H:%M UTC"),
            format_for_display(ev.event_time_utc, display_tz),
        )

    # 2. Haberleri çek ve SQLite önbelleğine kaydet
    cache = NewsCacheStorage(db_path=data_dir / "news_cache.db")
    fetcher = NewsFetcher(
        cache=cache,
        finnhub_api_key=(
            config.env.finnhub_api_key.get_secret_value()
            if config.env.finnhub_api_key
            else None
        ),
        cryptopanic_api_key=(
            config.env.cryptopanic_api_key.get_secret_value()
            if config.env.cryptopanic_api_key
            else None
        ),
        enable_rss_fallback=config.settings.news.enable_rss_fallback,
    )
    newly_saved = fetcher.refresh_news(now_utc=now_dt)
    logger.info("Haber önbelleği güncellendi | Yeni kaydedilen makale: {}", newly_saved)

    # 3. Gemini Sentiment & Veto Analizi
    analyzer = GeminiNewsAnalyzer(
        api_key=(
            config.env.gemini_api_key.get_secret_value()
            if config.env.gemini_api_key
            else None
        ),
        cache=cache,
        model_name=config.settings.news.gemini_model,
        cache_ttl_minutes=config.settings.news.cache_ttl_minutes,
        veto_confidence_threshold=config.settings.news.veto_confidence_threshold,
        timeout_seconds=config.settings.news.gemini_timeout_seconds,
    )

    logger.info("------------------------------------------------------------")
    for asset_name, profile in config.assets.assets.items():
        if not profile.enabled:
            continue

        lock_clear, lock_reasons = check_news_lock(
            asset=asset_name,
            profile=profile,
            now_utc=now_dt,
            events=events,
            minutes_before=config.settings.risk.news_lock_minutes_before,
            minutes_after=config.settings.risk.news_lock_minutes_after,
        )
        articles = cache.get_recent_articles(
            asset=asset_name,
            now_utc=now_dt,
            lookback_hours=config.settings.news.lookback_hours,
        )
        assessment = analyzer.analyze_asset_news(
            asset=asset_name,
            articles=articles,
            now_utc=now_dt,
        )

        lock_badge = "KİLİTLİ" if not lock_clear else "AÇIK"
        veto_badge = f"VETO ({assessment.veto_reason})" if assessment.veto_trade else "YOK"
        logger.info(
            "{:<5} | Takvim: {:<7} | Haber: {:<2} başlık | Sentiment: {:<15} (güven:{:.2f}) | Veto: {}",
            asset_name,
            lock_badge,
            len(articles),
            assessment.sentiment,
            assessment.confidence,
            veto_badge,
        )
        logger.info("        Özet: {}", assessment.summary_tr)
        if lock_reasons:
            logger.warning("        Takvim Kilidi: {}", "; ".join(lock_reasons))

    logger.info("============================================================")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())