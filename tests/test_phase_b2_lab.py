"""Faz B2 birim testleri: parametrik makro EMA (100/150/200), GOLD min_stop_pct_override ve pullback_calibrated skorlama."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.core.config import load_config
from src.core.time_utils import utc_to_ms
from src.strategy.models import MTFAlignment, SignalDirection
from src.strategy.scoring import compute_weighted_score, score_volume_derivatives_category
from src.strategy.signal_engine import SignalEngine, prepare_timeframe_frame

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _base_row(
    close: float = 100.0,
    atr: float = 1.0,
    rsi: float = 52.0,
    bb_pct_b: float = 0.50,
    stoch_k: float = 45.0,
    stoch_d: float = 40.0,
    ema20: float = 99.8,
    ema50: float = 98.5,
    ema100: float = 96.0,
    ema200: float = 94.0,
    adx: float = 30.0,
    macd_hist: float = 0.2,
    fr_z: float = 0.1,
    oi_chg: float = np.nan,
    ls_ratio: float = np.nan,
) -> pd.Series:
    dt = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    o_ms = utc_to_ms(dt)
    return pd.Series(
        {
            "open_time_ms": o_ms,
            "close_time_ms": o_ms + 15 * 60 * 1000 - 1,
            "open": close - 0.1,
            "high": close + 0.3,
            "low": close - 0.3,
            "close": close,
            "volume": 2000.0,
            "rel_volume": 1.4,
            "obv": 10000.0,
            "atr": atr,
            "atr_pct": (atr / close) * 100.0,
            "atr_vol_ratio": 1.0,
            "adx": adx,
            "plus_di": 32.0,
            "minus_di": 14.0,
            "rsi": rsi,
            "ema_20": ema20,
            "ema_50": ema50,
            "ema_100": ema100,
            "ema_200": ema200,
            "supertrend_direction": 1.0,
            "structure_trend": 1,
            "macd_hist": macd_hist,
            "stoch_rsi_k": stoch_k,
            "stoch_rsi_d": stoch_d,
            "bb_percent_b": bb_pct_b,
            "vwap": close - 0.2,
            "dist_to_resistance_pct": 8.0,
            "dist_to_support_pct": 1.2,
            "funding_zscore": fr_z,
            "oi_change_pct": oi_chg,
            "long_short_ratio": ls_ratio,
            "regime": "TREND_UP",
            "is_squeeze": False,
        }
    )


def test_macro_ema_period_100_auto_computed_and_enforced() -> None:
    """macro_ema_period=100 seçildiğinde prepare_timeframe_frame ema_100 üretmeli ve SignalEngine bunu uygulamalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    st_100 = cfg.strategy.model_copy(
        update={
            "thresholds": cfg.strategy.thresholds.model_copy(
                update={"macro_ema200_filter": "1d", "macro_ema_period": 100}
            )
        }
    )

    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    n = 140
    closes = np.linspace(100.0, 120.0, n)
    open_ms = [utc_to_ms(start + timedelta(days=i)) for i in range(n)]
    raw_df = pd.DataFrame(
        {
            "open_time_ms": open_ms,
            "open_time": [start + timedelta(days=i) for i in range(n)],
            "open": closes - 0.5,
            "high": closes + 1.0,
            "low": closes - 1.0,
            "close": closes,
            "volume": np.full(n, 1000.0),
            "close_time_ms": [m + 24 * 60 * 60 * 1000 - 1 for m in open_ms],
        }
    )
    prepared = prepare_timeframe_frame(raw_df, st_100)
    assert "ema_100" in prepared.columns
    assert np.isfinite(prepared["ema_100"].iloc[-1])

    engine = SignalEngine(strategy_cfg=st_100, risk_cfg=cfg.settings.risk)
    # 1d close (100) < ema_100 (110) -> LONG engellenmeli
    sig = engine.evaluate_snapshot(
        "BTC",
        cfg.assets.assets["BTC"],
        row_1d=_base_row(close=100.0, ema100=110.0),
        row_4h=_base_row(close=100.0),
        row_1h=_base_row(close=100.0),
        row_15m=_base_row(close=100.0),
    )
    assert sig.direction == SignalDirection.NO_TRADE
    assert any("EMA100" in r for r in sig.veto_reasons)


def test_asset_min_stop_pct_override_widens_gold_stop_only() -> None:
    """GOLD profilinde min_stop_pct_override=1.20 tanımlandığında GOLD stopu genişlemeli, BTC global tabanda kalmalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    engine = SignalEngine(strategy_cfg=cfg.strategy, risk_cfg=cfg.settings.risk)

    gold_shielded = cfg.assets.assets["GOLD"].model_copy(
        update={"min_stop_pct_override": 1.20, "sl_atr_mult_override": 2.10}
    )
    btc_prof = cfg.assets.assets["BTC"]

    # 1h ATR = 0.30 (%0.30) -> global min_stop_pct=0.75 vs GOLD override=1.20
    r1d = _base_row(close=100.0, atr=1.0, ema200=90.0)
    r4h = _base_row(close=100.0, atr=0.6)
    r1h = _base_row(close=100.0, atr=0.30)
    r15m = _base_row(close=100.0, atr=0.15, ema20=99.9)

    sig_btc = engine.evaluate_snapshot("BTC", btc_prof, r1d, r4h, r1h, r15m)
    sig_gold = engine.evaluate_snapshot("GOLD", gold_shielded, r1d, r4h, r1h, r15m)

    assert sig_btc.is_actionable and sig_gold.is_actionable
    assert sig_btc.stop_distance_pct == pytest.approx(0.75, abs=1e-4)
    assert sig_gold.stop_distance_pct == pytest.approx(1.20, abs=1e-4)


def test_pullback_calibrated_scoring_rewards_pullback_over_chasing() -> None:
    """pullback_calibrated modu, üst banda yapışık tepe kovalama yerine sağlıklı geri çekilmeye daha yüksek puan vermelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    profile = cfg.assets.assets["BTC"]
    mtf = MTFAlignment(1, 1, 1, 1, "TREND_UP", "TREND_UP", "TREND_UP", "TREND_UP", SignalDirection.LONG, "FULL_ALIGN", "OK")

    r1h = _base_row(close=100.0, rsi=55.0, adx=30.0)
    prev_pull = _base_row(close=99.8, macd_hist=0.05)
    row_pullback = _base_row(close=100.0, ema20=99.9, rsi=49.0, bb_pct_b=0.45, stoch_k=38.0, stoch_d=30.0, macd_hist=0.15)
    row_chasing = _base_row(close=100.0, ema20=98.2, rsi=68.0, bb_pct_b=0.88, stoch_k=81.0, stoch_d=75.0, macd_hist=0.15)

    score_pull, _, _ = compute_weighted_score(
        SignalDirection.LONG, profile, mtf, cfg.strategy.weights, r1h, row_pullback, prev_pull, scoring_mode="pullback_calibrated"
    )
    score_chase, _, _ = compute_weighted_score(
        SignalDirection.LONG, profile, mtf, cfg.strategy.weights, r1h, row_chasing, prev_pull, scoring_mode="pullback_calibrated"
    )

    assert score_pull > score_chase + 15.0


def test_pullback_calibrated_derivatives_eliminates_missing_oi_ls_drift() -> None:
    """pullback_calibrated modunda OI ve L/S NaN iken (backtest) ve nötr doluyken (canlı) skor kaymamalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    profile = cfg.assets.assets["BTC"]
    r15 = _base_row(close=100.0)
    prev15 = _base_row(close=99.9)

    r1h_backtest = _base_row(close=100.0, fr_z=0.1, oi_chg=np.nan, ls_ratio=np.nan)
    r1h_live_neutral = _base_row(close=100.0, fr_z=0.1, oi_chg=0.2, ls_ratio=1.2)

    s_bt = score_volume_derivatives_category(
        SignalDirection.LONG, profile, r15, prev15, r1h_backtest, weight=0.15, scoring_mode="pullback_calibrated"
    )
    s_live = score_volume_derivatives_category(
        SignalDirection.LONG, profile, r15, prev15, r1h_live_neutral, weight=0.15, scoring_mode="pullback_calibrated"
    )

    assert s_bt.score == pytest.approx(s_live.score, abs=1e-6)


def test_production_defaults_lock_classic_ema200_and_proven_b2b_gold() -> None:
    """Üretim config varsayılanı classic + EMA200 + kanıtlı B2b GOLD kalkanını kilitlemelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    assert cfg.strategy.thresholds.macro_ema_period == 200
    assert cfg.strategy.thresholds.scoring_mode == "classic"
    assert cfg.assets.assets["GOLD"].min_stop_pct_override == pytest.approx(1.20)
    assert cfg.assets.assets["GOLD"].sl_atr_mult_override == pytest.approx(2.10)