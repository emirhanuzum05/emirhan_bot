"""Faz 4 çoklu zaman dilimli sinyal motoru, skorlama, cooldown ve look-ahead testleri."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.core.config import AssetProfile, load_config
from src.core.time_utils import utc_to_ms
from src.strategy.models import SignalDirection
from src.strategy.mtf import get_latest_closed_row_pos
from src.strategy.regime import MarketRegime
from src.strategy.signal_engine import (
    SignalEngine,
    is_commodity_weekend_window,
    prepare_timeframe_frame,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_ohlcv_series(
    n: int,
    step_minutes: int,
    trend_per_bar: float,
    start_dt: datetime | None = None,
    wave_amp: float = 0.008,
    base_price: float = 100.0,
) -> pd.DataFrame:
    """Trend + sağlıklı geri çekilme (dalga) içeren deterministik OHLCV serisi üretir."""
    start = start_dt or datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc)
    idx = np.arange(n, dtype=float)
    closes = base_price * np.exp(trend_per_bar * idx) * (1.0 + wave_amp * np.sin(idx * 0.45))
    opens = np.concatenate([[closes[0]], closes[:-1]])
    highs = np.maximum(opens, closes) * 1.004
    lows = np.minimum(opens, closes) * 0.996
    volumes = 1000.0 + 300.0 * (1.0 + np.cos(idx * 0.3))

    step_ms = step_minutes * 60 * 1000
    open_times = [start + timedelta(minutes=step_minutes * i) for i in range(n)]
    open_ms = [utc_to_ms(dt) for dt in open_times]
    close_ms = [ms + step_ms - 1 for ms in open_ms]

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


def _make_snapshot_row(
    close: float = 100.0,
    regime: str = MarketRegime.TREND_UP.value,
    direction_sign: int = 1,
    open_dt: datetime | None = None,
    step_minutes: int = 15,
    rsi: float = 58.0,
    macd_hist: float = 0.4,
    stoch_k: float = 60.0,
    stoch_d: float = 48.0,
    atr: float = 0.8,
    adx: float = 30.0,
    dist_res_pct: float = 4.0,
    dist_sup_pct: float = 0.9,
    rel_volume: float = 1.4,
    obv: float = 5000.0,
) -> pd.Series:
    """Doğrudan evaluate_snapshot birim testleri için temiz tek mum satırı oluşturur."""
    dt = open_dt or datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    open_ms = utc_to_ms(dt)
    close_ms = open_ms + step_minutes * 60 * 1000 - 1

    is_bull = direction_sign >= 0
    ema20 = close * (0.992 if is_bull else 1.008)
    ema50 = close * (0.985 if is_bull else 1.015)
    ema200 = close * (0.960 if is_bull else 1.040)
    vwap = close * (0.996 if is_bull else 1.004)
    plus_di = 32.0 if is_bull else 14.0
    minus_di = 14.0 if is_bull else 32.0
    st_dir = 1.0 if is_bull else -1.0

    return pd.Series(
        {
            "open_time_ms": open_ms,
            "close_time_ms": close_ms,
            "open_time": dt,
            "close": close,
            "ema_20": ema20,
            "ema_50": ema50,
            "ema_200": ema200,
            "adx": adx,
            "plus_di": plus_di,
            "minus_di": minus_di,
            "supertrend_direction": st_dir,
            "rsi": rsi,
            "macd_hist": macd_hist,
            "stoch_rsi_k": stoch_k,
            "stoch_rsi_d": stoch_d,
            "atr": atr,
            "atr_pct": (atr / close) * 100.0,
            "bb_percent_b": 0.62 if is_bull else 0.38,
            "vwap": vwap,
            "rel_volume": rel_volume,
            "obv": obv,
            "structure_trend": direction_sign,
            "last_swing_low": close - (atr * 1.2),
            "last_swing_high": close + (atr * 1.2),
            "dist_to_resistance_pct": dist_res_pct,
            "dist_to_support_pct": dist_sup_pct,
            "regime": regime,
            "atr_vol_ratio": 1.05,
            "is_squeeze": False,
            "funding_zscore": np.nan,
            "oi_change_pct": np.nan,
            "long_short_ratio": np.nan,
        }
    )


def test_mtf_sync_never_peeks_into_unclosed_higher_candle() -> None:
    """12:00-12:15 (15m) mumu kapanırken 12:00-13:00 (1h) mumu henüz kapanmamıştır; 11:00 seçilmelidir."""
    h1_opens = [
        datetime(2026, 11, 10, 10, 0, tzinfo=timezone.utc),
        datetime(2026, 11, 10, 11, 0, tzinfo=timezone.utc),
        datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc),
    ]
    h1_closes = np.array([utc_to_ms(dt) + 3600 * 1000 - 1 for dt in h1_opens], dtype=np.int64)

    entry_12_00_close = utc_to_ms(datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)) + 15 * 60 * 1000 - 1
    assert get_latest_closed_row_pos(h1_closes, entry_12_00_close) == 1

    entry_12_45_close = utc_to_ms(datetime(2026, 11, 10, 12, 45, tzinfo=timezone.utc)) + 15 * 60 * 1000 - 1
    assert get_latest_closed_row_pos(h1_closes, entry_12_45_close) == 2


def test_generates_complete_long_signal_with_valid_levels() -> None:
    """Tüm zaman dilimleri uyumlu yükselişte eksiksiz LONG sinyali ve doğru SL/TP üretmelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    engine = SignalEngine(strategy_cfg=cfg.strategy, risk_cfg=cfg.settings.risk)
    profile = cfg.assets.assets["BTC"]

    row_1d = _make_snapshot_row(close=60000.0, regime=MarketRegime.TREND_UP.value, direction_sign=1, step_minutes=1440, atr=1800.0)
    row_4h = _make_snapshot_row(close=60000.0, regime=MarketRegime.TREND_UP.value, direction_sign=1, step_minutes=240, atr=900.0)
    row_1h = _make_snapshot_row(close=60000.0, regime=MarketRegime.TREND_UP.value, direction_sign=1, step_minutes=60, atr=500.0, dist_res_pct=4.5, dist_sup_pct=0.8)
    row_15m = _make_snapshot_row(close=60000.0, regime=MarketRegime.TREND_UP.value, direction_sign=1, step_minutes=15, atr=220.0, obv=5200.0)
    prev_15m = _make_snapshot_row(close=59900.0, regime=MarketRegime.TREND_UP.value, direction_sign=1, step_minutes=15, atr=220.0, macd_hist=0.2, obv=5000.0)

    sig = engine.evaluate_snapshot("BTC", profile, row_1d, row_4h, row_1h, row_15m, prev_15m=prev_15m)

    assert sig.direction == SignalDirection.LONG
    assert sig.is_actionable is True
    assert sig.score >= cfg.strategy.thresholds.min_signal_score
    assert sig.stop_loss is not None and sig.entry_price is not None
    assert sig.tp1 is not None and sig.tp2 is not None and sig.tp3 is not None
    assert sig.stop_loss < sig.entry_zone_low <= sig.entry_price <= sig.entry_zone_high < sig.tp1 < sig.tp2 < sig.tp3  # type: ignore[operator]
    assert sig.rr_tp1 is not None and sig.rr_tp1 >= cfg.settings.risk.min_risk_reward_ratio
    assert len(sig.reasons) > 0
    assert sig.invalidation_condition != ""
    assert sig.valid_until_utc is not None and sig.generated_at_utc is not None
    assert sig.valid_until_utc > sig.generated_at_utc


def test_generates_valid_short_signal_with_descending_targets() -> None:
    """Uyumlu düşüşte SHORT sinyali tp3 < tp2 < tp1 < entry < stop_loss sırasıyla üretmelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    engine = SignalEngine(strategy_cfg=cfg.strategy, risk_cfg=cfg.settings.risk)
    profile = cfg.assets.assets["ETH"]

    row_1d = _make_snapshot_row(close=2000.0, regime=MarketRegime.TREND_DOWN.value, direction_sign=-1, step_minutes=1440, rsi=40.0, macd_hist=-2.0, stoch_k=30.0, stoch_d=45.0, atr=70.0)
    row_4h = _make_snapshot_row(close=2000.0, regime=MarketRegime.TREND_DOWN.value, direction_sign=-1, step_minutes=240, rsi=42.0, macd_hist=-1.5, stoch_k=35.0, stoch_d=48.0, atr=35.0)
    row_1h = _make_snapshot_row(close=2000.0, regime=MarketRegime.TREND_DOWN.value, direction_sign=-1, step_minutes=60, rsi=44.0, macd_hist=-0.8, stoch_k=38.0, stoch_d=50.0, atr=18.0, dist_sup_pct=5.0, dist_res_pct=0.8)
    row_15m = _make_snapshot_row(close=2000.0, regime=MarketRegime.TREND_DOWN.value, direction_sign=-1, step_minutes=15, rsi=45.0, macd_hist=-0.5, stoch_k=35.0, stoch_d=48.0, atr=8.0, obv=4800.0)
    prev_15m = _make_snapshot_row(close=2005.0, regime=MarketRegime.TREND_DOWN.value, direction_sign=-1, step_minutes=15, rsi=47.0, macd_hist=-0.2, stoch_k=40.0, stoch_d=48.0, atr=8.0, obv=5000.0)

    sig = engine.evaluate_snapshot("ETH", profile, row_1d, row_4h, row_1h, row_15m, prev_15m=prev_15m)

    assert sig.direction == SignalDirection.SHORT
    assert sig.tp3 < sig.tp2 < sig.tp1 < sig.entry_price < sig.stop_loss  # type: ignore[operator]


def test_counter_trend_trade_is_blocked_by_default() -> None:
    """1d/4h düşüş trendindeyken 1h/15m yükseliş gösterse bile varsayılan olarak NO_TRADE dönmelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    engine = SignalEngine(strategy_cfg=cfg.strategy, risk_cfg=cfg.settings.risk)
    profile = cfg.assets.assets["BTC"]

    row_1d = _make_snapshot_row(regime=MarketRegime.TREND_DOWN.value, direction_sign=-1, step_minutes=1440)
    row_4h = _make_snapshot_row(regime=MarketRegime.TREND_DOWN.value, direction_sign=-1, step_minutes=240)
    row_1h = _make_snapshot_row(regime=MarketRegime.TREND_UP.value, direction_sign=1, step_minutes=60)
    row_15m = _make_snapshot_row(regime=MarketRegime.TREND_UP.value, direction_sign=1, step_minutes=15)

    sig = engine.evaluate_snapshot("BTC", profile, row_1d, row_4h, row_1h, row_15m)

    assert sig.direction == SignalDirection.NO_TRADE
    assert sig.is_actionable is False
    assert len(sig.veto_reasons) > 0


def test_1h_ranging_regime_blocks_entry_when_required() -> None:
    """require_1h_trend_regime=True iken 1h yatay (RANGING) piyasada sinyal NO_TRADE dönmelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    engine = SignalEngine(strategy_cfg=cfg.strategy, risk_cfg=cfg.settings.risk)
    profile = cfg.assets.assets["BTC"]

    row_1d = _make_snapshot_row(regime=MarketRegime.TREND_UP.value, direction_sign=1, step_minutes=1440)
    row_4h = _make_snapshot_row(regime=MarketRegime.TREND_UP.value, direction_sign=1, step_minutes=240)
    row_1h_ranging = _make_snapshot_row(regime=MarketRegime.RANGING.value, direction_sign=1, step_minutes=60)
    row_15m = _make_snapshot_row(regime=MarketRegime.TREND_UP.value, direction_sign=1, step_minutes=15)

    sig = engine.evaluate_snapshot("BTC", profile, row_1d, row_4h, row_1h_ranging, row_15m)

    assert sig.direction == SignalDirection.NO_TRADE
    assert any("1h kurulum rejimi" in r.lower() for r in sig.veto_reasons)


def test_asset_profile_overrides_adjust_stop_and_min_score() -> None:
    """BRENT/SOL varlık profilindeki sl_atr_mult_override ve min_score_override değerleri uygulanmalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    engine = SignalEngine(strategy_cfg=cfg.strategy, risk_cfg=cfg.settings.risk)

    tuesday = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    r1d = _make_snapshot_row(close=100.0, open_dt=tuesday, step_minutes=1440, atr=3.0)
    r4h = _make_snapshot_row(close=100.0, open_dt=tuesday, step_minutes=240, atr=1.5)
    # 1h ATR = 1.0 -> varsayılan stop = 1.50; BRENT (1.85x) -> stop = 1.85
    # last_swing_low değerini 95'e çekelim ki ATR bazlı stop seçilsin
    r1h = _make_snapshot_row(close=100.0, open_dt=tuesday, step_minutes=60, atr=1.0, dist_res_pct=8.0)
    r15m = _make_snapshot_row(close=100.0, open_dt=tuesday, step_minutes=15, atr=0.4)
    r15m["last_swing_low"] = 95.0

    btc_sig = engine.evaluate_snapshot("BTC", cfg.assets.assets["BTC"], r1d, r4h, r1h, r15m)
    brent_sig = engine.evaluate_snapshot("BRENT", cfg.assets.assets["BRENT"], r1d, r4h, r1h, r15m)

    assert btc_sig.is_actionable and brent_sig.is_actionable
    expected_default = cfg.strategy.levels.sl_atr_mult
    expected_brent = cfg.assets.assets["BRENT"].sl_atr_mult_override
    assert expected_brent is not None
    assert btc_sig.stop_distance_pct == pytest.approx(expected_default, abs=1e-4)
    assert brent_sig.stop_distance_pct == pytest.approx(expected_brent, abs=1e-4)
    assert brent_sig.stop_distance_pct > btc_sig.stop_distance_pct


def test_commodity_works_without_derivatives_and_blocks_weekend() -> None:
    """Altın/Brent türev verisi olmadan hafta içi çalışmalı, hafta sonu ise NO_TRADE ile korunmalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    engine = SignalEngine(strategy_cfg=cfg.strategy, risk_cfg=cfg.settings.risk)
    gold_profile: AssetProfile = cfg.assets.assets["GOLD"]

    tuesday = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    assert is_commodity_weekend_window(tuesday) is False

    r1d = _make_snapshot_row(close=3650.0, open_dt=tuesday, step_minutes=1440, atr=45.0)
    r4h = _make_snapshot_row(close=3650.0, open_dt=tuesday, step_minutes=240, atr=25.0)
    r1h = _make_snapshot_row(close=3650.0, open_dt=tuesday, step_minutes=60, atr=15.0, dist_res_pct=3.5, dist_sup_pct=0.5)
    r15m = _make_snapshot_row(close=3650.0, open_dt=tuesday, step_minutes=15, atr=6.0)
    r15m["ema_20"] = 3644.0  # Gerçekçi 1x 15m ATR mesafesi (No-Chase testiyle uyumlu)

    weekday_sig = engine.evaluate_snapshot("GOLD", gold_profile, r1d, r4h, r1h, r15m)
    assert weekday_sig.direction == SignalDirection.LONG
    assert np.isfinite(weekday_sig.score)

    saturday = datetime(2026, 11, 14, 12, 0, tzinfo=timezone.utc)
    assert is_commodity_weekend_window(saturday) is True
    r15m_sat = _make_snapshot_row(close=3650.0, open_dt=saturday, step_minutes=15, atr=6.0)

    weekend_sig = engine.evaluate_snapshot("GOLD", gold_profile, r1d, r4h, r1h, r15m_sat)
    assert weekend_sig.direction == SignalDirection.NO_TRADE
    assert any("hafta sonu" in r.lower() for r in weekend_sig.veto_reasons)


def test_high_volatility_shock_and_cooldown_protection() -> None:
    """Aşırı volatilite vetosunu ve aynı yönde soğuma süresi (cooldown) engelini doğrular."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    engine = SignalEngine(strategy_cfg=cfg.strategy, risk_cfg=cfg.settings.risk)
    profile = cfg.assets.assets["SOL"]

    t0 = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    r1d = _make_snapshot_row(open_dt=t0, step_minutes=1440)
    r4h = _make_snapshot_row(open_dt=t0, step_minutes=240)
    r1h = _make_snapshot_row(open_dt=t0, step_minutes=60)
    r15m_shock = _make_snapshot_row(
        open_dt=t0, step_minutes=15, regime=MarketRegime.HIGH_VOLATILITY.value
    )

    shock_sig = engine.evaluate_snapshot("SOL", profile, r1d, r4h, r1h, r15m_shock)
    assert shock_sig.direction == SignalDirection.NO_TRADE
    assert any("volatilite" in r.lower() for r in shock_sig.veto_reasons)

    r15m_ok = _make_snapshot_row(open_dt=t0, step_minutes=15)
    prev_long_time = t0 - timedelta(minutes=15)
    cooldown_sig = engine.evaluate_snapshot(
        "SOL",
        profile,
        r1d,
        r4h,
        r1h,
        r15m_ok,
        last_signal_time_by_dir={SignalDirection.LONG: prev_long_time},
    )
    assert cooldown_sig.direction == SignalDirection.NO_TRADE
    assert any("cooldown" in r.lower() for r in cooldown_sig.veto_reasons)


def test_historical_scan_has_zero_lookahead_bias() -> None:
    """KRİTİK TEST: Gelecek mumlara eklenen 5x şok, t anındaki tarama sinyalini ASLA değiştirmemelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    engine = SignalEngine(strategy_cfg=cfg.strategy, risk_cfg=cfg.settings.risk)
    profile = cfg.assets.assets["BTC"]

    start_1d = datetime(2026, 2, 1, 0, 0, tzinfo=timezone.utc)
    raw_1d = _make_ohlcv_series(n=310, step_minutes=1440, trend_per_bar=0.002, start_dt=start_1d)
    raw_4h = _make_ohlcv_series(n=400, step_minutes=240, trend_per_bar=0.0008, start_dt=datetime(2026, 9, 25, 0, 0, tzinfo=timezone.utc))
    raw_1h = _make_ohlcv_series(n=450, step_minutes=60, trend_per_bar=0.0004, start_dt=datetime(2026, 11, 15, 0, 0, tzinfo=timezone.utc))
    raw_15m = _make_ohlcv_series(n=360, step_minutes=15, trend_per_bar=0.0002, start_dt=datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc))

    cut_bar = 300
    cut_close_ms = int(raw_15m["close_time_ms"].iloc[cut_bar])

    shocked_raw = {}
    for tf, df in (("1d", raw_1d), ("4h", raw_4h), ("1h", raw_1h), ("15m", raw_15m)):
        cpy = df.copy()
        future_mask = cpy["close_time_ms"] > cut_close_ms
        cpy.loc[future_mask, ["open", "high", "low", "close"]] *= 5.0
        shocked_raw[tf] = cpy

    frames_clean = {
        tf: prepare_timeframe_frame(df[df["close_time_ms"] <= cut_close_ms], cfg.strategy)
        for tf, df in (("1d", raw_1d), ("4h", raw_4h), ("1h", raw_1h), ("15m", raw_15m))
    }
    frames_shocked = {
        tf: prepare_timeframe_frame(shocked_raw[tf], cfg.strategy)
        for tf in ("1d", "4h", "1h", "15m")
    }

    sigs_clean = engine.scan_historical("BTC", profile, frames_clean, start_pos=250, end_pos=cut_bar + 1)
    sigs_shocked = engine.scan_historical("BTC", profile, frames_shocked, start_pos=250, end_pos=cut_bar + 1)

    assert len(sigs_clean) == len(sigs_shocked)
    assert len(sigs_clean) > 0

    last_clean = sigs_clean[-1]
    last_shocked = sigs_shocked[-1]

    assert last_clean.direction == last_shocked.direction
    assert last_clean.score == pytest.approx(last_shocked.score)
    assert last_clean.stop_loss == pytest.approx(last_shocked.stop_loss)
    assert last_clean.tp1 == pytest.approx(last_shocked.tp1)