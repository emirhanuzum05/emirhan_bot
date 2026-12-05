# """Kural tabanlı, ağırlıklı ve açıklanabilir 5 kategorili skor motoru.

# Her kategori 0-100 puan üretir ve neden o puanı verdiğini Türkçe gerekçe listesiyle
# raporlar. Toplam skor config/strategy.yaml'daki ağırlıklarla hesaplanır:
#     - trend (varsayılan 0.30)
#     - momentum (varsayılan 0.20)
#     - structure (varsayılan 0.20)
#     - volume_derivatives (varsayılan 0.15)
#     - volatility (varsayılan 0.15)
# """

# from __future__ import annotations

# import numpy as np
# import pandas as pd

# from src.core.config import AssetProfile, StrategyWeights
# from src.strategy.models import CategoryScore, MTFAlignment, SignalDirection
# from src.strategy.regime import MarketRegime


# def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
#     return float(max(low, min(high, value)))


# def _finite(val: object) -> bool:
#     try:
#         return bool(np.isfinite(float(val)))  # type: ignore[arg-type]
#     except (TypeError, ValueError):
#         return False


# def score_trend_category(
#     direction: SignalDirection,
#     mtf: MTFAlignment,
#     row_1h: pd.Series,
#     row_15m: pd.Series,
#     weight: float,
# ) -> CategoryScore:
#     """Trend gücü ve çoklu zaman dilimi hizalamasını 0-100 arasında puanlar."""
#     score = 0.0
#     reasons: list[str] = []
#     is_long = direction == SignalDirection.LONG
#     target_sign = 1 if is_long else -1

#     # 1. Makro hizalama (en fazla 35 puan)
#     if mtf.macro_1d_bias == target_sign and mtf.macro_4h_bias == target_sign:
#         score += 35.0
#         reasons.append(f"Trend: 1d ve 4h makro yönleri tam uyumlu ({direction.value}).")
#     elif mtf.macro_1d_bias == target_sign or mtf.macro_4h_bias == target_sign:
#         score += 22.0
#         reasons.append(f"Trend: Üst zaman dilimlerinden biri {direction.value}, diğeri nötr (kısmi uyum).")

#     # 2. 1h EMA dizilimi (en fazla 25 puan)
#     c_1h = float(row_1h["close"])
#     e20_1h = float(row_1h["ema_20"])
#     e50_1h = float(row_1h["ema_50"])
#     e200_1h = float(row_1h.get("ema_200", np.nan))

#     if is_long:
#         if c_1h > e20_1h > e50_1h:
#             score += 18.0
#             reasons.append("Trend: 1h fiyat > EMA20 > EMA50 yükseliş diziliminde.")
#         elif c_1h > e50_1h:
#             score += 10.0
#         if _finite(e200_1h) and c_1h > e200_1h:
#             score += 7.0
#             reasons.append("Trend: 1h fiyat EMA200 üzerinde.")
#     else:
#         if c_1h < e20_1h < e50_1h:
#             score += 18.0
#             reasons.append("Trend: 1h fiyat < EMA20 < EMA50 düşüş diziliminde.")
#         elif c_1h < e50_1h:
#             score += 10.0
#         if _finite(e200_1h) and c_1h < e200_1h:
#             score += 7.0
#             reasons.append("Trend: 1h fiyat EMA200 altında.")

#     # 3. 1h ADX trend gücü ve +DI/-DI (en fazla 20 puan)
#     adx_1h = float(row_1h["adx"])
#     pdi_1h = float(row_1h["plus_di"])
#     mdi_1h = float(row_1h["minus_di"])
#     di_aligned = (pdi_1h > mdi_1h) if is_long else (mdi_1h > pdi_1h)

#     if di_aligned:
#         if adx_1h >= 28.0:
#             score += 20.0
#             reasons.append(f"Trend: 1h ADX={adx_1h:.1f} ile güçlü yönlü trend.")
#         elif adx_1h >= 20.0:
#             score += 14.0
#             reasons.append(f"Trend: 1h ADX={adx_1h:.1f} ile orta güçte trend.")
#         else:
#             score += 6.0

#     # 4. 1h ve 15m Supertrend uyumu (en fazla 20 puan)
#     st_1h = float(row_1h["supertrend_direction"])
#     st_15m = float(row_15m["supertrend_direction"])
#     if st_1h == target_sign:
#         score += 10.0
#     if st_15m == target_sign:
#         score += 10.0
#         reasons.append("Trend: 15m Supertrend yön onayı veriyor.")

#     return CategoryScore(
#         name="trend",
#         score=_clamp(score),
#         weight=weight,
#         reasons=reasons,
#     )


# def score_momentum_category(
#     direction: SignalDirection,
#     row_1h: pd.Series,
#     row_15m: pd.Series,
#     prev_15m: pd.Series | None,
#     weight: float,
# ) -> CategoryScore:
#     """RSI, MACD ve Stochastic RSI ile aşırı alım/satıma yakalanmadan momentumu puanlar."""
#     score = 0.0
#     reasons: list[str] = []
#     is_long = direction == SignalDirection.LONG

#     rsi_1h = float(row_1h["rsi"])
#     rsi_15m = float(row_15m["rsi"])
#     macd_hist_1h = float(row_1h["macd_hist"])
#     macd_hist_15m = float(row_15m["macd_hist"])
#     prev_hist_15m = float(prev_15m["macd_hist"]) if prev_15m is not None else np.nan
#     stoch_k = float(row_15m["stoch_rsi_k"])
#     stoch_d = float(row_15m["stoch_rsi_d"])

#     # 1. RSI konumu (sağlıklı momentum bölgesi en yüksek puanı alır; aşırı uçlar cezalandırılır)
#     if is_long:
#         if 48.0 <= rsi_1h <= 68.0:
#             score += 25.0
#             reasons.append(f"Momentum: 1h RSI={rsi_1h:.1f} sağlıklı yükseliş bölgesinde.")
#         elif 42.0 <= rsi_1h < 48.0 or 68.0 < rsi_1h <= 74.0:
#             score += 15.0
#         elif rsi_1h > 78.0:
#             score += 0.0
#             reasons.append(f"Momentum uyarısı: 1h RSI={rsi_1h:.1f} aşırı alım bölgesinde.")
#         else:
#             score += 8.0

#         if 45.0 <= rsi_15m <= 68.0:
#             score += 15.0
#         elif rsi_15m > 75.0:
#             reasons.append(f"Momentum uyarısı: 15m RSI={rsi_15m:.1f} tepeye yakın (aşırı alım).")
#         elif 35.0 <= rsi_15m < 45.0:
#             score += 10.0
#     else:
#         if 32.0 <= rsi_1h <= 52.0:
#             score += 25.0
#             reasons.append(f"Momentum: 1h RSI={rsi_1h:.1f} sağlıklı düşüş bölgesinde.")
#         elif 26.0 <= rsi_1h < 32.0 or 52.0 < rsi_1h <= 58.0:
#             score += 15.0
#         elif rsi_1h < 22.0:
#             score += 0.0
#             reasons.append(f"Momentum uyarısı: 1h RSI={rsi_1h:.1f} aşırı satım bölgesinde.")
#         else:
#             score += 8.0

#         if 32.0 <= rsi_15m <= 55.0:
#             score += 15.0
#         elif rsi_15m < 25.0:
#             reasons.append(f"Momentum uyarısı: 15m RSI={rsi_15m:.1f} dibe yakın (aşırı satım).")
#         elif 55.0 < rsi_15m <= 65.0:
#             score += 10.0

#     # 2. MACD Histogram yönü ve ivmesi (en fazla 35 puan)
#     if is_long:
#         if _finite(macd_hist_1h) and macd_hist_1h > 0.0:
#             score += 15.0
#         if _finite(macd_hist_15m) and macd_hist_15m > 0.0:
#             score += 12.0
#             if _finite(prev_hist_15m) and macd_hist_15m > prev_hist_15m:
#                 score += 8.0
#                 reasons.append("Momentum: 15m MACD histogramı pozitif ve ivmeleniyor.")
#             else:
#                 reasons.append("Momentum: 15m MACD histogramı pozitif.")
#     else:
#         if _finite(macd_hist_1h) and macd_hist_1h < 0.0:
#             score += 15.0
#         if _finite(macd_hist_15m) and macd_hist_15m < 0.0:
#             score += 12.0
#             if _finite(prev_hist_15m) and macd_hist_15m < prev_hist_15m:
#                 score += 8.0
#                 reasons.append("Momentum: 15m MACD histogramı negatif ve hızlanıyor.")
#             else:
#                 reasons.append("Momentum: 15m MACD histogramı negatif.")

#     # 3. 15m Stochastic RSI giriş zamanlaması (en fazla 25 puan)
#     if _finite(stoch_k) and _finite(stoch_d):
#         if is_long:
#             if stoch_k > stoch_d and stoch_k < 82.0:
#                 score += 25.0
#                 reasons.append(f"Momentum: 15m StochRSI ({stoch_k:.0f}>{stoch_d:.0f}) yukarı dönük.")
#             elif stoch_k < 85.0:
#                 score += 12.0
#         else:
#             if stoch_k < stoch_d and stoch_k > 18.0:
#                 score += 25.0
#                 reasons.append(f"Momentum: 15m StochRSI ({stoch_k:.0f}<{stoch_d:.0f}) aşağı dönük.")
#             elif stoch_k > 15.0:
#                 score += 12.0

#     return CategoryScore(
#         name="momentum",
#         score=_clamp(score),
#         weight=weight,
#         reasons=reasons,
#     )


# def score_structure_category(
#     direction: SignalDirection,
#     row_1h: pd.Series,
#     row_15m: pd.Series,
#     weight: float,
# ) -> CategoryScore:
#     """HH/HL–LH/LL piyasa yapısı ve en yakın destek/dirence göre konumu puanlar."""
#     score = 0.0
#     reasons: list[str] = []
#     is_long = direction == SignalDirection.LONG
#     target_sign = 1 if is_long else -1

#     struct_1h = int(row_1h.get("structure_trend", 0)) if pd.notna(row_1h.get("structure_trend")) else 0
#     struct_15m = int(row_15m.get("structure_trend", 0)) if pd.notna(row_15m.get("structure_trend")) else 0

#     # 1. Piyasa yapısı uyumu (en fazla 45 puan)
#     if struct_1h == target_sign:
#         score += 30.0
#         label = "HH/HL yükseliş" if is_long else "LH/LL düşüş"
#         reasons.append(f"Yapı: 1h piyasa yapısı {label} diziliminde.")
#     elif struct_1h == 0:
#         score += 15.0

#     if struct_15m == target_sign:
#         score += 15.0
#         reasons.append("Yapı: 15m mikro yapı işlem yönünü teyit ediyor.")
#     elif struct_15m == 0:
#         score += 7.0

#     # 2. Hedef yönündeki kâr alanı (1h karşı S/R mesafesi / 1h ATR%, en fazla 35 puan)
#     atr_pct_1h = float(row_1h.get("atr_pct", np.nan))
#     opposing_dist = (
#         float(row_1h.get("dist_to_resistance_pct", np.nan))
#         if is_long
#         else float(row_1h.get("dist_to_support_pct", np.nan))
#     )
#     favorable_dist = (
#         float(row_1h.get("dist_to_support_pct", np.nan))
#         if is_long
#         else float(row_1h.get("dist_to_resistance_pct", np.nan))
#     )

#     if not _finite(opposing_dist):
#         # Önünde taze direnç/destek yok -> açık alan
#         score += 35.0
#         reasons.append("Yapı: 1h grafikte yakın karşı S/R engeli yok (açık alan).")
#     elif _finite(atr_pct_1h) and atr_pct_1h > 0.0:
#         clearance_in_atr = opposing_dist / atr_pct_1h
#         if clearance_in_atr >= 2.5:
#             score += 35.0
#             reasons.append(f"Yapı: Karşı S/R bölgesi yeterince uzak (%{opposing_dist:.2f}).")
#         elif clearance_in_atr >= 1.5:
#             score += 22.0
#         elif clearance_in_atr >= 1.0:
#             score += 10.0
#         else:
#             reasons.append(
#                 f"Yapı uyarısı: Fiyat karşı S/R bölgesine çok yakın (%{opposing_dist:.2f})."
#             )

#     # 3. Arkadaki destek/dirence yakınlık (pullback kalitesi, en fazla 20 puan)
#     if _finite(favorable_dist) and _finite(atr_pct_1h) and atr_pct_1h > 0.0:
#         support_in_atr = favorable_dist / atr_pct_1h
#         if 0.3 <= support_in_atr <= 2.0:
#             score += 20.0
#             side_name = "desteğe" if is_long else "dirence"
#             reasons.append(f"Yapı: Fiyat yakın {side_name} yaslı (%{favorable_dist:.2f}).")
#         elif support_in_atr < 3.5:
#             score += 12.0
#         else:
#             score += 5.0
#     else:
#         score += 10.0

#     return CategoryScore(
#         name="structure",
#         score=_clamp(score),
#         weight=weight,
#         reasons=reasons,
#     )


# def score_volume_derivatives_category(
#     direction: SignalDirection,
#     profile: AssetProfile,
#     row_15m: pd.Series,
#     prev_15m: pd.Series | None,
#     row_1h: pd.Series,
#     weight: float,
# ) -> CategoryScore:
#     """Hacim (VWAP, RelVol, OBV) ve kripto türev verilerini (Funding, OI, L/S) puanlar.

#     Altın/Brent gibi türev verisi olmayan varlıklarda veya türev verisi NaN olan
#     eski backtest tarihlerinde otomatik olarak %100 hacim puanına geçer (graceful degradation).
#     """
#     reasons: list[str] = []
#     is_long = direction == SignalDirection.LONG

#     # --- A) Hacim alt skoru (0-100) ---
#     vol_score = 0.0
#     close_15m = float(row_15m["close"])
#     vwap_15m = float(row_15m.get("vwap", np.nan))
#     rel_vol_15m = float(row_15m.get("rel_volume", np.nan))
#     obv_now = float(row_15m.get("obv", np.nan))
#     obv_prev = float(prev_15m.get("obv", np.nan)) if prev_15m is not None else np.nan

#     # VWAP konumu (en fazla 40 puan)
#     if _finite(vwap_15m):
#         if (is_long and close_15m >= vwap_15m) or (not is_long and close_15m <= vwap_15m):
#             vol_score += 40.0
#             pos_txt = "üzerinde" if is_long else "altında"
#             reasons.append(f"Hacim: 15m fiyat günlük VWAP {pos_txt}.")
#         else:
#             vol_score += 10.0

#     # Göreli hacim (en fazla 35 puan)
#     if _finite(rel_vol_15m):
#         if rel_vol_15m >= 1.3:
#             vol_score += 35.0
#             reasons.append(f"Hacim: Göreli hacim güçlü ({rel_vol_15m:.2f}x).")
#         elif rel_vol_15m >= 0.85:
#             vol_score += 24.0
#         elif rel_vol_15m >= 0.5:
#             vol_score += 12.0
#         else:
#             vol_score += 5.0
#             reasons.append(f"Hacim uyarısı: İşlem hacmi düşük ({rel_vol_15m:.2f}x).")
#     else:
#         vol_score += 15.0

#     # OBV ivmesi (en fazla 25 puan)
#     if _finite(obv_now) and _finite(obv_prev):
#         if (is_long and obv_now > obv_prev) or (not is_long and obv_now < obv_prev):
#             vol_score += 25.0
#         else:
#             vol_score += 8.0
#     else:
#         vol_score += 12.0

#     # --- B) Kripto türev alt skoru (yalnızca kripto ve veri mevcutsa) ---
#     fr_z = row_1h.get("funding_zscore", np.nan)
#     oi_chg = row_1h.get("oi_change_pct", np.nan)
#     ls_ratio = row_1h.get("long_short_ratio", np.nan)
#     has_deriv = profile.uses_derivatives_data and any(
#         _finite(v) for v in (fr_z, oi_chg, ls_ratio)
#     )

#     if not has_deriv:
#         return CategoryScore(
#             name="volume_derivatives",
#             score=_clamp(vol_score),
#             weight=weight,
#             reasons=reasons,
#         )

#     deriv_score = 55.0  # Nötr başlangıç

#     # Funding z-skoru: kalabalık tarafa karşı temkinli ol
#     if _finite(fr_z):
#         fr_val = float(fr_z)
#         if is_long:
#             if fr_val > 2.0:
#                 deriv_score -= 30.0
#                 reasons.append(f"Türev uyarısı: Funding z={fr_val:.2f} (long tarafı aşırı kalabalık).")
#             elif fr_val < -0.5:
#                 deriv_score += 20.0
#                 reasons.append(f"Türev: Negatif funding z={fr_val:.2f} long lehine.")
#             else:
#                 deriv_score += 10.0
#         else:
#             if fr_val < -2.0:
#                 deriv_score -= 30.0
#                 reasons.append(f"Türev uyarısı: Funding z={fr_val:.2f} (short tarafı aşırı kalabalık).")
#             elif fr_val > 0.5:
#                 deriv_score += 20.0
#                 reasons.append(f"Türev: Pozitif funding z={fr_val:.2f} short lehine.")
#             else:
#                 deriv_score += 10.0

#     # Open Interest değişimi
#     if _finite(oi_chg):
#         oi_val = float(oi_chg)
#         if oi_val >= 1.5:
#             deriv_score += 15.0
#             reasons.append(f"Türev: Open Interest %{oi_val:+.1f} artışla trendi destekliyor.")
#         elif oi_val <= -5.0:
#             deriv_score -= 10.0

#     # Long/Short oranı aşırı kalabalıklık kontrolü
#     if _finite(ls_ratio):
#         ls_val = float(ls_ratio)
#         if is_long and ls_val > 2.5:
#             deriv_score -= 12.0
#             reasons.append(f"Türev uyarısı: L/S={ls_val:.2f} bireysel long yoğunluğu yüksek.")
#         elif not is_long and ls_val < 0.6:
#             deriv_score -= 12.0
#             reasons.append(f"Türev uyarısı: L/S={ls_val:.2f} bireysel short yoğunluğu yüksek.")
#         else:
#             deriv_score += 10.0

#     blended = (0.55 * _clamp(vol_score)) + (0.45 * _clamp(deriv_score))
#     return CategoryScore(
#         name="volume_derivatives",
#         score=_clamp(blended),
#         weight=weight,
#         reasons=reasons,
#     )


# def score_volatility_category(
#     direction: SignalDirection,
#     row_1h: pd.Series,
#     row_15m: pd.Series,
#     weight: float,
# ) -> CategoryScore:
#     """Volatilite sağlıklı aralıkta mı, fiyat Bollinger bandında aşırı uzamış mı puanlar."""
#     score = 0.0
#     reasons: list[str] = []
#     is_long = direction == SignalDirection.LONG

#     atr_ratio_1h = float(row_1h.get("atr_vol_ratio", np.nan))
#     atr_ratio_15m = float(row_15m.get("atr_vol_ratio", np.nan))
#     bb_pct_b_15m = float(row_15m.get("bb_percent_b", np.nan))
#     reg_1h = str(row_1h.get("regime", MarketRegime.UNKNOWN.value))
#     is_squeeze_1h = bool(row_1h.get("is_squeeze", False))

#     # 1. 1h volatilite sağlığı (0.7x - 1.5x medyan aralığı idealdir, en fazla 45 puan)
#     if _finite(atr_ratio_1h):
#         if 0.70 <= atr_ratio_1h <= 1.50:
#             score += 45.0
#             reasons.append(f"Volatilite: 1h ATR oranı sağlıklı aralıkta ({atr_ratio_1h:.2f}x).")
#         elif 0.50 <= atr_ratio_1h < 0.70 or 1.50 < atr_ratio_1h <= 1.85:
#             score += 28.0
#         else:
#             score += 10.0
#             reasons.append(f"Volatilite uyarısı: 1h ATR oranı uç bölgede ({atr_ratio_1h:.2f}x).")
#     else:
#         score += 25.0

#     # 2. 15m volatilite dengesi (en fazla 25 puan)
#     if _finite(atr_ratio_15m):
#         if 0.65 <= atr_ratio_15m <= 1.65:
#             score += 25.0
#         elif atr_ratio_15m <= 1.95:
#             score += 14.0
#         else:
#             score += 5.0
#     else:
#         score += 15.0

#     # 3. Bollinger %B (aşırı uzamış girişten kaçınma, en fazla 30 puan)
#     if _finite(bb_pct_b_15m):
#         if is_long:
#             if 0.35 <= bb_pct_b_15m <= 0.85:
#                 score += 30.0
#                 reasons.append(f"Volatilite: 15m fiyat Bollinger bandı içinde dengeli (%B={bb_pct_b_15m:.2f}).")
#             elif bb_pct_b_15m > 1.05:
#                 score += 5.0
#                 reasons.append(f"Volatilite uyarısı: Fiyat üst Bollinger bandından aşırı taşmış (%B={bb_pct_b_15m:.2f}).")
#             else:
#                 score += 18.0
#         else:
#             if 0.15 <= bb_pct_b_15m <= 0.65:
#                 score += 30.0
#                 reasons.append(f"Volatilite: 15m fiyat Bollinger bandı içinde dengeli (%B={bb_pct_b_15m:.2f}).")
#             elif bb_pct_b_15m < -0.05:
#                 score += 5.0
#                 reasons.append(f"Volatilite uyarısı: Fiyat alt Bollinger bandından aşırı taşmış (%B={bb_pct_b_15m:.2f}).")
#             else:
#                 score += 18.0
#     else:
#         score += 15.0

#     if reg_1h == MarketRegime.HIGH_VOLATILITY.value:
#         score = min(score, 25.0)
#     elif is_squeeze_1h:
#         reasons.append("Volatilite notu: 1h grafikte Bollinger sıkışması (squeeze) mevcut.")

#     return CategoryScore(
#         name="volatility",
#         score=_clamp(score),
#         weight=weight,
#         reasons=reasons,
#     )


# def compute_weighted_score(
#     direction: SignalDirection,
#     profile: AssetProfile,
#     mtf: MTFAlignment,
#     weights: StrategyWeights,
#     row_1h: pd.Series,
#     row_15m: pd.Series,
#     prev_15m: pd.Series | None = None,
# ) -> tuple[float, dict[str, CategoryScore], list[str]]:
#     """5 kategorinin skorunu hesaplar ve ağırlıklı toplam skor + gerekçe listesi döndürür."""
#     categories = {
#         "trend": score_trend_category(
#             direction=direction,
#             mtf=mtf,
#             row_1h=row_1h,
#             row_15m=row_15m,
#             weight=weights.trend,
#         ),
#         "momentum": score_momentum_category(
#             direction=direction,
#             row_1h=row_1h,
#             row_15m=row_15m,
#             prev_15m=prev_15m,
#             weight=weights.momentum,
#         ),
#         "structure": score_structure_category(
#             direction=direction,
#             row_1h=row_1h,
#             row_15m=row_15m,
#             weight=weights.structure,
#         ),
#         "volume_derivatives": score_volume_derivatives_category(
#             direction=direction,
#             profile=profile,
#             row_15m=row_15m,
#             prev_15m=prev_15m,
#             row_1h=row_1h,
#             weight=weights.volume_derivatives,
#         ),
#         "volatility": score_volatility_category(
#             direction=direction,
#             row_1h=row_1h,
#             row_15m=row_15m,
#             weight=weights.volatility,
#         ),
#     }

#     total_score = sum(cat.weighted_contribution for cat in categories.values())
#     all_reasons: list[str] = []
#     for cat in categories.values():
#         all_reasons.extend(cat.reasons)

#     return round(_clamp(total_score), 2), categories, all_reasons






























"""Kural tabanlı, ağırlıklı ve açıklanabilir 5 kategorili skor motoru.

İki mod destekler:
- 'classic': Mevcut üretim referans skorlama mantığı (geriye dönük tam uyumlu).
- 'pullback_calibrated': Faz B2 kalibrasyonu — bedava trend enflasyonunu azaltır,
  tepe kovalamak yerine sağlıklı geri çekilme/dönüş bölgelerini ödüllendirir ve
  eksik OI/L-S türev verilerinde backtest-canlı skor sapmasını sıfırlar.
"""

from __future__ import annotations

from typing import Literal

import numpy as np
import pandas as pd

from src.core.config import AssetProfile, StrategyWeights
from src.strategy.models import CategoryScore, MTFAlignment, SignalDirection
from src.strategy.regime import MarketRegime

ScoringMode = Literal["classic", "pullback_calibrated"]


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return float(max(low, min(high, value)))


def _finite(val: object) -> bool:
    try:
        return bool(np.isfinite(float(val)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False


def score_trend_category(
    direction: SignalDirection,
    mtf: MTFAlignment,
    row_1h: pd.Series,
    row_15m: pd.Series,
    weight: float,
    scoring_mode: ScoringMode = "classic",
) -> CategoryScore:
    """Trend gücü ve çoklu zaman dilimi hizalamasını 0-100 arasında puanlar."""
    score = 0.0
    reasons: list[str] = []
    is_long = direction == SignalDirection.LONG
    target_sign = 1 if is_long else -1

    c_1h = float(row_1h["close"])
    e20_1h = float(row_1h["ema_20"])
    e50_1h = float(row_1h["ema_50"])
    e200_1h = float(row_1h.get("ema_200", np.nan))
    adx_1h = float(row_1h["adx"])
    pdi_1h = float(row_1h["plus_di"])
    mdi_1h = float(row_1h["minus_di"])
    di_aligned = (pdi_1h > mdi_1h) if is_long else (mdi_1h > pdi_1h)
    st_1h = float(row_1h["supertrend_direction"])
    st_15m = float(row_15m["supertrend_direction"])

    if scoring_mode == "pullback_calibrated":
        # 1. Makro hizalama (enflasyonu önlemek için tavan 20 puan)
        if mtf.macro_1d_bias == target_sign and mtf.macro_4h_bias == target_sign:
            score += 20.0
            reasons.append(f"Trend: 1d ve 4h makro yönleri uyumlu ({direction.value}).")
        elif mtf.macro_1d_bias == target_sign or mtf.macro_4h_bias == target_sign:
            score += 10.0

        # 2. 1h tam EMA hiyerarşisi (en fazla 25 puan)
        if is_long:
            if c_1h > e20_1h > e50_1h:
                score += 15.0
                reasons.append("Trend: 1h fiyat > EMA20 > EMA50 yükseliş diziliminde.")
            elif c_1h > e50_1h:
                score += 8.0
            if _finite(e200_1h) and c_1h > e200_1h and e50_1h > e200_1h:
                score += 10.0
            elif _finite(e200_1h) and c_1h > e200_1h:
                score += 5.0
        else:
            if c_1h < e20_1h < e50_1h:
                score += 15.0
                reasons.append("Trend: 1h fiyat < EMA20 < EMA50 düşüş diziliminde.")
            elif c_1h < e50_1h:
                score += 8.0
            if _finite(e200_1h) and c_1h < e200_1h and e50_1h < e200_1h:
                score += 10.0
            elif _finite(e200_1h) and c_1h < e200_1h:
                score += 5.0

        # 3. 1h ADX sürdürülebilirlik bandı (aşırı yorulmuş ADX > 48 cezalandırılır, en fazla 30 puan)
        if di_aligned:
            if 24.0 <= adx_1h <= 42.0:
                score += 30.0
                reasons.append(f"Trend: 1h ADX={adx_1h:.1f} sürdürülebilir güçlü trend bandında.")
            elif 20.0 <= adx_1h < 24.0:
                score += 18.0
            elif 42.0 < adx_1h <= 50.0:
                score += 18.0
                reasons.append(f"Trend notu: 1h ADX={adx_1h:.1f} olgunlaşmış trend.")
            elif adx_1h > 50.0:
                score += 8.0
                reasons.append(f"Trend uyarısı: 1h ADX={adx_1h:.1f} aşırı yorulmuş/uzamış trend.")
            else:
                score += 6.0

        # 4. 15m EMA20 değer bölgesine yakınlık + Supertrend onayı (en fazla 25 puan)
        if st_1h == target_sign:
            score += 8.0
        if st_15m == target_sign:
            score += 5.0

        c_15m = float(row_15m.get("close", np.nan))
        e20_15m = float(row_15m.get("ema_20", np.nan))
        atr_15m = float(row_15m.get("atr", np.nan))
        if _finite(c_15m) and _finite(e20_15m) and _finite(atr_15m) and atr_15m > 0.0:
            signed_dist = ((c_15m - e20_15m) / atr_15m) if is_long else ((e20_15m - c_15m) / atr_15m)
            if -0.5 <= signed_dist <= 0.8:
                score += 12.0
                reasons.append(f"Trend: 15m fiyat EMA20 değer bölgesine yakın ({signed_dist:+.2f} ATR).")
            elif 0.8 < signed_dist <= 1.5:
                score += 6.0
            else:
                score += 1.0
        else:
            score += 6.0

        return CategoryScore(name="trend", score=_clamp(score), weight=weight, reasons=reasons)

    # --- CLASSIC MOD ---
    if mtf.macro_1d_bias == target_sign and mtf.macro_4h_bias == target_sign:
        score += 35.0
        reasons.append(f"Trend: 1d ve 4h makro yönleri tam uyumlu ({direction.value}).")
    elif mtf.macro_1d_bias == target_sign or mtf.macro_4h_bias == target_sign:
        score += 22.0
        reasons.append(f"Trend: Üst zaman dilimlerinden biri {direction.value}, diğeri nötr (kısmi uyum).")

    if is_long:
        if c_1h > e20_1h > e50_1h:
            score += 18.0
            reasons.append("Trend: 1h fiyat > EMA20 > EMA50 yükseliş diziliminde.")
        elif c_1h > e50_1h:
            score += 10.0
        if _finite(e200_1h) and c_1h > e200_1h:
            score += 7.0
            reasons.append("Trend: 1h fiyat EMA200 üzerinde.")
    else:
        if c_1h < e20_1h < e50_1h:
            score += 18.0
            reasons.append("Trend: 1h fiyat < EMA20 < EMA50 düşüş diziliminde.")
        elif c_1h < e50_1h:
            score += 10.0
        if _finite(e200_1h) and c_1h < e200_1h:
            score += 7.0
            reasons.append("Trend: 1h fiyat EMA200 altında.")

    if di_aligned:
        if adx_1h >= 28.0:
            score += 20.0
            reasons.append(f"Trend: 1h ADX={adx_1h:.1f} ile güçlü yönlü trend.")
        elif adx_1h >= 20.0:
            score += 14.0
            reasons.append(f"Trend: 1h ADX={adx_1h:.1f} ile orta güçte trend.")
        else:
            score += 6.0

    if st_1h == target_sign:
        score += 10.0
    if st_15m == target_sign:
        score += 10.0
        reasons.append("Trend: 15m Supertrend yön onayı veriyor.")

    return CategoryScore(name="trend", score=_clamp(score), weight=weight, reasons=reasons)


def score_momentum_category(
    direction: SignalDirection,
    row_1h: pd.Series,
    row_15m: pd.Series,
    prev_15m: pd.Series | None,
    weight: float,
    scoring_mode: ScoringMode = "classic",
) -> CategoryScore:
    """RSI, MACD ve Stochastic RSI ile momentumu puanlar."""
    score = 0.0
    reasons: list[str] = []
    is_long = direction == SignalDirection.LONG

    rsi_1h = float(row_1h["rsi"])
    rsi_15m = float(row_15m["rsi"])
    macd_hist_1h = float(row_1h["macd_hist"])
    macd_hist_15m = float(row_15m["macd_hist"])
    prev_hist_15m = float(prev_15m["macd_hist"]) if prev_15m is not None else np.nan
    stoch_k = float(row_15m["stoch_rsi_k"])
    stoch_d = float(row_15m["stoch_rsi_d"])

    if scoring_mode == "pullback_calibrated":
        # 1. 1h RSI sağlıklı trend momentumu (en fazla 25 puan)
        if is_long:
            if 46.0 <= rsi_1h <= 64.0:
                score += 25.0
                reasons.append(f"Momentum: 1h RSI={rsi_1h:.1f} sağlıklı yükseliş bölgesinde.")
            elif 40.0 <= rsi_1h < 46.0 or 64.0 < rsi_1h <= 70.0:
                score += 14.0
            elif rsi_1h > 72.0:
                score += 2.0
                reasons.append(f"Momentum uyarısı: 1h RSI={rsi_1h:.1f} aşırı uzamış.")
            else:
                score += 8.0

            # 2. 15m RSI soğumuş geri çekilme bölgesi (en fazla 25 puan)
            if 40.0 <= rsi_15m <= 58.0:
                score += 25.0
                reasons.append(f"Momentum: 15m RSI={rsi_15m:.1f} geri çekilme/değer bölgesinde.")
            elif 34.0 <= rsi_15m < 40.0 or 58.0 < rsi_15m <= 64.0:
                score += 14.0
            elif rsi_15m > 66.0:
                score += 3.0
                reasons.append(f"Momentum uyarısı: 15m RSI={rsi_15m:.1f} tepe kovalamaya yakın.")
            else:
                score += 6.0
        else:
            if 36.0 <= rsi_1h <= 54.0:
                score += 25.0
                reasons.append(f"Momentum: 1h RSI={rsi_1h:.1f} sağlıklı düşüş bölgesinde.")
            elif 30.0 <= rsi_1h < 36.0 or 54.0 < rsi_1h <= 60.0:
                score += 14.0
            elif rsi_1h < 28.0:
                score += 2.0
                reasons.append(f"Momentum uyarısı: 1h RSI={rsi_1h:.1f} aşırı satılmış.")
            else:
                score += 8.0

            if 42.0 <= rsi_15m <= 60.0:
                score += 25.0
                reasons.append(f"Momentum: 15m RSI={rsi_15m:.1f} geri çekilme/değer bölgesinde.")
            elif 36.0 <= rsi_15m < 42.0 or 60.0 < rsi_15m <= 66.0:
                score += 14.0
            elif rsi_15m < 34.0:
                score += 3.0
                reasons.append(f"Momentum uyarısı: 15m RSI={rsi_15m:.1f} dip kovalamaya yakın.")
            else:
                score += 6.0

        # 3. MACD 1h uyum + 15m dönüş ivmesi (en fazla 25 puan)
        if is_long:
            if _finite(macd_hist_1h) and macd_hist_1h > 0.0:
                score += 13.0
            if _finite(macd_hist_15m) and _finite(prev_hist_15m) and macd_hist_15m > prev_hist_15m:
                score += 12.0
                reasons.append("Momentum: 15m MACD histogramı yukarı dönüyor.")
            elif _finite(macd_hist_15m) and macd_hist_15m > 0.0:
                score += 6.0
        else:
            if _finite(macd_hist_1h) and macd_hist_1h < 0.0:
                score += 13.0
            if _finite(macd_hist_15m) and _finite(prev_hist_15m) and macd_hist_15m < prev_hist_15m:
                score += 12.0
                reasons.append("Momentum: 15m MACD histogramı aşağı dönüyor.")
            elif _finite(macd_hist_15m) and macd_hist_15m < 0.0:
                score += 6.0

        # 4. 15m StochRSI geri çekilme dönüşü (en fazla 25 puan; tepe > 75 cezalandırılır)
        if _finite(stoch_k) and _finite(stoch_d):
            if is_long:
                if stoch_k > stoch_d and 15.0 <= stoch_k <= 65.0:
                    score += 25.0
                    reasons.append(f"Momentum: 15m StochRSI ({stoch_k:.0f}>{stoch_d:.0f}) geri çekilmeden yukarı dönük.")
                elif 15.0 <= stoch_k <= 65.0:
                    score += 14.0
                elif 65.0 < stoch_k < 78.0:
                    score += 7.0
                else:
                    score += 0.0
            else:
                if stoch_k < stoch_d and 35.0 <= stoch_k <= 85.0:
                    score += 25.0
                    reasons.append(f"Momentum: 15m StochRSI ({stoch_k:.0f}<{stoch_d:.0f}) tepkiden aşağı dönük.")
                elif 35.0 <= stoch_k <= 85.0:
                    score += 14.0
                elif 22.0 < stoch_k < 35.0:
                    score += 7.0
                else:
                    score += 0.0

        return CategoryScore(name="momentum", score=_clamp(score), weight=weight, reasons=reasons)

    # --- CLASSIC MOD ---
    if is_long:
        if 48.0 <= rsi_1h <= 68.0:
            score += 25.0
            reasons.append(f"Momentum: 1h RSI={rsi_1h:.1f} sağlıklı yükseliş bölgesinde.")
        elif 42.0 <= rsi_1h < 48.0 or 68.0 < rsi_1h <= 74.0:
            score += 15.0
        elif rsi_1h > 78.0:
            score += 0.0
            reasons.append(f"Momentum uyarısı: 1h RSI={rsi_1h:.1f} aşırı alım bölgesinde.")
        else:
            score += 8.0

        if 45.0 <= rsi_15m <= 68.0:
            score += 15.0
        elif rsi_15m > 75.0:
            reasons.append(f"Momentum uyarısı: 15m RSI={rsi_15m:.1f} tepeye yakın (aşırı alım).")
        elif 35.0 <= rsi_15m < 45.0:
            score += 10.0
    else:
        if 32.0 <= rsi_1h <= 52.0:
            score += 25.0
            reasons.append(f"Momentum: 1h RSI={rsi_1h:.1f} sağlıklı düşüş bölgesinde.")
        elif 26.0 <= rsi_1h < 32.0 or 52.0 < rsi_1h <= 58.0:
            score += 15.0
        elif rsi_1h < 22.0:
            score += 0.0
            reasons.append(f"Momentum uyarısı: 1h RSI={rsi_1h:.1f} aşırı satım bölgesinde.")
        else:
            score += 8.0

        if 32.0 <= rsi_15m <= 55.0:
            score += 15.0
        elif rsi_15m < 25.0:
            reasons.append(f"Momentum uyarısı: 15m RSI={rsi_15m:.1f} dibe yakın (aşırı satım).")
        elif 55.0 < rsi_15m <= 65.0:
            score += 10.0

    if is_long:
        if _finite(macd_hist_1h) and macd_hist_1h > 0.0:
            score += 15.0
        if _finite(macd_hist_15m) and macd_hist_15m > 0.0:
            score += 12.0
            if _finite(prev_hist_15m) and macd_hist_15m > prev_hist_15m:
                score += 8.0
                reasons.append("Momentum: 15m MACD histogramı pozitif ve ivmeleniyor.")
            else:
                reasons.append("Momentum: 15m MACD histogramı pozitif.")
    else:
        if _finite(macd_hist_1h) and macd_hist_1h < 0.0:
            score += 15.0
        if _finite(macd_hist_15m) and macd_hist_15m < 0.0:
            score += 12.0
            if _finite(prev_hist_15m) and macd_hist_15m < prev_hist_15m:
                score += 8.0
                reasons.append("Momentum: 15m MACD histogramı negatif ve hızlanıyor.")
            else:
                reasons.append("Momentum: 15m MACD histogramı negatif.")

    if _finite(stoch_k) and _finite(stoch_d):
        if is_long:
            if stoch_k > stoch_d and stoch_k < 82.0:
                score += 25.0
                reasons.append(f"Momentum: 15m StochRSI ({stoch_k:.0f}>{stoch_d:.0f}) yukarı dönük.")
            elif stoch_k < 85.0:
                score += 12.0
        else:
            if stoch_k < stoch_d and stoch_k > 18.0:
                score += 25.0
                reasons.append(f"Momentum: 15m StochRSI ({stoch_k:.0f}<{stoch_d:.0f}) aşağı dönük.")
            elif stoch_k > 15.0:
                score += 12.0

    return CategoryScore(name="momentum", score=_clamp(score), weight=weight, reasons=reasons)


def score_structure_category(
    direction: SignalDirection,
    row_1h: pd.Series,
    row_15m: pd.Series,
    weight: float,
) -> CategoryScore:
    """HH/HL–LH/LL piyasa yapısı ve en yakın destek/dirence göre konumu puanlar."""
    score = 0.0
    reasons: list[str] = []
    is_long = direction == SignalDirection.LONG
    target_sign = 1 if is_long else -1

    struct_1h = int(row_1h.get("structure_trend", 0)) if pd.notna(row_1h.get("structure_trend")) else 0
    struct_15m = int(row_15m.get("structure_trend", 0)) if pd.notna(row_15m.get("structure_trend")) else 0

    if struct_1h == target_sign:
        score += 30.0
        label = "HH/HL yükseliş" if is_long else "LH/LL düşüş"
        reasons.append(f"Yapı: 1h piyasa yapısı {label} diziliminde.")
    elif struct_1h == 0:
        score += 15.0

    if struct_15m == target_sign:
        score += 15.0
        reasons.append("Yapı: 15m mikro yapı işlem yönünü teyit ediyor.")
    elif struct_15m == 0:
        score += 7.0

    atr_pct_1h = float(row_1h.get("atr_pct", np.nan))
    opposing_dist = (
        float(row_1h.get("dist_to_resistance_pct", np.nan))
        if is_long
        else float(row_1h.get("dist_to_support_pct", np.nan))
    )
    favorable_dist = (
        float(row_1h.get("dist_to_support_pct", np.nan))
        if is_long
        else float(row_1h.get("dist_to_resistance_pct", np.nan))
    )

    if not _finite(opposing_dist):
        score += 35.0
        reasons.append("Yapı: 1h grafikte yakın karşı S/R engeli yok (açık alan).")
    elif _finite(atr_pct_1h) and atr_pct_1h > 0.0:
        clearance_in_atr = opposing_dist / atr_pct_1h
        if clearance_in_atr >= 2.5:
            score += 35.0
            reasons.append(f"Yapı: Karşı S/R bölgesi yeterince uzak (%{opposing_dist:.2f}).")
        elif clearance_in_atr >= 1.5:
            score += 22.0
        elif clearance_in_atr >= 1.0:
            score += 10.0
        else:
            reasons.append(
                f"Yapı uyarısı: Fiyat karşı S/R bölgesine çok yakın (%{opposing_dist:.2f})."
            )

    if _finite(favorable_dist) and _finite(atr_pct_1h) and atr_pct_1h > 0.0:
        support_in_atr = favorable_dist / atr_pct_1h
        if 0.3 <= support_in_atr <= 2.0:
            score += 20.0
            side_name = "desteğe" if is_long else "dirence"
            reasons.append(f"Yapı: Fiyat yakın {side_name} yaslı (%{favorable_dist:.2f}).")
        elif support_in_atr < 3.5:
            score += 12.0
        else:
            score += 5.0
    else:
        score += 10.0

    return CategoryScore(name="structure", score=_clamp(score), weight=weight, reasons=reasons)


def score_volume_derivatives_category(
    direction: SignalDirection,
    profile: AssetProfile,
    row_15m: pd.Series,
    prev_15m: pd.Series | None,
    row_1h: pd.Series,
    weight: float,
    scoring_mode: ScoringMode = "classic",
) -> CategoryScore:
    """Hacim (VWAP, RelVol, OBV) ve kripto türev verilerini (Funding, OI, L/S) puanlar."""
    reasons: list[str] = []
    is_long = direction == SignalDirection.LONG

    vol_score = 0.0
    close_15m = float(row_15m["close"])
    vwap_15m = float(row_15m.get("vwap", np.nan))
    rel_vol_15m = float(row_15m.get("rel_volume", np.nan))
    obv_now = float(row_15m.get("obv", np.nan))
    obv_prev = float(prev_15m.get("obv", np.nan)) if prev_15m is not None else np.nan

    if _finite(vwap_15m):
        if (is_long and close_15m >= vwap_15m) or (not is_long and close_15m <= vwap_15m):
            vol_score += 40.0
            pos_txt = "üzerinde" if is_long else "altında"
            reasons.append(f"Hacim: 15m fiyat günlük VWAP {pos_txt}.")
        else:
            vol_score += 10.0

    if _finite(rel_vol_15m):
        if rel_vol_15m >= 1.3:
            vol_score += 35.0
            reasons.append(f"Hacim: Göreli hacim güçlü ({rel_vol_15m:.2f}x).")
        elif rel_vol_15m >= 0.85:
            vol_score += 24.0
        elif rel_vol_15m >= 0.5:
            vol_score += 12.0
        else:
            vol_score += 5.0
            reasons.append(f"Hacim uyarısı: İşlem hacmi düşük ({rel_vol_15m:.2f}x).")
    else:
        vol_score += 15.0

    if _finite(obv_now) and _finite(obv_prev):
        if (is_long and obv_now > obv_prev) or (not is_long and obv_now < obv_prev):
            vol_score += 25.0
        else:
            vol_score += 8.0
    else:
        vol_score += 12.0

    fr_z = row_1h.get("funding_zscore", np.nan)
    oi_chg = row_1h.get("oi_change_pct", np.nan)
    ls_ratio = row_1h.get("long_short_ratio", np.nan)
    has_deriv = profile.uses_derivatives_data and any(
        _finite(v) for v in (fr_z, oi_chg, ls_ratio)
    )

    if not has_deriv:
        return CategoryScore(
            name="volume_derivatives",
            score=_clamp(vol_score),
            weight=weight,
            reasons=reasons,
        )

    if scoring_mode == "pullback_calibrated":
        # Her mevcut türev alt metriği bağımsız 0-100 ölçeğinde puanlanır ve yalnızca
        # mevcut olanların ortalaması alınır -> eski 11 ayda NaN olan OI/L-S kayma yaratmaz.
        sub_scores: list[float] = []

        if _finite(fr_z):
            fr_val = float(fr_z)
            if is_long:
                if fr_val > 2.0:
                    sub_scores.append(15.0)
                    reasons.append(f"Türev uyarısı: Funding z={fr_val:.2f} (long tarafı aşırı kalabalık).")
                elif fr_val < -0.5:
                    sub_scores.append(85.0)
                    reasons.append(f"Türev: Negatif funding z={fr_val:.2f} long lehine.")
                else:
                    sub_scores.append(60.0)
            else:
                if fr_val < -2.0:
                    sub_scores.append(15.0)
                    reasons.append(f"Türev uyarısı: Funding z={fr_val:.2f} (short tarafı aşırı kalabalık).")
                elif fr_val > 0.5:
                    sub_scores.append(85.0)
                    reasons.append(f"Türev: Pozitif funding z={fr_val:.2f} short lehine.")
                else:
                    sub_scores.append(60.0)

        if _finite(oi_chg):
            oi_val = float(oi_chg)
            if oi_val >= 1.5:
                sub_scores.append(80.0)
                reasons.append(f"Türev: Open Interest %{oi_val:+.1f} artışla trendi destekliyor.")
            elif oi_val <= -5.0:
                sub_scores.append(35.0)
            else:
                sub_scores.append(60.0)

        if _finite(ls_ratio):
            ls_val = float(ls_ratio)
            if is_long and ls_val > 2.5:
                sub_scores.append(30.0)
                reasons.append(f"Türev uyarısı: L/S={ls_val:.2f} bireysel long yoğunluğu yüksek.")
            elif not is_long and ls_val < 0.6:
                sub_scores.append(30.0)
                reasons.append(f"Türev uyarısı: L/S={ls_val:.2f} bireysel short yoğunluğu yüksek.")
            else:
                sub_scores.append(60.0)

        deriv_score = sum(sub_scores) / len(sub_scores) if sub_scores else 60.0
        blended = (0.55 * _clamp(vol_score)) + (0.45 * _clamp(deriv_score))
        return CategoryScore(
            name="volume_derivatives",
            score=_clamp(blended),
            weight=weight,
            reasons=reasons,
        )

    # --- CLASSIC MOD ---
    deriv_score = 55.0

    if _finite(fr_z):
        fr_val = float(fr_z)
        if is_long:
            if fr_val > 2.0:
                deriv_score -= 30.0
                reasons.append(f"Türev uyarısı: Funding z={fr_val:.2f} (long tarafı aşırı kalabalık).")
            elif fr_val < -0.5:
                deriv_score += 20.0
                reasons.append(f"Türev: Negatif funding z={fr_val:.2f} long lehine.")
            else:
                deriv_score += 10.0
        else:
            if fr_val < -2.0:
                deriv_score -= 30.0
                reasons.append(f"Türev uyarısı: Funding z={fr_val:.2f} (short tarafı aşırı kalabalık).")
            elif fr_val > 0.5:
                deriv_score += 20.0
                reasons.append(f"Türev: Pozitif funding z={fr_val:.2f} short lehine.")
            else:
                deriv_score += 10.0

    if _finite(oi_chg):
        oi_val = float(oi_chg)
        if oi_val >= 1.5:
            deriv_score += 15.0
            reasons.append(f"Türev: Open Interest %{oi_val:+.1f} artışla trendi destekliyor.")
        elif oi_val <= -5.0:
            deriv_score -= 10.0

    if _finite(ls_ratio):
        ls_val = float(ls_ratio)
        if is_long and ls_val > 2.5:
            deriv_score -= 12.0
            reasons.append(f"Türev uyarısı: L/S={ls_val:.2f} bireysel long yoğunluğu yüksek.")
        elif not is_long and ls_val < 0.6:
            deriv_score -= 12.0
            reasons.append(f"Türev uyarısı: L/S={ls_val:.2f} bireysel short yoğunluğu yüksek.")
        else:
            deriv_score += 10.0

    blended = (0.55 * _clamp(vol_score)) + (0.45 * _clamp(deriv_score))
    return CategoryScore(
        name="volume_derivatives",
        score=_clamp(blended),
        weight=weight,
        reasons=reasons,
    )


def score_volatility_category(
    direction: SignalDirection,
    row_1h: pd.Series,
    row_15m: pd.Series,
    weight: float,
    scoring_mode: ScoringMode = "classic",
) -> CategoryScore:
    """Volatilite sağlığını ve Bollinger bant konumunu puanlar."""
    score = 0.0
    reasons: list[str] = []
    is_long = direction == SignalDirection.LONG

    atr_ratio_1h = float(row_1h.get("atr_vol_ratio", np.nan))
    atr_ratio_15m = float(row_15m.get("atr_vol_ratio", np.nan))
    bb_pct_b_15m = float(row_15m.get("bb_percent_b", np.nan))
    reg_1h = str(row_1h.get("regime", MarketRegime.UNKNOWN.value))
    is_squeeze_1h = bool(row_1h.get("is_squeeze", False))

    if scoring_mode == "pullback_calibrated":
        # 1. 1h volatilite sağlığı (en fazla 40 puan)
        if _finite(atr_ratio_1h):
            if 0.70 <= atr_ratio_1h <= 1.50:
                score += 40.0
                reasons.append(f"Volatilite: 1h ATR oranı sağlıklı aralıkta ({atr_ratio_1h:.2f}x).")
            elif 0.50 <= atr_ratio_1h < 0.70 or 1.50 < atr_ratio_1h <= 1.85:
                score += 24.0
            else:
                score += 8.0
        else:
            score += 20.0

        # 2. 15m volatilite dengesi (en fazla 25 puan)
        if _finite(atr_ratio_15m):
            if 0.65 <= atr_ratio_15m <= 1.65:
                score += 25.0
            elif atr_ratio_15m <= 1.95:
                score += 14.0
            else:
                score += 5.0
        else:
            score += 15.0

        # 3. Bollinger %B değer bölgesi (en fazla 35 puan; banda yapışık kovalamaya ceza)
        if _finite(bb_pct_b_15m):
            if is_long:
                if 0.25 <= bb_pct_b_15m <= 0.65:
                    score += 35.0
                    reasons.append(f"Volatilite: 15m fiyat Bollinger değer bölgesinde (%B={bb_pct_b_15m:.2f}).")
                elif 0.65 < bb_pct_b_15m <= 0.80 or 0.10 <= bb_pct_b_15m < 0.25:
                    score += 18.0
                else:
                    score += 4.0
                    reasons.append(f"Volatilite uyarısı: 15m fiyat üst banda aşırı uzamış (%B={bb_pct_b_15m:.2f}).")
            else:
                if 0.35 <= bb_pct_b_15m <= 0.75:
                    score += 35.0
                    reasons.append(f"Volatilite: 15m fiyat Bollinger değer bölgesinde (%B={bb_pct_b_15m:.2f}).")
                elif 0.20 <= bb_pct_b_15m < 0.35 or 0.75 < bb_pct_b_15m <= 0.90:
                    score += 18.0
                else:
                    score += 4.0
                    reasons.append(f"Volatilite uyarısı: 15m fiyat alt banda aşırı uzamış (%B={bb_pct_b_15m:.2f}).")
        else:
            score += 15.0
    else:
        # --- CLASSIC MOD ---
        if _finite(atr_ratio_1h):
            if 0.70 <= atr_ratio_1h <= 1.50:
                score += 45.0
                reasons.append(f"Volatilite: 1h ATR oranı sağlıklı aralıkta ({atr_ratio_1h:.2f}x).")
            elif 0.50 <= atr_ratio_1h < 0.70 or 1.50 < atr_ratio_1h <= 1.85:
                score += 28.0
            else:
                score += 10.0
                reasons.append(f"Volatilite uyarısı: 1h ATR oranı uç bölgede ({atr_ratio_1h:.2f}x).")
        else:
            score += 25.0

        if _finite(atr_ratio_15m):
            if 0.65 <= atr_ratio_15m <= 1.65:
                score += 25.0
            elif atr_ratio_15m <= 1.95:
                score += 14.0
            else:
                score += 5.0
        else:
            score += 15.0

        if _finite(bb_pct_b_15m):
            if is_long:
                if 0.35 <= bb_pct_b_15m <= 0.85:
                    score += 30.0
                    reasons.append(f"Volatilite: 15m fiyat Bollinger bandı içinde dengeli (%B={bb_pct_b_15m:.2f}).")
                elif bb_pct_b_15m > 1.05:
                    score += 5.0
                    reasons.append(f"Volatilite uyarısı: Fiyat üst Bollinger bandından aşırı taşmış (%B={bb_pct_b_15m:.2f}).")
                else:
                    score += 18.0
            else:
                if 0.15 <= bb_pct_b_15m <= 0.65:
                    score += 30.0
                    reasons.append(f"Volatilite: 15m fiyat Bollinger bandı içinde dengeli (%B={bb_pct_b_15m:.2f}).")
                elif bb_pct_b_15m < -0.05:
                    score += 5.0
                    reasons.append(f"Volatilite uyarısı: Fiyat alt Bollinger bandından aşırı taşmış (%B={bb_pct_b_15m:.2f}).")
                else:
                    score += 18.0
        else:
            score += 15.0

    if reg_1h == MarketRegime.HIGH_VOLATILITY.value:
        score = min(score, 25.0)
    elif is_squeeze_1h:
        reasons.append("Volatilite notu: 1h grafikte Bollinger sıkışması (squeeze) mevcut.")

    return CategoryScore(name="volatility", score=_clamp(score), weight=weight, reasons=reasons)


def compute_weighted_score(
    direction: SignalDirection,
    profile: AssetProfile,
    mtf: MTFAlignment,
    weights: StrategyWeights,
    row_1h: pd.Series,
    row_15m: pd.Series,
    prev_15m: pd.Series | None = None,
    scoring_mode: ScoringMode = "classic",
) -> tuple[float, dict[str, CategoryScore], list[str]]:
    """5 kategorinin skorunu hesaplar ve ağırlıklı toplam skor + gerekçe listesi döndürür."""
    categories = {
        "trend": score_trend_category(
            direction=direction,
            mtf=mtf,
            row_1h=row_1h,
            row_15m=row_15m,
            weight=weights.trend,
            scoring_mode=scoring_mode,
        ),
        "momentum": score_momentum_category(
            direction=direction,
            row_1h=row_1h,
            row_15m=row_15m,
            prev_15m=prev_15m,
            weight=weights.momentum,
            scoring_mode=scoring_mode,
        ),
        "structure": score_structure_category(
            direction=direction,
            row_1h=row_1h,
            row_15m=row_15m,
            weight=weights.structure,
        ),
        "volume_derivatives": score_volume_derivatives_category(
            direction=direction,
            profile=profile,
            row_15m=row_15m,
            prev_15m=prev_15m,
            row_1h=row_1h,
            weight=weights.volume_derivatives,
            scoring_mode=scoring_mode,
        ),
        "volatility": score_volatility_category(
            direction=direction,
            row_1h=row_1h,
            row_15m=row_15m,
            weight=weights.volatility,
            scoring_mode=scoring_mode,
        ),
    }

    total_score = sum(cat.weighted_contribution for cat in categories.values())
    all_reasons: list[str] = []
    for cat in categories.values():
        all_reasons.extend(cat.reasons)

    return round(_clamp(total_score), 2), categories, all_reasons