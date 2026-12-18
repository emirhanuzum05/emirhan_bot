"""Tüm risk kurallarını tek merkezde birleştiren RiskManager orkestrasyon sınıfı.

Herhangi bir sinyalin onaylanması için sırasıyla şu kapılardan geçmesi zorunludur:
1. Global kill switch pasif olmalı
2. Sinyal LONG veya SHORT olmalı (NO_TRADE reddedilir)
3. Stop-loss, R:R oranı ve (varsa) anlık spread kuralları sağlanmalı
4. Günlük maksimum kayıp limiti (%3) aşılmamış olmalı
5. Aynı varlıkta açık pozisyon olmamalı ve toplam açık pozisyon limiti dolmamış olmalı
6. Korelasyonlu kripto grubu (BTC/ETH/SOL) aynı yön limiti aşılmamış olmalı
7. Makro haber kilidi (FOMC/CPI/NFP/EIA/OPEC) penceresi dışında olunmalı
8. Pozisyon boyutu (%1 risk), kaldıraç üst sınırı, borsa adım kuralları,
   serbest teminat ve likidasyon güvenlik mesafesi sağlanmalı
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path

from src.core.config import AssetProfile, RiskSettings, SafetySettings
from src.core.time_utils import ensure_utc, utc_now
from src.risk.correlation import check_correlation_limit
from src.risk.leverage import check_liquidation_safety, derive_leverage_from_sizing
from src.risk.limits import (
    check_daily_loss_limit,
    check_position_count_limits,
    check_signal_quality_limits,
    is_kill_switch_active,
)
from src.risk.models import (
    PortfolioState,
    PositionPlan,
    RiskDecision,
    ScheduledMacroEvent,
    SymbolTradingRules,
)
from src.risk.news_lock import check_news_lock
from src.risk.position_sizing import (
    apply_exchange_quantity_rules,
    calculate_risk_based_size,
    validate_stop_geometry,
)
from src.strategy.models import TradeSignal


class RiskManager:
    """Sinyalleri sermaye koruma kurallarına göre onaylayan veya reddeden ana yönetici."""

    def __init__(
        self,
        risk_cfg: RiskSettings,
        safety_cfg: SafetySettings,
        kill_switch_path: Path | str | None = None,
    ) -> None:
        self.risk_cfg = risk_cfg
        self.safety_cfg = safety_cfg
        self.kill_switch_path = Path(
            kill_switch_path if kill_switch_path is not None else safety_cfg.kill_switch_file
        )
        self.manual_kill_switch: bool = False

    def evaluate(
        self,
        signal: TradeSignal,
        profile: AssetProfile,
        portfolio: PortfolioState,
        now_utc: datetime | None = None,
        macro_events: list[ScheduledMacroEvent] | None = None,
        current_spread_pct: float | None = None,
        symbol_rules: SymbolTradingRules | None = None,
        min_rr_override: float | None = None,
    ) -> RiskDecision:
        """Bir TradeSignal adayını tüm risk bariyerlerinden geçirir ve RiskDecision döndürür."""
        eval_time = utc_now() if now_utc is None else ensure_utc(now_utc)
        rejections: list[str] = []
        warnings: list[str] = []

        # 1. Global Kill Switch (en yüksek öncelik)
        ks_active, ks_reason = is_kill_switch_active(
            kill_switch_path=self.kill_switch_path,
            manual_flag=self.manual_kill_switch,
        )
        if ks_active:
            return RiskDecision(
                approved=False,
                signal=signal,
                rejection_reasons=[ks_reason],
            )

        # 2. Aksiyon sinyali kontrolü
        if not signal.is_actionable:
            return RiskDecision(
                approved=False,
                signal=signal,
                rejection_reasons=["Sinyal NO_TRADE durumunda olduğu için risk onayı verilmedi."],
            )

        # 3. Hesap bakiyesi kontrolü
        if portfolio.equity_usd <= 0.0:
            return RiskDecision(
                approved=False,
                signal=signal,
                rejection_reasons=["Hesap bakiyesi sıfır veya negatif."],
            )

        # 4. Sinyal kalitesi (Stop-Loss zorunluluğu, min R:R, spread)
        quality_ok, quality_errors = check_signal_quality_limits(
            signal=signal,
            profile=profile,
            risk_cfg=self.risk_cfg,
            safety_cfg=self.safety_cfg,
            current_spread_pct=current_spread_pct,
            min_rr_override=min_rr_override,
        )
        if not quality_ok:
            rejections.extend(quality_errors)

        # Stop geometrisi kontrolü
        if signal.entry_price is not None and signal.stop_loss is not None:
            geom_ok, geom_err = validate_stop_geometry(
                direction=signal.direction,
                entry_price=signal.entry_price,
                stop_loss=signal.stop_loss,
            )
            if not geom_ok:
                rejections.append(geom_err)

        # 5. Günlük maksimum kayıp limiti
        daily_ok, daily_reason = check_daily_loss_limit(portfolio, self.risk_cfg)
        if not daily_ok:
            rejections.append(daily_reason)

        # 6. Aynı varlık ve toplam açık pozisyon sınırı
        pos_ok, pos_reason = check_position_count_limits(
            asset=signal.asset,
            portfolio=portfolio,
            risk_cfg=self.risk_cfg,
        )
        if not pos_ok:
            rejections.append(pos_reason)

        # 7. Korelasyonlu kripto grubu (BTC/ETH/SOL) aynı yön kilidi
        corr_ok, corr_reason = check_correlation_limit(
            asset=signal.asset,
            direction=signal.direction,
            open_positions=portfolio.open_positions,
            risk_cfg=self.risk_cfg,
        )
        if not corr_ok:
            rejections.append(corr_reason)

        # 8. Haber / Makro olay kilidi
        news_ok, news_reasons = check_news_lock(
            asset=signal.asset,
            profile=profile,
            now_utc=eval_time,
            events=macro_events,
            minutes_before=self.risk_cfg.news_lock_minutes_before,
            minutes_after=self.risk_cfg.news_lock_minutes_after,
        )
        if not news_ok:
            rejections.extend(news_reasons)

        # Temel kapılardan geçemeyen işlem için boyutlandırma hesaplamaya gerek yok
        if rejections:
            return RiskDecision(
                approved=False,
                signal=signal,
                rejection_reasons=rejections,
            )

        assert signal.entry_price is not None and signal.stop_loss is not None

        # 9. %1 risk bazlı pozisyon boyutlandırma (korele bölünmüş risk bayrağı varsa risk paylaştırılır)
        risk_per_trade = self.risk_cfg.risk_per_trade_pct
        if (
            self.risk_cfg.split_correlated_crypto_risk
            and signal.asset.upper() in {a.upper() for a in self.risk_cfg.correlated_crypto_group}
            and self.risk_cfg.max_same_direction_correlated > 1
        ):
            risk_per_trade = self.risk_cfg.risk_per_trade_pct / float(self.risk_cfg.max_same_direction_correlated)

        raw_sizing = calculate_risk_based_size(
            equity_usd=portfolio.equity_usd,
            risk_per_trade_pct=risk_per_trade,
            entry_price=signal.entry_price,
            stop_loss=signal.stop_loss,
            direction=signal.direction,
        )

        # 10. Kaldıraç türetme ve varlık üst sınırı (BTC/ETH/Altın 5x, SOL/Brent 3x)
        lev_alloc = derive_leverage_from_sizing(
            raw_notional_usd=raw_sizing.raw_notional_usd,
            equity_usd=portfolio.equity_usd,
            max_leverage_cap=profile.max_leverage,
            max_margin_per_trade_pct=self.risk_cfg.max_margin_per_trade_pct,
        )

        if lev_alloc.was_capped_by_leverage:
            warnings.append(
                f"Pozisyon büyüklüğü {profile.max_leverage}x kaldıraç üst sınırı nedeniyle "
                f"${raw_sizing.raw_notional_usd:.2f} -> ${lev_alloc.final_notional_usd:.2f} "
                "seviyesine kısıldı (gerçek risk %1'in altında kalır)."
            )

        # Kısıtlanmış notional'a göre hedef miktarı belirle ve borsa kurallarını uygula
        target_qty = lev_alloc.final_notional_usd / signal.entry_price
        final_qty, final_notional, qty_errors = apply_exchange_quantity_rules(
            quantity=target_qty,
            entry_price=signal.entry_price,
            rules=symbol_rules,
        )
        if qty_errors:
            return RiskDecision(
                approved=False,
                signal=signal,
                rejection_reasons=qty_errors,
                warnings=warnings,
            )

        # Yuvarlama sonrası kesin teminat ve gerçek risk tutarı
        final_margin_usd = final_notional / float(lev_alloc.leverage)
        actual_risk_usd = final_qty * raw_sizing.stop_distance
        actual_risk_pct = (actual_risk_usd / portfolio.equity_usd) * 100.0
        effective_acct_lev = final_notional / portfolio.equity_usd

        # 11. Serbest teminat kontrolü
        if final_margin_usd > portfolio.free_margin_usd:
            return RiskDecision(
                approved=False,
                signal=signal,
                rejection_reasons=[
                    f"Yetersiz serbest teminat: gereken ${final_margin_usd:.2f}, "
                    f"mevcut ${portfolio.free_margin_usd:.2f}."
                ],
                warnings=warnings,
            )

        # 12. Likidasyon güvenlik mesafesi kontrolü
        liq_check = check_liquidation_safety(
            entry_price=signal.entry_price,
            stop_loss=signal.stop_loss,
            leverage=lev_alloc.leverage,
            direction=signal.direction,
            maintenance_margin_rate=self.risk_cfg.maintenance_margin_rate,
            liquidation_safety_multiplier=self.risk_cfg.liquidation_safety_multiplier,
            min_liquidation_buffer_pct=self.risk_cfg.min_liquidation_buffer_pct,
        )
        if not liq_check.is_safe:
            return RiskDecision(
                approved=False,
                signal=signal,
                rejection_reasons=[liq_check.reason],
                warnings=warnings,
            )

        plan = PositionPlan(
            quantity=final_qty,
            notional_usd=round(final_notional, 4),
            margin_usd=round(final_margin_usd, 4),
            planned_risk_usd=round(raw_sizing.risk_usd, 4),
            actual_risk_usd=round(actual_risk_usd, 4),
            actual_risk_pct=round(actual_risk_pct, 4),
            leverage=lev_alloc.leverage,
            effective_account_leverage=round(effective_acct_lev, 3),
            stop_distance_pct=round(raw_sizing.stop_distance_pct, 4),
            est_liquidation_price=round(liq_check.est_liquidation_price, 6),
            liq_distance_pct=round(liq_check.liq_distance_pct, 4),
            stop_to_liq_buffer_pct=round(liq_check.stop_to_liq_buffer_pct, 4),
            was_capped_by_leverage=lev_alloc.was_capped_by_leverage,
        )

        # Onaylanan sinyalin kopyasını kesin kaldıraç ve miktarla zenginleştir
        enriched_signal = replace(
            signal,
            recommended_leverage=plan.leverage,
            position_size=plan.quantity,
        )

        return RiskDecision(
            approved=True,
            signal=enriched_signal,
            position_plan=plan,
            rejection_reasons=[],
            warnings=warnings,
        )