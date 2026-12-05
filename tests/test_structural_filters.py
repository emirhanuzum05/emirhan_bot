# """4 yapısal iyileştirmenin (FULL_ALIGN, 4h trend rejimi, dar stop kalkanı ve temiz portföy) testleri."""

# from __future__ import annotations

# from datetime import datetime, timezone
# from pathlib import Path

# import pandas as pd

# from src.core.config import load_config
# from src.core.time_utils import utc_to_ms
# from src.strategy.models import SignalDirection
# from src.strategy.signal_engine import SignalEngine

# PROJECT_ROOT = Path(__file__).resolve().parents[1]


# def _make_row(
#     regime: str,
#     close: float = 60000.0,
#     atr: float = 200.0,
#     adx: float = 30.0,
#     rsi: float = 58.0,
#     st_dir: float = 1.0,
#     struct: int = 1,
# ) -> pd.Series:
#     dt = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
#     o_ms = utc_to_ms(dt)
#     return pd.Series(
#         {
#             "open_time_ms": o_ms,
#             "close_time_ms": o_ms + 15 * 60 * 1000 - 1,
#             "open": close - 20.0,
#             "high": close + 40.0,
#             "low": close - 40.0,
#             "close": close,
#             "volume": 2000.0,
#             "rel_volume": 1.6,
#             "atr": atr,
#             "adx": adx,
#             "rsi": rsi,
#             "ema_20": close - 100.0,
#             "ema_50": close - 300.0,
#             "ema_200": close - 1000.0,
#             "supertrend_direction": st_dir,
#             "structure_trend": struct,
#             "macd_hist": 15.0,
#             "stoch_rsi_k": 55.0,
#             "bb_percent_b": 0.65,
#             "vwap": close - 150.0,
#             "dist_to_resistance_pct": 5.0,
#             "dist_to_support_pct": 1.0,
#             "regime": regime,
#         }
#     )


# def test_4h_ranging_regime_blocks_entry_when_required() -> None:
#     """require_4h_trend_regime=True iken 4h RANGING ise giriş engellenmelidir."""
#     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
#     engine = SignalEngine(strategy_cfg=cfg.strategy, risk_cfg=cfg.settings.risk)
#     profile = cfg.assets.assets["BTC"]

#     sig = engine.evaluate_snapshot(
#         asset="BTC",
#         profile=profile,
#         row_1d=_make_row("TREND_UP"),
#         row_4h=_make_row("RANGING"),
#         row_1h=_make_row("TREND_UP"),
#         row_15m=_make_row("TREND_UP"),
#     )

#     assert sig.direction == SignalDirection.NO_TRADE
#     assert any("4h makro rejimi" in r for r in sig.veto_reasons)


# def test_partial_alignment_blocked_when_full_align_required() -> None:
#     """require_full_alignment=True iken 1d nötr (PARTIAL_ALIGN) olduğunda giriş engellenmelidir."""
#     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
#     engine = SignalEngine(strategy_cfg=cfg.strategy, risk_cfg=cfg.settings.risk)
#     profile = cfg.assets.assets["BTC"]

#     neutral_1d = _make_row("RANGING", st_dir=-1.0, struct=0)
#     sig = engine.evaluate_snapshot(
#         asset="BTC",
#         profile=profile,
#         row_1d=neutral_1d,
#         row_4h=_make_row("TREND_UP"),
#         row_1h=_make_row("TREND_UP"),
#         row_15m=_make_row("TREND_UP"),
#     )

#     assert sig.direction == SignalDirection.NO_TRADE
#     assert any("FULL_ALIGN" in r for r in sig.veto_reasons)


# def test_default_portfolio_and_min_stop_floor_configuration() -> None:
#     """Varsayılan portföy yalnızca BTC, ETH ve GOLD aktif olmalı; Scalp kapalı ve min_stop_pct >= 0.75 olmalıdır."""
#     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
#     enabled = sorted(name for name, p in cfg.assets.assets.items() if p.enabled)

#     assert enabled == ["BTC", "ETH", "GOLD"]
#     assert cfg.strategy.scalp.enabled is False
#     assert cfg.strategy.thresholds.require_4h_trend_regime is True
#     assert cfg.strategy.thresholds.require_full_alignment is True
#     assert cfg.strategy.levels.min_stop_pct >= 0.75
#     assert cfg.strategy.levels.tp1_rr >= 2.0












"""Yapısal filtreler (FULL_ALIGN, 4h trend, No-Chase, Limit Maker Pullback ve TP2 kâr kilidi) testleri."""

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


def _make_row(
    regime: str,
    close: float = 60000.0,
    atr: float = 200.0,
    adx: float = 30.0,
    rsi: float = 58.0,
    st_dir: float = 1.0,
    struct: int = 1,
    ema20: float | None = None,
) -> pd.Series:
    dt = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    o_ms = utc_to_ms(dt)
    return pd.Series(
        {
            "open_time_ms": o_ms,
            "close_time_ms": o_ms + 15 * 60 * 1000 - 1,
            "open": close - 20.0,
            "high": close + 40.0,
            "low": close - 40.0,
            "close": close,
            "volume": 2000.0,
            "rel_volume": 1.6,
            "atr": atr,
            "adx": adx,
            "rsi": rsi,
            "ema_20": (close - 100.0) if ema20 is None else ema20,
            "ema_50": close - 300.0,
            "ema_200": close - 1000.0,
            "supertrend_direction": st_dir,
            "structure_trend": struct,
            "macd_hist": 15.0,
            "stoch_rsi_k": 55.0,
            "bb_percent_b": 0.65,
            "vwap": close - 150.0,
            "dist_to_resistance_pct": 5.0,
            "dist_to_support_pct": 1.0,
            "regime": regime,
        }
    )


def test_4h_ranging_regime_blocks_entry_when_required() -> None:
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    engine = SignalEngine(strategy_cfg=cfg.strategy, risk_cfg=cfg.settings.risk)
    profile = cfg.assets.assets["BTC"]

    sig = engine.evaluate_snapshot(
        asset="BTC",
        profile=profile,
        row_1d=_make_row("TREND_UP"),
        row_4h=_make_row("RANGING"),
        row_1h=_make_row("TREND_UP"),
        row_15m=_make_row("TREND_UP"),
    )

    assert sig.direction == SignalDirection.NO_TRADE
    assert any("4h makro rejimi" in r for r in sig.veto_reasons)


def test_partial_alignment_blocked_when_full_align_required() -> None:
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    engine = SignalEngine(strategy_cfg=cfg.strategy, risk_cfg=cfg.settings.risk)
    profile = cfg.assets.assets["BTC"]

    neutral_1d = _make_row("RANGING", st_dir=-1.0, struct=0)
    sig = engine.evaluate_snapshot(
        asset="BTC",
        profile=profile,
        row_1d=neutral_1d,
        row_4h=_make_row("TREND_UP"),
        row_1h=_make_row("TREND_UP"),
        row_15m=_make_row("TREND_UP"),
    )

    assert sig.direction == SignalDirection.NO_TRADE
    assert any("FULL_ALIGN" in r for r in sig.veto_reasons)


def test_no_chase_blocks_overextended_long_above_ema20_and_rsi() -> None:
    """Fiyat 15m EMA20'den aşırı kopmuşsa veya 15m RSI>70 ise tepeden LONG engellenmelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    engine = SignalEngine(strategy_cfg=cfg.strategy, risk_cfg=cfg.settings.risk)
    profile = cfg.assets.assets["BTC"]

    # 1h ATR = 400 -> 15m close=60000, ema20=59200 => 2.0x 1h ATR kopuş (>1.25x limit)
    stretched_15m = _make_row("TREND_UP", close=60000.0, atr=150.0, rsi=62.0, ema20=59200.0)
    sig1 = engine.evaluate_snapshot(
        asset="BTC",
        profile=profile,
        row_1d=_make_row("TREND_UP"),
        row_4h=_make_row("TREND_UP"),
        row_1h=_make_row("TREND_UP", atr=400.0),
        row_15m=stretched_15m,
    )
    assert sig1.direction == SignalDirection.NO_TRADE
    assert any("No-Chase" in r for r in sig1.veto_reasons)

    # RSI=76 > 70 -> aşırı alım engeli
    overbought_15m = _make_row("TREND_UP", close=60000.0, atr=150.0, rsi=76.0, ema20=59900.0)
    sig2 = engine.evaluate_snapshot(
        asset="BTC",
        profile=profile,
        row_1d=_make_row("TREND_UP"),
        row_4h=_make_row("TREND_UP"),
        row_1h=_make_row("TREND_UP", atr=400.0),
        row_15m=overbought_15m,
    )
    assert sig2.direction == SignalDirection.NO_TRADE
    assert any("No-Chase" in r for r in sig2.veto_reasons)


def test_limit_pullback_fills_as_maker_zero_slippage_and_locks_tp2_profit() -> None:
    """Limit emri geri çekilmede sıfır slippage + maker fee ile dolmalı, TP2 sonrası TP1'de kâr kilitlemelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    profile = cfg.assets.assets["BTC"]

    start = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    bars = [
        # Bar 0 (warmup=0): sinyal burada üretilecek (close=100.0, limit_low=99.5, SL=98.0, TP1=102.4, TP2=103.9, TP3=105.7)
        (100.0, 100.2, 99.8, 100.0),
        # Bar 1: open=100.1 > 99.5, low=99.4 <= 99.5 -> MAKER LIMIT DOLUMU (99.50'den, 0 slippage!)
        (100.1, 100.5, 99.4, 100.3),
        # Bar 2: TP1 (102.4) ve TP2 (103.9) vurulur -> SL artık TP1 (102.4) seviyesine çekilir
        (100.3, 104.2, 100.2, 104.0),
        # Bar 3: Fiyat 102.0'ye geri çekilir -> PROFIT_LOCK_STOP (TP1'den kârlı çıkış!)
        (103.8, 103.9, 102.0, 102.1),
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
            "close_time_ms": [prior_ms + 60 * 60 * 1000 - 1],
        }
    )

    mtf = MTFAlignment(1, 1, 1, 1, "TREND_UP", "TREND_UP", "TREND_UP", "TREND_UP", SignalDirection.LONG, "FULL_ALIGN", "OK")
    forced_sig = TradeSignal(
        asset="BTC",
        symbol="BTCUSDT",
        asset_class="crypto",
        direction=SignalDirection.LONG,
        score=85.0,
        confidence_label="STRONG",
        mtf_alignment=mtf,
        category_scores={},
        entry_price=100.0,
        entry_zone_low=99.5,
        entry_zone_high=100.5,
        stop_loss=98.0,
        tp1=102.4,
        tp2=103.9,
        tp3=105.7,
        stop_distance_pct=2.0,
        rr_tp1=1.6,
        rr_tp2=2.6,
        rr_tp3=3.8,
        risk_per_trade_pct=1.0,
        max_leverage_cap=5,
        recommended_leverage=3,
        position_size=None,
        candle_time_utc=start,
        generated_at_utc=start + timedelta(minutes=15),
        valid_until_utc=start + timedelta(minutes=75),
    )
    no_trade_sig = TradeSignal(
        asset="BTC",
        symbol="BTCUSDT",
        asset_class="crypto",
        direction=SignalDirection.NO_TRADE,
        score=0.0,
        confidence_label="NONE",
        mtf_alignment=mtf,
        category_scores={},
        entry_price=None,
        entry_zone_low=None,
        entry_zone_high=None,
        stop_loss=None,
        tp1=None,
        tp2=None,
        tp3=None,
        stop_distance_pct=None,
        rr_tp1=None,
        rr_tp2=None,
        rr_tp3=None,
        risk_per_trade_pct=1.0,
        max_leverage_cap=5,
        recommended_leverage=None,
        position_size=None,
    )

    bt = BacktestEngine(
        strategy_cfg=cfg.strategy,
        risk_cfg=cfg.settings.risk,
        safety_cfg=cfg.settings.safety,
        backtest_cfg=BacktestConfig(
            initial_equity_usd=1000.0,
            entry_order_type="limit",
            limit_expiry_bars_15m=4,
            move_sl_to_tp1_after_tp2=True,
            warmup_bars_15m=0,
            costs=CostModelConfig(maker_fee_rate=0.0002, taker_fee_rate=0.0005, slippage_bps=3.0),
        ),
    )

    with patch.object(
        SignalEngine,
        "evaluate_snapshot",
        side_effect=[forced_sig, no_trade_sig, no_trade_sig, no_trade_sig],
    ):
        res = bt.run(
            assets_frames={"BTC": {"1d": df_hi, "4h": df_hi, "1h": df_hi, "15m": df_15m}},
            asset_profiles={"BTC": profile},
        )

    assert len(res.trades) == 1
    tr = res.trades[0]
    assert tr.entry_price == pytest.approx(99.5)
    assert tr.exit_reason == "PROFIT_LOCK_STOP"
    assert tr.tp1_hit is True and tr.tp2_hit is True
    assert tr.net_pnl_usd > 0.0


def test_default_portfolio_and_execution_configuration() -> None:
    """H1b üretim portföyü 5 varlığı, 1d EMA200 filtresini ve PaperBroker Limit/TP2 kilidini eşitlemelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    enabled = sorted(name for name, p in cfg.assets.assets.items() if p.enabled)

    assert enabled == ["BRENT", "BTC", "ETH", "GOLD", "SOL"]
    assert cfg.strategy.scalp.enabled is False
    assert cfg.strategy.thresholds.require_4h_trend_regime is True
    assert cfg.strategy.thresholds.require_full_alignment is True
    assert cfg.strategy.thresholds.macro_ema200_filter == "1d"
    assert cfg.strategy.levels.entry_order_type == "limit"
    assert cfg.strategy.levels.move_sl_to_tp1_after_tp2 is True
    assert cfg.strategy.levels.min_stop_pct >= 0.75
    assert cfg.strategy.levels.tp1_rr >= 1.5
    assert cfg.settings.paper_trading.entry_order_type == "limit"
    assert cfg.settings.paper_trading.limit_expiry_bars_15m == cfg.strategy.levels.limit_expiry_bars_15m
    assert cfg.settings.paper_trading.move_sl_to_tp1_after_tp2 is True