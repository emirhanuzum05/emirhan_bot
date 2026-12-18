from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from src.core.config import load_config
from src.data.storage import MarketDataStorage
from src.execution.paper_broker import PaperBroker
from src.execution.runner import PaperTradingRunner
from src.execution.store import PaperTradingStore
from src.risk.manager import RiskManager
from src.strategy.models import CategoryScore, MTFAlignment, SignalDirection, TradeSignal
from tests.test_p3_part3_integration import _StubTelegramClient

DB_PATH = Path("data/market_data.db")


def _make_exp_c1_signal(entry: float, sl: float, tp: float, ref_utc: datetime) -> TradeSignal:
    mtf = MTFAlignment(
        macro_1d_bias=0,
        macro_4h_bias=1,
        setup_1h_bias=1,
        entry_15m_bias=1,
        macro_1d_regime="RANGING",
        macro_4h_regime="RANGING",
        setup_1h_regime="RANGING",
        entry_15m_regime="RANGING",
        allowed_direction=SignalDirection.LONG,
        alignment_level="PARTIAL_ALIGN",
        summary="4H Mean-Rev EXP-C1 (LONG)",
    )
    return TradeSignal(
        asset="BTC",
        symbol="BTCUSDT",
        asset_class="crypto",
        direction=SignalDirection.LONG,
        score=82.0,
        confidence_label="STRONG",
        mtf_alignment=mtf,
        category_scores={"mean_rev_4h": CategoryScore("mean_rev_4h", 82.0, 1.0, ["test"])},
        entry_price=entry,
        entry_zone_low=entry,
        entry_zone_high=entry,
        stop_loss=sl,
        tp1=tp,
        tp2=tp,
        tp3=tp,
        stop_distance_pct=abs(entry - sl) / entry * 100.0,
        rr_tp1=abs(tp - entry) / abs(entry - sl),
        rr_tp2=abs(tp - entry) / abs(entry - sl),
        rr_tp3=abs(tp - entry) / abs(entry - sl),
        risk_per_trade_pct=0.75,
        max_leverage_cap=5,
        reasons=["test"],
        generated_at_utc=ref_utc,
    )


def test_step7_paper_broker_trade_through_no_gap_taker_and_100pct_single_tp_close(tmp_path):
    cfg = load_config()
    store = PaperTradingStore(tmp_path / "paper.db", initial_equity_usd=1000.0)
    broker = PaperBroker(
        store=store,
        cfg=cfg.settings.paper_trading,
        require_limit_trade_through=True,
        limit_trade_through_bps=1.0,
        allow_limit_gap_taker_fill=False,
    )
    rm = RiskManager(risk_cfg=cfg.settings.risk, safety_cfg=cfg.settings.safety, kill_switch_path=tmp_path / "NO_KS")

    t0 = 1_700_000_000_000
    step = 15 * 60 * 1000
    ref_utc = datetime.fromtimestamp(t0 / 1000.0, tz=timezone.utc)
    sig = _make_exp_c1_signal(entry=100.0, sl=96.0, tp=104.0, ref_utc=ref_utc)

    # 1. Gap-through acilis (b_open=99.5 <= lim=100.0) -> allow_limit_gap_taker_fill=False oldugu icin IPTAL edilmeli!
    broker.place_pending_limit(sig, candle_open_ms=t0, now_utc=ref_utc, bars_remaining_override=16)
    df_gap = pd.DataFrame(
        [{"open_time_ms": t0 + step, "close_time_ms": t0 + 2 * step - 1, "open": 99.5, "high": 100.5, "low": 99.0, "close": 100.0, "volume": 100.0}]
    )
    filled_gap = broker.process_pending_limits({"BTC": df_gap}, cfg.assets.assets, rm, now_utc=ref_utc)
    assert filled_gap == []
    assert "BTC" in broker.last_cancelled_gap_assets
    assert store.get_pending_limits() == []

    # 2. Tam dokunus (b_low == 100.0) -> 1 bps trade-through istendigi icin DOLMAMALI, beklemede kalmali!
    broker.place_pending_limit(sig, candle_open_ms=t0, now_utc=ref_utc, bars_remaining_override=16)
    df_touch = pd.DataFrame(
        [{"open_time_ms": t0 + step, "close_time_ms": t0 + 2 * step - 1, "open": 100.5, "high": 101.0, "low": 100.0, "close": 100.4, "volume": 100.0}]
    )
    filled_touch = broker.process_pending_limits({"BTC": df_touch}, cfg.assets.assets, rm, now_utc=ref_utc)
    assert filled_touch == []
    assert len(store.get_pending_limits()) == 1

    # 3. Gercek 1 bps gecis (b_low=99.95 < 99.99) -> Maker olarak DOLMALI!
    df_fill = pd.DataFrame(
        [{"open_time_ms": t0 + 2 * step, "close_time_ms": t0 + 3 * step - 1, "open": 100.4, "high": 100.8, "low": 99.95, "close": 100.2, "volume": 100.0}]
    )
    filled_real = broker.process_pending_limits({"BTC": df_fill}, cfg.assets.assets, rm, now_utc=ref_utc)
    assert len(filled_real) == 1
    assert filled_real[0].entered_via_limit is True
    assert filled_real[0].entry_price == 100.0

    # 4. EXP-C1 (tp1==tp2==tp3==104.0): Sonraki barda high>=104.0 olunca TEK BARDA %100 kapanmali!
    df_tp = pd.DataFrame(
        [{"open_time_ms": t0 + 3 * step, "close_time_ms": t0 + 4 * step - 1, "open": 100.2, "high": 104.5, "low": 100.1, "close": 104.2, "volume": 100.0}]
    )
    closed = broker.update_open_positions({"BTC": df_tp}, now_utc=ref_utc)
    assert len(closed) == 1
    assert store.get_open_positions() == []
    assert closed[0].net_pnl_usd > 0.0
    assert closed[0].avg_exit_price == pytest.approx(104.0, abs=1e-6)


@pytest.mark.skipif(not DB_PATH.exists(), reason="data/market_data.db mevcut degil")
def test_step7_uni_p2_real_db_one_cycle_isolated_smoke(tmp_path):
    cfg = load_config()
    cfg.settings.app.data_dir = str(tmp_path / "isolated_data")
    cfg.settings.safety.kill_switch_file = str(tmp_path / "KILL_SWITCH")
    cfg.env.telegram_chat_id = "8103842990"
    assert cfg.is_dry_run is True

    runner = PaperTradingRunner(
        config=cfg,
        project_root=Path.cwd(),
        sync_market_data=False,
        refresh_news=False,
        telegram_client=_StubTelegramClient(),
        observability_db_path=tmp_path / "obs_uni_p2_smoke.db",
        healthcheck_url="",
    )
    runner.market_storage = MarketDataStorage(db_path=DB_PATH)

    # UNI_P2 modunu izole test orneginde aktive et (YAML dosyasina dokunmadan)
    runner.swing_allowed_assets = ("ETH", "SOL")
    runner.uni_p2_paper_cfg["enabled"] = True
    runner.paper_broker.configure_limit_execution(
        require_trade_through=True,
        trade_through_bps=1.0,
        allow_gap_taker_fill=False,
    )

    btc_15m = runner.market_storage.load_ohlcv("BTCUSDT", "15m")
    latest_ms = int(btc_15m["close_time_ms"].max()) + 2000
    ref_utc = datetime.fromtimestamp(latest_ms / 1000.0, tz=timezone.utc)

    summary = runner.run_once(now_utc=ref_utc)
    assert summary is not None
    # Swing izolasyonu BTC/GOLD/BRENT'i pasif etmis, ETH ve SOL'u taramis olmali
    assert runner.paper_broker.require_limit_trade_through is True
    assert runner.paper_broker.allow_limit_gap_taker_fill is False
    report = runner.build_shadow_report_html()
    assert "Pasif Limit Telemetrisi" in report

    runner.limit_telemetry.close()
    runner.cursor_store.close()
    runner.obs_store.close()
