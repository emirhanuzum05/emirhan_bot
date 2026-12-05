"""Faz 5 Risk Yöneticisi doğrulama ve canlı kalkan simülasyon aracı.

Neleri test edip raporlar?
1. Yerel veritabanındaki son 30 günde 5 varlık için üretilen en güncel sinyalleri
   RiskManager'dan geçirir; her biri için kesin pozisyon boyutu, teminat, kaldıraç,
   gerçek risk ve tahmini likidasyon fiyatını gösterir.
2. 4 kritik koruma kalkanını (Korelasyon Kilidi, Günlük %3 Kayıp Limiti,
   Makro Haber Kilidi ve Kill Switch) somut senaryolarla doğrulayıp ekrana basar.

Çalıştırma:
    python -m scripts.check_risk
    python -m scripts.check_risk --equity 2500
"""

from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from pathlib import Path

from loguru import logger

from src.core.config import load_config
from src.core.exceptions import ConfigError
from src.core.logger import setup_logger
from src.core.time_utils import utc_now
from src.data.storage import MarketDataStorage
from src.risk.manager import RiskManager
from src.risk.models import (
    OpenPosition,
    PortfolioState,
    ScheduledMacroEvent,
    SymbolTradingRules,
)
from src.strategy.models import TradeSignal
from src.strategy.signal_engine import SignalEngine, prepare_timeframe_frame

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Faz 1 check_symbols.py ile doğrulanmış varsayılan borsa kuralları
VERIFIED_SYMBOL_RULES: dict[str, SymbolTradingRules] = {
    "BTC": SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=50.0),
    "ETH": SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=20.0),
    "SOL": SymbolTradingRules(step_size=0.01, min_qty=0.01, min_notional=5.0),
    "GOLD": SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=5.0),
    "BRENT": SymbolTradingRules(step_size=0.01, min_qty=0.01, min_notional=5.0),
}


def main() -> int:
    """Gerçek sinyaller üzerinde Risk Yöneticisi değerlendirmesi yapar."""
    parser = argparse.ArgumentParser(
        description="Faz 5 Risk Yöneticisi boyutlandırma ve kalkan doğrulama aracı"
    )
    parser.add_argument(
        "--equity",
        type=float,
        default=1000.0,
        help="Simülasyon hesap bakiyesi USD cinsinden (varsayılan: 1000)",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=30,
        help="Örnek gerçek sinyallerin taranacağı son gün sayısı (varsayılan: 30)",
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
    signal_engine = SignalEngine(
        strategy_cfg=config.strategy,
        risk_cfg=config.settings.risk,
    )
    risk_manager = RiskManager(
        risk_cfg=config.settings.risk,
        safety_cfg=config.settings.safety,
        kill_switch_path=PROJECT_ROOT / config.settings.safety.kill_switch_file,
    )

    base_portfolio = PortfolioState(
        equity_usd=args.equity,
        free_margin_usd=args.equity,
    )

    logger.info("============================================================")
    logger.info(
        "FAZ 5 RİSK YÖNETİCİSİ DOĞRULAMASI | Örnek Bakiye: ${:.2f} | İşlem Riski: %{:.1f}",
        args.equity,
        config.settings.risk.risk_per_trade_pct,
    )
    logger.info("============================================================")

    latest_signals: dict[str, TradeSignal] = {}
    bars_to_scan = max(1, args.days * 96)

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
        missing = False
        for tf in ("1d", "4h", "1h", "15m"):
            raw = storage.load_ohlcv(symbol, tf)
            if raw.empty:
                missing = True
                break
            frames[tf] = prepare_timeframe_frame(
                ohlcv_df=raw,
                strategy_cfg=config.strategy,
                funding_df=funding_df if tf == "1h" else None,
                derivatives_df=deriv_df if tf == "1h" else None,
                include_derivatives=(tf == "1h" and profile.uses_derivatives_data),
            )
        if missing:
            continue

        start_pos = max(210, len(frames["15m"]) - bars_to_scan)
        scanned = signal_engine.scan_historical(asset_name, profile, frames, start_pos=start_pos)
        actionable = [s for s in scanned if s.is_actionable]
        if not actionable:
            logger.info("{:<5} ({:<7}) | Son {} günde aksiyon sinyali yok.", asset_name, symbol, args.days)
            continue

        sample_sig = actionable[-1]
        latest_signals[asset_name] = sample_sig

        decision = risk_manager.evaluate(
            signal=sample_sig,
            profile=profile,
            portfolio=base_portfolio,
            now_utc=sample_sig.generated_at_utc,
            symbol_rules=VERIFIED_SYMBOL_RULES.get(asset_name),
        )

        if decision.approved and decision.position_plan is not None:
            p = decision.position_plan
            cap_note = " [KALDIRAÇ SINIRI]" if p.was_capped_by_leverage else ""
            logger.info(
                "[ONAY] {:<5} {:<5} | Giriş={:.2f} SL={:.2f} (-%{:.2f}) | "
                "Miktar={} | Büyüklük=${:.2f} | Teminat=${:.2f} | Kaldıraç={}x (max {}x) | "
                "Risk=${:.2f} (%{:.2f}) | Est.Liq={:.2f} (Tampon:%{:.1f}){}",
                asset_name,
                sample_sig.direction.value,
                sample_sig.entry_price or 0.0,
                sample_sig.stop_loss or 0.0,
                p.stop_distance_pct,
                p.quantity,
                p.notional_usd,
                p.margin_usd,
                p.leverage,
                profile.max_leverage,
                p.actual_risk_usd,
                p.actual_risk_pct,
                p.est_liquidation_price,
                p.stop_to_liq_buffer_pct,
                cap_note,
            )
        else:
            logger.warning(
                "[RET ] {:<5} {:<5} | Gerekçe: {}",
                asset_name,
                sample_sig.direction.value,
                "; ".join(decision.rejection_reasons),
            )

    # Koruma kalkanları hızlı doğrulama senaryoları
    logger.info("------------------------------------------------------------")
    logger.info("KORUMA KALKANLARI DOĞRULAMA TESTİ")
    logger.info("------------------------------------------------------------")

    sample_crypto = latest_signals.get("ETH") or latest_signals.get("SOL") or latest_signals.get("BTC")
    if sample_crypto is not None:
        other_asset = "BTC" if sample_crypto.asset != "BTC" else "ETH"
        other_symbol = config.assets.assets[other_asset].symbol

        # 1. Korelasyon kilidi testi
        corr_portfolio = PortfolioState(
            equity_usd=args.equity,
            free_margin_usd=args.equity * 0.7,
            open_positions=[
                OpenPosition(
                    asset=other_asset,
                    symbol=other_symbol,
                    direction=sample_crypto.direction,
                    entry_price=100.0,
                    stop_loss=98.0,
                    quantity=1.0,
                    notional_usd=300.0,
                    margin_usd=100.0,
                    leverage=3,
                    risk_usd=10.0,
                )
            ],
        )
        corr_dec = risk_manager.evaluate(
            signal=sample_crypto,
            profile=config.assets.assets[sample_crypto.asset],
            portfolio=corr_portfolio,
            now_utc=sample_crypto.generated_at_utc,
        )
        logger.info(
            "1) Korelasyon Kilidi ({} {} açıkken {} {}) -> {}",
            other_asset,
            sample_crypto.direction.value,
            sample_crypto.asset,
            sample_crypto.direction.value,
            "ENGELLENDİ (" + corr_dec.rejection_reasons[0] + ")" if not corr_dec.approved else "BEKLENMEDİK ONAY!",
        )

        # 2. Günlük kayıp limiti testi (-%3.2)
        loss_portfolio = PortfolioState(
            equity_usd=args.equity * 0.968,
            free_margin_usd=args.equity * 0.968,
            daily_realized_pnl_usd=-(args.equity * 0.032),
        )
        loss_dec = risk_manager.evaluate(
            signal=sample_crypto,
            profile=config.assets.assets[sample_crypto.asset],
            portfolio=loss_portfolio,
            now_utc=sample_crypto.generated_at_utc,
        )
        logger.info(
            "2) Günlük -%3 Kayıp Limiti -> {}",
            "ENGELLENDİ (" + loss_dec.rejection_reasons[0] + ")" if not loss_dec.approved else "BEKLENMEDİK ONAY!",
        )

        # 3. FOMC Haber Kilidi testi
        ev_time = (sample_crypto.generated_at_utc or utc_now()) + timedelta(minutes=15)
        fomc_event = ScheduledMacroEvent(
            event_type="FOMC",
            title="FED Faiz Kararı",
            event_time_utc=ev_time,
            impact="HIGH",
        )
        news_dec = risk_manager.evaluate(
            signal=sample_crypto,
            profile=config.assets.assets[sample_crypto.asset],
            portfolio=base_portfolio,
            now_utc=sample_crypto.generated_at_utc,
            macro_events=[fomc_event],
        )
        logger.info(
            "3) FOMC Haber Kilidi (15 dk kala) -> {}",
            "ENGELLENDİ (" + news_dec.rejection_reasons[0] + ")" if not news_dec.approved else "BEKLENMEDİK ONAY!",
        )

        # 4. Kill Switch testi (bellek üzerinden, dosya bırakmadan)
        risk_manager.manual_kill_switch = True
        ks_dec = risk_manager.evaluate(
            signal=sample_crypto,
            profile=config.assets.assets[sample_crypto.asset],
            portfolio=base_portfolio,
            now_utc=sample_crypto.generated_at_utc,
        )
        risk_manager.manual_kill_switch = False
        logger.info(
            "4) Global Kill Switch -> {}",
            "ENGELLENDİ (" + ks_dec.rejection_reasons[0] + ")" if not ks_dec.approved else "BEKLENMEDİK ONAY!",
        )

    logger.info("============================================================")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())