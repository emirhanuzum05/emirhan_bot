"""İndikatör katmanı için referans değer, kenar durum ve look-ahead bias testleri."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from src.core.config import IndicatorParams
from src.core.time_utils import utc_to_ms
from src.indicators.momentum import (
    calculate_macd,
    calculate_rsi,
    calculate_stoch_rsi,
)
from src.indicators.pipeline import compute_ohlcv_indicators
from src.indicators.trend import (
    calculate_adx,
    calculate_ema,
    calculate_supertrend,
)
from src.indicators.volatility import (
    calculate_atr,
    calculate_atr_pct,
    calculate_bollinger_bands,
)
from src.indicators.volume import (
    calculate_obv,
    calculate_relative_volume,
    calculate_vwap,
)


def _make_synthetic_ohlcv(n: int = 260, seed: int = 42) -> pd.DataFrame:
    """Deterministik, geçerli sentetik 15 dakikalık OHLCV DataFrame'i üretir."""
    rng = np.random.default_rng(seed)
    start = datetime(2026, 11, 1, 0, 0, 0, tzinfo=timezone.utc)
    step = timedelta(minutes=15)

    returns = rng.normal(loc=0.0004, scale=0.01, size=n)
    closes = 100.0 * np.exp(np.cumsum(returns))
    opens = np.concatenate([[100.0], closes[:-1]])
    spreads = rng.uniform(0.002, 0.015, size=n)
    highs = np.maximum(opens, closes) * (1.0 + spreads)
    lows = np.minimum(opens, closes) * (1.0 - spreads)
    volumes = rng.uniform(100.0, 2000.0, size=n)

    open_times = [start + i * step for i in range(n)]
    open_ms = [utc_to_ms(dt) for dt in open_times]
    close_ms = [ms + 15 * 60 * 1000 - 1 for ms in open_ms]

    return pd.DataFrame(
        {
            "open_time_ms": open_ms,
            "open_time": open_times,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": volumes,
            "close_time_ms": close_ms,
        }
    )


def test_ema_matches_exact_hand_calculation() -> None:
    """EMA(3) sonucunun elle hesaplanan SMA başlangıçlı referans değerle örtüştüğünü doğrular."""
    series = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
    ema = calculate_ema(series, period=3)

    assert pd.isna(ema.iloc[0])
    assert pd.isna(ema.iloc[1])
    assert ema.iloc[2] == pytest.approx(2.0, abs=1e-9)
    assert ema.iloc[3] == pytest.approx(3.0, abs=1e-9)
    assert ema.iloc[4] == pytest.approx(4.0, abs=1e-9)


def test_rsi_matches_classic_wilder_reference_dataset() -> None:
    """RSI(14) sonucunu klasik StockCharts/Wilder referans veri setiyle doğrular."""
    prices = pd.Series(
        [
            44.00, 44.34, 44.09, 43.61, 44.33,
            44.83, 45.10, 45.42, 45.84, 46.08,
            45.89, 46.03, 45.61, 46.28, 46.28,
            46.00,
        ]
    )
    rsi = calculate_rsi(prices, period=14)

    # İlk 14 değer (indeks 0..13) NaN olmalı, ilk RSI değeri indeks 14'te üretilir
    assert rsi.iloc[:14].isna().all()
    assert rsi.iloc[14] == pytest.approx(72.983871, abs=1e-4)
    assert rsi.iloc[15] == pytest.approx(68.801170, abs=1e-4)


def test_rsi_edge_cases_flat_and_pure_trends() -> None:
    """Tamamen yatay fiyatta RSI=50, saf yükselişte 100, saf düşüşte 0 dönmelidir."""
    flat = pd.Series([100.0] * 20)
    up = pd.Series([float(i) for i in range(1, 25)])
    down = pd.Series([float(100 - i) for i in range(25)])

    assert calculate_rsi(flat, period=14).iloc[-1] == pytest.approx(50.0)
    assert calculate_rsi(up, period=14).iloc[-1] == pytest.approx(100.0)
    assert calculate_rsi(down, period=14).iloc[-1] == pytest.approx(0.0)


def test_atr_matches_hand_calculation() -> None:
    """ATR(3) ve ATR yüzdesi değerlerini elle hesaplanan referansla doğrular."""
    high = pd.Series([12.0, 15.0, 14.0, 12.0])
    low = pd.Series([10.0, 11.0, 8.0, 9.0])
    close = pd.Series([11.0, 14.0, 9.0, 12.0])

    # TR = [2, 4, 6, 3] -> ATR[2] = 4.0, ATR[3] = (4*2 + 3)/3 = 3.6666667
    atr = calculate_atr(high, low, close, period=3)
    atr_pct = calculate_atr_pct(high, low, close, period=3)

    assert pd.isna(atr.iloc[0])
    assert pd.isna(atr.iloc[1])
    assert atr.iloc[2] == pytest.approx(4.0, abs=1e-9)
    assert atr.iloc[3] == pytest.approx(11.0 / 3.0, abs=1e-9)
    assert atr_pct.iloc[3] == pytest.approx((11.0 / 3.0) / 12.0 * 100.0, abs=1e-9)


def test_bollinger_bands_exact_population_std() -> None:
    """Bollinger Bantlarının ddof=0 popülasyon standart sapmasıyla doğru hesaplandığını doğrular."""
    close = pd.Series([10.0, 20.0, 30.0])
    bb = calculate_bollinger_bands(close, period=3, std_multiplier=2.0)

    expected_std = np.sqrt(200.0 / 3.0)
    assert bb["bb_middle"].iloc[2] == pytest.approx(20.0, abs=1e-9)
    assert bb["bb_upper"].iloc[2] == pytest.approx(20.0 + 2.0 * expected_std, abs=1e-9)
    assert bb["bb_lower"].iloc[2] == pytest.approx(20.0 - 2.0 * expected_std, abs=1e-9)


def test_adx_strong_uptrend_reaches_high_values() -> None:
    """Kesintisiz doğrusal yükselişte +DI > -DI ve ADX yüksek (100'e yakın) olmalıdır."""
    n = 40
    low = pd.Series([100.0 + i for i in range(n)])
    high = low + 2.0
    close = low + 1.5

    adx_df = calculate_adx(high, low, close, period=14)

    assert adx_df["plus_di"].iloc[-1] > adx_df["minus_di"].iloc[-1]
    assert adx_df["minus_di"].iloc[-1] == pytest.approx(0.0, abs=1e-9)
    assert adx_df["adx"].iloc[-1] == pytest.approx(100.0, abs=1e-6)


def test_supertrend_flips_direction_on_trend_reversal() -> None:
    """Yükselişten sert düşüşe geçişte Supertrend yönünün +1'den -1'e döndüğünü doğrular."""
    # İlk 25 mum istikrarlı yükseliş, sonraki 15 mum sert düşüş
    up_part = [100.0 + i * 2.0 for i in range(25)]
    down_part = [up_part[-1] - (i + 1) * 4.0 for i in range(15)]
    closes = pd.Series(up_part + down_part)
    highs = closes + 1.0
    lows = closes - 1.0

    st = calculate_supertrend(highs, lows, closes, period=5, multiplier=2.0)

    assert st["supertrend_direction"].iloc[20] == 1.0
    assert st["supertrend_direction"].iloc[-1] == -1.0


def test_macd_and_stoch_rsi_ranges_and_consistency() -> None:
    """MACD histogramının (macd - signal) eşitliğini ve Stoch RSI [0, 100] aralığını doğrular."""
    df = _make_synthetic_ohlcv(n=120)
    macd_df = calculate_macd(df["close"], fast_period=12, slow_period=26, signal_period=9)
    stoch_df = calculate_stoch_rsi(df["close"], rsi_period=14, stoch_period=14)

    valid_macd = macd_df.dropna()
    assert not valid_macd.empty
    assert np.allclose(
        valid_macd["macd"] - valid_macd["macd_signal"],
        valid_macd["macd_hist"],
    )

    valid_stoch = stoch_df.dropna()
    assert not valid_stoch.empty
    assert (valid_stoch["stoch_rsi_k"] >= 0.0).all()
    assert (valid_stoch["stoch_rsi_k"] <= 100.0).all()
    assert (valid_stoch["stoch_rsi_d"] >= 0.0).all()
    assert (valid_stoch["stoch_rsi_d"] <= 100.0).all()


def test_vwap_resets_at_utc_midnight_and_obv_matches_reference() -> None:
    """VWAP'ın UTC 00:00'da sıfırlandığını ve OBV/göreli hacim hesabının doğruluğunu test eder."""
    times = pd.Series(
        [
            datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 1, 23, 15, tzinfo=timezone.utc),
            datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc),
        ]
    )
    high = pd.Series([11.0, 21.0, 31.0])
    low = pd.Series([9.0, 19.0, 29.0])
    close = pd.Series([10.0, 20.0, 30.0])
    volume = pd.Series([100.0, 300.0, 50.0])

    vwap = calculate_vwap(high, low, close, volume, open_time=times, anchor="D")

    assert vwap.iloc[0] == pytest.approx(10.0)
    assert vwap.iloc[1] == pytest.approx(17.5)
    # 2 Aralık 00:00 UTC'de yeni gün başladığı için VWAP sıfırlanmalı
    assert vwap.iloc[2] == pytest.approx(30.0)

    obv = calculate_obv(
        close=pd.Series([10.0, 12.0, 11.0, 11.0, 15.0]),
        volume=pd.Series([100.0, 200.0, 150.0, 300.0, 400.0]),
    )
    assert obv.tolist() == [0.0, 200.0, 50.0, 50.0, 450.0]

    rel_vol = calculate_relative_volume(pd.Series([100.0, 100.0, 200.0]), period=2)
    assert pd.isna(rel_vol.iloc[0])
    assert rel_vol.iloc[1] == pytest.approx(1.0)
    assert rel_vol.iloc[2] == pytest.approx(200.0 / 150.0)


def test_pipeline_has_zero_lookahead_bias_and_does_not_mutate_input() -> None:
    """KRİTİK TEST: Gelecek mumlardaki aşırı fiyat şokları geçmiş indikatörleri ASLA değiştirmemelidir."""
    full_df = _make_synthetic_ohlcv(n=260, seed=7)
    original_columns = list(full_df.columns)

    # 200. mumdan sonraki veriye yapay ve devasa bir fiyat şoku ekle
    shocked_df = full_df.copy()
    shocked_df.loc[200:, ["open", "high", "low", "close"]] *= 5.0
    shocked_df.loc[200:, "volume"] *= 20.0

    params = IndicatorParams(
        ema_periods=[20, 50, 200],
        adx_period=14,
        supertrend_period=10,
        supertrend_multiplier=3.0,
        rsi_period=14,
        macd_fast=12,
        macd_slow=26,
        macd_signal=9,
        stoch_rsi_period=14,
        atr_period=14,
        bollinger_period=20,
        bollinger_std=2.0,
        volume_ma_period=20,
    )

    cut_result = compute_ohlcv_indicators(full_df.iloc[:200], params=params)
    shocked_result = compute_ohlcv_indicators(shocked_df, params=params)

    # Girdi DataFrame'i değiştirilmemiş olmalı
    assert list(full_df.columns) == original_columns

    # İndeks 199'daki (şoktan hemen önceki) TÜM indikatörler birebir aynı olmalı
    row_cut = cut_result.iloc[199]
    row_shocked = shocked_result.iloc[199]

    indicator_cols = [c for c in cut_result.columns if c not in original_columns]
    for col in indicator_cols:
        val_a = float(row_cut[col])
        val_b = float(row_shocked[col])
        assert np.isclose(val_a, val_b, equal_nan=True), (
            f"Look-ahead bias şüphesi! Sütun '{col}': {val_a} != {val_b}"
        )