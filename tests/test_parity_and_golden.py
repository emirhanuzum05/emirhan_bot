from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from src.core.config import load_config
from src.observability.parity import (
    check_indicator_causality,
    load_raw_asset_data,
    run_live_vs_backtest_parity,
    verify_golden_sample,
)
from src.strategy.mtf import get_latest_closed_row_pos

DB_PATH = Path("data/market_data.db")
GOLDEN_PATH = Path("tests/fixtures/golden_sample.json.gz")


def test_mtf_closed_row_pos_boundaries():
    h4_close = np.array([14_399_999, 28_799_999, 43_199_999], dtype=np.int64)
    assert get_latest_closed_row_pos(h4_close, 14_399_998) is None
    assert get_latest_closed_row_pos(h4_close, 14_399_999) == 0
    assert get_latest_closed_row_pos(h4_close, 28_799_998) == 0
    assert get_latest_closed_row_pos(h4_close, 28_799_999) == 1
    assert get_latest_closed_row_pos(np.array([], dtype=np.int64), 28_799_999) is None


@pytest.mark.skipif(not DB_PATH.exists(), reason="data/market_data.db mevcut degil")
def test_btc_15m_indicator_causality_no_lookahead():
    cfg = load_config()
    raw_frames, _, _ = load_raw_asset_data(DB_PATH, "BTCUSDT", include_derivatives=False)
    rep = check_indicator_causality(
        ohlcv_df=raw_frames["15m"],
        strategy_cfg=cfg.strategy,
        symbol="BTCUSDT",
        timeframe="15m",
        n_cuts=2,
    )
    assert rep.leaking_columns == {}, f"Look-ahead tespit edildi: {rep.leaking_columns}"
    assert rep.nan_issues == {}, f"Warmup sonrasi NaN sorunu: {rep.nan_issues}"


@pytest.mark.skipif(not DB_PATH.exists(), reason="data/market_data.db mevcut degil")
def test_btc_live_vs_backtest_parity_recent_window():
    cfg = load_config()
    rep = run_live_vs_backtest_parity(
        db_path=DB_PATH,
        config=cfg,
        asset_name="BTC",
        n_bars=24,
        live_window_15m=800,
        live_window_htf=500,
    )
    assert rep.passed, f"Parity uyumsuzlugu: {rep.mismatches[:5]}"


@pytest.mark.skipif(not GOLDEN_PATH.exists(), reason="Altin ornek henuz dondurulmadi")
def test_golden_sample_regression():
    cfg = load_config()
    res = verify_golden_sample(fixture_path=GOLDEN_PATH, config=cfg)
    assert res.passed, f"Altin ornek regresyonu: {res.diffs}"