"""Binance Futures üzerinde 5 varlığın sembollerini ve erişilebilirliğini doğrulayan araç.

Neleri kontrol eder?
1. Yerel saat ile Binance sunucu saati arasındaki fark (clock drift)
2. assets.yaml'daki 5 sembolün Binance Futures'ta gerçekten var olup olmadığı
3. Tick size, lot size, min notional, anlık bid-ask spread ve en eski mum tarihi
4. Altın veya Brent sembolü tam eşleşmezse tüm borsada ilgili aday sembolleri tarama
5. Bölge kısıtı (HTTP 451) veya bağlantı sorunları

Çalıştırma:
    python -m scripts.check_symbols
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from loguru import logger

from src.core.config import load_config
from src.core.exceptions import ConfigError, DataError
from src.core.logger import setup_logger
from src.data.binance_client import (
    MAINNET_FAPI_URL,
    TESTNET_FAPI_URL,
    BinanceFuturesClient,
    SymbolMetadata,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Eşleşme bulunamazsa TradFi emtia kontratlarını keşfetmek için arama kelimeleri
DISCOVERY_KEYWORDS: dict[str, list[str]] = {
    "GOLD": ["XAU", "GOLD", "PAXG"],
    "BRENT": ["BZ", "BRENT", "CL", "OIL", "WTI"],
}


def main() -> int:
    """Sembol doğrulama aracını çalıştırır."""
    parser = argparse.ArgumentParser(
        description="Binance Futures sembol ve TradFi erişim doğrulama aracı"
    )
    parser.add_argument(
        "--testnet",
        action="store_true",
        help="Mainnet yerine Binance Futures Testnet'i sorgula",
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

    base_url = TESTNET_FAPI_URL if args.testnet else MAINNET_FAPI_URL
    env_label = "TESTNET" if args.testnet else "MAINNET (Salt Okunur Piyasa Verisi)"

    # Güvenlik: Testnet anahtarlarını Mainnet'e, Mainnet anahtarlarını Testnet'e gönderme
    can_use_auth = (args.testnet == config.env.binance_testnet) and (
        config.env.binance_api_key is not None
        and config.env.binance_api_secret is not None
    )
    api_key = config.env.binance_api_key.get_secret_value() if can_use_auth else None
    api_secret = (
        config.env.binance_api_secret.get_secret_value() if can_use_auth else None
    )

    logger.info("============================================================")
    logger.info("Binance Futures Sembol Doğrulama Başlıyor | Hedef: {}", env_label)
    logger.info("============================================================")

    with BinanceFuturesClient(
        base_url=base_url,
        api_key=api_key,
        api_secret=api_secret,
        candle_close_buffer_seconds=config.settings.app.candle_close_buffer_seconds,
    ) as client:
        # 1. Saat kayması (clock drift) kontrolü
        try:
            drift_ms = client.check_clock_drift_ms()
            if abs(drift_ms) > 1000:
                logger.warning(
                    "DİKKAT: Yerel saat ile Binance arasında {} ms fark var! "
                    "Windows saat eşitlemesini kontrol edin.",
                    drift_ms,
                )
            else:
                logger.info("Saat farkı (clock drift): {} ms (normal)", drift_ms)
        except DataError as exc:
            logger.error("Binance sunucu saati okunamadı: {}", exc)
            return 1

        # 2. Tüm exchangeInfo verisini çek
        try:
            exchange_info = client.get_exchange_info()
        except DataError as exc:
            logger.error("exchangeInfo çekilemedi: {}", exc)
            return 1

        symbol_map: dict[str, SymbolMetadata] = {
            str(item["symbol"]): BinanceFuturesClient.parse_symbol_metadata(item)
            for item in exchange_info.get("symbols", [])
        }
        logger.info("Toplam {} Futures kontratı listelendi.", len(symbol_map))

        # 3. assets.yaml içindeki 5 varlığı tek tek doğrula
        missing_assets: list[str] = []

        for asset_name, profile in config.assets.assets.items():
            target_sym = profile.symbol.upper()
            meta = symbol_map.get(target_sym)

            if meta is None:
                missing_assets.append(asset_name)
                logger.warning(
                    "[BULUNAMADI] {} -> Aranan sembol '{}' Binance Futures listesinde yok!",
                    asset_name,
                    target_sym,
                )
                keywords = DISCOVERY_KEYWORDS.get(asset_name, [asset_name])
                candidates = BinanceFuturesClient.find_symbols_by_keywords(
                    exchange_info, keywords
                )
                if candidates:
                    cand_str = ", ".join(
                        f"{c.symbol} ({c.status}, {c.contract_type})"
                        for c in candidates[:10]
                    )
                    logger.info("  -> Olası aday semboller: {}", cand_str)
                else:
                    logger.info(
                        "  -> '{}' için bu borsada eşleşen aday sembol bulunamadı.",
                        asset_name,
                    )
                continue

            # Bulunan sembol için anlık spread, en eski mum ve (varsa) kaldıraç kontrolü
            try:
                ticker = client.get_book_ticker(target_sym)
                spread_text = (
                    f"bid={ticker.bid_price}, ask={ticker.ask_price}, "
                    f"spread=%{ticker.spread_pct:.4f}"
                )
            except DataError as exc:
                spread_text = f"okunamadı ({exc})"

            try:
                oldest_1d = client.get_oldest_candle_utc(target_sym, interval="1d")
                oldest_text = (
                    oldest_1d.strftime("%Y-%m-%d") if oldest_1d else "veri yok"
                )
            except DataError as exc:
                oldest_text = f"okunamadı ({exc})"

            try:
                max_lev = client.get_max_leverage_bracket(target_sym)
                lev_text = (
                    f"{max_lev}x"
                    if max_lev is not None
                    else "API anahtarı yok (atlandı)"
                )
            except DataError as exc:
                lev_text = f"okunamadı ({exc})"

            logger.info(
                "[DOĞRULANDI] {} ({}) | Durum: {} | Tür: {} | "
                "tick: {} | step: {} | minNotional: {} | "
                "en_eski_1d: {} | borsa_max_lev: {} | {}",
                asset_name,
                meta.symbol,
                meta.status,
                meta.contract_type,
                meta.tick_size,
                meta.step_size,
                meta.min_notional,
                oldest_text,
                lev_text,
                spread_text,
            )

        logger.info("============================================================")
        if missing_assets:
            logger.warning(
                "Doğrulanamayan varlıklar: {}. Yukarıdaki aday listesine göre "
                "config/assets.yaml veya yedek veri kaynağı kararını verelim.",
                ", ".join(missing_assets),
            )
        else:
            logger.info("Tüm 5 varlık Binance Futures üzerinde başarıyla doğrulandı!")
        logger.info("============================================================")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())