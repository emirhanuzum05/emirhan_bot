"""Piyasa yapısı (swing high/low, S/R bölgeleri) ve look-ahead bias testleri."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from src.core.config import StructureParams
from src.core.time_utils import utc_to_ms
from src.indicators.structure import (
    STRUCTURE_COLUMNS,
    compute_market_structure,
    detect_confirmed_swings,
    extract_sr_zones,
)


def _make_ohlcv_from_closes(closes: list[float], spread: float = 0.5) -> pd.DataFrame:
    """Verilen kapanış listesinden geçerli OHLCV DataFrame'i üretir."""
    start = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    rows = []
    for i, c in enumerate(closes):
        dt = start + timedelta(hours=i)
        open_ms = utc_to_ms(dt)
        rows.append(
            {
                "open_time_ms": open_ms,
                "open_time": dt,
                "open": c,
                "high": c + spread,
                "low": c - spread,
                "close": c,
                "volume": 100.0,
                "close_time_ms": open_ms + 3600 * 1000 - 1,
                "atr": spread * 2.0,
            }
        )
    return pd.DataFrame(rows)


def test_swing_high_and_low_confirmed_with_exact_delay() -> None:
    """Swing tepe/dip noktası pivot mumunda değil, tam swing_right mum sonra onaylanmalıdır."""
    # Tepe indeks 3'te (115.0); swing_left=2, swing_right=2 -> onay indeksi 3 + 2 = 5
    # Dip indeks 7'de (95.0); onay indeksi 7 + 2 = 9
    highs = pd.Series([100, 105, 110, 115, 110, 105, 102, 98, 103, 108, 112], dtype=float)
    lows = pd.Series([98, 103, 108, 112, 107, 101, 99, 95, 100, 105, 109], dtype=float)

    res = detect_confirmed_swings(highs, lows, swing_left=2, swing_right=2)

    # Pivot anında (indeks 3) henüz onaylanmamış olmalı (look-ahead yok!)
    assert pd.isna(res["confirmed_swing_high"].iloc[3])
    assert pd.isna(res["confirmed_swing_high"].iloc[4])
    assert res["confirmed_swing_high"].iloc[5] == pytest.approx(115.0)

    # Dip anında (indeks 7) henüz onaylanmamış olmalı; tam indeks 9'da ortaya çıkmalı
    assert pd.isna(res["confirmed_swing_low"].iloc[7])
    assert pd.isna(res["confirmed_swing_low"].iloc[8])
    assert res["confirmed_swing_low"].iloc[9] == pytest.approx(95.0)


def test_flat_plateau_swing_is_not_double_counted() -> None:
    """İki mum süren düz bir tepede swing high yalnızca bir kez üretilmelidir."""
    highs = pd.Series([100, 105, 110, 110, 105, 100, 98], dtype=float)
    lows = highs - 2.0

    res = detect_confirmed_swings(highs, lows, swing_left=2, swing_right=2)

    non_null_highs = res["confirmed_swing_high"].dropna()
    assert len(non_null_highs) == 1
    assert non_null_highs.iloc[0] == pytest.approx(110.0)


def test_structure_trend_detects_uptrend_and_downtrend() -> None:
    """Yükselen tepe/dip (HH/HL) için +1, düşen tepe/dip (LH/LL) için -1 üretmelidir."""
    # Yükselen zikzak: dipler 100 -> 106, tepeler 110 -> 118
    up_wave = [
        102, 100, 104, 110, 107, 106, 112, 118, 114, 112, 115,
    ]
    up_df = _make_ohlcv_from_closes(up_wave, spread=0.5)
    up_res = compute_market_structure(
        up_df, params=StructureParams(swing_left=1, swing_right=1)
    )
    assert int(up_res["structure_trend"].iloc[-1]) == 1

    # Düşen zikzak: tepeler 120 -> 112, dipler 110 -> 102
    down_wave = [
        116, 120, 115, 110, 111, 112, 107, 102, 105, 108, 104,
    ]
    down_df = _make_ohlcv_from_closes(down_wave, spread=0.5)
    down_res = compute_market_structure(
        down_df, params=StructureParams(swing_left=1, swing_right=1)
    )
    assert int(down_res["structure_trend"].iloc[-1]) == -1


def test_extract_sr_zones_clusters_nearby_swings() -> None:
    """Aynı bölgeden 2 kez dönen dipler tek bir güçlü destek (touch_count >= 2) olarak kümelenmelidir."""
    # İki kez ~100 seviyesinden dip, arada 115 tepesi, son fiyat 108
    wave = [
        106, 103, 100.0, 104, 109, 115.0, 110, 105, 100.3, 104, 108, 108,
    ]
    df = _make_ohlcv_from_closes(wave, spread=0.5)
    params = StructureParams(
        swing_left=1,
        swing_right=1,
        sr_lookback_bars=50,
        sr_cluster_atr_mult=1.0,  # ATR = 1.0 -> 0.3 fark aynı kümeye girer
    )
    structured = compute_market_structure(df, params=params)
    zones = extract_sr_zones(structured, params=params)

    supports = [z for z in zones if z.zone_type == "SUPPORT"]
    resistances = [z for z in zones if z.zone_type == "RESISTANCE"]

    assert len(supports) >= 1
    assert len(resistances) >= 1
    # İki dip (99.5 ve 99.8 = c - 0.5) tek bölgede birleşmeli -> 2 temas
    assert supports[0].touch_count == 2
    assert supports[0].center_price < 108.0
    assert resistances[0].center_price > 108.0


def test_structure_has_zero_lookahead_bias() -> None:
    """KRİTİK TEST: Gelecek mumlara eklenen 5x fiyat şoku geçmiş yapı sütunlarını ASLA değiştirmemelidir."""
    rng = np.random.default_rng(123)
    closes = (100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.015, size=180)))).tolist()
    full_df = _make_ohlcv_from_closes(closes, spread=0.8)

    shocked_df = full_df.copy()
    shocked_df.loc[140:, ["open", "high", "low", "close"]] *= 5.0

    params = StructureParams(swing_left=3, swing_right=3, sr_lookback_bars=100)

    cut_res = compute_market_structure(full_df.iloc[:140], params=params)
    shocked_res = compute_market_structure(shocked_df, params=params)

    row_cut = cut_res.iloc[139]
    row_shocked = shocked_res.iloc[139]

    for col in STRUCTURE_COLUMNS:
        val_a = float(row_cut[col])
        val_b = float(row_shocked[col])
        assert np.isclose(val_a, val_b, equal_nan=True), (
            f"Piyasa yapısında look-ahead bias! Sütun '{col}': {val_a} != {val_b}"
        )


def test_structure_handles_short_and_empty_dataframes() -> None:
    """Boş veya swing penceresinden kısa DataFrame'lerde hata vermeden çalışmalıdır."""
    empty = pd.DataFrame(columns=["high", "low", "close"])
    empty_res = compute_market_structure(empty)
    assert empty_res.empty
    for col in STRUCTURE_COLUMNS:
        assert col in empty_res.columns

    short_df = _make_ohlcv_from_closes([100.0, 101.0, 102.0])
    short_res = compute_market_structure(
        short_df, params=StructureParams(swing_left=3, swing_right=3)
    )
    assert len(short_res) == 3
    assert short_res["confirmed_swing_high"].isna().all()
    assert (short_res["structure_trend"] == 0).all()