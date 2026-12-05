"""Yerel SQLite verisi üzerinde 5 varlık için anlık ve geçmiş sinyal motoru taraması.

Neleri gösterir?
1. Her varlığın en son kapanmış 15m mumu için anlık karar (LONG / SHORT / NO_TRADE)
2. Son N günlük (varsayılan 30 gün) geçmiş veride kaç sinyal üretildi, günlük ortalama kaç
3. En son üretilen aksiyon sinyalinin TÜM alanlarıyla tam açıklamalı kartı

Çalıştırma:
    python -m scripts.check_signals
    python -m scripts.check_signals --days 45
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from loguru import logger

from src.core.config import load_config
from src.core.exceptions import ConfigError
from src.core.logger import setup_logger
from src.core.time_utils import format_for_display
from src.data.storage import MarketDataStorage
from src.strategy.models import SignalDirection, TradeSignal
from src.strategy.signal_engine import SignalEngine, prepare_timeframe_frame

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _log_detailed_signal(sig: TradeSignal, display_tz: str) -> None:
    """Bir LONG/SHORT sinyalini tüm zorunlu alanlarıyla okunaklı şekilde loglar."""
    gen_str = (
        format_for_display(sig.generated_at_utc, display_tz)
        if sig.generated_at_utc
        else "-"
    )
    valid_str = (
        format_for_display(sig.valid_until_utc, display_tz)
        if sig.valid_until_utc
        else "-"
    )
    cat_summary = ", ".join(
        f"{name}={cat.score:.0f}" for name, cat in sig.category_scores.items()
    )

    logger.info("------------------------------------------------------------")
    logger.info(
        "ÖRNEK SİNYAL KARTI | {} ({}) -> {} [{} | Skor: {:.1f}/100]",
        sig.asset,
        sig.symbol,
        sig.direction.value,
        sig.confidence_label,
        sig.score,
    )
    logger.info("  Üretim Zamanı : {} | Geçerlilik: {}", gen_str, valid_str)
    logger.info("  MTF Uyumu     : {}", sig.mtf_alignment.summary)
    logger.info("  Kategori Puan : {}", cat_summary)
    logger.info(
        "  Giriş Bölgesi : {:.4f} - {:.4f} (Referans: {:.4f})",
        sig.entry_zone_low or 0.0,
        sig.entry_zone_high or 0.0,
        sig.entry_price or 0.0,
    )
    logger.info(
        "  Stop-Loss     : {:.4f} (Mesafe: %{:.2f})",
        sig.stop_loss or 0.0,
        sig.stop_distance_pct or 0.0,
    )
    logger.info(
        "  Hedefler      : TP1={:.4f} (1:{:.1f}) | TP2={:.4f} (1:{:.1f}) | TP3={:.4f} (1:{:.1f})",
        sig.tp1 or 0.0,
        sig.rr_tp1 or 0.0,
        sig.tp2 or 0.0,
        sig.rr_tp2 or 0.0,
        sig.tp3 or 0.0,
        sig.rr_tp3 or 0.0,
    )
    logger.info(
        "  Risk Ön Bilgi : İşlem riski=%{:.1f} | Max kaldıraç sınırı={}x "
        "(Kesin kaldıraç & boyut Faz 5'te hesaplanır)",
        sig.risk_per_trade_pct,
        sig.max_leverage_cap,
    )
    logger.info("  Geçersizlik   : {}", sig.invalidation_condition)
    logger.info("  Gerekçeler    :")
    for reason in sig.reasons:
        logger.info("    * {}", reason)
    logger.info("------------------------------------------------------------")


def main() -> int:
    """5 varlık için sinyal motorunu çalıştırır ve istatistikleri raporlar."""
    parser = argparse.ArgumentParser(
        description="Faz 4 çoklu zaman dilimli sinyal motoru doğrulama aracı"
    )
    parser.add_argument(
        "--days",
        type=int,
        default=30,
        help="Geçmiş tarama yapılacak son gün sayısı (varsayılan: 30)",
    )
    args = parser.parse_args()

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

    db_path = PROJECT_ROOT / config.settings.app.data_dir / "market_data.db"
    if not db_path.exists():
        logger.error(
            "Veritabanı bulunamadı ({}). Önce 'python -m scripts.download_history' çalıştırın.",
            db_path,
        )
        return 1

    storage = MarketDataStorage(db_path=db_path)
    engine = SignalEngine(
        strategy_cfg=config.strategy,
        risk_cfg=config.settings.risk,
    )
    display_tz = config.settings.app.display_timezone

    bars_to_scan = max(1, args.days * 96)  # Günde 96 adet 15m mumu vardır

    logger.info("============================================================")
    logger.info("FAZ 4 SİNYAL MOTORU TARAMASI (Son {} Gün | 15m Kapanmış Mumlar)", args.days)
    logger.info("============================================================")

    total_actionable = 0
    latest_actionable_overall: TradeSignal | None = None

    for asset_name, profile in config.assets.assets.items():
        if not profile.enabled:
            continue

        symbol = profile.symbol.upper()
        funding_df = (
            storage.load_funding_rates(symbol) if profile.uses_derivatives_data else None
        )
        deriv_df = (
            storage.load_derivatives_metrics(symbol, period="1h")
            if profile.uses_derivatives_data
            else None
        )

        frames = {}
        missing_tf = False
        for tf in ("1d", "4h", "1h", "15m"):
            raw = storage.load_ohlcv(symbol, tf)
            if raw.empty:
                logger.warning("{} ({}) için {} verisi eksik.", asset_name, symbol, tf)
                missing_tf = True
                break
            frames[tf] = prepare_timeframe_frame(
                ohlcv_df=raw,
                strategy_cfg=config.strategy,
                funding_df=funding_df if tf == "1h" else None,
                derivatives_df=deriv_df if tf == "1h" else None,
                include_derivatives=(tf == "1h" and profile.uses_derivatives_data),
            )

        if missing_tf:
            continue

        total_15m = len(frames["15m"])
        start_pos = max(210, total_15m - bars_to_scan)

        scanned = engine.scan_historical(
            asset=asset_name,
            profile=profile,
            frames=frames,
            start_pos=start_pos,
        )
        if not scanned:
            logger.warning("{} için taranabilir mum bulunamadı.", asset_name)
            continue

        longs = [s for s in scanned if s.direction == SignalDirection.LONG]
        shorts = [s for s in scanned if s.direction == SignalDirection.SHORT]
        actionable = [s for s in scanned if s.is_actionable]
        total_actionable += len(actionable)

        if actionable:
            candidate = actionable[-1]
            if (
                latest_actionable_overall is None
                or (
                    candidate.generated_at_utc is not None
                    and latest_actionable_overall.generated_at_utc is not None
                    and candidate.generated_at_utc > latest_actionable_overall.generated_at_utc
                )
            ):
                latest_actionable_overall = candidate

        latest = scanned[-1]
        latest_detail = (
            f"{latest.direction.value} (skor:{latest.score:.1f})"
            if latest.is_actionable
            else f"NO_TRADE ({latest.veto_reasons[0] if latest.veto_reasons else '-'})"
        )

        scanned_days = max(len(scanned) / 96.0, 1.0)
        logger.info(
            "{:<5} ({:<7}) | Taranan: {} mum (~{:.1f}g) | Sinyal: {} (LONG:{}, SHORT:{}) | "
            "Günlük ort: {:.2f} | Son Mum: {}",
            asset_name,
            symbol,
            len(scanned),
            scanned_days,
            len(actionable),
            len(longs),
            len(shorts),
            len(actionable) / scanned_days,
            latest_detail,
        )

    logger.info("============================================================")
    logger.info(
        "TOPLAM (5 Varlık): Son {} günde {} sinyal (Günlük ortalama: {:.2f} sinyal/gün)",
        args.days,
        total_actionable,
        total_actionable / max(args.days, 1),
    )
    if latest_actionable_overall is not None:
        _log_detailed_signal(latest_actionable_overall, display_tz=display_tz)
    else:
        logger.info("Taranan aralıkta aksiyon sinyali oluşmadı (tüm mumlar NO_TRADE).")
    logger.info("============================================================")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())