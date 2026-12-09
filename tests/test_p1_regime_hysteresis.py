from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.data.storage import MarketDataStorage
from src.strategy.regime_hysteresis import (
    HysteresisConfig,
    HysteresisRegimeClassifier,
    classify_latest_regime,
    classify_regime_series,
)

DB_PATH = Path("data/market_data.db")


def _synthetic_ohlcv(n: int = 200, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    steps = rng.normal(0.0, 0.5, size=n)
    # 100..150 arasi guclu yukselis trendi
    steps[100:150] += 0.9
    close = 100.0 + np.cumsum(steps)
    high = close + np.abs(rng.normal(0.4, 0.15, size=n))
    low = close - np.abs(rng.normal(0.4, 0.15, size=n))
    op = np.roll(close, 1)
    op[0] = close[0]
    return pd.DataFrame({"open": op, "high": high, "low": low, "close": close, "volume": 1000.0})


def test_hysteresis_suppresses_single_bar_whipsaw_and_confirms_on_second():
    clf = HysteresisRegimeClassifier(HysteresisConfig(confirm_bars=2))

    # Baslangic RANGING
    s0 = clf.step(adx=15.0, er=0.15, vol_pct=50.0, bb_width_pct=40.0, slope=0.001)
    assert s0.regime_label == "RANGING"

    # Tek barlik sahte ADX sicramasi -> rejim degismemeli
    s1 = clf.step(adx=28.0, er=0.40, vol_pct=55.0, bb_width_pct=45.0, slope=0.005)
    assert s1.regime_label == "RANGING"

    # Geri dusus -> bekleyen aday sifirlanir
    s2 = clf.step(adx=16.0, er=0.18, vol_pct=50.0, bb_width_pct=42.0, slope=0.001)
    assert s2.regime_label == "RANGING"

    # 2 ardisik guclu bar -> TRENDING_UP onaylanir
    s3 = clf.step(adx=27.0, er=0.38, vol_pct=55.0, bb_width_pct=50.0, slope=0.006)
    assert s3.regime_label == "RANGING"
    s4 = clf.step(adx=29.0, er=0.42, vol_pct=58.0, bb_width_pct=52.0, slope=0.008)
    assert s4.regime_label == "TRENDING_UP"
    assert s4.prev_regime_label == "RANGING"
    assert s4.bars_in_regime == 1

    # Orta bolge (ADX=21, exit=18 uzeri) -> histerezis sayesinde trendde kalir
    s5 = clf.step(adx=21.0, er=0.25, vol_pct=55.0, bb_width_pct=50.0, slope=0.004)
    assert s5.regime_label == "TRENDING_UP"
    assert s5.bars_in_regime == 2


def test_high_vol_shock_immediate_entry_and_hysteresis_exit():
    clf = HysteresisRegimeClassifier(HysteresisConfig(confirm_bars=2, shock_enter_vol_pct=92.0, shock_exit_vol_pct=75.0))
    clf.step(adx=15.0, er=0.15, vol_pct=40.0, bb_width_pct=15.0, slope=0.001)

    # %95 volatilite -> aninda HIGH_VOL_SHOCK
    s_shock = clf.step(adx=20.0, er=0.20, vol_pct=95.0, bb_width_pct=85.0, slope=-0.01)
    assert s_shock.regime_label == "HIGH_VOL_SHOCK"

    # %82 volatilite (>75%) -> sokta kalmaya devam
    s_hold = clf.step(adx=18.0, er=0.18, vol_pct=82.0, bb_width_pct=70.0, slope=-0.005)
    assert s_hold.regime_label == "HIGH_VOL_SHOCK"

    # %70 volatilite -> 1. bar onay bekler, 2. bar cikis yapar
    s_c1 = clf.step(adx=15.0, er=0.15, vol_pct=70.0, bb_width_pct=50.0, slope=0.001)
    assert s_c1.regime_label == "HIGH_VOL_SHOCK"
    s_c2 = clf.step(adx=15.0, er=0.15, vol_pct=68.0, bb_width_pct=45.0, slope=0.001)
    assert s_c2.regime_label == "RANGING"


def test_squeeze_flag_triggers_at_low_bb_width_percentile():
    clf = HysteresisRegimeClassifier(HysteresisConfig(squeeze_bb_pct=20.0))
    st_sq = clf.step(adx=14.0, er=0.12, vol_pct=30.0, bb_width_pct=12.5, slope=0.0)
    assert st_sq.squeeze_active is True

    st_no = clf.step(adx=14.0, er=0.12, vol_pct=30.0, bb_width_pct=45.0, slope=0.0)
    assert st_no.squeeze_active is False


def test_regime_classifier_has_zero_lookahead():
    df = _synthetic_ohlcv(n=220)
    full = classify_regime_series(df)

    for cut in (140, 175):
        trunc = classify_regime_series(df.iloc[:cut].copy())
        for col in ("regime_er", "regime_vol_pct", "regime_bb_width_pct", "hyst_regime", "hyst_squeeze_active"):
            v_t = trunc.iloc[cut - 1][col]
            v_f = full.iloc[cut - 1][col]
            if isinstance(v_t, (float, np.floating)):
                assert np.isclose(v_t, v_f, equal_nan=True), f"Look-ahead tespit edildi: {col}"
            else:
                assert v_t == v_f, f"Look-ahead tespit edildi: {col}"


@pytest.mark.skipif(not DB_PATH.exists(), reason="data/market_data.db mevcut degil")
def test_btc_1h_real_data_latest_regime_smoke():
    storage = MarketDataStorage(db_path=DB_PATH)
    df_1h = storage.load_ohlcv("BTCUSDT", "1h")
    st = classify_latest_regime(df_1h, tail_bars=240)
    assert st.regime_label in ("TRENDING_UP", "TRENDING_DOWN", "RANGING", "HIGH_VOL_SHOCK")
    assert st.vol_pct is not None and 0.0 <= st.vol_pct <= 100.0
    assert st.bb_width_pct is not None and 0.0 <= st.bb_width_pct <= 100.0
    assert st.bars_in_regime >= 1
