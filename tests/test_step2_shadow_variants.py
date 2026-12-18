from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from src.data.data_hub import DataHub
from src.data.storage import MarketDataStorage
from src.strategy.base import StrategyContext, StrategyRegistry
from src.strategy.mean_reversion_4h import (
    CryptoMeanRev4hFundingShadowStrategy,
    CryptoMeanRev4hPartialZShadowStrategy,
    CryptoMeanReversion4hStrategy,
)


def _find_real_btc_signal_bar() -> tuple[pd.DataFrame, int, str]:
    db_p = Path("data/market_data.db")
    raw = MarketDataStorage(db_path=db_p).load_ohlcv("BTCUSDT", "4h").sort_values("open_time_ms").reset_index(drop=True)
    hub = DataHub()
    hub.put_ohlcv("BTCUSDT", "4h", raw)
    base = CryptoMeanReversion4hStrategy()
    for idx in range(len(raw) - 20, max(150, len(raw) - 600), -1):
        as_of = int(raw.iloc[idx]["close_time_ms"])
        ctx = StrategyContext("BTC", "BTCUSDT", "crypto", as_of, datetime.now(timezone.utc), "RANGING")
        intent = base.evaluate(hub, ctx)
        if intent is not None:
            return raw.iloc[max(0, idx - 230) : idx + 1].reset_index(drop=True), as_of, intent.direction
    raise AssertionError("Gercek DB icinde BTC 4h mean-rev sinyal bari bulunamadi.")


def test_step2_exp_c1_funding_filter_respects_direction_and_zero_lookahead():
    df_4h, as_of_ms, direction = _find_real_btc_signal_bar()
    step_8h = 8 * 3600 * 1000
    f_times = [as_of_ms - (120 - i) * step_8h for i in range(120)]
    neutral_rates = list(np.linspace(-0.0001, 0.0001, 119))

    ctx = StrategyContext("BTC", "BTCUSDT", "crypto", as_of_ms, datetime.now(timezone.utc), "RANGING")
    strat_c1 = CryptoMeanRev4hFundingShadowStrategy()

    # 1. Funding yoksa -> None
    hub = DataHub()
    hub.put_ohlcv("BTCUSDT", "4h", df_4h)
    assert strat_c1.evaluate(hub, ctx) is None

    # 2. Notr funding + GELECEKTE asiri funding (as_of_ms + 1h) -> Gelecek sizmamali, None donmeli!
    extreme_val = -0.0020 if direction == "LONG" else 0.0020
    f_df_future = pd.DataFrame(
        {
            "funding_time_ms": f_times + [as_of_ms + 3600_000],
            "funding_rate": neutral_rates + [0.0, extreme_val],
        }
    )
    hub.put_funding("BTCUSDT", f_df_future)
    assert strat_c1.evaluate(hub, ctx) is None

    # 3. as_of_ms aninda dogru yonde asiri funding -> Sinyal uretmeli!
    f_df_valid = pd.DataFrame(
        {
            "funding_time_ms": f_times,
            "funding_rate": neutral_rates + [extreme_val],
        }
    )
    hub.put_funding("BTCUSDT", f_df_valid)
    intent = strat_c1.evaluate(hub, ctx)
    assert intent is not None
    assert intent.strategy_id == "mean_rev_4h_v1"
    assert intent.variant_id == "exp_c1_funding_shadow"
    assert intent.direction == direction
    assert intent.expected_net_edge_r == 0.307
    assert "funding_latest" in intent.metadata


def test_step2_exp_b_sets_mean20_tp_and_partial_z_metadata():
    df_4h, as_of_ms, direction = _find_real_btc_signal_bar()
    hub = DataHub()
    hub.put_ohlcv("BTCUSDT", "4h", df_4h)
    ctx = StrategyContext("BTC", "BTCUSDT", "crypto", as_of_ms, datetime.now(timezone.utc), "RANGING")

    base_intent = CryptoMeanReversion4hStrategy().evaluate(hub, ctx)
    exp_b_intent = CryptoMeanRev4hPartialZShadowStrategy().evaluate(hub, ctx)

    assert base_intent is not None and exp_b_intent is not None
    assert base_intent.variant_id == "crypto_v1"
    assert exp_b_intent.variant_id == "exp_b_partial_z_shadow"
    assert exp_b_intent.direction == direction
    assert exp_b_intent.metadata["tp_mode"] == "mean20"
    assert exp_b_intent.metadata["partial_z_trigger"] == 0.5
    assert abs(exp_b_intent.tp1 - exp_b_intent.metadata["mean20"]) < 1e-4
    # Baseline TP1 (2 ATR) degismemis olmali
    assert abs(base_intent.tp1 - exp_b_intent.tp1) > 1e-6


def test_step2_registry_runs_all_three_variants_without_collision():
    df_4h, as_of_ms, direction = _find_real_btc_signal_bar()
    step_8h = 8 * 3600 * 1000
    f_times = [as_of_ms - (120 - i) * step_8h for i in range(120)]
    extreme_val = -0.0020 if direction == "LONG" else 0.0020
    f_df = pd.DataFrame(
        {"funding_time_ms": f_times, "funding_rate": list(np.linspace(-0.0001, 0.0001, 119)) + [extreme_val]}
    )

    hub = DataHub()
    hub.put_ohlcv("BTCUSDT", "4h", df_4h)
    hub.put_funding("BTCUSDT", f_df)

    reg = StrategyRegistry()
    reg.register(CryptoMeanReversion4hStrategy())
    reg.register(CryptoMeanRev4hFundingShadowStrategy())
    reg.register(CryptoMeanRev4hPartialZShadowStrategy())

    ctx = StrategyContext("BTC", "BTCUSDT", "crypto", as_of_ms, datetime.now(timezone.utc), "RANGING")
    intents = reg.evaluate_all(hub, ctx)
    variants = {i.variant_id for i in intents}
    assert variants == {"crypto_v1", "exp_c1_funding_shadow", "exp_b_partial_z_shadow"}
