from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.data.data_hub import DataHub
from src.data.storage import MarketDataStorage
from src.risk.portfolio_coordinator import PortfolioCoordinator, PortfolioRiskState
from src.strategy.base import StrategyContext, StrategyRegistry
from src.strategy.mean_reversion_4h import CryptoMeanReversion4hStrategy, MeanRev4hConfig

DB_PATH = Path("data/market_data.db")


def _make_ranging_4h_with_drop(n: int = 160, drop_at_end: float = -3.2) -> pd.DataFrame:
    t0 = datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc)
    idx = np.arange(n)
    close = 100.0 + 1.5 * np.sin(idx * 0.6)
    close[-1] = 100.0 + drop_at_end
    op = np.roll(close, 1)
    op[0] = close[0]

    # 120 barlik pencerede dogal volatilite varyasyonu (80..100 arasi biraz daha genis fitil)
    wick = np.full(n, 1.8, dtype=float)
    wick[80:100] = 2.6
    high = np.maximum(op, close) + wick
    low = np.minimum(op, close) - wick

    rows = []
    for i in range(n):
        t_op = t0 + timedelta(hours=4 * i)
        t_cl = t_op + timedelta(hours=4) - timedelta(milliseconds=1)
        rows.append(
            {
                "open_time_ms": int(t_op.timestamp() * 1000),
                "open": float(op[i]),
                "high": float(high[i]),
                "low": float(low[i]),
                "close": float(close[i]),
                "volume": 1000.0,
                "close_time_ms": int(t_cl.timestamp() * 1000),
            }
        )
    return pd.DataFrame(rows)


def test_mean_rev_4h_generates_long_for_crypto_and_blocks_commodity():
    df = _make_ranging_4h_with_drop(160, drop_at_end=-3.2)
    hub = DataHub()
    hub.put_ohlcv("BTCUSDT", "4h", df)
    hub.put_ohlcv("XAUUSDT", "4h", df)

    as_of_ms = int(df.iloc[-1]["close_time_ms"])
    now_utc = datetime.fromtimestamp(as_of_ms / 1000.0, tz=timezone.utc)
    strat = CryptoMeanReversion4hStrategy()

    # Kripto -> LONG niyet uretmeli
    ctx_btc = StrategyContext(
        asset="BTC",
        symbol="BTCUSDT",
        asset_class="crypto",
        as_of_ms=as_of_ms,
        now_utc=now_utc,
        regime_label="RANGING",
    )
    intent = strat.evaluate(hub, ctx_btc)
    assert intent is not None
    assert intent.direction == "LONG"
    assert intent.order_type == "LIMIT"
    assert intent.rr_tp1 == pytest.approx(1.0, rel=1e-2)
    assert intent.score >= 70.0

    # Emtia (XAUUSDT) -> kripto kisiti nedeniyle None donmeli
    ctx_gold = StrategyContext(
        asset="GOLD",
        symbol="XAUUSDT",
        asset_class="commodity",
        as_of_ms=as_of_ms,
        now_utc=now_utc,
        regime_label="RANGING",
    )
    assert strat.evaluate(hub, ctx_gold) is None

    # Sert cokus (-28.0) -> HIGH_VOL_SHOCK tarafindan engellenmeli
    df_shock = _make_ranging_4h_with_drop(160, drop_at_end=-28.0)
    hub.put_ohlcv("BTCUSDT", "4h", df_shock)
    assert strat.evaluate(hub, ctx_btc) is None


def test_mean_rev_4h_integrates_with_registry_and_coordinator():
    df_long = _make_ranging_4h_with_drop(160, drop_at_end=-3.2)
    df_short = _make_ranging_4h_with_drop(160, drop_at_end=+3.2)
    hub = DataHub()
    hub.put_ohlcv("ETHUSDT", "4h", df_long)
    hub.put_ohlcv("SOLUSDT", "4h", df_short)

    as_of_ms = int(df_long.iloc[-1]["close_time_ms"])
    now_utc = datetime.fromtimestamp(as_of_ms / 1000.0, tz=timezone.utc)

    reg = StrategyRegistry()
    reg.register(CryptoMeanReversion4hStrategy(MeanRev4hConfig(risk_r=0.75)))

    intents = []
    for asset, sym in (("ETH", "ETHUSDT"), ("SOL", "SOLUSDT")):
        ctx = StrategyContext(
            asset=asset,
            symbol=sym,
            asset_class="crypto",
            as_of_ms=as_of_ms,
            now_utc=now_utc,
            regime_label="RANGING",
        )
        intents.extend(reg.evaluate_all(hub, ctx))

    assert len(intents) == 2
    assert {i.symbol: i.direction for i in intents} == {"ETHUSDT": "LONG", "SOLUSDT": "SHORT"}

    coord = PortfolioCoordinator()
    decisions = coord.coordinate(intents, PortfolioRiskState())
    assert all(d.approved for d in decisions)
    assert sum(d.allocated_risk_r for d in decisions) == pytest.approx(1.5)


@pytest.mark.skipif(not DB_PATH.exists(), reason="data/market_data.db mevcut degil")
def test_mean_rev_4h_real_btc_data_smoke():
    storage = MarketDataStorage(db_path=DB_PATH)
    hub = DataHub(storage=storage)
    df_4h = storage.load_ohlcv("BTCUSDT", "4h")
    as_of_ms = int(df_4h.iloc[-1]["close_time_ms"])
    now_utc = datetime.fromtimestamp(as_of_ms / 1000.0, tz=timezone.utc)

    strat = CryptoMeanReversion4hStrategy()
    ctx = StrategyContext(
        asset="BTC",
        symbol="BTCUSDT",
        asset_class="crypto",
        as_of_ms=as_of_ms,
        now_utc=now_utc,
        regime_label="RANGING",
    )
    res = strat.evaluate(hub, ctx)
    assert res is None or res.direction in ("LONG", "SHORT")
