"""Faz B yapısal mekanizma testleri: Simetrik Makro EMA200, Koşullu Time-Exit, Komisyonlu Başabaş ve Trailing Stop."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from src.backtest.costs import CostModelConfig
from src.backtest.engine import BacktestConfig, BacktestEngine
from src.core.config import load_config
from src.core.time_utils import utc_to_ms
from src.strategy.models import MTFAlignment, SignalDirection, TradeSignal
from src.strategy.signal_engine import SignalEngine

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _snap_row(
    regime: str,
    close: float = 100.0,
    ema200: float = 95.0,
    atr: float = 1.0,
    st_dir: float = 1.0,
    struct: int = 1,
) -> pd.Series:
    dt = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    o_ms = utc_to_ms(dt)
    return pd.Series(
        {
            "open_time_ms": o_ms,
            "close_time_ms": o_ms + 15 * 60 * 1000 - 1,
            "open": close,
            "high": close + 0.5,
            "low": close - 0.5,
            "close": close,
            "volume": 2000.0,
            "rel_volume": 1.6,
            "atr": atr,
            "adx": 30.0,
            "rsi": 55.0 if st_dir > 0 else 45.0,
            "ema_20": close - 0.3 if st_dir > 0 else close + 0.3,
            "ema_50": close - 1.0 if st_dir > 0 else close + 1.0,
            "ema_200": ema200,
            "supertrend_direction": st_dir,
            "structure_trend": struct,
            "macd_hist": 0.5 if st_dir > 0 else -0.5,
            "stoch_rsi_k": 55.0 if st_dir > 0 else 45.0,
            "stoch_rsi_d": 50.0,
            "bb_percent_b": 0.55 if st_dir > 0 else 0.45,
            "vwap": close - 0.2 if st_dir > 0 else close + 0.2,
            "dist_to_resistance_pct": 8.0,
            "dist_to_support_pct": 8.0,
            "regime": regime,
        }
    )


def test_macro_ema200_filter_blocks_bear_rally_long_and_bull_pullback_short() -> None:
    """Simetrik 4h EMA200 kalkanı fiyat EMA200 altındayken LONG'u, üstündeyken SHORT'u engellemelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    cfg.strategy.thresholds.macro_ema200_filter = "4h"
    engine = SignalEngine(strategy_cfg=cfg.strategy, risk_cfg=cfg.settings.risk)
    profile = cfg.assets.assets["BTC"]

    # Fiyat 100 < 4h EMA200 (110) -> ayı rallisinde LONG engellenmeli
    sig_long = engine.evaluate_snapshot(
        "BTC",
        profile,
        row_1d=_snap_row("TREND_UP", close=100.0, ema200=110.0),
        row_4h=_snap_row("TREND_UP", close=100.0, ema200=110.0),
        row_1h=_snap_row("TREND_UP", close=100.0, ema200=98.0),
        row_15m=_snap_row("TREND_UP", close=100.0, ema200=99.0),
    )
    assert sig_long.direction == SignalDirection.NO_TRADE
    assert any("EMA200" in r for r in sig_long.veto_reasons)

    # Fiyat 100 > 4h EMA200 (90) -> boğa düzeltmesinde SHORT engellenmeli
    sig_short = engine.evaluate_snapshot(
        "BTC",
        profile,
        row_1d=_snap_row("TREND_DOWN", close=100.0, ema200=90.0, st_dir=-1.0, struct=-1),
        row_4h=_snap_row("TREND_DOWN", close=100.0, ema200=90.0, st_dir=-1.0, struct=-1),
        row_1h=_snap_row("TREND_DOWN", close=100.0, ema200=102.0, st_dir=-1.0, struct=-1),
        row_15m=_snap_row("TREND_DOWN", close=100.0, ema200=101.0, st_dir=-1.0, struct=-1),
    )
    assert sig_short.direction == SignalDirection.NO_TRADE
    assert any("EMA200" in r for r in sig_short.veto_reasons)


def test_conditional_time_exit_lets_tp1_winners_run_to_tp3() -> None:
    """time_exit_only_before_tp1=True iken TP1 vurmuş işlem max_holding_bars sınırında kesilmemelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    profile = cfg.assets.assets["BTC"]
    start = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)

    # Bar 0: sinyal, Bar 1: giriş (100), Bar 2: TP1 (102.5) vurulur, Bar 3 (max_hold=2 aşılır ama TP1 vurulduğu için devam!), Bar 4: TP3 (106)
    bars = [
        (100.0, 100.2, 99.8, 100.0),
        (100.0, 100.5, 99.7, 100.4),
        (100.4, 103.5, 100.3, 103.3),
        (103.3, 103.8, 102.0, 103.5),
        (103.5, 106.5, 103.4, 106.2),
    ]
    rows = []
    for i, (o, h, l, c) in enumerate(bars):
        dt = start + timedelta(minutes=15 * i)
        o_ms = utc_to_ms(dt)
        rows.append(
            {
                "open_time_ms": o_ms,
                "open_time": dt,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": 1000.0,
                "close_time_ms": o_ms + 15 * 60 * 1000 - 1,
            }
        )
    df_15m = pd.DataFrame(rows)
    prior_ms = utc_to_ms(start - timedelta(days=2))
    df_hi = pd.DataFrame(
        {
            "open_time_ms": [prior_ms],
            "open_time": [start - timedelta(days=2)],
            "open": [100.0],
            "high": [101.0],
            "low": [99.0],
            "close": [100.0],
            "volume": [1000.0],
            "atr": [1.0],
            "close_time_ms": [prior_ms + 60 * 60 * 1000 - 1],
        }
    )

    mtf = MTFAlignment(1, 1, 1, 1, "TREND_UP", "TREND_UP", "TREND_UP", "TREND_UP", SignalDirection.LONG, "FULL_ALIGN", "OK")
    forced = TradeSignal(
        asset="BTC", symbol="BTCUSDT", asset_class="crypto", direction=SignalDirection.LONG,
        score=85.0, confidence_label="STRONG", mtf_alignment=mtf, category_scores={},
        entry_price=100.0, entry_zone_low=99.8, entry_zone_high=100.2,
        stop_loss=98.0, tp1=103.2, tp2=104.8, tp3=106.0,
        stop_distance_pct=2.0, rr_tp1=1.6, rr_tp2=2.4, rr_tp3=3.0,
        risk_per_trade_pct=1.0, max_leverage_cap=5, recommended_leverage=3, position_size=None,
        candle_time_utc=start, generated_at_utc=start + timedelta(minutes=15),
    )
    no_tr = TradeSignal(
        asset="BTC", symbol="BTCUSDT", asset_class="crypto", direction=SignalDirection.NO_TRADE,
        score=0.0, confidence_label="NONE", mtf_alignment=mtf, category_scores={},
        entry_price=None, entry_zone_low=None, entry_zone_high=None,
        stop_loss=None, tp1=None, tp2=None, tp3=None,
        stop_distance_pct=None, rr_tp1=None, rr_tp2=None, rr_tp3=None,
        risk_per_trade_pct=1.0, max_leverage_cap=5, recommended_leverage=None, position_size=None,
    )

    bt = BacktestEngine(
        strategy_cfg=cfg.strategy,
        risk_cfg=cfg.settings.risk,
        safety_cfg=cfg.settings.safety,
        backtest_cfg=BacktestConfig(
            initial_equity_usd=1000.0,
            entry_order_type="market",
            max_holding_bars_15m=2,
            time_exit_only_before_tp1=True,
            breakeven_fee_buffer_pct=0.10,
            warmup_bars_15m=0,
            costs=CostModelConfig(slippage_bps=0.0),
        ),
    )

    with patch.object(SignalEngine, "evaluate_snapshot", side_effect=[forced, no_tr, no_tr, no_tr, no_tr]):
        res = bt.run(
            assets_frames={"BTC": {"1d": df_hi, "4h": df_hi, "1h": df_hi, "15m": df_15m}},
            asset_profiles={"BTC": profile},
        )

    assert len(res.trades) == 1
    assert res.trades[0].exit_reason == "TP3_FULL"
    assert res.trades[0].bars_held == 4


def test_trailing_stop_exits_with_trailing_reason_after_tp1() -> None:
    """TP1 sonrası 1h ATR trailing stop yükselerek kârı kilitleyip TRAILING_STOP ile çıkmalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    profile = cfg.assets.assets["BTC"]
    start = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)

    # Bar 1: giriş 100, Bar 2: TP1 (103) vurulur ve close=105 -> trail SL = 105 - 2*1.0 = 103.0
    # Bar 3: fiyat 102.5'e iner -> TRAILING_STOP (103.0'dan kârlı kapanış!)
    bars = [
        (100.0, 100.1, 99.9, 100.0),
        (100.0, 100.5, 99.8, 100.4),
        (100.4, 105.2, 100.3, 105.0),
        (104.8, 104.9, 102.5, 102.6),
    ]
    rows = []
    for i, (o, h, l, c) in enumerate(bars):
        dt = start + timedelta(minutes=15 * i)
        o_ms = utc_to_ms(dt)
        rows.append(
            {
                "open_time_ms": o_ms,
                "open_time": dt,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": 1000.0,
                "close_time_ms": o_ms + 15 * 60 * 1000 - 1,
            }
        )
    df_15m = pd.DataFrame(rows)
    prior_ms = utc_to_ms(start - timedelta(days=2))
    df_hi = pd.DataFrame(
        {
            "open_time_ms": [prior_ms],
            "open_time": [start - timedelta(days=2)],
            "open": [100.0],
            "high": [101.0],
            "low": [99.0],
            "close": [100.0],
            "volume": [1000.0],
            "atr": [1.0],
            "close_time_ms": [prior_ms + 60 * 60 * 1000 - 1],
        }
    )

    mtf = MTFAlignment(1, 1, 1, 1, "TREND_UP", "TREND_UP", "TREND_UP", "TREND_UP", SignalDirection.LONG, "FULL_ALIGN", "OK")
    forced = TradeSignal(
        asset="BTC", symbol="BTCUSDT", asset_class="crypto", direction=SignalDirection.LONG,
        score=85.0, confidence_label="STRONG", mtf_alignment=mtf, category_scores={},
        entry_price=100.0, entry_zone_low=99.8, entry_zone_high=100.2,
        stop_loss=98.0, tp1=103.0, tp2=107.0, tp3=110.0,
        stop_distance_pct=2.0, rr_tp1=1.5, rr_tp2=3.5, rr_tp3=5.0,
        risk_per_trade_pct=1.0, max_leverage_cap=5, recommended_leverage=3, position_size=None,
        candle_time_utc=start, generated_at_utc=start + timedelta(minutes=15),
    )
    no_tr = TradeSignal(
        asset="BTC", symbol="BTCUSDT", asset_class="crypto", direction=SignalDirection.NO_TRADE,
        score=0.0, confidence_label="NONE", mtf_alignment=mtf, category_scores={},
        entry_price=None, entry_zone_low=None, entry_zone_high=None,
        stop_loss=None, tp1=None, tp2=None, tp3=None,
        stop_distance_pct=None, rr_tp1=None, rr_tp2=None, rr_tp3=None,
        risk_per_trade_pct=1.0, max_leverage_cap=5, recommended_leverage=None, position_size=None,
    )

    bt = BacktestEngine(
        strategy_cfg=cfg.strategy,
        risk_cfg=cfg.settings.risk,
        safety_cfg=cfg.settings.safety,
        backtest_cfg=BacktestConfig(
            initial_equity_usd=1000.0,
            entry_order_type="market",
            trailing_atr_mult_after_tp1=2.0,
            warmup_bars_15m=0,
            costs=CostModelConfig(slippage_bps=0.0),
        ),
    )

    with patch.object(SignalEngine, "evaluate_snapshot", side_effect=[forced, no_tr, no_tr, no_tr]):
        res = bt.run(
            assets_frames={"BTC": {"1d": df_hi, "4h": df_hi, "1h": df_hi, "15m": df_15m}},
            asset_profiles={"BTC": profile},
        )

    assert len(res.trades) == 1
    assert res.trades[0].exit_reason == "TRAILING_STOP"
    assert res.trades[0].net_pnl_usd > 0.0


def test_default_ema200_and_exit_flags_preserve_backward_compatibility() -> None:
    """Pydantic model varsayılanı geriye dönük uyumlu 'none', H1b üretim YAML ayarı ise '1d' olmalıdır."""
    from src.core.config import StrategyThresholds

    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    bt = BacktestConfig()
    assert StrategyThresholds(min_signal_score=70.0, strong_signal_score=80.0).macro_ema200_filter == "none"
    assert cfg.strategy.thresholds.macro_ema200_filter == "1d"
    assert bt.breakeven_fee_buffer_pct == 0.0
    assert bt.time_exit_only_before_tp1 is False
    assert bt.trailing_atr_mult_after_tp1 == 0.0