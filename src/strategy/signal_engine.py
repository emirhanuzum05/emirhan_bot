



























# """Çoklu zaman dilimli (1d/4h/1h/15m) kural tabanlı ana sinyal motoru.

# Sorumlulukları:
# 1. Veriyi hazırlama (indikatörler + piyasa yapısı + rejim)
# 2. Look-ahead bias'sız MTF hizalama (yalnızca kapanmış üst zaman dilimi mumları)
# 3. Koruma filtreleri: aşırı volatilite vetosu, 4h/1h trend rejimi, FULL_ALIGN, emtia hafta sonu, cooldown
# 4. Varlık profiline uyumlu ATR + yapı hibrit Stop-Loss, TP1/TP2/TP3 ve minimum R:R / S-R kontrolü
# 5. Her sinyal için açıklanabilir gerekçe listesi ve geçersizlik koşulu üretme
# """

# from __future__ import annotations

# from datetime import datetime, timedelta
# from typing import Literal

# import numpy as np
# import pandas as pd

# from src.core.config import AssetProfile, RiskSettings, StrategyConfig
# from src.core.time_utils import ensure_utc, ms_to_utc
# from src.indicators.pipeline import compute_ohlcv_indicators
# from src.indicators.structure import compute_market_structure
# from src.strategy.models import (
#     CategoryScore,
#     MTFAlignment,
#     SignalDirection,
#     TradeSignal,
# )
# from src.strategy.mtf import evaluate_mtf_alignment, get_latest_closed_row_pos
# from src.strategy.regime import MarketRegime, classify_market_regime
# from src.strategy.scoring import compute_weighted_score


# def prepare_timeframe_frame(
#     ohlcv_df: pd.DataFrame,
#     strategy_cfg: StrategyConfig,
#     funding_df: pd.DataFrame | None = None,
#     derivatives_df: pd.DataFrame | None = None,
#     include_derivatives: bool = False,
# ) -> pd.DataFrame:
#     """Tek bir zaman dilimi için indikatör + piyasa yapısı + rejim boru hattını çalıştırır."""
#     enriched = compute_ohlcv_indicators(
#         df=ohlcv_df,
#         params=strategy_cfg.indicators,
#         funding_df=funding_df,
#         derivatives_df=derivatives_df,
#         include_derivatives=include_derivatives,
#     )
#     structured = compute_market_structure(
#         df=enriched,
#         params=strategy_cfg.structure,
#     )
#     analyzed = classify_market_regime(
#         df=structured,
#         params=strategy_cfg.regime,
#     )
#     return analyzed.sort_values("close_time_ms").reset_index(drop=True)


# def is_commodity_weekend_window(dt_utc: datetime) -> bool:
#     """Altın/Brent spot piyasasının kapalı olduğu hafta sonu risk penceresini tespit eder.

#     Cuma 20:00 UTC ile Pazar 22:00 UTC arası hafta sonu boşluk/likidite riski kabul edilir.
#     """
#     utc_dt = ensure_utc(dt_utc)
#     weekday = utc_dt.weekday()  # 0=Pzt ... 4=Cum, 5=Cmt, 6=Paz
#     if weekday == 4 and utc_dt.hour >= 20:
#         return True
#     if weekday == 5:
#         return True
#     if weekday == 6 and utc_dt.hour < 22:
#         return True
#     return False


# class SignalEngine:
#     """Çoklu zaman dilimli sinyal üreten deterministik kural motoru."""

#     def __init__(
#         self,
#         strategy_cfg: StrategyConfig,
#         risk_cfg: RiskSettings,
#     ) -> None:
#         self.strategy_cfg = strategy_cfg
#         self.risk_cfg = risk_cfg

#     def _build_no_trade(
#         self,
#         asset: str,
#         profile: AssetProfile,
#         mtf: MTFAlignment,
#         candle_time_utc: datetime,
#         generated_at_utc: datetime,
#         veto_reasons: list[str],
#         score: float = 0.0,
#         category_scores: dict[str, CategoryScore] | None = None,
#         reasons: list[str] | None = None,
#     ) -> TradeSignal:
#         """Standart NO_TRADE karar nesnesi oluşturur."""
#         return TradeSignal(
#             asset=asset,
#             symbol=profile.symbol.upper(),
#             asset_class=profile.asset_class,
#             direction=SignalDirection.NO_TRADE,
#             score=score,
#             confidence_label="NONE",
#             mtf_alignment=mtf,
#             category_scores=category_scores or {},
#             entry_price=None,
#             entry_zone_low=None,
#             entry_zone_high=None,
#             stop_loss=None,
#             tp1=None,
#             tp2=None,
#             tp3=None,
#             stop_distance_pct=None,
#             rr_tp1=None,
#             rr_tp2=None,
#             rr_tp3=None,
#             risk_per_trade_pct=self.risk_cfg.risk_per_trade_pct,
#             max_leverage_cap=profile.max_leverage,
#             recommended_leverage=None,
#             position_size=None,
#             reasons=reasons or [],
#             veto_reasons=veto_reasons,
#             invalidation_condition="İşlem yok (NO_TRADE).",
#             candle_time_utc=candle_time_utc,
#             generated_at_utc=generated_at_utc,
#             valid_until_utc=generated_at_utc,
#         )

#     def _compute_trade_levels(
#         self,
#         direction: SignalDirection,
#         row_1h: pd.Series,
#         row_15m: pd.Series,
#         profile: AssetProfile | None = None,
#     ) -> tuple[
#         float, float, float, float, float, float, float, float, float, float, float, str
#     ]:
#         """ATR + yapısal swing hibrit Stop-Loss, giriş bölgesi ve TP1/TP2/TP3 seviyelerini hesaplar."""
#         lv = self.strategy_cfg.levels
#         entry = float(row_15m["close"])
#         atr_15m = float(row_15m["atr"])
#         atr_1h = float(row_1h["atr"])

#         zone_half = atr_15m * lv.entry_zone_atr_mult
#         entry_low = entry - zone_half
#         entry_high = entry + zone_half

#         base_sl_mult = (
#             profile.sl_atr_mult_override
#             if (profile is not None and profile.sl_atr_mult_override is not None)
#             else lv.sl_atr_mult
#         )
#         default_sl_dist = atr_1h * base_sl_mult
#         min_sl_dist = max(atr_1h * lv.min_sl_atr_mult, entry * (lv.min_stop_pct / 100.0))
#         eff_max_sl_mult = max(lv.max_sl_atr_mult, base_sl_mult + 0.5)
#         max_sl_dist = max(atr_1h * eff_max_sl_mult, min_sl_dist * 1.1)

#         is_long = direction == SignalDirection.LONG
#         swing_ref = (
#             row_15m.get("last_swing_low", np.nan)
#             if is_long
#             else row_15m.get("last_swing_high", np.nan)
#         )

#         sl_dist = default_sl_dist
#         sl_source = f"1h ATR ({base_sl_mult:.2f}x)"

#         if pd.notna(swing_ref) and np.isfinite(float(swing_ref)):
#             swing_val = float(swing_ref)
#             buffer = atr_15m * lv.swing_sl_buffer_atr_mult
#             candidate_sl = (swing_val - buffer) if is_long else (swing_val + buffer)
#             candidate_dist = (entry - candidate_sl) if is_long else (candidate_sl - entry)
#             if min_sl_dist <= candidate_dist <= max_sl_dist:
#                 sl_dist = candidate_dist
#                 sl_source = "15m onaylı swing + ATR tamponu"

#         sl_dist = float(max(min_sl_dist, min(sl_dist, max_sl_dist)))
#         stop_dist_pct = (sl_dist / entry) * 100.0

#         eff_tp1_rr = max(lv.tp1_rr, self.risk_cfg.min_risk_reward_ratio)
#         eff_tp2_rr = max(lv.tp2_rr, eff_tp1_rr + 0.5)
#         eff_tp3_rr = max(lv.tp3_rr, eff_tp2_rr + 0.5)

#         if is_long:
#             stop_loss = entry - sl_dist
#             tp1 = entry + sl_dist * eff_tp1_rr
#             tp2 = entry + sl_dist * eff_tp2_rr
#             tp3 = entry + sl_dist * eff_tp3_rr
#             invalidation = (
#                 f"15m kapanış {stop_loss:.4f} altına inerse ({sl_source}) veya "
#                 f"1h Supertrend düşüşe dönerse sinyal geçersizdir."
#             )
#         else:
#             stop_loss = entry + sl_dist
#             tp1 = entry - sl_dist * eff_tp1_rr
#             tp2 = entry - sl_dist * eff_tp2_rr
#             tp3 = entry - sl_dist * eff_tp3_rr
#             invalidation = (
#                 f"15m kapanış {stop_loss:.4f} üstüne çıkarsa ({sl_source}) veya "
#                 f"1h Supertrend yükselişe dönerse sinyal geçersizdir."
#             )

#         return (
#             entry,
#             entry_low,
#             entry_high,
#             stop_loss,
#             tp1,
#             tp2,
#             tp3,
#             stop_dist_pct,
#             eff_tp1_rr,
#             eff_tp2_rr,
#             eff_tp3_rr,
#             invalidation,
#         )

#     def evaluate_snapshot(
#         self,
#         asset: str,
#         profile: AssetProfile,
#         row_1d: pd.Series,
#         row_4h: pd.Series,
#         row_1h: pd.Series,
#         row_15m: pd.Series,
#         prev_15m: pd.Series | None = None,
#         external_veto_reasons: list[str] | None = None,
#         last_signal_time_by_dir: dict[SignalDirection, datetime] | None = None,
#     ) -> TradeSignal:
#         """4 zaman diliminin kapanmış tek bir anlık fotoğrafı üzerinden sinyal üretir."""
#         close_ms = int(row_15m["close_time_ms"])
#         open_ms = int(row_15m["open_time_ms"])
#         candle_time_utc = ms_to_utc(open_ms)
#         generated_at_utc = ms_to_utc(close_ms + 1)

#         mtf = evaluate_mtf_alignment(
#             row_1d=row_1d,
#             row_4h=row_4h,
#             row_1h=row_1h,
#             row_15m=row_15m,
#             allow_counter_trend=self.strategy_cfg.thresholds.allow_counter_trend,
#         )

#         # 1. Dış veto kontrolü (haber/Gemini veya ekonomik takvim kilidi)
#         if external_veto_reasons:
#             return self._build_no_trade(
#                 asset=asset,
#                 profile=profile,
#                 mtf=mtf,
#                 candle_time_utc=candle_time_utc,
#                 generated_at_utc=generated_at_utc,
#                 veto_reasons=list(external_veto_reasons),
#             )

#         # 2. Temel indikatör ısınma kontrolü
#         critical_values = [
#             row_15m.get("close"),
#             row_15m.get("atr"),
#             row_15m.get("rsi"),
#             row_15m.get("ema_20"),
#             row_15m.get("ema_50"),
#             row_1h.get("close"),
#             row_1h.get("atr"),
#             row_1h.get("rsi"),
#             row_1h.get("adx"),
#         ]
#         if any(pd.isna(v) or not np.isfinite(float(v)) for v in critical_values):
#             return self._build_no_trade(
#                 asset=asset,
#                 profile=profile,
#                 mtf=mtf,
#                 candle_time_utc=candle_time_utc,
#                 generated_at_utc=generated_at_utc,
#                 veto_reasons=["İndikatör ısınma dönemi tamamlanmadı (yetersiz geçmiş mum)."],
#             )

#         # 3. Emtia hafta sonu likidite / boşluk koruması
#         if (
#             profile.asset_class == "commodity"
#             and self.strategy_cfg.levels.block_commodity_weekend_signals
#             and is_commodity_weekend_window(generated_at_utc)
#         ):
#             return self._build_no_trade(
#                 asset=asset,
#                 profile=profile,
#                 mtf=mtf,
#                 candle_time_utc=candle_time_utc,
#                 generated_at_utc=generated_at_utc,
#                 veto_reasons=[
#                     "Emtia hafta sonu koruması: Spot piyasa kapalı (Cuma 20:00 - Pazar 22:00 UTC)."
#                 ],
#             )

#         # 4. Aşırı volatilite şoku vetosu
#         if (
#             mtf.setup_1h_regime == MarketRegime.HIGH_VOLATILITY.value
#             or mtf.entry_15m_regime == MarketRegime.HIGH_VOLATILITY.value
#         ):
#             return self._build_no_trade(
#                 asset=asset,
#                 profile=profile,
#                 mtf=mtf,
#                 candle_time_utc=candle_time_utc,
#                 generated_at_utc=generated_at_utc,
#                 veto_reasons=[
#                     f"Yüksek volatilite şoku vetosu (1h={mtf.setup_1h_regime}, 15m={mtf.entry_15m_regime})."
#                 ],
#             )

#         # 5a. 1h kurulum zaman dilimi trend rejimi şartı (yatay chop filtresi)
#         if self.strategy_cfg.thresholds.require_1h_trend_regime and mtf.setup_1h_regime not in (
#             MarketRegime.TREND_UP.value,
#             MarketRegime.TREND_DOWN.value,
#         ):
#             return self._build_no_trade(
#                 asset=asset,
#                 profile=profile,
#                 mtf=mtf,
#                 candle_time_utc=candle_time_utc,
#                 generated_at_utc=generated_at_utc,
#                 veto_reasons=[
#                     f"1h kurulum rejimi trendde değil ({mtf.setup_1h_regime}) -> yatay piyasada giriş engellendi."
#                 ],
#             )

#         # 5b. 4h makro zaman dilimi trend rejimi şartı (yatay dönem testere kalkanı)
#         if (
#             self.strategy_cfg.thresholds.require_4h_trend_regime
#             and not self.strategy_cfg.thresholds.allow_counter_trend
#             and mtf.macro_4h_regime
#             not in (
#                 MarketRegime.TREND_UP.value,
#                 MarketRegime.TREND_DOWN.value,
#             )
#         ):
#             return self._build_no_trade(
#                 asset=asset,
#                 profile=profile,
#                 mtf=mtf,
#                 candle_time_utc=candle_time_utc,
#                 generated_at_utc=generated_at_utc,
#                 veto_reasons=[
#                     f"4h makro rejimi trendde değil ({mtf.macro_4h_regime}) -> yatay makro piyasada giriş engellendi."
#                 ],
#             )

#         # 6a. MTF yön onayı yoksa NO_TRADE
#         if mtf.allowed_direction == SignalDirection.NO_TRADE:
#             return self._build_no_trade(
#                 asset=asset,
#                 profile=profile,
#                 mtf=mtf,
#                 candle_time_utc=candle_time_utc,
#                 generated_at_utc=generated_at_utc,
#                 veto_reasons=[mtf.summary],
#             )

#         # 6b. Sadece FULL_ALIGN zorunluluğu (düşük kaliteli PARTIAL_ALIGN kurulumlarını engelle)
#         if (
#             self.strategy_cfg.thresholds.require_full_alignment
#             and not self.strategy_cfg.thresholds.allow_counter_trend
#             and mtf.alignment_level != "FULL_ALIGN"
#         ):
#             return self._build_no_trade(
#                 asset=asset,
#                 profile=profile,
#                 mtf=mtf,
#                 candle_time_utc=candle_time_utc,
#                 generated_at_utc=generated_at_utc,
#                 veto_reasons=[
#                     f"Tam MTF uyumu (FULL_ALIGN) zorunlu; mevcut durum {mtf.alignment_level} -> pas geçildi."
#                 ],
#             )

#         candidate_dir = mtf.allowed_direction

#         # 6c. Tepeden/Dipten Kovalama Kalkanı (No-Chase / Overextension filtresi)
#         lv = self.strategy_cfg.levels
#         close_15m_val = float(row_15m["close"])
#         ema20_15m_val = float(row_15m["ema_20"])
#         rsi_15m_val = float(row_15m["rsi"])
#         atr_1h_val = float(row_1h["atr"])

#         if atr_1h_val > 0.0:
#             if candidate_dir == SignalDirection.LONG:
#                 stretch_1h = (close_15m_val - ema20_15m_val) / atr_1h_val
#                 if stretch_1h > lv.max_ema20_stretch_atr_1h:
#                     return self._build_no_trade(
#                         asset=asset,
#                         profile=profile,
#                         mtf=mtf,
#                         candle_time_utc=candle_time_utc,
#                         generated_at_utc=generated_at_utc,
#                         veto_reasons=[
#                             f"No-Chase (Tepeden kovalama engeli): Fiyat 15m EMA20'den "
#                             f"{stretch_1h:.2f}x 1h ATR yukarıda (limit: {lv.max_ema20_stretch_atr_1h:.2f}x)."
#                         ],
#                     )
#                 if rsi_15m_val > lv.max_entry_rsi_long:
#                     return self._build_no_trade(
#                         asset=asset,
#                         profile=profile,
#                         mtf=mtf,
#                         candle_time_utc=candle_time_utc,
#                         generated_at_utc=generated_at_utc,
#                         veto_reasons=[
#                             f"No-Chase (Aşırı alım): 15m RSI={rsi_15m_val:.1f} > {lv.max_entry_rsi_long:.1f}."
#                         ],
#                     )
#             else:
#                 stretch_1h = (ema20_15m_val - close_15m_val) / atr_1h_val
#                 if stretch_1h > lv.max_ema20_stretch_atr_1h:
#                     return self._build_no_trade(
#                         asset=asset,
#                         profile=profile,
#                         mtf=mtf,
#                         candle_time_utc=candle_time_utc,
#                         generated_at_utc=generated_at_utc,
#                         veto_reasons=[
#                             f"No-Chase (Dipten kovalama engeli): Fiyat 15m EMA20'den "
#                             f"{stretch_1h:.2f}x 1h ATR aşağıda (limit: {lv.max_ema20_stretch_atr_1h:.2f}x)."
#                         ],
#                     )
#                 if rsi_15m_val < lv.min_entry_rsi_short:
#                     return self._build_no_trade(
#                         asset=asset,
#                         profile=profile,
#                         mtf=mtf,
#                         candle_time_utc=candle_time_utc,
#                         generated_at_utc=generated_at_utc,
#                         veto_reasons=[
#                             f"No-Chase (Aşırı satım): 15m RSI={rsi_15m_val:.1f} < {lv.min_entry_rsi_short:.1f}."
#                         ],
#                     )
                
# # 6d. Simetrik Makro EMA200 Rejim Kalkanı (ayı rallisi LONG / boğa düzeltmesi SHORT filtresi)
#         ema200_mode = self.strategy_cfg.thresholds.macro_ema200_filter
#         if ema200_mode in ("4h", "1d") and not self.strategy_cfg.thresholds.allow_counter_trend:
#             macro_row = row_4h if ema200_mode == "4h" else row_1d
#             m_close = macro_row.get("close", np.nan)
#             m_ema200 = macro_row.get("ema_200", np.nan)
#             if (
#                 pd.notna(m_close)
#                 and pd.notna(m_ema200)
#                 and np.isfinite(float(m_close))
#                 and np.isfinite(float(m_ema200))
#             ):
#                 if candidate_dir == SignalDirection.LONG and float(m_close) < float(m_ema200):
#                     return self._build_no_trade(
#                         asset=asset,
#                         profile=profile,
#                         mtf=mtf,
#                         candle_time_utc=candle_time_utc,
#                         generated_at_utc=generated_at_utc,
#                         veto_reasons=[
#                             f"Makro EMA200 kalkanı: {ema200_mode} fiyat ({float(m_close):.2f}) "
#                             f"EMA200 ({float(m_ema200):.2f}) altında -> LONG engellendi."
#                         ],
#                     )
#                 if candidate_dir == SignalDirection.SHORT and float(m_close) > float(m_ema200):
#                     return self._build_no_trade(
#                         asset=asset,
#                         profile=profile,
#                         mtf=mtf,
#                         candle_time_utc=candle_time_utc,
#                         generated_at_utc=generated_at_utc,
#                         veto_reasons=[
#                             f"Makro EMA200 kalkanı: {ema200_mode} fiyat ({float(m_close):.2f}) "
#                             f"EMA200 ({float(m_ema200):.2f}) üstünde -> SHORT engellendi."
#                         ],
#                     )
                
#         # 7. Soğuma süresi (cooldown) kontrolü
#         cooldown_mins = self.strategy_cfg.cooldown.same_direction_minutes
#         if (
#             cooldown_mins > 0
#             and last_signal_time_by_dir is not None
#             and candidate_dir in last_signal_time_by_dir
#         ):
#             prev_ts = ensure_utc(last_signal_time_by_dir[candidate_dir])
#             elapsed_min = (generated_at_utc - prev_ts).total_seconds() / 60.0
#             if elapsed_min < cooldown_mins:
#                 return self._build_no_trade(
#                     asset=asset,
#                     profile=profile,
#                     mtf=mtf,
#                     candle_time_utc=candle_time_utc,
#                     generated_at_utc=generated_at_utc,
#                     veto_reasons=[
#                         f"Soğuma süresi (cooldown) aktif: Son {candidate_dir.value} sinyalinden "
#                         f"bu yana {elapsed_min:.0f}/{cooldown_mins} dk geçti."
#                     ],
#                 )

#         # 8. Ağırlıklı 5 kategori skorlaması
#         total_score, cat_scores, reasons = compute_weighted_score(
#             direction=candidate_dir,
#             profile=profile,
#             mtf=mtf,
#             weights=self.strategy_cfg.weights,
#             row_1h=row_1h,
#             row_15m=row_15m,
#             prev_15m=prev_15m,
#         )

#         effective_min_score = (
#             profile.min_score_override
#             if profile.min_score_override is not None
#             else self.strategy_cfg.thresholds.min_signal_score
#         )

#         if total_score < effective_min_score:
#             return self._build_no_trade(
#                 asset=asset,
#                 profile=profile,
#                 mtf=mtf,
#                 candle_time_utc=candle_time_utc,
#                 generated_at_utc=generated_at_utc,
#                 score=total_score,
#                 category_scores=cat_scores,
#                 reasons=reasons,
#                 veto_reasons=[
#                     f"Skor eşik altında ({total_score:.1f} < {effective_min_score:.1f})."
#                 ],
#             )

#         # 9. Giriş, SL ve TP seviyelerini hesapla
#         (
#             entry,
#             entry_low,
#             entry_high,
#             stop_loss,
#             tp1,
#             tp2,
#             tp3,
#             stop_dist_pct,
#             rr_tp1,
#             rr_tp2,
#             rr_tp3,
#             invalidation,
#         ) = self._compute_trade_levels(
#             direction=candidate_dir,
#             row_1h=row_1h,
#             row_15m=row_15m,
#             profile=profile,
#         )

#         # 10. Karşı 1h destek/dirence yeterli kâr alanı (S/R clearance) kontrolü
#         opposing_dist_pct = (
#             row_1h.get("dist_to_resistance_pct", np.nan)
#             if candidate_dir == SignalDirection.LONG
#             else row_1h.get("dist_to_support_pct", np.nan)
#         )
#         min_clearance = self.strategy_cfg.levels.min_sr_clearance_rr
#         if (
#             min_clearance > 0.0
#             and pd.notna(opposing_dist_pct)
#             and np.isfinite(float(opposing_dist_pct))
#             and stop_dist_pct > 0.0
#         ):
#             available_rr = float(opposing_dist_pct) / stop_dist_pct
#             if available_rr < min_clearance:
#                 wall = "dirence" if candidate_dir == SignalDirection.LONG else "desteğe"
#                 return self._build_no_trade(
#                     asset=asset,
#                     profile=profile,
#                     mtf=mtf,
#                     candle_time_utc=candle_time_utc,
#                     generated_at_utc=generated_at_utc,
#                     score=total_score,
#                     category_scores=cat_scores,
#                     reasons=reasons,
#                     veto_reasons=[
#                         f"S/R kâr alanı yetersiz: 1h {wall} mesafe {available_rr:.2f}R "
#                         f"(min {min_clearance:.2f}R gerekli)."
#                     ],
#                 )

#         # 11. Geçerli LONG / SHORT sinyali üret
#         confidence: Literal["STRONG", "MODERATE", "NONE"] = (
#             "STRONG"
#             if total_score >= self.strategy_cfg.thresholds.strong_signal_score
#             else "MODERATE"
#         )
#         valid_until = generated_at_utc + timedelta(
#             minutes=self.strategy_cfg.cooldown.signal_validity_minutes
#         )

#         return TradeSignal(
#             asset=asset,
#             symbol=profile.symbol.upper(),
#             asset_class=profile.asset_class,
#             direction=candidate_dir,
#             score=total_score,
#             confidence_label=confidence,
#             mtf_alignment=mtf,
#             category_scores=cat_scores,
#             entry_price=entry,
#             entry_zone_low=entry_low,
#             entry_zone_high=entry_high,
#             stop_loss=stop_loss,
#             tp1=tp1,
#             tp2=tp2,
#             tp3=tp3,
#             stop_distance_pct=stop_dist_pct,
#             rr_tp1=rr_tp1,
#             rr_tp2=rr_tp2,
#             rr_tp3=rr_tp3,
#             risk_per_trade_pct=self.risk_cfg.risk_per_trade_pct,
#             max_leverage_cap=profile.max_leverage,
#             recommended_leverage=None,
#             position_size=None,
#             reasons=reasons,
#             veto_reasons=[],
#             invalidation_condition=invalidation,
#             candle_time_utc=candle_time_utc,
#             generated_at_utc=generated_at_utc,
#             valid_until_utc=valid_until,
#         )

#     def scan_historical(
#         self,
#         asset: str,
#         profile: AssetProfile,
#         frames: dict[str, pd.DataFrame],
#         start_pos: int = 0,
#         end_pos: int | None = None,
#     ) -> list[TradeSignal]:
#         """Hazırlanmış 4 zaman dilimli veride kapanmış 15m mumlarını sırayla tarar."""
#         for tf in ("1d", "4h", "1h", "15m"):
#             if tf not in frames or frames[tf].empty:
#                 raise ValueError(f"scan_historical için '{tf}' verisi eksik veya boş.")

#         df_1d = frames["1d"]
#         df_4h = frames["4h"]
#         df_1h = frames["1h"]
#         df_15m = frames["15m"]

#         close_1d = df_1d["close_time_ms"].to_numpy(dtype=np.int64)
#         close_4h = df_4h["close_time_ms"].to_numpy(dtype=np.int64)
#         close_1h = df_1h["close_time_ms"].to_numpy(dtype=np.int64)
#         close_15m = df_15m["close_time_ms"].to_numpy(dtype=np.int64)

#         stop_idx = len(df_15m) if end_pos is None else min(end_pos, len(df_15m))
#         begin_idx = max(0, start_pos)

#         signals: list[TradeSignal] = []
#         last_signal_time: dict[SignalDirection, datetime] = {}

#         for i in range(begin_idx, stop_idx):
#             entry_close_ms = int(close_15m[i])

#             pos_1d = get_latest_closed_row_pos(close_1d, entry_close_ms)
#             pos_4h = get_latest_closed_row_pos(close_4h, entry_close_ms)
#             pos_1h = get_latest_closed_row_pos(close_1h, entry_close_ms)

#             if pos_1d is None or pos_4h is None or pos_1h is None:
#                 continue

#             row_15m = df_15m.iloc[i]
#             prev_15m = df_15m.iloc[i - 1] if i > 0 else None

#             sig = self.evaluate_snapshot(
#                 asset=asset,
#                 profile=profile,
#                 row_1d=df_1d.iloc[pos_1d],
#                 row_4h=df_4h.iloc[pos_4h],
#                 row_1h=df_1h.iloc[pos_1h],
#                 row_15m=row_15m,
#                 prev_15m=prev_15m,
#                 last_signal_time_by_dir=last_signal_time,
#             )
#             signals.append(sig)

#             if sig.is_actionable and sig.generated_at_utc is not None:
#                 last_signal_time[sig.direction] = sig.generated_at_utc

#         return signals

































"""Çoklu zaman dilimli (1d/4h/1h/15m) kural tabanlı ana sinyal motoru."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

import numpy as np
import pandas as pd

from src.core.config import AssetProfile, RiskSettings, StrategyConfig
from src.core.time_utils import ensure_utc, ms_to_utc
from src.indicators.pipeline import compute_ohlcv_indicators
from src.indicators.structure import compute_market_structure
from src.strategy.models import (
    CategoryScore,
    MTFAlignment,
    SignalDirection,
    TradeSignal,
)
from src.strategy.mtf import evaluate_mtf_alignment, get_latest_closed_row_pos
from src.strategy.regime import MarketRegime, classify_market_regime
from src.strategy.scoring import compute_weighted_score


def prepare_timeframe_frame(
    ohlcv_df: pd.DataFrame,
    strategy_cfg: StrategyConfig,
    funding_df: pd.DataFrame | None = None,
    derivatives_df: pd.DataFrame | None = None,
    include_derivatives: bool = False,
) -> pd.DataFrame:
    """Tek bir zaman dilimi için indikatör + piyasa yapısı + rejim boru hattını çalıştırır."""
    ind_params = strategy_cfg.indicators
    req_macro_ema = strategy_cfg.thresholds.macro_ema_period
    if req_macro_ema not in ind_params.ema_periods:
        ind_params = ind_params.model_copy(
            update={"ema_periods": sorted(set(ind_params.ema_periods) | {req_macro_ema})}
        )

    enriched = compute_ohlcv_indicators(
        df=ohlcv_df,
        params=ind_params,
        funding_df=funding_df,
        derivatives_df=derivatives_df,
        include_derivatives=include_derivatives,
    )
    structured = compute_market_structure(
        df=enriched,
        params=strategy_cfg.structure,
    )
    analyzed = classify_market_regime(
        df=structured,
        params=strategy_cfg.regime,
    )
    return analyzed.sort_values("close_time_ms").reset_index(drop=True)


def is_commodity_weekend_window(dt_utc: datetime) -> bool:
    """Altın/Brent spot piyasasının kapalı olduğu hafta sonu risk penceresini tespit eder."""
    utc_dt = ensure_utc(dt_utc)
    weekday = utc_dt.weekday()
    if weekday == 4 and utc_dt.hour >= 20:
        return True
    if weekday == 5:
        return True
    if weekday == 6 and utc_dt.hour < 22:
        return True
    return False


class SignalEngine:
    """Çoklu zaman dilimli sinyal üreten deterministik kural motoru."""

    def __init__(
        self,
        strategy_cfg: StrategyConfig,
        risk_cfg: RiskSettings,
    ) -> None:
        self.strategy_cfg = strategy_cfg
        self.risk_cfg = risk_cfg

    def _build_no_trade(
        self,
        asset: str,
        profile: AssetProfile,
        mtf: MTFAlignment,
        candle_time_utc: datetime,
        generated_at_utc: datetime,
        veto_reasons: list[str],
        score: float = 0.0,
        category_scores: dict[str, CategoryScore] | None = None,
        reasons: list[str] | None = None,
    ) -> TradeSignal:
        return TradeSignal(
            asset=asset,
            symbol=profile.symbol.upper(),
            asset_class=profile.asset_class,
            direction=SignalDirection.NO_TRADE,
            score=score,
            confidence_label="NONE",
            mtf_alignment=mtf,
            category_scores=category_scores or {},
            entry_price=None,
            entry_zone_low=None,
            entry_zone_high=None,
            stop_loss=None,
            tp1=None,
            tp2=None,
            tp3=None,
            stop_distance_pct=None,
            rr_tp1=None,
            rr_tp2=None,
            rr_tp3=None,
            risk_per_trade_pct=self.risk_cfg.risk_per_trade_pct,
            max_leverage_cap=profile.max_leverage,
            recommended_leverage=None,
            position_size=None,
            reasons=reasons or [],
            veto_reasons=veto_reasons,
            invalidation_condition="İşlem yok (NO_TRADE).",
            candle_time_utc=candle_time_utc,
            generated_at_utc=generated_at_utc,
            valid_until_utc=generated_at_utc,
        )

    def _compute_trade_levels(
        self,
        direction: SignalDirection,
        row_1h: pd.Series,
        row_15m: pd.Series,
        profile: AssetProfile | None = None,
    ) -> tuple[
        float, float, float, float, float, float, float, float, float, float, float, str
    ]:
        """ATR + yapısal swing hibrit Stop-Loss, giriş bölgesi ve TP1/TP2/TP3 seviyelerini hesaplar."""
        lv = self.strategy_cfg.levels
        entry = float(row_15m["close"])
        atr_15m = float(row_15m["atr"])
        atr_1h = float(row_1h["atr"])

        zone_half = atr_15m * lv.entry_zone_atr_mult
        entry_low = entry - zone_half
        entry_high = entry + zone_half

        base_sl_mult = (
            profile.sl_atr_mult_override
            if (profile is not None and profile.sl_atr_mult_override is not None)
            else lv.sl_atr_mult
        )
        eff_min_stop_pct = (
            profile.min_stop_pct_override
            if (profile is not None and profile.min_stop_pct_override is not None)
            else lv.min_stop_pct
        )
        default_sl_dist = atr_1h * base_sl_mult
        min_sl_dist = max(atr_1h * lv.min_sl_atr_mult, entry * (eff_min_stop_pct / 100.0))
        eff_max_sl_mult = max(lv.max_sl_atr_mult, base_sl_mult + 0.5)
        max_sl_dist = max(atr_1h * eff_max_sl_mult, min_sl_dist * 1.1)

        is_long = direction == SignalDirection.LONG
        swing_ref = (
            row_15m.get("last_swing_low", np.nan)
            if is_long
            else row_15m.get("last_swing_high", np.nan)
        )

        sl_dist = default_sl_dist
        sl_source = f"1h ATR ({base_sl_mult:.2f}x)"

        if pd.notna(swing_ref) and np.isfinite(float(swing_ref)):
            swing_val = float(swing_ref)
            buffer = atr_15m * lv.swing_sl_buffer_atr_mult
            candidate_sl = (swing_val - buffer) if is_long else (swing_val + buffer)
            candidate_dist = (entry - candidate_sl) if is_long else (candidate_sl - entry)
            if min_sl_dist <= candidate_dist <= max_sl_dist:
                sl_dist = candidate_dist
                sl_source = "15m onaylı swing + ATR tamponu"

        sl_dist = float(max(min_sl_dist, min(sl_dist, max_sl_dist)))
        stop_dist_pct = (sl_dist / entry) * 100.0

        eff_tp1_rr = max(lv.tp1_rr, self.risk_cfg.min_risk_reward_ratio)
        eff_tp2_rr = max(lv.tp2_rr, eff_tp1_rr + 0.5)
        eff_tp3_rr = max(lv.tp3_rr, eff_tp2_rr + 0.5)

        if is_long:
            stop_loss = entry - sl_dist
            tp1 = entry + sl_dist * eff_tp1_rr
            tp2 = entry + sl_dist * eff_tp2_rr
            tp3 = entry + sl_dist * eff_tp3_rr
            invalidation = (
                f"15m kapanış {stop_loss:.4f} altına inerse ({sl_source}) veya "
                f"1h Supertrend düşüşe dönerse sinyal geçersizdir."
            )
        else:
            stop_loss = entry + sl_dist
            tp1 = entry - sl_dist * eff_tp1_rr
            tp2 = entry - sl_dist * eff_tp2_rr
            tp3 = entry - sl_dist * eff_tp3_rr
            invalidation = (
                f"15m kapanış {stop_loss:.4f} üstüne çıkarsa ({sl_source}) veya "
                f"1h Supertrend yükselişe dönerse sinyal geçersizdir."
            )

        return (
            entry,
            entry_low,
            entry_high,
            stop_loss,
            tp1,
            tp2,
            tp3,
            stop_dist_pct,
            eff_tp1_rr,
            eff_tp2_rr,
            eff_tp3_rr,
            invalidation,
        )

    def evaluate_snapshot(
        self,
        asset: str,
        profile: AssetProfile,
        row_1d: pd.Series,
        row_4h: pd.Series,
        row_1h: pd.Series,
        row_15m: pd.Series,
        prev_15m: pd.Series | None = None,
        external_veto_reasons: list[str] | None = None,
        last_signal_time_by_dir: dict[SignalDirection, datetime] | None = None,
        funnel_tracker: SignalFunnelTracker | None = None,
    ) -> TradeSignal:
        """4 zaman diliminin kapanmış tek bir anlık fotoğrafı üzerinden sinyal üretir."""
        close_ms = int(row_15m["close_time_ms"])
        open_ms = int(row_15m["open_time_ms"])
        candle_time_utc = ms_to_utc(open_ms)
        generated_at_utc = ms_to_utc(close_ms + 1)

        mtf = evaluate_mtf_alignment(
            row_1d=row_1d,
            row_4h=row_4h,
            row_1h=row_1h,
            row_15m=row_15m,
            allow_counter_trend=self.strategy_cfg.thresholds.allow_counter_trend,
        )
        if funnel_tracker is not None:
            self._record_funnel_shadow(
                tracker=funnel_tracker,
                asset=asset,
                profile=profile,
                mtf=mtf,
                row_1d=row_1d,
                row_4h=row_4h,
                row_1h=row_1h,
                row_15m=row_15m,
                prev_15m=prev_15m,
                generated_at_utc=generated_at_utc,
                external_veto_reasons=external_veto_reasons,
                last_signal_time_by_dir=last_signal_time_by_dir,
            )

        # 1. Dış veto kontrolü
        if external_veto_reasons:
            return self._build_no_trade(
                asset=asset,
                profile=profile,
                mtf=mtf,
                candle_time_utc=candle_time_utc,
                generated_at_utc=generated_at_utc,
                veto_reasons=list(external_veto_reasons),
            )

        # 2. Temel indikatör ısınma kontrolü
        critical_values = [
            row_15m.get("close"),
            row_15m.get("atr"),
            row_15m.get("rsi"),
            row_15m.get("ema_20"),
            row_15m.get("ema_50"),
            row_1h.get("close"),
            row_1h.get("atr"),
            row_1h.get("rsi"),
            row_1h.get("adx"),
        ]
        if any(pd.isna(v) or not np.isfinite(float(v)) for v in critical_values):
            return self._build_no_trade(
                asset=asset,
                profile=profile,
                mtf=mtf,
                candle_time_utc=candle_time_utc,
                generated_at_utc=generated_at_utc,
                veto_reasons=["İndikatör ısınma dönemi tamamlanmadı (yetersiz geçmiş mum)."],
            )

        # 3. Emtia hafta sonu koruması
        if (
            profile.asset_class == "commodity"
            and self.strategy_cfg.levels.block_commodity_weekend_signals
            and is_commodity_weekend_window(generated_at_utc)
        ):
            return self._build_no_trade(
                asset=asset,
                profile=profile,
                mtf=mtf,
                candle_time_utc=candle_time_utc,
                generated_at_utc=generated_at_utc,
                veto_reasons=[
                    "Emtia hafta sonu koruması: Spot piyasa kapalı (Cuma 20:00 - Pazar 22:00 UTC)."
                ],
            )

        # 4. Aşırı volatilite şoku vetosu
        if (
            mtf.setup_1h_regime == MarketRegime.HIGH_VOLATILITY.value
            or mtf.entry_15m_regime == MarketRegime.HIGH_VOLATILITY.value
        ):
            return self._build_no_trade(
                asset=asset,
                profile=profile,
                mtf=mtf,
                candle_time_utc=candle_time_utc,
                generated_at_utc=generated_at_utc,
                veto_reasons=[
                    f"Yüksek volatilite şoku vetosu (1h={mtf.setup_1h_regime}, 15m={mtf.entry_15m_regime})."
                ],
            )

        # 5a. 1h trend rejimi şartı
        if self.strategy_cfg.thresholds.require_1h_trend_regime and mtf.setup_1h_regime not in (
            MarketRegime.TREND_UP.value,
            MarketRegime.TREND_DOWN.value,
        ):
            return self._build_no_trade(
                asset=asset,
                profile=profile,
                mtf=mtf,
                candle_time_utc=candle_time_utc,
                generated_at_utc=generated_at_utc,
                veto_reasons=[
                    f"1h kurulum rejimi trendde değil ({mtf.setup_1h_regime}) -> yatay piyasada giriş engellendi."
                ],
            )

        # 5b. 4h makro trend rejimi şartı
        if (
            self.strategy_cfg.thresholds.require_4h_trend_regime
            and not self.strategy_cfg.thresholds.allow_counter_trend
            and mtf.macro_4h_regime
            not in (
                MarketRegime.TREND_UP.value,
                MarketRegime.TREND_DOWN.value,
            )
        ):
            return self._build_no_trade(
                asset=asset,
                profile=profile,
                mtf=mtf,
                candle_time_utc=candle_time_utc,
                generated_at_utc=generated_at_utc,
                veto_reasons=[
                    f"4h makro rejimi trendde değil ({mtf.macro_4h_regime}) -> yatay makro piyasada giriş engellendi."
                ],
            )

        # 6a. MTF yön onayı
        if mtf.allowed_direction == SignalDirection.NO_TRADE:
            return self._build_no_trade(
                asset=asset,
                profile=profile,
                mtf=mtf,
                candle_time_utc=candle_time_utc,
                generated_at_utc=generated_at_utc,
                veto_reasons=[mtf.summary],
            )

        # 6b. FULL_ALIGN zorunluluğu
        if (
            self.strategy_cfg.thresholds.require_full_alignment
            and not self.strategy_cfg.thresholds.allow_counter_trend
            and mtf.alignment_level != "FULL_ALIGN"
        ):
            return self._build_no_trade(
                asset=asset,
                profile=profile,
                mtf=mtf,
                candle_time_utc=candle_time_utc,
                generated_at_utc=generated_at_utc,
                veto_reasons=[
                    f"Tam MTF uyumu (FULL_ALIGN) zorunlu; mevcut durum {mtf.alignment_level} -> pas geçildi."
                ],
            )

        candidate_dir = mtf.allowed_direction

        # 6c. Tepeden/Dipten Kovalama Kalkanı (No-Chase)
        lv = self.strategy_cfg.levels
        close_15m_val = float(row_15m["close"])
        ema20_15m_val = float(row_15m["ema_20"])
        rsi_15m_val = float(row_15m["rsi"])
        atr_1h_val = float(row_1h["atr"])

        if atr_1h_val > 0.0:
            if candidate_dir == SignalDirection.LONG:
                stretch_1h = (close_15m_val - ema20_15m_val) / atr_1h_val
                if stretch_1h > lv.max_ema20_stretch_atr_1h:
                    return self._build_no_trade(
                        asset=asset,
                        profile=profile,
                        mtf=mtf,
                        candle_time_utc=candle_time_utc,
                        generated_at_utc=generated_at_utc,
                        veto_reasons=[
                            f"No-Chase (Tepeden kovalama engeli): Fiyat 15m EMA20'den "
                            f"{stretch_1h:.2f}x 1h ATR yukarıda (limit: {lv.max_ema20_stretch_atr_1h:.2f}x)."
                        ],
                    )
                if rsi_15m_val > lv.max_entry_rsi_long:
                    return self._build_no_trade(
                        asset=asset,
                        profile=profile,
                        mtf=mtf,
                        candle_time_utc=candle_time_utc,
                        generated_at_utc=generated_at_utc,
                        veto_reasons=[
                            f"No-Chase (Aşırı alım): 15m RSI={rsi_15m_val:.1f} > {lv.max_entry_rsi_long:.1f}."
                        ],
                    )
            else:
                stretch_1h = (ema20_15m_val - close_15m_val) / atr_1h_val
                if stretch_1h > lv.max_ema20_stretch_atr_1h:
                    return self._build_no_trade(
                        asset=asset,
                        profile=profile,
                        mtf=mtf,
                        candle_time_utc=candle_time_utc,
                        generated_at_utc=generated_at_utc,
                        veto_reasons=[
                            f"No-Chase (Dipten kovalama engeli): Fiyat 15m EMA20'den "
                            f"{stretch_1h:.2f}x 1h ATR aşağıda (limit: {lv.max_ema20_stretch_atr_1h:.2f}x)."
                        ],
                    )
                if rsi_15m_val < lv.min_entry_rsi_short:
                    return self._build_no_trade(
                        asset=asset,
                        profile=profile,
                        mtf=mtf,
                        candle_time_utc=candle_time_utc,
                        generated_at_utc=generated_at_utc,
                        veto_reasons=[
                            f"No-Chase (Aşırı satım): 15m RSI={rsi_15m_val:.1f} < {lv.min_entry_rsi_short:.1f}."
                        ],
                    )

        # 6d. Simetrik Makro EMA Kalkanı (varsayılan EMA200; duyarlılık testi için 100/150/200 parametrik)
        ema_mode = self.strategy_cfg.thresholds.macro_ema200_filter
        ema_period = int(self.strategy_cfg.thresholds.macro_ema_period)
        if ema_mode in ("4h", "1d") and not self.strategy_cfg.thresholds.allow_counter_trend:
            macro_row = row_4h if ema_mode == "4h" else row_1d
            ema_col = f"ema_{ema_period}"
            m_close = macro_row.get("close", np.nan)
            m_ema = macro_row.get(ema_col, np.nan)
            if (
                pd.notna(m_close)
                and pd.notna(m_ema)
                and np.isfinite(float(m_close))
                and np.isfinite(float(m_ema))
            ):
                if candidate_dir == SignalDirection.LONG and float(m_close) < float(m_ema):
                    return self._build_no_trade(
                        asset=asset,
                        profile=profile,
                        mtf=mtf,
                        candle_time_utc=candle_time_utc,
                        generated_at_utc=generated_at_utc,
                        veto_reasons=[
                            f"Makro EMA{ema_period} kalkanı: {ema_mode} fiyat ({float(m_close):.2f}) "
                            f"EMA{ema_period} ({float(m_ema):.2f}) altında -> LONG engellendi."
                        ],
                    )
                if candidate_dir == SignalDirection.SHORT and float(m_close) > float(m_ema):
                    return self._build_no_trade(
                        asset=asset,
                        profile=profile,
                        mtf=mtf,
                        candle_time_utc=candle_time_utc,
                        generated_at_utc=generated_at_utc,
                        veto_reasons=[
                            f"Makro EMA{ema_period} kalkanı: {ema_mode} fiyat ({float(m_close):.2f}) "
                            f"EMA{ema_period} ({float(m_ema):.2f}) üstünde -> SHORT engellendi."
                        ],
                    )

        # 7. Soğuma süresi (cooldown) kontrolü
        cooldown_mins = self.strategy_cfg.cooldown.same_direction_minutes
        if (
            cooldown_mins > 0
            and last_signal_time_by_dir is not None
            and candidate_dir in last_signal_time_by_dir
        ):
            prev_ts = ensure_utc(last_signal_time_by_dir[candidate_dir])
            elapsed_min = (generated_at_utc - prev_ts).total_seconds() / 60.0
            if elapsed_min < cooldown_mins:
                return self._build_no_trade(
                    asset=asset,
                    profile=profile,
                    mtf=mtf,
                    candle_time_utc=candle_time_utc,
                    generated_at_utc=generated_at_utc,
                    veto_reasons=[
                        f"Soğuma süresi (cooldown) aktif: Son {candidate_dir.value} sinyalinden "
                        f"bu yana {elapsed_min:.0f}/{cooldown_mins} dk geçti."
                    ],
                )

        # 8. Ağırlıklı 5 kategori skorlaması
        total_score, cat_scores, reasons = compute_weighted_score(
            direction=candidate_dir,
            profile=profile,
            mtf=mtf,
            weights=self.strategy_cfg.weights,
            row_1h=row_1h,
            row_15m=row_15m,
            prev_15m=prev_15m,
            scoring_mode=self.strategy_cfg.thresholds.scoring_mode,
        )

        effective_min_score = (
            profile.min_score_override
            if profile.min_score_override is not None
            else self.strategy_cfg.thresholds.min_signal_score
        )

        if total_score < effective_min_score:
            return self._build_no_trade(
                asset=asset,
                profile=profile,
                mtf=mtf,
                candle_time_utc=candle_time_utc,
                generated_at_utc=generated_at_utc,
                score=total_score,
                category_scores=cat_scores,
                reasons=reasons,
                veto_reasons=[
                    f"Skor eşik altında ({total_score:.1f} < {effective_min_score:.1f})."
                ],
            )

        # 9. Giriş, SL ve TP seviyelerini hesapla
        (
            entry,
            entry_low,
            entry_high,
            stop_loss,
            tp1,
            tp2,
            tp3,
            stop_dist_pct,
            rr_tp1,
            rr_tp2,
            rr_tp3,
            invalidation,
        ) = self._compute_trade_levels(
            direction=candidate_dir,
            row_1h=row_1h,
            row_15m=row_15m,
            profile=profile,
        )

        # 10. Karşı 1h destek/dirence yeterli kâr alanı (S/R clearance) kontrolü
        opposing_dist_pct = (
            row_1h.get("dist_to_resistance_pct", np.nan)
            if candidate_dir == SignalDirection.LONG
            else row_1h.get("dist_to_support_pct", np.nan)
        )
        min_clearance = self.strategy_cfg.levels.min_sr_clearance_rr
        if (
            min_clearance > 0.0
            and pd.notna(opposing_dist_pct)
            and np.isfinite(float(opposing_dist_pct))
            and stop_dist_pct > 0.0
        ):
            available_rr = float(opposing_dist_pct) / stop_dist_pct
            if available_rr < min_clearance:
                wall = "dirence" if candidate_dir == SignalDirection.LONG else "desteğe"
                return self._build_no_trade(
                    asset=asset,
                    profile=profile,
                    mtf=mtf,
                    candle_time_utc=candle_time_utc,
                    generated_at_utc=generated_at_utc,
                    score=total_score,
                    category_scores=cat_scores,
                    reasons=reasons,
                    veto_reasons=[
                        f"S/R kâr alanı yetersiz: 1h {wall} mesafe {available_rr:.2f}R "
                        f"(min {min_clearance:.2f}R gerekli)."
                    ],
                )

        # 11. Geçerli LONG / SHORT sinyali üret
        confidence: Literal["STRONG", "MODERATE", "NONE"] = (
            "STRONG"
            if total_score >= self.strategy_cfg.thresholds.strong_signal_score
            else "MODERATE"
        )
        valid_until = generated_at_utc + timedelta(
            minutes=self.strategy_cfg.cooldown.signal_validity_minutes
        )

        return TradeSignal(
            asset=asset,
            symbol=profile.symbol.upper(),
            asset_class=profile.asset_class,
            direction=candidate_dir,
            score=total_score,
            confidence_label=confidence,
            mtf_alignment=mtf,
            category_scores=cat_scores,
            entry_price=entry,
            entry_zone_low=entry_low,
            entry_zone_high=entry_high,
            stop_loss=stop_loss,
            tp1=tp1,
            tp2=tp2,
            tp3=tp3,
            stop_distance_pct=stop_dist_pct,
            rr_tp1=rr_tp1,
            rr_tp2=rr_tp2,
            rr_tp3=rr_tp3,
            risk_per_trade_pct=self.risk_cfg.risk_per_trade_pct,
            max_leverage_cap=profile.max_leverage,
            recommended_leverage=None,
            position_size=None,
            reasons=reasons,
            veto_reasons=[],
            invalidation_condition=invalidation,
            candle_time_utc=candle_time_utc,
            generated_at_utc=generated_at_utc,
            valid_until_utc=valid_until,
        )


    def _record_funnel_shadow(
        self,
        *,
        tracker: SignalFunnelTracker,
        asset: str,
        profile: AssetProfile,
        mtf: MTFAlignment,
        row_1d: pd.Series,
        row_4h: pd.Series,
        row_1h: pd.Series,
        row_15m: pd.Series,
        prev_15m: pd.Series | None,
        generated_at_utc: datetime,
        external_veto_reasons: list[str] | None,
        last_signal_time_by_dir: dict[SignalDirection, datetime] | None,
    ) -> None:
        """Tum kapilari karar akisini etkilemeden golgede olcer (reached, vetoed, sole_blocker)."""
        failed: list[str] = []
        if external_veto_reasons:
            failed.append("01_external_veto")

        critical_values = [
            row_15m.get("close"), row_15m.get("atr"), row_15m.get("rsi"),
            row_15m.get("ema_20"), row_15m.get("ema_50"),
            row_1h.get("close"), row_1h.get("atr"), row_1h.get("rsi"), row_1h.get("adx"),
        ]
        if any(pd.isna(v) or not np.isfinite(float(v)) for v in critical_values):
            failed.append("02_warmup_nan")
            tracker.record(failed)
            return

        if (
            profile.asset_class == "commodity"
            and self.strategy_cfg.levels.block_commodity_weekend_signals
            and is_commodity_weekend_window(generated_at_utc)
        ):
            failed.append("03_commodity_weekend")

        if (
            mtf.setup_1h_regime == MarketRegime.HIGH_VOLATILITY.value
            or mtf.entry_15m_regime == MarketRegime.HIGH_VOLATILITY.value
        ):
            failed.append("04_high_volatility")

        if self.strategy_cfg.thresholds.require_1h_trend_regime and mtf.setup_1h_regime not in (
            MarketRegime.TREND_UP.value, MarketRegime.TREND_DOWN.value
        ):
            failed.append("05a_1h_trend_regime")

        if (
            self.strategy_cfg.thresholds.require_4h_trend_regime
            and not self.strategy_cfg.thresholds.allow_counter_trend
            and mtf.macro_4h_regime not in (MarketRegime.TREND_UP.value, MarketRegime.TREND_DOWN.value)
        ):
            failed.append("05b_4h_trend_regime")

        if mtf.allowed_direction == SignalDirection.NO_TRADE:
            failed.append("06a_mtf_direction")
            tracker.record(failed)
            return

        if (
            self.strategy_cfg.thresholds.require_full_alignment
            and not self.strategy_cfg.thresholds.allow_counter_trend
            and mtf.alignment_level != "FULL_ALIGN"
        ):
            failed.append("06b_full_alignment")

        candidate_dir = mtf.allowed_direction
        lv = self.strategy_cfg.levels
        close_15m_val = float(row_15m["close"])
        ema20_15m_val = float(row_15m["ema_20"])
        rsi_15m_val = float(row_15m["rsi"])
        atr_1h_val = float(row_1h["atr"])
        if atr_1h_val > 0.0:
            if candidate_dir == SignalDirection.LONG:
                if ((close_15m_val - ema20_15m_val) / atr_1h_val > lv.max_ema20_stretch_atr_1h) or (rsi_15m_val > lv.max_entry_rsi_long):
                    failed.append("06c_no_chase")
            else:
                if ((ema20_15m_val - close_15m_val) / atr_1h_val > lv.max_ema20_stretch_atr_1h) or (rsi_15m_val < lv.min_entry_rsi_short):
                    failed.append("06c_no_chase")

        ema_mode = self.strategy_cfg.thresholds.macro_ema200_filter
        ema_period = int(self.strategy_cfg.thresholds.macro_ema_period)
        if ema_mode in ("4h", "1d") and not self.strategy_cfg.thresholds.allow_counter_trend:
            macro_row = row_4h if ema_mode == "4h" else row_1d
            m_close = macro_row.get("close", np.nan)
            m_ema = macro_row.get(f"ema_{ema_period}", np.nan)
            if pd.notna(m_close) and pd.notna(m_ema) and np.isfinite(float(m_close)) and np.isfinite(float(m_ema)):
                if (candidate_dir == SignalDirection.LONG and float(m_close) < float(m_ema)) or (
                    candidate_dir == SignalDirection.SHORT and float(m_close) > float(m_ema)
                ):
                    failed.append("06d_macro_ema200")

        cooldown_mins = self.strategy_cfg.cooldown.same_direction_minutes
        if cooldown_mins > 0 and last_signal_time_by_dir is not None and candidate_dir in last_signal_time_by_dir:
            prev_ts = ensure_utc(last_signal_time_by_dir[candidate_dir])
            if (generated_at_utc - prev_ts).total_seconds() / 60.0 < cooldown_mins:
                failed.append("07_cooldown")

        total_score, _, _ = compute_weighted_score(
            direction=candidate_dir, profile=profile, mtf=mtf, weights=self.strategy_cfg.weights,
            row_1h=row_1h, row_15m=row_15m, prev_15m=prev_15m,
            scoring_mode=self.strategy_cfg.thresholds.scoring_mode,
        )
        eff_min = profile.min_score_override if profile.min_score_override is not None else self.strategy_cfg.thresholds.min_signal_score
        if total_score < eff_min:
            failed.append("08_min_score")

        _, _, _, _, _, _, _, stop_dist_pct, _, _, _, _ = self._compute_trade_levels(
            direction=candidate_dir, row_1h=row_1h, row_15m=row_15m, profile=profile,
        )
        opp_dist = row_1h.get("dist_to_resistance_pct", np.nan) if candidate_dir == SignalDirection.LONG else row_1h.get("dist_to_support_pct", np.nan)
        min_clr = self.strategy_cfg.levels.min_sr_clearance_rr
        if min_clr > 0.0 and pd.notna(opp_dist) and np.isfinite(float(opp_dist)) and stop_dist_pct > 0.0:
            if (float(opp_dist) / stop_dist_pct) < min_clr:
                failed.append("10_sr_clearance")

        tracker.record(failed)

    def scan_historical(
        self,
        asset: str,
        profile: AssetProfile,
        frames: dict[str, pd.DataFrame],
        start_pos: int = 0,
        end_pos: int | None = None,
    ) -> list[TradeSignal]:
        """Hazırlanmış 4 zaman dilimli veride kapanmış 15m mumlarını sırayla tarar."""
        for tf in ("1d", "4h", "1h", "15m"):
            if tf not in frames or frames[tf].empty:
                raise ValueError(f"scan_historical için '{tf}' verisi eksik veya boş.")

        df_1d = frames["1d"]
        df_4h = frames["4h"]
        df_1h = frames["1h"]
        df_15m = frames["15m"]

        close_1d = df_1d["close_time_ms"].to_numpy(dtype=np.int64)
        close_4h = df_4h["close_time_ms"].to_numpy(dtype=np.int64)
        close_1h = df_1h["close_time_ms"].to_numpy(dtype=np.int64)
        close_15m = df_15m["close_time_ms"].to_numpy(dtype=np.int64)

        stop_idx = len(df_15m) if end_pos is None else min(end_pos, len(df_15m))
        begin_idx = max(0, start_pos)

        signals: list[TradeSignal] = []
        last_signal_time: dict[SignalDirection, datetime] = {}

        for i in range(begin_idx, stop_idx):
            entry_close_ms = int(close_15m[i])

            pos_1d = get_latest_closed_row_pos(close_1d, entry_close_ms)
            pos_4h = get_latest_closed_row_pos(close_4h, entry_close_ms)
            pos_1h = get_latest_closed_row_pos(close_1h, entry_close_ms)

            if pos_1d is None or pos_4h is None or pos_1h is None:
                continue

            row_15m = df_15m.iloc[i]
            prev_15m = df_15m.iloc[i - 1] if i > 0 else None

            sig = self.evaluate_snapshot(
                asset=asset,
                profile=profile,
                row_1d=df_1d.iloc[pos_1d],
                row_4h=df_4h.iloc[pos_4h],
                row_1h=df_1h.iloc[pos_1h],
                row_15m=row_15m,
                prev_15m=prev_15m,
                last_signal_time_by_dir=last_signal_time,
            )
            signals.append(sig)

            if sig.is_actionable and sig.generated_at_utc is not None:
                last_signal_time[sig.direction] = sig.generated_at_utc

        return signals


class SignalFunnelTracker:
    """SignalEngine.evaluate_snapshot icin davranis degistirmeyen salt-okunur filtre hunisi sayaci."""

    GATES: tuple[str, ...] = (
        "01_external_veto",
        "02_warmup_nan",
        "03_commodity_weekend",
        "04_high_volatility",
        "05a_1h_trend_regime",
        "05b_4h_trend_regime",
        "06a_mtf_direction",
        "06b_full_alignment",
        "06c_no_chase",
        "06d_macro_ema200",
        "07_cooldown",
        "08_min_score",
        "10_sr_clearance",
    )

    def __init__(self) -> None:
        self.total_bars: int = 0
        self.passed_all: int = 0
        self.reached: dict[str, int] = {g: 0 for g in self.GATES}
        self.vetoed: dict[str, int] = {g: 0 for g in self.GATES}
        self.sole_blocker: dict[str, int] = {g: 0 for g in self.GATES}

    def record(self, failed_gates: list[str]) -> None:
        self.total_bars += 1
        failed_set = set(failed_gates)
        for g in self.GATES:
            self.reached[g] += 1
            if g in failed_set:
                self.vetoed[g] += 1
                break
        if not failed_gates:
            self.passed_all += 1
        elif len(failed_gates) == 1:
            self.sole_blocker[failed_gates[0]] += 1
