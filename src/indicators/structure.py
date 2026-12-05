"""Geleceğe bakmayan (look-ahead bias'sız) piyasa yapısı ve destek/direnç modülü.

Nasıl çalışır?
1. Bir mumdaki (p) tepe/dip noktası ancak sağındaki 'swing_right' adet mum
   kapandıktan sonra kesinleşir.
2. Bu nedenle swing olayı geçmişteki p indeksine değil, kesinleştiği t = p + swing_right
   indeksine yazılır. Böylece backtest ve canlı çalışma birebir aynı bilgiyi görür.
3. Onaylanmış swing seviyeleri ATR tabanlı toleransla kümelenerek dinamik
   destek/direnç bölgeleri (zone) üretilir.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd

from src.core.config import StructureParams
from src.indicators._math import validate_period

STRUCTURE_COLUMNS = [
    "confirmed_swing_high",
    "confirmed_swing_low",
    "last_swing_high",
    "prev_swing_high",
    "last_swing_low",
    "prev_swing_low",
    "structure_trend",
    "nearest_support",
    "nearest_resistance",
    "dist_to_support_pct",
    "dist_to_resistance_pct",
]


@dataclass(frozen=True)
class SupportResistanceZone:
    """Yakın swing seviyelerinin kümelenmesiyle oluşan destek veya direnç bölgesi."""

    zone_type: Literal["SUPPORT", "RESISTANCE"]
    center_price: float
    lower_bound: float
    upper_bound: float
    touch_count: int
    distance_pct: float
    last_confirm_bar: int


def detect_confirmed_swings(
    high: pd.Series,
    low: pd.Series,
    swing_left: int = 3,
    swing_right: int = 3,
) -> pd.DataFrame:
    """Yalnızca sağ onay mumları kapandığında ortaya çıkan swing high/low serilerini hesaplar.

    Eşit tepe/dip (plato) kuralı:
        - Sol pencerede >= (veya low için <=)
        - Sağ pencerede kesin > (veya low için <)
    Bu kural aynı düz tepede iki kez swing üretilmesini engeller.
    """
    validate_period(swing_left, name="swing_left", min_value=1)
    validate_period(swing_right, name="swing_right", min_value=1)

    n = len(high)
    high_arr = high.to_numpy(dtype=float)
    low_arr = low.to_numpy(dtype=float)

    confirmed_sh = np.full(n, np.nan, dtype=float)
    confirmed_sl = np.full(n, np.nan, dtype=float)
    last_sh = np.full(n, np.nan, dtype=float)
    prev_sh = np.full(n, np.nan, dtype=float)
    last_sl = np.full(n, np.nan, dtype=float)
    prev_sl = np.full(n, np.nan, dtype=float)
    structure_trend = np.zeros(n, dtype=int)

    cur_last_sh = np.nan
    cur_prev_sh = np.nan
    cur_last_sl = np.nan
    cur_prev_sl = np.nan

    min_confirm_idx = swing_left + swing_right

    for t in range(n):
        if t >= min_confirm_idx:
            # Aday pivot noktası p; t anında [p - left .. p + right = t] tamamen kapanmıştır
            p = t - swing_right

            window_highs = high_arr[p - swing_left : t + 1]
            window_lows = low_arr[p - swing_left : t + 1]

            if np.all(np.isfinite(window_highs)):
                pivot_h = high_arr[p]
                left_h = high_arr[p - swing_left : p]
                right_h = high_arr[p + 1 : t + 1]
                if pivot_h >= float(np.max(left_h)) and pivot_h > float(np.max(right_h)):
                    confirmed_sh[t] = pivot_h
                    cur_prev_sh = cur_last_sh
                    cur_last_sh = pivot_h

            if np.all(np.isfinite(window_lows)):
                pivot_l = low_arr[p]
                left_l = low_arr[p - swing_left : p]
                right_l = low_arr[p + 1 : t + 1]
                if pivot_l <= float(np.min(left_l)) and pivot_l < float(np.min(right_l)):
                    confirmed_sl[t] = pivot_l
                    cur_prev_sl = cur_last_sl
                    cur_last_sl = pivot_l

        last_sh[t] = cur_last_sh
        prev_sh[t] = cur_prev_sh
        last_sl[t] = cur_last_sl
        prev_sl[t] = cur_prev_sl

        # Klasik piyasa yapısı yönü: HH+HL (+1), LH+LL (-1), geçiş/kararsız (0)
        if (
            np.isfinite(cur_last_sh)
            and np.isfinite(cur_prev_sh)
            and np.isfinite(cur_last_sl)
            and np.isfinite(cur_prev_sl)
        ):
            is_hh = cur_last_sh > cur_prev_sh
            is_hl = cur_last_sl > cur_prev_sl
            is_lh = cur_last_sh < cur_prev_sh
            is_ll = cur_last_sl < cur_prev_sl

            if is_hh and is_hl:
                structure_trend[t] = 1
            elif is_lh and is_ll:
                structure_trend[t] = -1
            else:
                structure_trend[t] = 0

    return pd.DataFrame(
        {
            "confirmed_swing_high": confirmed_sh,
            "confirmed_swing_low": confirmed_sl,
            "last_swing_high": last_sh,
            "prev_swing_high": prev_sh,
            "last_swing_low": last_sl,
            "prev_swing_low": prev_sl,
            "structure_trend": structure_trend,
        },
        index=high.index,
    )


def cluster_swing_levels(
    swing_points: list[tuple[int, float]],
    current_price: float,
    atr_value: float | None,
    cluster_atr_mult: float = 0.75,
    zone_padding_atr_mult: float = 0.25,
    max_zones_per_side: int = 5,
) -> list[SupportResistanceZone]:
    """Onaylanmış (bar_indeksi, fiyat) çiftlerini yakınlıklarına göre S/R bölgelerine kümeler.

    Determinizm için fiyatlar küçükten büyüğe sıralanır; böylece küme sınırları
    eklenme sırasına bağlı kalmaz.
    """
    if not swing_points or not np.isfinite(current_price) or current_price <= 0.0:
        return []

    if atr_value is not None and np.isfinite(atr_value) and atr_value > 0.0:
        tolerance = max(atr_value * cluster_atr_mult, current_price * 0.001)
        half_pad = atr_value * zone_padding_atr_mult
    else:
        # ATR ısınma dönemindeyse fiyata oranlı güvenli yedek tolerans (%0.5)
        tolerance = current_price * 0.005
        half_pad = current_price * 0.0015

    # Fiyata göre sırala
    sorted_pts = sorted(swing_points, key=lambda item: item[1])

    clusters: list[list[tuple[int, float]]] = [[sorted_pts[0]]]
    for bar_idx, price in sorted_pts[1:]:
        current_cluster = clusters[-1]
        cluster_mean = sum(p for _, p in current_cluster) / len(current_cluster)
        if abs(price - cluster_mean) <= tolerance:
            current_cluster.append((bar_idx, price))
        else:
            clusters.append([(bar_idx, price)])

    supports: list[SupportResistanceZone] = []
    resistances: list[SupportResistanceZone] = []

    for cluster in clusters:
        prices = [p for _, p in cluster]
        bars = [b for b, _ in cluster]
        center = float(sum(prices) / len(prices))
        lower = float(min(prices) - half_pad)
        upper = float(max(prices) + half_pad)
        dist_pct = abs(center - current_price) / current_price * 100.0
        zone_type: Literal["SUPPORT", "RESISTANCE"] = (
            "SUPPORT" if center <= current_price else "RESISTANCE"
        )

        zone = SupportResistanceZone(
            zone_type=zone_type,
            center_price=center,
            lower_bound=lower,
            upper_bound=upper,
            touch_count=len(cluster),
            distance_pct=dist_pct,
            last_confirm_bar=max(bars),
        )
        if zone_type == "SUPPORT":
            supports.append(zone)
        else:
            resistances.append(zone)

    # Fiyata en yakın bölgeleri öne al
    supports.sort(key=lambda z: z.distance_pct)
    resistances.sort(key=lambda z: z.distance_pct)

    return supports[:max_zones_per_side] + resistances[:max_zones_per_side]


def extract_sr_zones(
    df: pd.DataFrame,
    params: StructureParams | None = None,
    as_of_pos: int | None = None,
) -> list[SupportResistanceZone]:
    """Belirli bir mum anı itibarıyla geçerli tüm destek ve direnç bölgelerini döndürür.

    Args:
        df: 'confirmed_swing_high', 'confirmed_swing_low', 'close' (ve tercihen 'atr')
            sütunlarını içeren DataFrame.
        params: StructureParams ayarları.
        as_of_pos: Hangi satır (pozisyonel indeks) itibarıyla hesaplanacağı (None = son mum).

    Returns:
        Destek ve direnç SupportResistanceZone listesi (yalnızca as_of_pos ve öncesindeki
        onaylanmış swing'ler kullanılır).
    """
    cfg = params or StructureParams()
    if df.empty:
        return []

    required = {"confirmed_swing_high", "confirmed_swing_low", "close"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(
            f"extract_sr_zones için eksik sütun(lar): {', '.join(sorted(missing))}"
        )

    end_pos = len(df) - 1 if as_of_pos is None else as_of_pos
    if end_pos < 0 or end_pos >= len(df):
        raise ValueError(f"Geçersiz as_of_pos: {end_pos} (satır sayısı: {len(df)})")

    start_pos = max(0, end_pos - cfg.sr_lookback_bars + 1)

    sh_arr = df["confirmed_swing_high"].to_numpy(dtype=float)
    sl_arr = df["confirmed_swing_low"].to_numpy(dtype=float)
    close_val = float(df["close"].iloc[end_pos])
    atr_val = float(df["atr"].iloc[end_pos]) if "atr" in df.columns else None

    swing_points: list[tuple[int, float]] = []
    for i in range(start_pos, end_pos + 1):
        if np.isfinite(sh_arr[i]):
            swing_points.append((i, float(sh_arr[i])))
        if np.isfinite(sl_arr[i]):
            swing_points.append((i, float(sl_arr[i])))

    return cluster_swing_levels(
        swing_points=swing_points,
        current_price=close_val,
        atr_value=atr_val,
        cluster_atr_mult=cfg.sr_cluster_atr_mult,
        zone_padding_atr_mult=cfg.sr_zone_padding_atr_mult,
        max_zones_per_side=cfg.max_zones_per_side,
    )


def compute_market_structure(
    df: pd.DataFrame,
    params: StructureParams | None = None,
) -> pd.DataFrame:
    """OHLCV (ve tercihen ATR) üzerine tüm piyasa yapısı ve S/R mesafe sütunlarını ekler.

    Girdi DataFrame'ini bozmaz; kopya üzerinde çalışır ve tamamen nedenseldir (zero look-ahead).
    """
    cfg = params or StructureParams()
    required = {"high", "low", "close"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(
            f"compute_market_structure için eksik sütun(lar): {', '.join(sorted(missing))}"
        )

    out = df.copy()
    if out.empty:
        for col in STRUCTURE_COLUMNS:
            out[col] = pd.Series(dtype=float)
        return out

    swings_df = detect_confirmed_swings(
        high=out["high"],
        low=out["low"],
        swing_left=cfg.swing_left,
        swing_right=cfg.swing_right,
    )

    n = len(out)
    sh_arr = swings_df["confirmed_swing_high"].to_numpy(dtype=float)
    sl_arr = swings_df["confirmed_swing_low"].to_numpy(dtype=float)
    close_arr = out["close"].to_numpy(dtype=float)
    atr_arr = (
        out["atr"].to_numpy(dtype=float)
        if "atr" in out.columns
        else np.full(n, np.nan, dtype=float)
    )

    nearest_support = np.full(n, np.nan, dtype=float)
    nearest_resistance = np.full(n, np.nan, dtype=float)
    dist_support_pct = np.full(n, np.nan, dtype=float)
    dist_resistance_pct = np.full(n, np.nan, dtype=float)

    # Kayan pencere içindeki onaylanmış swing'leri verimli tutan kuyruk
    active_swings: deque[tuple[int, float]] = deque()

    for t in range(n):
        cutoff = t - cfg.sr_lookback_bars + 1
        while active_swings and active_swings[0][0] < cutoff:
            active_swings.popleft()

        if np.isfinite(sh_arr[t]):
            active_swings.append((t, float(sh_arr[t])))
        if np.isfinite(sl_arr[t]):
            active_swings.append((t, float(sl_arr[t])))

        if not active_swings:
            continue

        zones = cluster_swing_levels(
            swing_points=list(active_swings),
            current_price=float(close_arr[t]),
            atr_value=float(atr_arr[t]) if np.isfinite(atr_arr[t]) else None,
            cluster_atr_mult=cfg.sr_cluster_atr_mult,
            zone_padding_atr_mult=cfg.sr_zone_padding_atr_mult,
            max_zones_per_side=1,
        )

        for zone in zones:
            if zone.zone_type == "SUPPORT":
                nearest_support[t] = zone.center_price
                dist_support_pct[t] = zone.distance_pct
            else:
                nearest_resistance[t] = zone.center_price
                dist_resistance_pct[t] = zone.distance_pct

    out = pd.concat([out, swings_df], axis=1)
    out["nearest_support"] = nearest_support
    out["nearest_resistance"] = nearest_resistance
    out["dist_to_support_pct"] = dist_support_pct
    out["dist_to_resistance_pct"] = dist_resistance_pct

    return out