from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.core.config import load_config
from src.data.storage import MarketDataStorage
from src.execution.runner import PaperTradingRunner
from src.telegram.client import TelegramIncomingMessage

DB_PATH = Path("data/market_data.db")


class _StubTelegramClient:
    is_configured = True

    def __init__(self) -> None:
        self.sent_messages: list[str] = []

    def get_updates(self, offset=None, timeout_seconds=1):
        return []

    def send_message(self, text: str, chat_id: str | None = None) -> int:
        self.sent_messages.append(text)
        return len(self.sent_messages)


def _make_ranging_4h_drop(n: int = 160, drop_at_end: float = -3.2) -> pd.DataFrame:
    t0 = datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc)
    idx = np.arange(n)
    close = 100.0 + 1.5 * np.sin(idx * 0.6)
    close[-1] = 100.0 + drop_at_end
    op = np.roll(close, 1)
    op[0] = close[0]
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


def test_runner_challenger_mean_rev_4h_shadow_register_idempotent_and_settle(tmp_path):
    cfg = load_config()
    cfg.settings.app.data_dir = str(tmp_path / "isolated_data")
    cfg.settings.safety.kill_switch_file = str(tmp_path / "KILL_SWITCH")
    cfg.env.telegram_chat_id = "8103842990"

    runner = PaperTradingRunner(
        config=cfg,
        project_root=Path.cwd(),
        sync_market_data=False,
        refresh_news=False,
        telegram_client=_StubTelegramClient(),
        observability_db_path=tmp_path / "obs_p3.db",
        healthcheck_url="",
    )

    df_4h = _make_ranging_4h_drop(160, drop_at_end=-3.2)
    ref_utc = datetime.fromtimestamp((int(df_4h["close_time_ms"].iloc[-1]) + 2000) / 1000.0, tz=timezone.utc)

    # BTC (crypto) sinyal uretmeli, GOLD (commodity) uretmemeli
    shadows = runner._evaluate_challengers_shadow(
        ref_utc=ref_utc,
        frames_by_asset={"BTC": {"4h": df_4h}, "GOLD": {"4h": df_4h}},
        ks_active=False,
    )
    assert len(shadows) == 2
    assert {s.variant_id for s in shadows} == {"crypto_v1", "exp_b_partial_z_shadow"}
    assert all(s.symbol == "BTCUSDT" for s in shadows)
    sh = next(s for s in shadows if s.variant_id == "crypto_v1")
    assert sh.strategy_id == "mean_rev_4h_v1"
    assert sh.variant_id == "crypto_v1"
    assert sh.source_type == "challenger"
    assert sh.timeframe == "4h"
    assert sh.direction == "LONG"

    # Ayni 4h mum iki kez kaydedilirse idempotent kalmali (tek satir)
    runner.shadow_ledger.register(sh)
    runner.shadow_ledger.register(sh)
    assert len(runner.shadow_ledger.get_open_trades(timeframe="4h")) == 1

    # Sonraki 4h mumu TP'yi vurunca kapanmali ve /golge kartinda gorunmeli
    next_open = datetime.fromtimestamp(int(df_4h["open_time_ms"].iloc[-1]) / 1000.0, tz=timezone.utc) + timedelta(hours=4)
    next_close = next_open + timedelta(hours=4) - timedelta(milliseconds=1)
    tp_bar = pd.DataFrame(
        [
            {
                "open_time_ms": int(next_open.timestamp() * 1000),
                "open": sh.entry_price,
                "high": sh.tp_price + 2.0,
                "low": sh.entry_price - 0.5,
                "close": sh.tp_price + 1.0,
                "volume": 1000.0,
                "close_time_ms": int(next_close.timestamp() * 1000),
            }
        ]
    )
    settled = runner.shadow_ledger.settle_open_trades({"BTCUSDT": tp_bar}, timeframe="4h")
    assert len(settled) == 1
    assert settled[0].status == "CLOSED_TP"
    assert settled[0].net_r > 0.9

    report = runner.build_shadow_report_html()
    assert "mean_rev_4h_v1/crypto_v1" in report
    assert "challenger" in report

    runner.cursor_store.close()
    runner.obs_store.close()


@pytest.mark.skipif(not DB_PATH.exists(), reason="data/market_data.db mevcut degil")
def test_runner_p3_full_cycle_real_db_smoke(tmp_path):
    cfg = load_config()
    cfg.settings.app.data_dir = str(tmp_path / "isolated_data")
    cfg.settings.safety.kill_switch_file = str(tmp_path / "KILL_SWITCH")
    cfg.env.telegram_chat_id = "8103842990"

    runner = PaperTradingRunner(
        config=cfg,
        project_root=Path.cwd(),
        sync_market_data=False,
        refresh_news=False,
        telegram_client=_StubTelegramClient(),
        observability_db_path=tmp_path / "obs_p3_smoke.db",
        healthcheck_url="",
    )
    runner.market_storage = MarketDataStorage(db_path=DB_PATH)
    btc_15m = runner.market_storage.load_ohlcv("BTCUSDT", "15m")
    ref_utc = datetime.fromtimestamp((int(btc_15m["close_time_ms"].iloc[-1]) + 5000) / 1000.0, tz=timezone.utc)

    summary = runner.run_once(now_utc=ref_utc)
    assert len(summary.evaluated_assets) >= 1
    assert runner.data_hub.stats().cached_series >= 3

    nabiz = runner.command_router.handle_message(
        TelegramIncomingMessage(update_id=1, chat_id="8103842990", text="/nabiz", sender_username="emirhan")
    )
    golge = runner.command_router.handle_message(
        TelegramIncomingMessage(update_id=2, chat_id="8103842990", text="/golge", sender_username="emirhan")
    )
    assert nabiz is not None and "NABIZ KARTI" in nabiz
    assert golge is not None and "LGE DEFTER" in golge

    runner.cursor_store.close()
    runner.obs_store.close()
