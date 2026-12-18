from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Literal, get_args, get_origin
from unittest.mock import patch

import pandas as pd

from src.backtest.costs import CostModelConfig
from src.backtest.engine import BacktestConfig, BacktestEngine
from src.core.config import load_config
from src.core.time_utils import utc_to_ms
from src.strategy.models import MTFAlignment, SignalDirection, TradeSignal
from src.strategy.signal_engine import SignalEngine


def _make_bars(start: datetime, ohlc_list: list[tuple[float, float, float, float]], step_m: int) -> pd.DataFrame:
    rows = []
    for i, (o, h, l, c) in enumerate(ohlc_list):
        t_op = start + timedelta(minutes=step_m * i)
        op_ms = utc_to_ms(t_op)
        rows.append(
            {
                "open_time_ms": op_ms,
                "open_time": t_op,
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
                "volume": 500.0,
                "atr": 1.0,
                "close_time_ms": op_ms + step_m * 60 * 1000 - 1,
                "regime": "TREND_UP",
            }
        )
    return pd.DataFrame(rows)


def _none_direction() -> SignalDirection:
    for name in ("NONE", "NEUTRAL", "NO_SIGNAL", "FLAT"):
        if hasattr(SignalDirection, name):
            return getattr(SignalDirection, name)
    return list(SignalDirection)[-1]


def _default_for_annotation(ann, sig_dt: datetime, actionable: bool):
    origin = get_origin(ann)
    args = get_args(ann)
    if origin is Literal and args:
        return args[0]
    if origin in (list, tuple):
        return [] if origin is list else ()
    if origin is dict:
        return {}
    if isinstance(ann, type):
        if issubclass(ann, Enum):
            if ann is MTFAlignment:
                key = "FULL" if actionable else "CONFLICT"
                for m in ann:
                    if key in m.name.upper():
                        return m
            return list(ann)[0]
        if ann is str:
            return "STRONG" if actionable else "NO_SIGNAL"
        if ann is float:
            return 0.0
        if ann is int:
            return 0
        if ann is bool:
            return actionable
        if ann is datetime:
            return sig_dt
        if ann is MTFAlignment:
            return _construct_model(MTFAlignment, {}, sig_dt, actionable)
    if args:
        non_none = [a for a in args if a is not type(None)]
        if non_none:
            return _default_for_annotation(non_none[0], sig_dt, actionable)
    return None


def _construct_model(cls, overrides: dict, sig_dt: datetime, actionable: bool):
    if issubclass(cls, Enum):
        key = "FULL" if actionable else "CONFLICT"
        for m in cls:
            if key in m.name.upper():
                return m
        return list(cls)[0]

    kwargs = {}
    if hasattr(cls, "model_fields"):
        for fname, finfo in cls.model_fields.items():
            if fname in overrides:
                kwargs[fname] = overrides[fname]
            elif finfo.is_required():
                kwargs[fname] = _default_for_annotation(finfo.annotation, sig_dt, actionable)
    elif dataclasses.is_dataclass(cls):
        for f in dataclasses.fields(cls):
            if f.name in overrides:
                kwargs[f.name] = overrides[f.name]
            elif f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
                kwargs[f.name] = _default_for_annotation(f.type, sig_dt, actionable)
    return cls(**kwargs)


def _build_signal(actionable: bool, sig_dt: datetime) -> TradeSignal:
    mtf_val = _construct_model(
        MTFAlignment,
        {
            "level": "FULL_ALIGN" if actionable else "CONFLICT",
            "alignment": "FULL_ALIGN" if actionable else "CONFLICT",
            "direction": SignalDirection.LONG if actionable else _none_direction(),
            "aligned_timeframes": ["1d", "4h", "1h", "15m"] if actionable else [],
            "is_aligned": actionable,
            "score_multiplier": 1.0,
        },
        sig_dt,
        actionable,
    )
    overrides = {
        "asset": "ETH",
        "symbol": "ETHUSDT",
        "direction": SignalDirection.LONG if actionable else _none_direction(),
        "score": 80.0 if actionable else 0.0,
        "is_actionable": actionable,
        "mtf_alignment": mtf_val,
        "mtf_alignment_level": "FULL_ALIGN" if actionable else "CONFLICT",
        "generated_at_utc": sig_dt,
        "candle_time_utc": sig_dt,
        "valid_until_utc": sig_dt + timedelta(hours=1),
        "timeframe_regimes": {"1d": "TREND_UP", "4h": "TREND_UP", "1h": "TREND_UP", "15m": "TREND_UP"},
        "reasons": ["test"] if actionable else [],
    }
    if actionable:
        overrides.update(
            {
                "entry_price": 100.0,
                "entry_zone_low": 99.5,
                "entry_zone_high": 100.2,
                "stop_loss": 95.0,
                "tp1": 108.0,
                "tp2": 112.0,
                "tp3": 116.0,
                "risk_reward_ratio": 1.6,
            }
        )
    return _construct_model(TradeSignal, overrides, sig_dt, actionable)


def _run_limit_scenario(
    *,
    next_bar: tuple[float, float, float, float],
    require_trade_through: bool,
    allow_gap_taker: bool,
):
    cfg = load_config(config_dir=Path("config"), env_file=None)
    start = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    # 12 bar warmup + 1 sinyal bari (idx=12) + 1 test bari (idx=13) + 1 kapanis bari (idx=14)
    bars_15m = [(100.0, 101.0, 99.0, 100.0)] * 13 + [next_bar, (101.0, 102.0, 100.5, 101.5)]
    df_15m = _make_bars(start, bars_15m, 15)
    prior = start - timedelta(days=2)
    frames = {
        "15m": df_15m,
        "1h": _make_bars(prior, [(100.0, 102.0, 98.0, 100.5)], 60),
        "4h": _make_bars(prior, [(100.0, 102.0, 98.0, 100.5)], 240),
        "1d": _make_bars(prior, [(100.0, 102.0, 98.0, 100.5)], 1440),
    }

    sig_bar_ms = int(df_15m.iloc[12]["open_time_ms"])
    sig_dt = datetime.fromtimestamp(sig_bar_ms / 1000.0, tz=timezone.utc)
    fired = {"done": False}

    def _fake_eval(self, asset, profile, row_1d, row_4h, row_1h, row_15m, prev_15m=None, last_signal_time_by_dir=None):
        if int(row_15m["open_time_ms"]) == sig_bar_ms and not fired["done"]:
            fired["done"] = True
            return _build_signal(True, sig_dt)
        return _build_signal(False, sig_dt)

    bt_cfg = BacktestConfig(
        entry_order_type="limit",
        limit_expiry_bars_15m=1,
        require_limit_trade_through=require_trade_through,
        limit_trade_through_bps=1.0,
        allow_limit_gap_taker_fill=allow_gap_taker,
        warmup_bars_15m=10,
        costs=CostModelConfig(slippage_bps=3.0),
    )
    engine = BacktestEngine(
        strategy_cfg=cfg.strategy,
        risk_cfg=cfg.settings.risk,
        safety_cfg=cfg.settings.safety,
        backtest_cfg=bt_cfg,
    )
    with patch.object(SignalEngine, "evaluate_snapshot", _fake_eval):
        return engine.run(
            assets_frames={"ETH": frames},
            asset_profiles={"ETH": cfg.assets.assets["ETH"]},
        )


def test_p0_trade_through_rejects_exact_touch_and_fills_on_real_penetration():
    # Limit = 99.50. Tam dokunma (low=99.50): touch modunda dolar, trade-through modunda DOLMAZ.
    res_touch = _run_limit_scenario(
        next_bar=(100.0, 100.5, 99.50, 100.2),
        require_trade_through=False,
        allow_gap_taker=False,
    )
    res_tt_touch = _run_limit_scenario(
        next_bar=(100.0, 100.5, 99.50, 100.2),
        require_trade_through=True,
        allow_gap_taker=False,
    )
    res_tt_pass = _run_limit_scenario(
        next_bar=(100.0, 100.5, 99.40, 100.2),
        require_trade_through=True,
        allow_gap_taker=False,
    )
    assert len(res_touch.trades) == 1
    assert len(res_tt_touch.trades) == 0
    assert len(res_tt_pass.trades) == 1
    assert res_tt_pass.trades[0].entry_price == 99.50
    assert res_tt_pass.trades[0].ideal_entry_price == 99.50


def test_p0_no_gap_taker_cancels_instead_of_converting_to_market():
    # Acilis 99.00 <= limit 99.50: allow_gap_taker=False iken markete donusturulmez, atlanir.
    res_no_conv = _run_limit_scenario(
        next_bar=(99.00, 100.5, 98.80, 100.2),
        require_trade_through=True,
        allow_gap_taker=False,
    )
    res_with_conv = _run_limit_scenario(
        next_bar=(99.00, 100.5, 98.80, 100.2),
        require_trade_through=True,
        allow_gap_taker=True,
    )
    assert len(res_no_conv.trades) == 0
    assert res_no_conv.signals_skipped_gap >= 1
    assert len(res_with_conv.trades) == 1
