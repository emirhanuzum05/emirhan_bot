"""Faz 1'de indirilen gerçek SQLite verisi üzerinde piyasa yapısı ve rejim özetini basar.

Çalıştırma:
    python -m scripts.check_structure_regime
    python -m scripts.check_structure_regime --timeframe 1h
    python -m scripts.check_structure_regime --all
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
from loguru import logger

from src.core.config import load_config
from src.core.exceptions import ConfigError
from src.core.logger import setup_logger
from src.data.storage import MarketDataStorage
from src.indicators.pipeline import compute_ohlcv_indicators
from src.indicators.structure import compute_market_structure, extract_sr_zones
from src.strategy.regime import classify_market_regime

PROJECT_ROOT = Path(__file__).resolve().parents[1]

STRUCTURE_LABELS = {
    1: "YÜKSELİŞ(HH/HL)",
    -1: "DÜŞÜŞ(LH/LL)",
    0: "NÖTR/GEÇİŞ",
}


def _fmt(val: float, decimals: int = 2) -> str:
    """Sayısal değeri güvenli formatlar (NaN ise 'N/A')."""
    if pd.isna(val):
        return "N/A"
    return f"{float(val):.{decimals}f}"


def main() -> int:
    """Aktif varlıklar için piyasa yapısı, destek/direnç ve rejim raporunu üretir."""
    parser = argparse.ArgumentParser(
        description="Yerel SQLite verisi üzerinde Faz 3 piyasa yapısı ve rejim doğrulama aracı"
    )
    parser.add_argument(
        "--timeframe",
        default="4h",
        choices=["15m", "1h", "4h", "1d"],
        help="İncelenecek zaman dilimi (varsayılan: 4h)",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Tüm 4 zaman dilimini (1d, 4h, 1h, 15m) sırayla raporla",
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
    timeframes = ["1d", "4h", "1h", "15m"] if args.all else [args.timeframe]

    for tf in timeframes:
        logger.info("============================================================")
        logger.info("Piyasa Yapısı & Rejim Özeti | Zaman Dilimi: {}", tf)
        logger.info("============================================================")

        for asset_name, profile in config.assets.assets.items():
            if not profile.enabled:
                continue

            symbol = profile.symbol.upper()
            ohlcv_df = storage.load_ohlcv(symbol, tf)
            if ohlcv_df.empty:
                logger.warning("{} ({}) için {} verisi bulunamadı.", asset_name, symbol, tf)
                continue

            enriched = compute_ohlcv_indicators(
                df=ohlcv_df,
                params=config.strategy.indicators,
                include_derivatives=False,
            )
            structured = compute_market_structure(
                df=enriched,
                params=config.strategy.structure,
            )
            analyzed = classify_market_regime(
                df=structured,
                params=config.strategy.regime,
            )

            last = analyzed.iloc[-1]
            zones = extract_sr_zones(analyzed, params=config.strategy.structure)
            supports = [z for z in zones if z.zone_type == "SUPPORT"]
            resistances = [z for z in zones if z.zone_type == "RESISTANCE"]

            sup_text = (
                f"{supports[0].center_price:.2f} (-%{supports[0].distance_pct:.2f}, "
                f"{supports[0].touch_count} temas)"
                if supports
                else "YOK"
            )
            res_text = (
                f"{resistances[0].center_price:.2f} (+%{resistances[0].distance_pct:.2f}, "
                f"{resistances[0].touch_count} temas)"
                if resistances
                else "YOK"
            )

            struct_label = STRUCTURE_LABELS.get(int(last["structure_trend"]), "NÖTR")
            squeeze_tag = " [SQUEEZE]" if bool(last["is_squeeze"]) else ""

            logger.info(
                "{:<5} ({:<7}) | Close={} | Rejim={:<15} (güç:{}) | VolOran={}x{} | "
                "Yapı={} | Destek={} | Direnç={}",
                asset_name,
                symbol,
                _fmt(last["close"]),
                str(last["regime"]),
                _fmt(last["regime_strength"], 1),
                _fmt(last["atr_vol_ratio"], 2),
                squeeze_tag,
                struct_label,
                sup_text,
                res_text,
            )

    logger.info("============================================================")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())