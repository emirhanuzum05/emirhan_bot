from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from src.data.data_hub import DataHub
from src.strategy.base import BaseStrategy, StrategyContext, StrategyIntent, StrategyRegistry


def _make_ohlcv(n: int = 10) -> pd.DataFrame:
    t0 = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(n):
        op_dt = t0 + timedelta(minutes=15 * i)
        cl_dt = op_dt + timedelta(minutes=15) - timedelta(milliseconds=1)
        rows.append(
            {
                "open_time_ms": int(op_dt.timestamp() * 1000),
                "open": 100.0 + i,
                "high": 101.0 + i,
                "low": 99.0 + i,
                "close": 100.5 + i,
                "volume": 500.0,
                "close_time_ms": int(cl_dt.timestamp() * 1000),
            }
        )
    return pd.DataFrame(rows)


class _DummyTrendStrategy(BaseStrategy):
    strategy_id = "trend_dummy"
    variant_id = "v1"
    allowed_regimes = ("TRENDING_UP",)

    def evaluate(self, hub: DataHub, ctx: StrategyContext) -> StrategyIntent | None:
        last = hub.get_latest_closed_row(ctx.symbol, "15m", as_of_ms=ctx.as_of_ms)
        if last is None:
            return None
        px = float(last["close"])
        return StrategyIntent(
            strategy_id=self.strategy_id,
            variant_id=self.variant_id,
            asset=ctx.asset,
            symbol=ctx.symbol,
            timeframe="15m",
            direction="LONG",
            entry_price=px,
            stop_loss=px - 2.0,
            tp1=px + 4.0,
            score=82.0,
            regime_label=ctx.regime_label,
            candle_open_ms=int(last["open_time_ms"]),
        )


class _DummyRangeStrategy(BaseStrategy):
    strategy_id = "range_dummy"
    variant_id = "v1"
    allowed_regimes = ("RANGING",)

    def evaluate(self, hub: DataHub, ctx: StrategyContext) -> StrategyIntent | None:
        last = hub.get_latest_closed_row(ctx.symbol, "15m", as_of_ms=ctx.as_of_ms)
        if last is None:
            return None
        px = float(last["close"])
        return StrategyIntent(
            strategy_id=self.strategy_id,
            variant_id=self.variant_id,
            asset=ctx.asset,
            symbol=ctx.symbol,
            timeframe="15m",
            direction="SHORT",
            entry_price=px,
            stop_loss=px + 2.0,
            tp1=px - 3.0,
            score=76.0,
            regime_label=ctx.regime_label,
            candle_open_ms=int(last["open_time_ms"]),
        )


def test_data_hub_strictly_filters_unclosed_bars_and_caches():
    hub = DataHub()
    df = _make_ohlcv(10)
    hub.put_ohlcv("BTCUSDT", "15m", df)

    # 5. barin (index=4) kapanis anina kadar sadece ilk 5 bar gorunmeli
    cutoff_ms = int(df.iloc[4]["close_time_ms"])
    closed = hub.get_closed("BTCUSDT", "15m", as_of_ms=cutoff_ms)
    assert len(closed) == 5
    assert int(closed["close_time_ms"].max()) <= cutoff_ms

    # 1 ms oncesinde 5. bar henuz kapanmamistir -> 4 bar donmeli
    closed_before = hub.get_closed("BTCUSDT", "15m", as_of_ms=cutoff_ms - 1)
    assert len(closed_before) == 4

    # limit parametresi ve cache hit kontrolu
    limited = hub.get_closed("BTCUSDT", "15m", as_of_ms=cutoff_ms, limit=2)
    assert len(limited) == 2
    st = hub.stats()
    assert st.cache_hits >= 3
    assert st.cached_series == 1


def test_strategy_intent_validates_sl_tp_geometry():
    ok = StrategyIntent(
        strategy_id="s1",
        variant_id="v1",
        asset="BTC",
        symbol="BTCUSDT",
        timeframe="15m",
        direction="LONG",
        entry_price=100.0,
        stop_loss=98.0,
        tp1=105.0,
        score=80.0,
    )
    assert ok.rr_tp1 == pytest.approx(2.5)

    # LONG icin SL >= entry gecersiz olmali
    with pytest.raises(ValueError):
        StrategyIntent(
            strategy_id="s1",
            variant_id="v1",
            asset="BTC",
            symbol="BTCUSDT",
            timeframe="15m",
            direction="LONG",
            entry_price=100.0,
            stop_loss=101.0,
            tp1=105.0,
            score=80.0,
        )

    # SHORT icin TP >= entry gecersiz olmali
    with pytest.raises(ValueError):
        StrategyIntent(
            strategy_id="s1",
            variant_id="v1",
            asset="BTC",
            symbol="BTCUSDT",
            timeframe="15m",
            direction="SHORT",
            entry_price=100.0,
            stop_loss=102.0,
            tp1=101.0,
            score=80.0,
        )


def test_strategy_registry_routes_by_regime_and_prevents_duplicates():
    hub = DataHub()
    df = _make_ohlcv(6)
    hub.put_ohlcv("BTCUSDT", "15m", df)
    as_of_ms = int(df.iloc[-1]["close_time_ms"])
    now_utc = datetime.fromtimestamp(as_of_ms / 1000.0, tz=timezone.utc)

    reg = StrategyRegistry()
    reg.register(_DummyTrendStrategy())
    reg.register(_DummyRangeStrategy())

    with pytest.raises(ValueError):
        reg.register(_DummyTrendStrategy())

    # TRENDING_UP rejiminde yalnizca trend_dummy calismali
    ctx_up = StrategyContext(
        asset="BTC",
        symbol="BTCUSDT",
        asset_class="crypto",
        as_of_ms=as_of_ms,
        now_utc=now_utc,
        regime_label="TRENDING_UP",
    )
    intents_up = reg.evaluate_all(hub, ctx_up)
    assert [i.strategy_id for i in intents_up] == ["trend_dummy"]
    assert intents_up[0].direction == "LONG"

    # RANGING rejiminde yalnizca range_dummy calismali
    ctx_rng = StrategyContext(
        asset="BTC",
        symbol="BTCUSDT",
        asset_class="crypto",
        as_of_ms=as_of_ms,
        now_utc=now_utc,
        regime_label="RANGING",
    )
    intents_rng = reg.evaluate_all(hub, ctx_rng)
    assert [i.strategy_id for i in intents_rng] == ["range_dummy"]
    assert intents_rng[0].direction == "SHORT"

    # HIGH_VOL_SHOCK rejiminde hicbiri calismamali
    ctx_shock = StrategyContext(
        asset="BTC",
        symbol="BTCUSDT",
        asset_class="crypto",
        as_of_ms=as_of_ms,
        now_utc=now_utc,
        regime_label="HIGH_VOL_SHOCK",
    )
    assert reg.evaluate_all(hub, ctx_shock) == []
