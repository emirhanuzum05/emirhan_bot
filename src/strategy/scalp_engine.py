# # """Beyin #2: Gün İçi Ortalamaya Dönüş (Intraday Mean-Reversion / Bounce Scalp) Motoru.

# # Ana Trend Motorundan (SignalEngine) tamamen bağımsız çalışır:
# # - Sert gün içi düşüş (%2.2+) veya VWAP'tan aşırı kopuş sonrası panik hacmi + likidite
# #   süpürme fitili + aşırı satım RSI birleştiğinde kısa vadeli tepki LONG sinyali üretir.
# # - Dikey +2.2%+ yükseliş sonrası tükeniş hacmi + üst fitil reddi + aşırı alım RSI
# #   birleştiğinde kısa vadeli düzeltme SHORT sinyali üretir.
# # - "Düşen bıçak" koruması: Fitil reddi veya yüksek hacim yoksa asla giriş vermez.
# # """

# # from __future__ import annotations

# # from datetime import datetime, timedelta
# # from typing import Literal

# # import numpy as np
# # import pandas as pd

# # from src.core.config import AssetProfile, RiskSettings, ScalpStrategyConfig
# # from src.core.time_utils import ensure_utc, ms_to_utc
# # from src.strategy.models import (
# #     CategoryScore,
# #     MTFAlignment,
# #     SignalDirection,
# #     TradeSignal,
# # )
# # from src.strategy.mtf import get_latest_closed_row_pos
# # from src.strategy.signal_engine import is_commodity_weekend_window


# # class ScalpMeanReversionEngine:
# #     """15m zaman diliminde istatistiksel aşırı uzama ve fitil reddi avlayan bağımsız scalp beyni."""

# #     def __init__(
# #         self,
# #         scalp_cfg: ScalpStrategyConfig,
# #         risk_cfg: RiskSettings,
# #     ) -> None:
# #         self.scalp_cfg = scalp_cfg
# #         self.risk_cfg = risk_cfg

# #     def _build_no_trade(
# #         self,
# #         asset: str,
# #         profile: AssetProfile,
# #         mtf: MTFAlignment,
# #         candle_time_utc: datetime,
# #         generated_at_utc: datetime,
# #         veto_reasons: list[str],
# #         score: float = 0.0,
# #         category_scores: dict[str, CategoryScore] | None = None,
# #         reasons: list[str] | None = None,
# #     ) -> TradeSignal:
# #         return TradeSignal(
# #             asset=asset,
# #             symbol=profile.symbol.upper(),
# #             asset_class=profile.asset_class,
# #             direction=SignalDirection.NO_TRADE,
# #             score=score,
# #             confidence_label="NONE",
# #             mtf_alignment=mtf,
# #             category_scores=category_scores or {},
# #             entry_price=None,
# #             entry_zone_low=None,
# #             entry_zone_high=None,
# #             stop_loss=None,
# #             tp1=None,
# #             tp2=None,
# #             tp3=None,
# #             stop_distance_pct=None,
# #             rr_tp1=None,
# #             rr_tp2=None,
# #             rr_tp3=None,
# #             risk_per_trade_pct=self.scalp_cfg.risk_per_trade_pct,
# #             max_leverage_cap=profile.max_leverage,
# #             recommended_leverage=None,
# #             position_size=None,
# #             reasons=reasons or [],
# #             veto_reasons=veto_reasons,
# #             invalidation_condition="Scalp fırsatı yok (NO_TRADE).",
# #             candle_time_utc=candle_time_utc,
# #             generated_at_utc=generated_at_utc,
# #             valid_until_utc=generated_at_utc,
# #         )

# #     def evaluate_snapshot(
# #         self,
# #         asset: str,
# #         profile: AssetProfile,
# #         row_15m: pd.Series,
# #         prev_15m: pd.Series | None = None,
# #         rolling_high_24h: float | None = None,
# #         rolling_low_24h: float | None = None,
# #         row_1h: pd.Series | None = None,
# #         external_veto_reasons: list[str] | None = None,
# #         last_scalp_time_by_dir: dict[SignalDirection, datetime] | None = None,
# #     ) -> TradeSignal:
# #         """Kapanmış tek bir 15m mumu üzerinden bağımsız tepki/scalp sinyali üretir."""
# #         close_ms = int(row_15m["close_time_ms"])
# #         open_ms = int(row_15m["open_time_ms"])
# #         candle_time_utc = ms_to_utc(open_ms)
# #         generated_at_utc = ms_to_utc(close_ms + 1)

# #         regime_1h = str(row_1h.get("regime", "RANGING")) if row_1h is not None else "RANGING"
# #         regime_15m = str(row_15m.get("regime", "RANGING"))

# #         base_mtf = MTFAlignment(
# #             macro_1d_bias=0,
# #             macro_4h_bias=0,
# #             setup_1h_bias=0,
# #             entry_15m_bias=0,
# #             macro_1d_regime="SCALP_24H",
# #             macro_4h_regime="MEAN_REVERSION",
# #             setup_1h_regime=regime_1h,
# #             entry_15m_regime=regime_15m,
# #             allowed_direction=SignalDirection.NO_TRADE,
# #             alignment_level="PARTIAL_ALIGN",
# #             summary="[SCALP TEPKİ] Tarama beklemede.",
# #         )

# #         if not self.scalp_cfg.enabled:
# #             return self._build_no_trade(
# #                 asset, profile, base_mtf, candle_time_utc, generated_at_utc,
# #                 ["Scalp motoru ayarlarda kapalı (scalp.enabled=false)."],
# #             )

# #         if external_veto_reasons:
# #             return self._build_no_trade(
# #                 asset, profile, base_mtf, candle_time_utc, generated_at_utc,
# #                 list(external_veto_reasons),
# #             )

# #         if profile.asset_class == "commodity" and is_commodity_weekend_window(generated_at_utc):
# #             return self._build_no_trade(
# #                 asset, profile, base_mtf, candle_time_utc, generated_at_utc,
# #                 ["Emtia hafta sonu likidite koruması aktif."],
# #             )

# #         # Temel fiyat ve indikatör doğrulaması
# #         req_fields = ["open", "high", "low", "close", "atr", "rsi", "ema_20", "vwap", "rel_volume"]
# #         if any(pd.isna(row_15m.get(f)) or not np.isfinite(float(row_15m.get(f))) for f in req_fields):
# #             return self._build_no_trade(
# #                 asset, profile, base_mtf, candle_time_utc, generated_at_utc,
# #                 ["Scalp indikatör ısınma dönemi tamamlanmadı."],
# #             )

# #         o_val = float(row_15m["open"])
# #         h_val = float(row_15m["high"])
# #         l_val = float(row_15m["low"])
# #         c_val = float(row_15m["close"])
# #         atr_15m = float(row_15m["atr"])
# #         rsi_15m = float(row_15m["rsi"])
# #         ema20_15m = float(row_15m["ema_20"])
# #         vwap_15m = float(row_15m["vwap"])
# #         rel_vol = float(row_15m["rel_volume"])
# #         bb_pct_b = float(row_15m.get("bb_percent_b", 0.5)) if pd.notna(row_15m.get("bb_percent_b")) else 0.5

# #         prev_rsi = (
# #             float(prev_15m["rsi"])
# #             if (prev_15m is not None and pd.notna(prev_15m.get("rsi")))
# #             else rsi_15m
# #         )

# #         candle_range = h_val - l_val
# #         if atr_15m <= 0.0 or candle_range <= 0.0:
# #             return self._build_no_trade(
# #                 asset, profile, base_mtf, candle_time_utc, generated_at_utc,
# #                 ["Sıfır mum aralığı veya geçersiz ATR."],
# #             )

# #         high_24h = float(rolling_high_24h) if rolling_high_24h is not None else h_val
# #         low_24h = float(rolling_low_24h) if rolling_low_24h is not None else l_val

# #         drop_from_high_pct = ((high_24h - c_val) / high_24h * 100.0) if high_24h > 0 else 0.0
# #         pump_from_low_pct = ((c_val - low_24h) / low_24h * 100.0) if low_24h > 0 else 0.0

# #         vwap_below_atr = (vwap_15m - c_val) / atr_15m
# #         vwap_above_atr = (c_val - vwap_15m) / atr_15m

# #         lower_wick = min(o_val, c_val) - l_val
# #         upper_wick = h_val - max(o_val, c_val)
# #         lower_wick_ratio = lower_wick / candle_range
# #         upper_wick_ratio = upper_wick / candle_range

# #         close_from_low_ratio = (c_val - l_val) / candle_range
# #         close_from_high_ratio = (h_val - c_val) / candle_range

# #         # LONG Tepki (Oversold Bounce) veya SHORT Tepki (Overbought Fade) adayı tespiti
# #         is_long_stretch = (
# #             drop_from_high_pct >= self.scalp_cfg.min_intraday_move_pct
# #             or vwap_below_atr >= self.scalp_cfg.min_vwap_atr_stretch
# #         )
# #         is_long_rsi = rsi_15m <= self.scalp_cfg.rsi_oversold or (
# #             prev_rsi <= self.scalp_cfg.rsi_oversold and rsi_15m > prev_rsi
# #         )
# #         is_long_rejection = (
# #             lower_wick_ratio >= self.scalp_cfg.min_wick_ratio
# #             and close_from_low_ratio >= 0.30
# #             and rel_vol >= self.scalp_cfg.min_rel_volume
# #         )

# #         is_short_stretch = (
# #             pump_from_low_pct >= self.scalp_cfg.min_intraday_move_pct
# #             or vwap_above_atr >= self.scalp_cfg.min_vwap_atr_stretch
# #         )
# #         is_short_rsi = rsi_15m >= self.scalp_cfg.rsi_overbought or (
# #             prev_rsi >= self.scalp_cfg.rsi_overbought and rsi_15m < prev_rsi
# #         )
# #         is_short_rejection = (
# #             upper_wick_ratio >= self.scalp_cfg.min_wick_ratio
# #             and close_from_high_ratio >= 0.30
# #             and rel_vol >= self.scalp_cfg.min_rel_volume
# #         )

# #         candidate_dir = SignalDirection.NO_TRADE
# #         if is_long_stretch and is_long_rsi and is_long_rejection:
# #             candidate_dir = SignalDirection.LONG
# #         elif is_short_stretch and is_short_rsi and is_short_rejection:
# #             candidate_dir = SignalDirection.SHORT
# #         else:
# #             return self._build_no_trade(
# #                 asset, profile, base_mtf, candle_time_utc, generated_at_utc,
# #                 ["Scalp aşırı uzama + panik hacmi + fitil reddi şartları oluşmadı."],
# #             )

# #         # Bağımsız Scalp Cooldown kontrolü
# #         cd_mins = self.scalp_cfg.cooldown_minutes
# #         if (
# #             cd_mins > 0
# #             and last_scalp_time_by_dir is not None
# #             and candidate_dir in last_scalp_time_by_dir
# #         ):
# #             prev_ts = ensure_utc(last_scalp_time_by_dir[candidate_dir])
# #             elapsed_min = (generated_at_utc - prev_ts).total_seconds() / 60.0
# #             if elapsed_min < cd_mins:
# #                 return self._build_no_trade(
# #                     asset, profile, base_mtf, candle_time_utc, generated_at_utc,
# #                     [f"Scalp cooldown aktif ({elapsed_min:.0f}/{cd_mins} dk)."],
# #                 )

# #         # 0-100 Scalp Kalite Skoru Hesaplama
# #         is_long = candidate_dir == SignalDirection.LONG
# #         stretch_atr = vwap_below_atr if is_long else vwap_above_atr
# #         move_pct = drop_from_high_pct if is_long else pump_from_low_pct
# #         wick_ratio = lower_wick_ratio if is_long else upper_wick_ratio

# #         # 1. Aşırı Uzama Skoru (max 35 puan)
# #         stretch_pts = min(20.0, max(0.0, (stretch_atr / 2.6) * 20.0))
# #         move_pts = min(15.0, max(0.0, (move_pct / 4.0) * 15.0))
# #         score_stretch = stretch_pts + move_pts

# #         # 2. Teslimiyet Hacmi + Fitil Reddi Skoru (max 35 puan)
# #         vol_pts = min(18.0, max(0.0, ((rel_vol - 1.0) / 2.2) * 18.0))
# #         wick_pts = min(17.0, max(0.0, (wick_ratio / 0.65) * 17.0))
# #         score_rejection = vol_pts + wick_pts

# #         # 3. RSI & Bollinger Ekstrem Skoru (max 20 puan)
# #         rsi_depth = (
# #             max(0.0, 35.0 - min(rsi_15m, prev_rsi)) / 20.0
# #             if is_long
# #             else max(0.0, max(rsi_15m, prev_rsi) - 65.0) / 20.0
# #         )
# #         bb_extreme = max(0.0, -bb_pct_b) if is_long else max(0.0, bb_pct_b - 1.0)
# #         score_osc = min(14.0, rsi_depth * 14.0) + min(6.0, bb_extreme * 12.0)

# #         # 4. Türev Sıkışma Bonusu (max 10 puan; emtiada nötr 5 puan)
# #         score_deriv = 5.0
# #         if profile.uses_derivatives_data:
# #             fz = row_15m.get("funding_zscore", np.nan)
# #             oi_chg = row_15m.get("oi_change_pct", np.nan)
# #             bonus = 4.0
# #             if pd.notna(fz) and np.isfinite(float(fz)):
# #                 if (is_long and float(fz) < -0.5) or ((not is_long) and float(fz) > 0.5):
# #                     bonus += 3.0
# #             if pd.notna(oi_chg) and np.isfinite(float(oi_chg)) and float(oi_chg) < -0.3:
# #                 bonus += 3.0
# #             score_deriv = min(10.0, bonus)

# #         total_score = round(float(min(100.0, score_stretch + score_rejection + score_osc + score_deriv)), 2)

# #         reasons = [
# #             f"[SCALP TEPKİ] 24s hareket: %{move_pct:.2f} | VWAP sapması: {stretch_atr:.2f}x ATR.",
# #             f"Teslimiyet hacmi: {rel_vol:.2f}x ortalama | Fitil reddi: %{wick_ratio * 100.0:.0f}.",
# #             f"15m RSI ekstrem: {rsi_15m:.1f} (önceki: {prev_rsi:.1f}) | Hedef: EMA20 ({ema20_15m:.2f}) / VWAP ({vwap_15m:.2f}).",
# #         ]

# #         mtf_ok = MTFAlignment(
# #             macro_1d_bias=0,
# #             macro_4h_bias=0,
# #             setup_1h_bias=1 if is_long else -1,
# #             entry_15m_bias=1 if is_long else -1,
# #             macro_1d_regime="SCALP_24H",
# #             macro_4h_regime="MEAN_REVERSION",
# #             setup_1h_regime=regime_1h,
# #             entry_15m_regime=regime_15m,
# #             allowed_direction=candidate_dir,
# #             alignment_level="PARTIAL_ALIGN",
# #             summary=f"[SCALP TEPKİ] {candidate_dir.value} (%{move_pct:.1f} uzama + {rel_vol:.1f}x hacim)",
# #         )

# #         if total_score < self.scalp_cfg.min_signal_score:
# #             return self._build_no_trade(
# #                 asset, profile, mtf_ok, candle_time_utc, generated_at_utc,
# #                 [f"Scalp skoru eşik altında ({total_score:.1f} < {self.scalp_cfg.min_signal_score:.1f})."],
# #                 score=total_score,
# #                 reasons=reasons,
# #             )

# #         # Fitil ucuna dayalı sıkı Stop-Loss ve ortalamaya dönüş TP1/TP2/TP3 seviyeleri
# #         entry = c_val
# #         buffer = atr_15m * self.scalp_cfg.wick_sl_buffer_atr_mult
# #         min_sl_dist = max(atr_15m * self.scalp_cfg.min_sl_atr_mult, entry * 0.0025)
# #         max_sl_dist = max(atr_15m * self.scalp_cfg.max_sl_atr_mult, min_sl_dist * 1.1)

# #         if is_long:
# #             raw_sl = l_val - buffer
# #             sl_dist = float(max(min_sl_dist, min(entry - raw_sl, max_sl_dist)))
# #             stop_loss = entry - sl_dist
# #             tp1 = entry + sl_dist * self.scalp_cfg.tp1_rr
# #             tp2 = entry + sl_dist * self.scalp_cfg.tp2_rr
# #             tp3 = entry + sl_dist * self.scalp_cfg.tp3_rr
# #             invalidation = f"[SCALP] 15m kapanış fitil dibi {stop_loss:.4f} altına inerse tepki kurulumu iptaldir."
# #         else:
# #             raw_sl = h_val + buffer
# #             sl_dist = float(max(min_sl_dist, min(raw_sl - entry, max_sl_dist)))
# #             stop_loss = entry + sl_dist
# #             tp1 = entry - sl_dist * self.scalp_cfg.tp1_rr
# #             tp2 = entry - sl_dist * self.scalp_cfg.tp2_rr
# #             tp3 = entry - sl_dist * self.scalp_cfg.tp3_rr
# #             invalidation = f"[SCALP] 15m kapanış fitil tepesi {stop_loss:.4f} üstüne çıkarsa tepki kurulumu iptaldir."

# #         stop_dist_pct = (sl_dist / entry) * 100.0
# #         zone_half = atr_15m * 0.12
# #         confidence: Literal["STRONG", "MODERATE", "NONE"] = (
# #             "STRONG" if total_score >= 80.0 else "MODERATE"
# #         )

# #         return TradeSignal(
# #             asset=asset,
# #             symbol=profile.symbol.upper(),
# #             asset_class=profile.asset_class,
# #             direction=candidate_dir,
# #             score=total_score,
# #             confidence_label=confidence,
# #             mtf_alignment=mtf_ok,
# #             category_scores={},
# #             entry_price=entry,
# #             entry_zone_low=entry - zone_half,
# #             entry_zone_high=entry + zone_half,
# #             stop_loss=stop_loss,
# #             tp1=tp1,
# #             tp2=tp2,
# #             tp3=tp3,
# #             stop_distance_pct=stop_dist_pct,
# #             rr_tp1=self.scalp_cfg.tp1_rr,
# #             rr_tp2=self.scalp_cfg.tp2_rr,
# #             rr_tp3=self.scalp_cfg.tp3_rr,
# #             risk_per_trade_pct=self.scalp_cfg.risk_per_trade_pct,
# #             max_leverage_cap=profile.max_leverage,
# #             recommended_leverage=None,
# #             position_size=None,
# #             reasons=reasons,
# #             veto_reasons=[],
# #             invalidation_condition=invalidation,
# #             candle_time_utc=candle_time_utc,
# #             generated_at_utc=generated_at_utc,
# #             valid_until_utc=generated_at_utc + timedelta(minutes=self.scalp_cfg.validity_minutes),
# #         )

# #     def scan_historical(
# #         self,
# #         asset: str,
# #         profile: AssetProfile,
# #         df_15m: pd.DataFrame,
# #         df_1h: pd.DataFrame | None = None,
# #         start_pos: int = 100,
# #         end_pos: int | None = None,
# #     ) -> list[TradeSignal]:
# #         """Look-ahead bias olmadan geçmiş 15m mumlarında bağımsız scalp fırsatlarını tarar."""
# #         if df_15m.empty:
# #             return []

# #         close_15m = df_15m["close_time_ms"].to_numpy(dtype=np.int64)
# #         high_15m = df_15m["high"].to_numpy(dtype=float)
# #         low_15m = df_15m["low"].to_numpy(dtype=float)
# #         close_1h = (
# #             df_1h["close_time_ms"].to_numpy(dtype=np.int64)
# #             if (df_1h is not None and not df_1h.empty)
# #             else None
# #         )

# #         stop_idx = len(df_15m) if end_pos is None else min(end_pos, len(df_15m))
# #         begin_idx = max(1, start_pos)

# #         signals: list[TradeSignal] = []
# #         last_time: dict[SignalDirection, datetime] = {}

# #         for i in range(begin_idx, stop_idx):
# #             w_start = max(0, i - 95)
# #             r_high = float(np.max(high_15m[w_start : i + 1]))
# #             r_low = float(np.min(low_15m[w_start : i + 1]))

# #             row_1h = None
# #             if close_1h is not None and df_1h is not None:
# #                 pos_1h = get_latest_closed_row_pos(close_1h, int(close_15m[i]))
# #                 if pos_1h is not None:
# #                     row_1h = df_1h.iloc[pos_1h]

# #             sig = self.evaluate_snapshot(
# #                 asset=asset,
# #                 profile=profile,
# #                 row_15m=df_15m.iloc[i],
# #                 prev_15m=df_15m.iloc[i - 1],
# #                 rolling_high_24h=r_high,
# #                 rolling_low_24h=r_low,
# #                 row_1h=row_1h,
# #                 last_scalp_time_by_dir=last_time,
# #             )
# #             signals.append(sig)
# #             if sig.is_actionable and sig.generated_at_utc is not None:
# #                 last_time[sig.direction] = sig.generated_at_utc

# #         return signals






























# """Beyin #2: Gün İçi Ortalamaya Dönüş (Intraday Mean-Reversion / Bounce Scalp) Motoru.

# Ana Trend Motorundan (SignalEngine) tamamen bağımsız çalışır:
# - Sert gün içi düşüş (%2.2+) veya VWAP'tan aşırı kopuş sonrası panik hacmi + likidite
#   süpürme fitili + aşırı satım RSI birleştiğinde kısa vadeli tepki LONG sinyali üretir.
# - Dikey +2.2%+ yükseliş sonrası tükeniş hacmi + üst fitil reddi + aşırı alım RSI
#   birleştiğinde kısa vadeli düzeltme SHORT sinyali üretir.
# - Stop-loss ASLA fitil ucunun içine çekilmez; fitil çok genişse kurulum reddedilir.
# """

# from __future__ import annotations

# from datetime import datetime, timedelta
# from typing import Literal

# import numpy as np
# import pandas as pd

# from src.core.config import AssetProfile, RiskSettings, ScalpStrategyConfig
# from src.core.time_utils import ensure_utc, ms_to_utc
# from src.strategy.models import (
#     CategoryScore,
#     MTFAlignment,
#     SignalDirection,
#     TradeSignal,
# )
# from src.strategy.mtf import get_latest_closed_row_pos
# from src.strategy.signal_engine import is_commodity_weekend_window


# class ScalpMeanReversionEngine:
#     """15m zaman diliminde istatistiksel aşırı uzama ve fitil reddi avlayan bağımsız scalp beyni."""

#     def __init__(
#         self,
#         scalp_cfg: ScalpStrategyConfig,
#         risk_cfg: RiskSettings,
#     ) -> None:
#         self.scalp_cfg = scalp_cfg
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
#             risk_per_trade_pct=self.scalp_cfg.risk_per_trade_pct,
#             max_leverage_cap=profile.max_leverage,
#             recommended_leverage=None,
#             position_size=None,
#             reasons=reasons or [],
#             veto_reasons=veto_reasons,
#             invalidation_condition="Scalp fırsatı yok (NO_TRADE).",
#             candle_time_utc=candle_time_utc,
#             generated_at_utc=generated_at_utc,
#             valid_until_utc=generated_at_utc,
#         )

#     def evaluate_snapshot(
#         self,
#         asset: str,
#         profile: AssetProfile,
#         row_15m: pd.Series,
#         prev_15m: pd.Series | None = None,
#         rolling_high_24h: float | None = None,
#         rolling_low_24h: float | None = None,
#         row_1h: pd.Series | None = None,
#         external_veto_reasons: list[str] | None = None,
#         last_scalp_time_by_dir: dict[SignalDirection, datetime] | None = None,
#     ) -> TradeSignal:
#         """Kapanmış tek bir 15m mumu üzerinden bağımsız tepki/scalp sinyali üretir."""
#         close_ms = int(row_15m["close_time_ms"])
#         open_ms = int(row_15m["open_time_ms"])
#         candle_time_utc = ms_to_utc(open_ms)
#         generated_at_utc = ms_to_utc(close_ms + 1)

#         regime_1h = str(row_1h.get("regime", "RANGING")) if row_1h is not None else "RANGING"
#         regime_15m = str(row_15m.get("regime", "RANGING"))

#         base_mtf = MTFAlignment(
#             macro_1d_bias=0,
#             macro_4h_bias=0,
#             setup_1h_bias=0,
#             entry_15m_bias=0,
#             macro_1d_regime="SCALP_24H",
#             macro_4h_regime="MEAN_REVERSION",
#             setup_1h_regime=regime_1h,
#             entry_15m_regime=regime_15m,
#             allowed_direction=SignalDirection.NO_TRADE,
#             alignment_level="PARTIAL_ALIGN",
#             summary="[SCALP TEPKİ] Tarama beklemede.",
#         )

#         if not self.scalp_cfg.enabled:
#             return self._build_no_trade(
#                 asset, profile, base_mtf, candle_time_utc, generated_at_utc,
#                 ["Scalp motoru ayarlarda kapalı (scalp.enabled=false)."],
#             )

#         if external_veto_reasons:
#             return self._build_no_trade(
#                 asset, profile, base_mtf, candle_time_utc, generated_at_utc,
#                 list(external_veto_reasons),
#             )

#         if profile.asset_class == "commodity" and is_commodity_weekend_window(generated_at_utc):
#             return self._build_no_trade(
#                 asset, profile, base_mtf, candle_time_utc, generated_at_utc,
#                 ["Emtia hafta sonu likidite koruması aktif."],
#             )

#         req_fields = ["open", "high", "low", "close", "atr", "rsi", "ema_20", "vwap", "rel_volume"]
#         if any(pd.isna(row_15m.get(f)) or not np.isfinite(float(row_15m.get(f))) for f in req_fields):
#             return self._build_no_trade(
#                 asset, profile, base_mtf, candle_time_utc, generated_at_utc,
#                 ["Scalp indikatör ısınma dönemi tamamlanmadı."],
#             )

#         o_val = float(row_15m["open"])
#         h_val = float(row_15m["high"])
#         l_val = float(row_15m["low"])
#         c_val = float(row_15m["close"])
#         atr_15m = float(row_15m["atr"])
#         rsi_15m = float(row_15m["rsi"])
#         ema20_15m = float(row_15m["ema_20"])
#         vwap_15m = float(row_15m["vwap"])
#         rel_vol = float(row_15m["rel_volume"])
#         bb_pct_b = float(row_15m.get("bb_percent_b", 0.5)) if pd.notna(row_15m.get("bb_percent_b")) else 0.5

#         prev_rsi = (
#             float(prev_15m["rsi"])
#             if (prev_15m is not None and pd.notna(prev_15m.get("rsi")))
#             else rsi_15m
#         )

#         candle_range = h_val - l_val
#         if atr_15m <= 0.0 or candle_range <= 0.0:
#             return self._build_no_trade(
#                 asset, profile, base_mtf, candle_time_utc, generated_at_utc,
#                 ["Sıfır mum aralığı veya geçersiz ATR."],
#             )

#         high_24h = float(rolling_high_24h) if rolling_high_24h is not None else h_val
#         low_24h = float(rolling_low_24h) if rolling_low_24h is not None else l_val

#         drop_from_high_pct = ((high_24h - c_val) / high_24h * 100.0) if high_24h > 0 else 0.0
#         pump_from_low_pct = ((c_val - low_24h) / low_24h * 100.0) if low_24h > 0 else 0.0

#         vwap_below_atr = (vwap_15m - c_val) / atr_15m
#         vwap_above_atr = (c_val - vwap_15m) / atr_15m

#         lower_wick = min(o_val, c_val) - l_val
#         upper_wick = h_val - max(o_val, c_val)
#         lower_wick_ratio = lower_wick / candle_range
#         upper_wick_ratio = upper_wick / candle_range

#         close_from_low_ratio = (c_val - l_val) / candle_range
#         close_from_high_ratio = (h_val - c_val) / candle_range

#         is_long_stretch = (
#             drop_from_high_pct >= self.scalp_cfg.min_intraday_move_pct
#             or vwap_below_atr >= self.scalp_cfg.min_vwap_atr_stretch
#         )
#         is_long_rsi = rsi_15m <= self.scalp_cfg.rsi_oversold or (
#             prev_rsi <= self.scalp_cfg.rsi_oversold and rsi_15m > prev_rsi
#         )
#         is_long_rejection = (
#             lower_wick_ratio >= self.scalp_cfg.min_wick_ratio
#             and close_from_low_ratio >= 0.30
#             and rel_vol >= self.scalp_cfg.min_rel_volume
#         )

#         is_short_stretch = (
#             pump_from_low_pct >= self.scalp_cfg.min_intraday_move_pct
#             or vwap_above_atr >= self.scalp_cfg.min_vwap_atr_stretch
#         )
#         is_short_rsi = rsi_15m >= self.scalp_cfg.rsi_overbought or (
#             prev_rsi >= self.scalp_cfg.rsi_overbought and rsi_15m < prev_rsi
#         )
#         is_short_rejection = (
#             upper_wick_ratio >= self.scalp_cfg.min_wick_ratio
#             and close_from_high_ratio >= 0.30
#             and rel_vol >= self.scalp_cfg.min_rel_volume
#         )

#         candidate_dir = SignalDirection.NO_TRADE
#         if is_long_stretch and is_long_rsi and is_long_rejection:
#             candidate_dir = SignalDirection.LONG
#         elif is_short_stretch and is_short_rsi and is_short_rejection:
#             candidate_dir = SignalDirection.SHORT
#         else:
#             return self._build_no_trade(
#                 asset, profile, base_mtf, candle_time_utc, generated_at_utc,
#                 ["Scalp aşırı uzama + panik hacmi + fitil reddi şartları oluşmadı."],
#             )

#         cd_mins = self.scalp_cfg.cooldown_minutes
#         if (
#             cd_mins > 0
#             and last_scalp_time_by_dir is not None
#             and candidate_dir in last_scalp_time_by_dir
#         ):
#             prev_ts = ensure_utc(last_scalp_time_by_dir[candidate_dir])
#             elapsed_min = (generated_at_utc - prev_ts).total_seconds() / 60.0
#             if elapsed_min < cd_mins:
#                 return self._build_no_trade(
#                     asset, profile, base_mtf, candle_time_utc, generated_at_utc,
#                     [f"Scalp cooldown aktif ({elapsed_min:.0f}/{cd_mins} dk)."],
#                 )

#         is_long = candidate_dir == SignalDirection.LONG
#         stretch_atr = vwap_below_atr if is_long else vwap_above_atr
#         move_pct = drop_from_high_pct if is_long else pump_from_low_pct
#         wick_ratio = lower_wick_ratio if is_long else upper_wick_ratio

#         stretch_pts = min(20.0, max(0.0, (stretch_atr / 2.6) * 20.0))
#         move_pts = min(15.0, max(0.0, (move_pct / 4.0) * 15.0))
#         score_stretch = stretch_pts + move_pts

#         vol_pts = min(18.0, max(0.0, ((rel_vol - 1.0) / 2.2) * 18.0))
#         wick_pts = min(17.0, max(0.0, (wick_ratio / 0.65) * 17.0))
#         score_rejection = vol_pts + wick_pts

#         rsi_depth = (
#             max(0.0, 35.0 - min(rsi_15m, prev_rsi)) / 20.0
#             if is_long
#             else max(0.0, max(rsi_15m, prev_rsi) - 65.0) / 20.0
#         )
#         bb_extreme = max(0.0, -bb_pct_b) if is_long else max(0.0, bb_pct_b - 1.0)
#         score_osc = min(14.0, rsi_depth * 14.0) + min(6.0, bb_extreme * 12.0)

#         score_deriv = 5.0
#         if profile.uses_derivatives_data:
#             fz = row_15m.get("funding_zscore", np.nan)
#             oi_chg = row_15m.get("oi_change_pct", np.nan)
#             bonus = 4.0
#             if pd.notna(fz) and np.isfinite(float(fz)):
#                 if (is_long and float(fz) < -0.5) or ((not is_long) and float(fz) > 0.5):
#                     bonus += 3.0
#             if pd.notna(oi_chg) and np.isfinite(float(oi_chg)) and float(oi_chg) < -0.3:
#                 bonus += 3.0
#             score_deriv = min(10.0, bonus)

#         total_score = round(float(min(100.0, score_stretch + score_rejection + score_osc + score_deriv)), 2)

#         reasons = [
#             f"[SCALP TEPKİ] 24s hareket: %{move_pct:.2f} | VWAP sapması: {stretch_atr:.2f}x ATR.",
#             f"Teslimiyet hacmi: {rel_vol:.2f}x ortalama | Fitil reddi: %{wick_ratio * 100.0:.0f}.",
#             f"15m RSI ekstrem: {rsi_15m:.1f} (önceki: {prev_rsi:.1f}) | Hedef: EMA20 ({ema20_15m:.2f}) / VWAP ({vwap_15m:.2f}).",
#         ]

#         mtf_ok = MTFAlignment(
#             macro_1d_bias=0,
#             macro_4h_bias=0,
#             setup_1h_bias=1 if is_long else -1,
#             entry_15m_bias=1 if is_long else -1,
#             macro_1d_regime="SCALP_24H",
#             macro_4h_regime="MEAN_REVERSION",
#             setup_1h_regime=regime_1h,
#             entry_15m_regime=regime_15m,
#             allowed_direction=candidate_dir,
#             alignment_level="PARTIAL_ALIGN",
#             summary=f"[SCALP TEPKİ] {candidate_dir.value} (%{move_pct:.1f} uzama + {rel_vol:.1f}x hacim)",
#         )

#         if total_score < self.scalp_cfg.min_signal_score:
#             return self._build_no_trade(
#                 asset, profile, mtf_ok, candle_time_utc, generated_at_utc,
#                 [f"Scalp skoru eşik altında ({total_score:.1f} < {self.scalp_cfg.min_signal_score:.1f})."],
#                 score=total_score,
#                 reasons=reasons,
#             )

#         # Yapısal fitil stopu: Stop ASLA fitil ucunun içine çekilmez; çok genişse işlem reddedilir
#         entry = c_val
#         buffer = atr_15m * self.scalp_cfg.wick_sl_buffer_atr_mult
#         min_sl_dist = max(atr_15m * self.scalp_cfg.min_sl_atr_mult, entry * 0.0025)
#         max_sl_dist = max(atr_15m * self.scalp_cfg.max_sl_atr_mult, min_sl_dist * 1.1)

#         if is_long:
#             raw_sl = l_val - buffer
#             raw_sl_dist = entry - raw_sl
#             if raw_sl_dist > max_sl_dist:
#                 return self._build_no_trade(
#                     asset, profile, mtf_ok, candle_time_utc, generated_at_utc,
#                     [f"Scalp fitil stopu çok geniş ({raw_sl_dist:.4f} > {max_sl_dist:.4f}) -> pas geçildi."],
#                     score=total_score,
#                     reasons=reasons,
#                 )
#             sl_dist = float(max(min_sl_dist, raw_sl_dist))
#             stop_loss = entry - sl_dist
#             tp1 = entry + sl_dist * self.scalp_cfg.tp1_rr
#             tp2 = entry + sl_dist * self.scalp_cfg.tp2_rr
#             tp3 = entry + sl_dist * self.scalp_cfg.tp3_rr
#             invalidation = f"[SCALP] 15m kapanış fitil dibi {stop_loss:.4f} altına inerse tepki kurulumu iptaldir."
#         else:
#             raw_sl = h_val + buffer
#             raw_sl_dist = raw_sl - entry
#             if raw_sl_dist > max_sl_dist:
#                 return self._build_no_trade(
#                     asset, profile, mtf_ok, candle_time_utc, generated_at_utc,
#                     [f"Scalp fitil stopu çok geniş ({raw_sl_dist:.4f} > {max_sl_dist:.4f}) -> pas geçildi."],
#                     score=total_score,
#                     reasons=reasons,
#                 )
#             sl_dist = float(max(min_sl_dist, raw_sl_dist))
#             stop_loss = entry + sl_dist
#             tp1 = entry - sl_dist * self.scalp_cfg.tp1_rr
#             tp2 = entry - sl_dist * self.scalp_cfg.tp2_rr
#             tp3 = entry - sl_dist * self.scalp_cfg.tp3_rr
#             invalidation = f"[SCALP] 15m kapanış fitil tepesi {stop_loss:.4f} üstüne çıkarsa tepki kurulumu iptaldir."

#         stop_dist_pct = (sl_dist / entry) * 100.0
#         zone_half = atr_15m * 0.12
#         confidence: Literal["STRONG", "MODERATE", "NONE"] = (
#             "STRONG" if total_score >= 80.0 else "MODERATE"
#         )

#         return TradeSignal(
#             asset=asset,
#             symbol=profile.symbol.upper(),
#             asset_class=profile.asset_class,
#             direction=candidate_dir,
#             score=total_score,
#             confidence_label=confidence,
#             mtf_alignment=mtf_ok,
#             category_scores={},
#             entry_price=entry,
#             entry_zone_low=entry - zone_half,
#             entry_zone_high=entry + zone_half,
#             stop_loss=stop_loss,
#             tp1=tp1,
#             tp2=tp2,
#             tp3=tp3,
#             stop_distance_pct=stop_dist_pct,
#             rr_tp1=self.scalp_cfg.tp1_rr,
#             rr_tp2=self.scalp_cfg.tp2_rr,
#             rr_tp3=self.scalp_cfg.tp3_rr,
#             risk_per_trade_pct=self.scalp_cfg.risk_per_trade_pct,
#             max_leverage_cap=profile.max_leverage,
#             recommended_leverage=None,
#             position_size=None,
#             reasons=reasons,
#             veto_reasons=[],
#             invalidation_condition=invalidation,
#             candle_time_utc=candle_time_utc,
#             generated_at_utc=generated_at_utc,
#             valid_until_utc=generated_at_utc + timedelta(minutes=self.scalp_cfg.validity_minutes),
#         )

#     def scan_historical(
#         self,
#         asset: str,
#         profile: AssetProfile,
#         df_15m: pd.DataFrame,
#         df_1h: pd.DataFrame | None = None,
#         start_pos: int = 100,
#         end_pos: int | None = None,
#     ) -> list[TradeSignal]:
#         if df_15m.empty:
#             return []

#         close_15m = df_15m["close_time_ms"].to_numpy(dtype=np.int64)
#         high_15m = df_15m["high"].to_numpy(dtype=float)
#         low_15m = df_15m["low"].to_numpy(dtype=float)
#         close_1h = (
#             df_1h["close_time_ms"].to_numpy(dtype=np.int64)
#             if (df_1h is not None and not df_1h.empty)
#             else None
#         )

#         stop_idx = len(df_15m) if end_pos is None else min(end_pos, len(df_15m))
#         begin_idx = max(1, start_pos)

#         signals: list[TradeSignal] = []
#         last_time: dict[SignalDirection, datetime] = {}

#         for i in range(begin_idx, stop_idx):
#             w_start = max(0, i - 95)
#             r_high = float(np.max(high_15m[w_start : i + 1]))
#             r_low = float(np.min(low_15m[w_start : i + 1]))

#             row_1h = None
#             if close_1h is not None and df_1h is not None:
#                 pos_1h = get_latest_closed_row_pos(close_1h, int(close_15m[i]))
#                 if pos_1h is not None:
#                     row_1h = df_1h.iloc[pos_1h]

#             sig = self.evaluate_snapshot(
#                 asset=asset,
#                 profile=profile,
#                 row_15m=df_15m.iloc[i],
#                 prev_15m=df_15m.iloc[i - 1],
#                 rolling_high_24h=r_high,
#                 rolling_low_24h=r_low,
#                 row_1h=row_1h,
#                 last_scalp_time_by_dir=last_time,
#             )
#             signals.append(sig)
#             if sig.is_actionable and sig.generated_at_utc is not None:
#                 last_time[sig.direction] = sig.generated_at_utc

#         return signals

















"""Beyin #2: Gün İçi Ortalamaya Dönüş (Intraday Mean-Reversion / Bounce Scalp) Motoru."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

import numpy as np
import pandas as pd

from src.core.config import AssetProfile, RiskSettings, ScalpStrategyConfig
from src.core.time_utils import ensure_utc, ms_to_utc
from src.strategy.models import (
    CategoryScore,
    MTFAlignment,
    SignalDirection,
    TradeSignal,
)
from src.strategy.mtf import get_latest_closed_row_pos
from src.strategy.signal_engine import is_commodity_weekend_window


class ScalpMeanReversionEngine:
    """15m zaman diliminde istatistiksel aşırı uzama ve fitil reddi avlayan bağımsız scalp beyni."""

    def __init__(
        self,
        scalp_cfg: ScalpStrategyConfig,
        risk_cfg: RiskSettings,
    ) -> None:
        self.scalp_cfg = scalp_cfg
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
            risk_per_trade_pct=self.scalp_cfg.risk_per_trade_pct,
            max_leverage_cap=profile.max_leverage,
            recommended_leverage=None,
            position_size=None,
            reasons=reasons or [],
            veto_reasons=veto_reasons,
            invalidation_condition="Scalp fırsatı yok (NO_TRADE).",
            candle_time_utc=candle_time_utc,
            generated_at_utc=generated_at_utc,
            valid_until_utc=generated_at_utc,
        )

    def evaluate_snapshot(
        self,
        asset: str,
        profile: AssetProfile,
        row_15m: pd.Series,
        prev_15m: pd.Series | None = None,
        rolling_high_24h: float | None = None,
        rolling_low_24h: float | None = None,
        row_1h: pd.Series | None = None,
        external_veto_reasons: list[str] | None = None,
        last_scalp_time_by_dir: dict[SignalDirection, datetime] | None = None,
    ) -> TradeSignal:
        close_ms = int(row_15m["close_time_ms"])
        open_ms = int(row_15m["open_time_ms"])
        candle_time_utc = ms_to_utc(open_ms)
        generated_at_utc = ms_to_utc(close_ms + 1)

        regime_1h = str(row_1h.get("regime", "RANGING")) if row_1h is not None else "RANGING"
        regime_15m = str(row_15m.get("regime", "RANGING"))

        base_mtf = MTFAlignment(
            macro_1d_bias=0,
            macro_4h_bias=0,
            setup_1h_bias=0,
            entry_15m_bias=0,
            macro_1d_regime="SCALP_24H",
            macro_4h_regime="MEAN_REVERSION",
            setup_1h_regime=regime_1h,
            entry_15m_regime=regime_15m,
            allowed_direction=SignalDirection.NO_TRADE,
            alignment_level="PARTIAL_ALIGN",
            summary="[SCALP TEPKİ] Tarama beklemede.",
        )

        if not self.scalp_cfg.enabled:
            return self._build_no_trade(
                asset, profile, base_mtf, candle_time_utc, generated_at_utc,
                ["Scalp motoru ayarlarda kapalı (scalp.enabled=false)."],
            )

        allowed = {a.upper() for a in self.scalp_cfg.allowed_assets}
        if allowed and asset.upper() not in allowed:
            return self._build_no_trade(
                asset, profile, base_mtf, candle_time_utc, generated_at_utc,
                [f"{asset} scalp allowed_assets listesinde değil."],
            )

        if external_veto_reasons:
            return self._build_no_trade(
                asset, profile, base_mtf, candle_time_utc, generated_at_utc,
                list(external_veto_reasons),
            )

        if profile.asset_class == "commodity" and is_commodity_weekend_window(generated_at_utc):
            return self._build_no_trade(
                asset, profile, base_mtf, candle_time_utc, generated_at_utc,
                ["Emtia hafta sonu likidite koruması aktif."],
            )

        req_fields = ["open", "high", "low", "close", "atr", "rsi", "ema_20", "vwap", "rel_volume"]
        if any(pd.isna(row_15m.get(f)) or not np.isfinite(float(row_15m.get(f))) for f in req_fields):
            return self._build_no_trade(
                asset, profile, base_mtf, candle_time_utc, generated_at_utc,
                ["Scalp indikatör ısınma dönemi tamamlanmadı."],
            )

        o_val = float(row_15m["open"])
        h_val = float(row_15m["high"])
        l_val = float(row_15m["low"])
        c_val = float(row_15m["close"])
        atr_15m = float(row_15m["atr"])
        rsi_15m = float(row_15m["rsi"])
        ema20_15m = float(row_15m["ema_20"])
        vwap_15m = float(row_15m["vwap"])
        rel_vol = float(row_15m["rel_volume"])
        bb_pct_b = float(row_15m.get("bb_percent_b", 0.5)) if pd.notna(row_15m.get("bb_percent_b")) else 0.5

        prev_rsi = (
            float(prev_15m["rsi"])
            if (prev_15m is not None and pd.notna(prev_15m.get("rsi")))
            else rsi_15m
        )

        candle_range = h_val - l_val
        if atr_15m <= 0.0 or candle_range <= 0.0:
            return self._build_no_trade(
                asset, profile, base_mtf, candle_time_utc, generated_at_utc,
                ["Sıfır mum aralığı veya geçersiz ATR."],
            )

        high_24h = float(rolling_high_24h) if rolling_high_24h is not None else h_val
        low_24h = float(rolling_low_24h) if rolling_low_24h is not None else l_val

        drop_from_high_pct = ((high_24h - c_val) / high_24h * 100.0) if high_24h > 0 else 0.0
        pump_from_low_pct = ((c_val - low_24h) / low_24h * 100.0) if low_24h > 0 else 0.0

        vwap_below_atr = (vwap_15m - c_val) / atr_15m
        vwap_above_atr = (c_val - vwap_15m) / atr_15m

        lower_wick = min(o_val, c_val) - l_val
        upper_wick = h_val - max(o_val, c_val)
        lower_wick_ratio = lower_wick / candle_range
        upper_wick_ratio = upper_wick / candle_range

        close_from_low_ratio = (c_val - l_val) / candle_range
        close_from_high_ratio = (h_val - c_val) / candle_range

        is_long_stretch = (
            drop_from_high_pct >= self.scalp_cfg.min_intraday_move_pct
            or vwap_below_atr >= self.scalp_cfg.min_vwap_atr_stretch
        )
        is_long_rsi = rsi_15m <= self.scalp_cfg.rsi_oversold or (
            prev_rsi <= self.scalp_cfg.rsi_oversold and rsi_15m > prev_rsi
        )
        is_long_rejection = (
            lower_wick_ratio >= self.scalp_cfg.min_wick_ratio
            and close_from_low_ratio >= 0.30
            and rel_vol >= self.scalp_cfg.min_rel_volume
        )

        is_short_stretch = (
            pump_from_low_pct >= self.scalp_cfg.min_intraday_move_pct
            or vwap_above_atr >= self.scalp_cfg.min_vwap_atr_stretch
        )
        is_short_rsi = rsi_15m >= self.scalp_cfg.rsi_overbought or (
            prev_rsi >= self.scalp_cfg.rsi_overbought and rsi_15m < prev_rsi
        )
        is_short_rejection = (
            upper_wick_ratio >= self.scalp_cfg.min_wick_ratio
            and close_from_high_ratio >= 0.30
            and rel_vol >= self.scalp_cfg.min_rel_volume
        )

        candidate_dir = SignalDirection.NO_TRADE
        if is_long_stretch and is_long_rsi and is_long_rejection:
            candidate_dir = SignalDirection.LONG
        elif is_short_stretch and is_short_rsi and is_short_rejection:
            candidate_dir = SignalDirection.SHORT
        else:
            return self._build_no_trade(
                asset, profile, base_mtf, candle_time_utc, generated_at_utc,
                ["Scalp aşırı uzama + panik hacmi + fitil reddi şartları oluşmadı."],
            )

        cd_mins = self.scalp_cfg.cooldown_minutes
        if (
            cd_mins > 0
            and last_scalp_time_by_dir is not None
            and candidate_dir in last_scalp_time_by_dir
        ):
            prev_ts = ensure_utc(last_scalp_time_by_dir[candidate_dir])
            elapsed_min = (generated_at_utc - prev_ts).total_seconds() / 60.0
            if elapsed_min < cd_mins:
                return self._build_no_trade(
                    asset, profile, base_mtf, candle_time_utc, generated_at_utc,
                    [f"Scalp cooldown aktif ({elapsed_min:.0f}/{cd_mins} dk)."],
                )

        is_long = candidate_dir == SignalDirection.LONG
        stretch_atr = vwap_below_atr if is_long else vwap_above_atr
        move_pct = drop_from_high_pct if is_long else pump_from_low_pct
        wick_ratio = lower_wick_ratio if is_long else upper_wick_ratio

        stretch_pts = min(20.0, max(0.0, (stretch_atr / 2.6) * 20.0))
        move_pts = min(15.0, max(0.0, (move_pct / 4.0) * 15.0))
        score_stretch = stretch_pts + move_pts

        vol_pts = min(18.0, max(0.0, ((rel_vol - 1.0) / 2.2) * 18.0))
        wick_pts = min(17.0, max(0.0, (wick_ratio / 0.65) * 17.0))
        score_rejection = vol_pts + wick_pts

        rsi_depth = (
            max(0.0, 35.0 - min(rsi_15m, prev_rsi)) / 20.0
            if is_long
            else max(0.0, max(rsi_15m, prev_rsi) - 65.0) / 20.0
        )
        bb_extreme = max(0.0, -bb_pct_b) if is_long else max(0.0, bb_pct_b - 1.0)
        score_osc = min(14.0, rsi_depth * 14.0) + min(6.0, bb_extreme * 12.0)

        score_deriv = 5.0
        if profile.uses_derivatives_data:
            fz = row_15m.get("funding_zscore", np.nan)
            oi_chg = row_15m.get("oi_change_pct", np.nan)
            bonus = 4.0
            if pd.notna(fz) and np.isfinite(float(fz)):
                if (is_long and float(fz) < -0.5) or ((not is_long) and float(fz) > 0.5):
                    bonus += 3.0
            if pd.notna(oi_chg) and np.isfinite(float(oi_chg)) and float(oi_chg) < -0.3:
                bonus += 3.0
            score_deriv = min(10.0, bonus)

        total_score = round(float(min(100.0, score_stretch + score_rejection + score_osc + score_deriv)), 2)

        reasons = [
            f"[SCALP TEPKİ] 24s hareket: %{move_pct:.2f} | VWAP sapması: {stretch_atr:.2f}x ATR.",
            f"Teslimiyet hacmi: {rel_vol:.2f}x ortalama | Fitil reddi: %{wick_ratio * 100.0:.0f}.",
            f"15m RSI ekstrem: {rsi_15m:.1f} (önceki: {prev_rsi:.1f}) | Hedef: EMA20 ({ema20_15m:.2f}) / VWAP ({vwap_15m:.2f}).",
        ]

        mtf_ok = MTFAlignment(
            macro_1d_bias=0,
            macro_4h_bias=0,
            setup_1h_bias=1 if is_long else -1,
            entry_15m_bias=1 if is_long else -1,
            macro_1d_regime="SCALP_24H",
            macro_4h_regime="MEAN_REVERSION",
            setup_1h_regime=regime_1h,
            entry_15m_regime=regime_15m,
            allowed_direction=candidate_dir,
            alignment_level="PARTIAL_ALIGN",
            summary=f"[SCALP TEPKİ] {candidate_dir.value} (%{move_pct:.1f} uzama + {rel_vol:.1f}x hacim)",
        )

        if total_score < self.scalp_cfg.min_signal_score:
            return self._build_no_trade(
                asset, profile, mtf_ok, candle_time_utc, generated_at_utc,
                [f"Scalp skoru eşik altında ({total_score:.1f} < {self.scalp_cfg.min_signal_score:.1f})."],
                score=total_score,
                reasons=reasons,
            )

        entry = c_val
        buffer = atr_15m * self.scalp_cfg.wick_sl_buffer_atr_mult
        min_sl_dist = max(atr_15m * self.scalp_cfg.min_sl_atr_mult, entry * 0.0025)
        max_sl_dist = max(atr_15m * self.scalp_cfg.max_sl_atr_mult, min_sl_dist * 1.1)

        if is_long:
            raw_sl = l_val - buffer
            raw_sl_dist = entry - raw_sl
            if raw_sl_dist > max_sl_dist:
                return self._build_no_trade(
                    asset, profile, mtf_ok, candle_time_utc, generated_at_utc,
                    [f"Scalp fitil stopu çok geniş ({raw_sl_dist:.4f} > {max_sl_dist:.4f}) -> pas geçildi."],
                    score=total_score,
                    reasons=reasons,
                )
            sl_dist = float(max(min_sl_dist, raw_sl_dist))
            stop_loss = entry - sl_dist
            tp1 = entry + sl_dist * self.scalp_cfg.tp1_rr
            tp2 = entry + sl_dist * self.scalp_cfg.tp2_rr
            tp3 = entry + sl_dist * self.scalp_cfg.tp3_rr
            invalidation = f"[SCALP] 15m kapanış fitil dibi {stop_loss:.4f} altına inerse tepki kurulumu iptaldir."
        else:
            raw_sl = h_val + buffer
            raw_sl_dist = raw_sl - entry
            if raw_sl_dist > max_sl_dist:
                return self._build_no_trade(
                    asset, profile, mtf_ok, candle_time_utc, generated_at_utc,
                    [f"Scalp fitil stopu çok geniş ({raw_sl_dist:.4f} > {max_sl_dist:.4f}) -> pas geçildi."],
                    score=total_score,
                    reasons=reasons,
                )
            sl_dist = float(max(min_sl_dist, raw_sl_dist))
            stop_loss = entry + sl_dist
            tp1 = entry - sl_dist * self.scalp_cfg.tp1_rr
            tp2 = entry - sl_dist * self.scalp_cfg.tp2_rr
            tp3 = entry - sl_dist * self.scalp_cfg.tp3_rr
            invalidation = f"[SCALP] 15m kapanış fitil tepesi {stop_loss:.4f} üstüne çıkarsa tepki kurulumu iptaldir."

        stop_dist_pct = (sl_dist / entry) * 100.0
        zone_half = atr_15m * 0.12
        confidence: Literal["STRONG", "MODERATE", "NONE"] = (
            "STRONG" if total_score >= 80.0 else "MODERATE"
        )

        return TradeSignal(
            asset=asset,
            symbol=profile.symbol.upper(),
            asset_class=profile.asset_class,
            direction=candidate_dir,
            score=total_score,
            confidence_label=confidence,
            mtf_alignment=mtf_ok,
            category_scores={},
            entry_price=entry,
            entry_zone_low=entry - zone_half,
            entry_zone_high=entry + zone_half,
            stop_loss=stop_loss,
            tp1=tp1,
            tp2=tp2,
            tp3=tp3,
            stop_distance_pct=stop_dist_pct,
            rr_tp1=self.scalp_cfg.tp1_rr,
            rr_tp2=self.scalp_cfg.tp2_rr,
            rr_tp3=self.scalp_cfg.tp3_rr,
            risk_per_trade_pct=self.scalp_cfg.risk_per_trade_pct,
            max_leverage_cap=profile.max_leverage,
            recommended_leverage=None,
            position_size=None,
            reasons=reasons,
            veto_reasons=[],
            invalidation_condition=invalidation,
            candle_time_utc=candle_time_utc,
            generated_at_utc=generated_at_utc,
            valid_until_utc=generated_at_utc + timedelta(minutes=self.scalp_cfg.validity_minutes),
        )

    def scan_historical(
        self,
        asset: str,
        profile: AssetProfile,
        df_15m: pd.DataFrame,
        df_1h: pd.DataFrame | None = None,
        start_pos: int = 100,
        end_pos: int | None = None,
    ) -> list[TradeSignal]:
        if df_15m.empty:
            return []

        close_15m = df_15m["close_time_ms"].to_numpy(dtype=np.int64)
        high_15m = df_15m["high"].to_numpy(dtype=float)
        low_15m = df_15m["low"].to_numpy(dtype=float)
        close_1h = (
            df_1h["close_time_ms"].to_numpy(dtype=np.int64)
            if (df_1h is not None and not df_1h.empty)
            else None
        )

        stop_idx = len(df_15m) if end_pos is None else min(end_pos, len(df_15m))
        begin_idx = max(1, start_pos)

        signals: list[TradeSignal] = []
        last_time: dict[SignalDirection, datetime] = {}

        for i in range(begin_idx, stop_idx):
            w_start = max(0, i - 95)
            r_high = float(np.max(high_15m[w_start : i + 1]))
            r_low = float(np.min(low_15m[w_start : i + 1]))

            row_1h = None
            if close_1h is not None and df_1h is not None:
                pos_1h = get_latest_closed_row_pos(close_1h, int(close_15m[i]))
                if pos_1h is not None:
                    row_1h = df_1h.iloc[pos_1h]

            sig = self.evaluate_snapshot(
                asset=asset,
                profile=profile,
                row_15m=df_15m.iloc[i],
                prev_15m=df_15m.iloc[i - 1],
                rolling_high_24h=r_high,
                rolling_low_24h=r_low,
                row_1h=row_1h,
                last_scalp_time_by_dir=last_time,
            )
            signals.append(sig)
            if sig.is_actionable and sig.generated_at_utc is not None:
                last_time[sig.direction] = sig.generated_at_utc

        return signals