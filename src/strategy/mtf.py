"""Çoklu zaman dilimi (MTF) senkronizasyonu ve ana yön filtresi.

Temel kurallar:
1. SIFIR LOOK-AHEAD BIAS: Bir 15m mumu değerlendirilirken üst zaman dilimlerinden
   (1h, 4h, 1d) yalnızca close_time_ms <= entry_close_time_ms koşulunu sağlayan
   (yani o an itibarıyla kesin olarak KAPANMIŞ) son mum seçilir.
2. Hiyerarşi:
   - 1d + 4h: Ana yön filtresi (macro bias)
   - 1h: Kurulum (setup) doğrulaması
   - 15m: Giriş zamanlaması
3. Üst zaman dilimi yönüne ters işlem varsayılan olarak (allow_counter_trend=False)
   engellenir.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.strategy.models import MTFAlignment, SignalDirection
from src.strategy.regime import MarketRegime


def get_latest_closed_row_pos(
    higher_close_times_ms: np.ndarray,
    entry_close_time_ms: int,
) -> int | None:
    """Artan sırada close_time_ms dizisinde entry_close_time_ms'den küçük/eşit son indeksi bulur.

    Args:
        higher_close_times_ms: Üst zaman diliminin artan sırada close_time_ms dizisi.
        entry_close_time_ms: Giriş (15m) mumunun kapanış zamanı (ms, UTC).

    Returns:
        Kapanmış son üst zaman dilimi satırının pozisyonel indeksi; yoksa None.
    """
    if len(higher_close_times_ms) == 0:
        return None
    idx = int(np.searchsorted(higher_close_times_ms, entry_close_time_ms, side="right")) - 1
    if idx < 0:
        return None
    return idx


def infer_timeframe_bias(row: pd.Series) -> int:
    """Tek bir zaman dilimi satırından yön eğilimini (+1 yükseliş, -1 düşüş, 0 nötr) çıkarır.

    Öncelik:
        1. Rejim TREND_UP ise doğrudan +1, TREND_DOWN ise doğrudan -1.
        2. Rejim RANGING veya HIGH_VOLATILITY ise ancak 4 yön kanıtından en az 3'ü
           aynı tarafı gösteriyorsa eğilim atanır; aksi halde 0 (nötr) kalır.
    """
    regime = str(row.get("regime", MarketRegime.UNKNOWN.value))
    if regime == MarketRegime.UNKNOWN.value:
        return 0
    if regime == MarketRegime.TREND_UP.value:
        return 1
    if regime == MarketRegime.TREND_DOWN.value:
        return -1

    # Yatay veya yüksek volatilite rejiminde yapısal/EMA eğilimi kontrolü
    close = float(row.get("close", np.nan))
    ema20 = float(row.get("ema_20", np.nan))
    ema50 = float(row.get("ema_50", np.nan))
    st_dir = float(row.get("supertrend_direction", np.nan))
    struct = int(row.get("structure_trend", 0)) if pd.notna(row.get("structure_trend")) else 0

    if not (np.isfinite(close) and np.isfinite(ema20) and np.isfinite(ema50) and np.isfinite(st_dir)):
        return 0

    bull_score = (
        int(close > ema50)
        + int(ema20 > ema50)
        + int(st_dir == 1.0)
        + int(struct == 1)
    )
    bear_score = (
        int(close < ema50)
        + int(ema20 < ema50)
        + int(st_dir == -1.0)
        + int(struct == -1)
    )

    if bull_score >= 3 and bear_score == 0:
        return 1
    if bear_score >= 3 and bull_score == 0:
        return -1
    return 0


def evaluate_mtf_alignment(
    row_1d: pd.Series,
    row_4h: pd.Series,
    row_1h: pd.Series,
    row_15m: pd.Series,
    allow_counter_trend: bool = False,
) -> MTFAlignment:
    """1d, 4h, 1h ve 15m kapanmış mumlarını karşılaştırarak izin verilen işlem yönünü belirler."""
    bias_1d = infer_timeframe_bias(row_1d)
    bias_4h = infer_timeframe_bias(row_4h)
    bias_1h = infer_timeframe_bias(row_1h)
    bias_15m = infer_timeframe_bias(row_15m)

    reg_1d = str(row_1d.get("regime", MarketRegime.UNKNOWN.value))
    reg_4h = str(row_4h.get("regime", MarketRegime.UNKNOWN.value))
    reg_1h = str(row_1h.get("regime", MarketRegime.UNKNOWN.value))
    reg_15m = str(row_15m.get("regime", MarketRegime.UNKNOWN.value))

    # 1. Makro yön (1d + 4h) belirleme
    if bias_1d != 0 and bias_4h != 0:
        if bias_1d == bias_4h:
            macro_dir = SignalDirection.LONG if bias_1d > 0 else SignalDirection.SHORT
            macro_status = "FULL_ALIGN"
        else:
            macro_dir = SignalDirection.NO_TRADE
            macro_status = "CONFLICT"
    elif bias_1d != 0 and bias_4h == 0:
        macro_dir = SignalDirection.LONG if bias_1d > 0 else SignalDirection.SHORT
        macro_status = "PARTIAL_ALIGN"
    elif bias_4h != 0 and bias_1d == 0:
        macro_dir = SignalDirection.LONG if bias_4h > 0 else SignalDirection.SHORT
        macro_status = "PARTIAL_ALIGN"
    else:
        macro_dir = SignalDirection.NO_TRADE
        macro_status = "NEUTRAL"

    # 2. Üst zaman dilimi çakışıyorsa veya yönsüzse
    if macro_dir == SignalDirection.NO_TRADE:
        if allow_counter_trend and bias_1h != 0 and bias_1h == bias_15m:
            allowed = SignalDirection.LONG if bias_1h > 0 else SignalDirection.SHORT
            return MTFAlignment(
                macro_1d_bias=bias_1d,
                macro_4h_bias=bias_4h,
                setup_1h_bias=bias_1h,
                entry_15m_bias=bias_15m,
                macro_1d_regime=reg_1d,
                macro_4h_regime=reg_4h,
                setup_1h_regime=reg_1h,
                entry_15m_regime=reg_15m,
                allowed_direction=allowed,
                alignment_level="PARTIAL_ALIGN",
                summary=f"Makro nötr/çakışmalı ({reg_1d}/{reg_4h}); counter-trend izniyle 1h+15m ({allowed.value}) yönü alındı.",
            )

        reason = (
            f"1d ({reg_1d}) ve 4h ({reg_4h}) yönleri birbiriyle çakışıyor."
            if macro_status == "CONFLICT"
            else f"Hem 1d ({reg_1d}) hem 4h ({reg_4h}) net bir makro yön göstermiyor."
        )
        return MTFAlignment(
            macro_1d_bias=bias_1d,
            macro_4h_bias=bias_4h,
            setup_1h_bias=bias_1h,
            entry_15m_bias=bias_15m,
            macro_1d_regime=reg_1d,
            macro_4h_regime=reg_4h,
            setup_1h_regime=reg_1h,
            entry_15m_regime=reg_15m,
            allowed_direction=SignalDirection.NO_TRADE,
            alignment_level=macro_status,  # type: ignore[arg-type]
            summary=reason,
        )

    # 3. Kurulum (1h) ve giriş (15m) zaman dilimlerinin makro yönle uyumu
    target_sign = 1 if macro_dir == SignalDirection.LONG else -1

    # 1h makro yöne açıkça tersse işlemi engelle (üst trende karşı işlem yok)
    if bias_1h == -target_sign:
        return MTFAlignment(
            macro_1d_bias=bias_1d,
            macro_4h_bias=bias_4h,
            setup_1h_bias=bias_1h,
            entry_15m_bias=bias_15m,
            macro_1d_regime=reg_1d,
            macro_4h_regime=reg_4h,
            setup_1h_regime=reg_1h,
            entry_15m_regime=reg_15m,
            allowed_direction=SignalDirection.NO_TRADE,
            alignment_level="CONFLICT",
            summary=(
                f"Makro yön {macro_dir.value} ({reg_1d}/{reg_4h}), ancak 1h kurulumu "
                f"ters yönde ({reg_1h}) -> işlem engellendi."
            ),
        )

    # 1h tamamen yönsüzken 15m de desteklemiyorsa giriş için erken
    if bias_1h == 0 and bias_15m != target_sign:
        return MTFAlignment(
            macro_1d_bias=bias_1d,
            macro_4h_bias=bias_4h,
            setup_1h_bias=bias_1h,
            entry_15m_bias=bias_15m,
            macro_1d_regime=reg_1d,
            macro_4h_regime=reg_4h,
            setup_1h_regime=reg_1h,
            entry_15m_regime=reg_15m,
            allowed_direction=SignalDirection.NO_TRADE,
            alignment_level="NEUTRAL",
            summary=(
                f"Makro yön {macro_dir.value}, fakat 1h nötr ({reg_1h}) ve "
                f"15m ({reg_15m}) henüz giriş onayı vermiyor."
            ),
        )

    # 15m açıkça ters yöndeyse düşen bıçağı tutma (ters dönüş onayı bekle)
    if bias_15m == -target_sign:
        return MTFAlignment(
            macro_1d_bias=bias_1d,
            macro_4h_bias=bias_4h,
            setup_1h_bias=bias_1h,
            entry_15m_bias=bias_15m,
            macro_1d_regime=reg_1d,
            macro_4h_regime=reg_4h,
            setup_1h_regime=reg_1h,
            entry_15m_regime=reg_15m,
            allowed_direction=SignalDirection.NO_TRADE,
            alignment_level="CONFLICT",
            summary=(
                f"Makro yön {macro_dir.value}, ancak 15m giriş grafiği şu an ters momentumda "
                f"({reg_15m}) -> dönüş onayı bekleniyor."
            ),
        )

    final_level = (
        "FULL_ALIGN"
        if (macro_status == "FULL_ALIGN" and bias_1h == target_sign and bias_15m == target_sign)
        else "PARTIAL_ALIGN"
    )
    summary = (
        f"MTF uyumu ({final_level}): {macro_dir.value} | "
        f"1d={reg_1d}, 4h={reg_4h}, 1h={reg_1h}, 15m={reg_15m}"
    )

    return MTFAlignment(
        macro_1d_bias=bias_1d,
        macro_4h_bias=bias_4h,
        setup_1h_bias=bias_1h,
        entry_15m_bias=bias_15m,
        macro_1d_regime=reg_1d,
        macro_4h_regime=reg_4h,
        setup_1h_regime=reg_1h,
        entry_15m_regime=reg_15m,
        allowed_direction=macro_dir,
        alignment_level=final_level,  # type: ignore[arg-type]
        summary=summary,
    )