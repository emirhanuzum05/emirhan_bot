from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from src.core.config import load_config
from src.data.data_hub import DataHub
from src.risk.portfolio_coordinator import CoordinatorConfig, OpenPositionSnapshot, PortfolioCoordinator, PortfolioRiskState
from src.strategy.base import StrategyContext
from src.strategy.funding_oi_crowding_4h import FundingOICrowding4hStrategy, FundingOICrowdingConfig


def _build_synthetic_hub(
    *,
    last_funding: float,
    oi_growth: float,
    last_close: float,
    prev_high: float = 102.0,
    prev_low: float = 98.0,
) -> tuple[DataHub, int]:
    t0 = 1_700_000_000_000
    step_4h = 4 * 3600 * 1000
    n = 50
    rows = []
    for i in range(n):
        op = t0 + i * step_4h
        cl = op + step_4h - 1
        o, h, l, c = 100.0, 101.5, 98.5, 100.0
        if i == n - 2:
            o, h, l, c = 100.0, prev_high, prev_low, 100.0
        elif i == n - 1:
            o, h, l, c = 100.0, max(100.5, last_close + 0.5), min(99.5, last_close - 0.5), last_close
        rows.append(
            {"open_time_ms": op, "close_time_ms": cl, "open": o, "high": h, "low": l, "close": c, "volume": 1000.0}
        )
    df_4h = pd.DataFrame(rows)
    as_of_ms = int(df_4h.iloc[-1]["close_time_ms"])

    # 120 adet 8h funding (gecmis dagilim normal, son kayit asiri)
    step_8h = 8 * 3600 * 1000
    f_times = [as_of_ms - (120 - i) * step_8h for i in range(120)]
    f_rates = list(np.linspace(-0.0001, 0.0001, 119)) + [last_funding]
    f_df = pd.DataFrame({"funding_time_ms": f_times, "funding_rate": f_rates})

    # 48 saatlik 1h OI verisi
    step_1h = 3600 * 1000
    oi_times = [as_of_ms - (48 - i) * step_1h for i in range(49)]
    oi_vals = [1000.0 * (1.0 + oi_growth * (i / 48.0)) for i in range(49)]
    oi_df = pd.DataFrame({"timestamp_ms": oi_times, "open_interest": oi_vals})

    hub = DataHub()
    hub.put_ohlcv("BTCUSDT", "4h", df_4h)
    hub.put_funding("BTCUSDT", f_df)
    hub.put_derivatives("BTCUSDT", "1h", oi_df)
    return hub, as_of_ms


def test_yaml_config_loads_shadow_and_existing_config_unbroken():
    full_cfg = load_config(config_dir=Path("config"), env_file=None)
    assert full_cfg.settings.safety.require_stop_loss is True
    c_cfg = FundingOICrowdingConfig.from_yaml("config/strategy.yaml")
    assert c_cfg.enabled is False
    assert c_cfg.mode == "SHADOW"
    assert c_cfg.risk_r == 0.35
    assert c_cfg.max_hold_bars_4h == 24
    assert c_cfg.allowed_symbols == ("BTCUSDT", "ETHUSDT", "SOLUSDT")


def test_crowded_long_triggers_short_and_crowded_short_triggers_long():
    strat = FundingOICrowding4hStrategy(FundingOICrowdingConfig(enabled=True, mode="SHADOW"))

    # CROWDED LONG -> SHORT (funding asiri pozitif, OI artiyor, close < prev_low 98.0)
    hub_s, as_of_s = _build_synthetic_hub(last_funding=0.0015, oi_growth=0.08, last_close=97.2)
    ctx_s = StrategyContext("BTC", "BTCUSDT", "crypto", as_of_s, datetime.now(timezone.utc), "TRENDING_DOWN")
    intent_s = strat.evaluate(hub_s, ctx_s)
    assert intent_s is not None
    assert intent_s.direction == "SHORT"
    assert intent_s.risk_r == 0.35
    assert intent_s.max_hold_bars == 24
    assert intent_s.metadata["crowding_signal"] == "CROWDED_LONG_BREAKDOWN"

    # CROWDED SHORT -> LONG (funding asiri negatif, OI artiyor, close > prev_high 102.0)
    hub_l, as_of_l = _build_synthetic_hub(last_funding=-0.0015, oi_growth=0.08, last_close=102.8)
    ctx_l = StrategyContext("BTC", "BTCUSDT", "crypto", as_of_l, datetime.now(timezone.utc), "TRENDING_UP")
    intent_l = strat.evaluate(hub_l, ctx_l)
    assert intent_l is not None
    assert intent_l.direction == "LONG"
    assert intent_l.metadata["crowding_signal"] == "CROWDED_SHORT_BREAKOUT"


def test_missing_oi_or_falling_oi_blocks_signal_and_coordinator_enforces_heat():
    strat = FundingOICrowding4hStrategy(FundingOICrowdingConfig(enabled=True, mode="SHADOW"))

    # OI dusuyorsa sinyal uretilmez
    hub_fall, as_of_f = _build_synthetic_hub(last_funding=0.0015, oi_growth=-0.05, last_close=97.2)
    ctx_f = StrategyContext("BTC", "BTCUSDT", "crypto", as_of_f, datetime.now(timezone.utc), "RANGING")
    assert strat.evaluate(hub_fall, ctx_f) is None

    # OI verisi yoksa uydurma yapilmaz -> None
    hub_fall.put_derivatives("BTCUSDT", "1h", None)
    assert strat.evaluate(hub_fall, ctx_f) is None

    # Coordinator 2R heat siniri doluyken 0.35R niyeti veto etmeli
    hub_ok, as_of_ok = _build_synthetic_hub(last_funding=0.0015, oi_growth=0.08, last_close=97.2)
    intent = strat.evaluate(hub_ok, StrategyContext("BTC", "BTCUSDT", "crypto", as_of_ok, datetime.now(timezone.utc), "RANGING"))
    assert intent is not None
    coord = PortfolioCoordinator(CoordinatorConfig(max_portfolio_heat_r=2.0, max_open_positions=4, max_same_direction_crypto=3))
    state = PortfolioRiskState(
        open_positions=(
            OpenPositionSnapshot("ETH", "ETHUSDT", "crypto", "SHORT", "mean_rev_4h_v1", risk_r=1.0),
            OpenPositionSnapshot("SOL", "SOLUSDT", "crypto", "SHORT", "swing_v1", risk_r=0.80),
        )
    )
    dec = coord.coordinate([intent], state)[0]
    assert not dec.approved
    assert any("PORTFOLIO_HEAT_CAP" in r for r in dec.rejection_reasons)
