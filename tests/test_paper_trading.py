






# """Faz 9 Paper Trading deposu, broker yürütme ve 15m döngü orkestratörü testleri."""

# from __future__ import annotations

# from datetime import datetime, timedelta, timezone
# from pathlib import Path
# from unittest.mock import patch

# import numpy as np
# import pandas as pd
# import pytest

# from src.core.config import PaperTradingSettings, load_config
# from src.core.time_utils import utc_to_ms
# from src.execution.paper_broker import PaperBroker
# from src.execution.runner import PaperTradingRunner, compute_next_15m_run_utc
# from src.execution.store import PaperTradingStore
# from src.news.models import GeminiSentimentAssessment
# from src.news.sentiment_gemini import GeminiNewsAnalyzer
# from src.risk.limits import activate_kill_switch
# from src.risk.models import PositionPlan, RiskDecision
# from src.strategy.models import MTFAlignment, SignalDirection, TradeSignal
# from src.strategy.signal_engine import SignalEngine

# PROJECT_ROOT = Path(__file__).resolve().parents[1]


# def _make_sample_decision(
#     asset: str = "BTC",
#     symbol: str = "BTCUSDT",
#     direction: SignalDirection = SignalDirection.LONG,
#     entry: float = 60000.0,
#     stop_loss: float = 59100.0,
#     tp1: float = 61485.0,
#     tp2: float = 62385.0,
#     tp3: float = 63285.0,
#     candle_dt: datetime | None = None,
# ) -> RiskDecision:
#     c_dt = candle_dt or datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
#     gen_dt = c_dt + timedelta(minutes=15)
#     mtf = MTFAlignment(
#         1, 1, 1, 1,
#         "TREND_UP", "TREND_UP", "TREND_UP", "TREND_UP",
#         direction, "FULL_ALIGN", "Test MTF",
#     )
#     sig = TradeSignal(
#         asset=asset,
#         symbol=symbol,
#         asset_class="crypto",
#         direction=direction,
#         score=82.0,
#         confidence_label="STRONG",
#         mtf_alignment=mtf,
#         category_scores={},
#         entry_price=entry,
#         entry_zone_low=entry * 0.999,
#         entry_zone_high=entry * 1.001,
#         stop_loss=stop_loss,
#         tp1=tp1,
#         tp2=tp2,
#         tp3=tp3,
#         stop_distance_pct=1.5,
#         rr_tp1=1.65,
#         rr_tp2=2.65,
#         rr_tp3=3.65,
#         risk_per_trade_pct=1.0,
#         max_leverage_cap=5,
#         recommended_leverage=3,
#         position_size=0.011,
#         reasons=["Test gerekçe"],
#         invalidation_condition="15m kapanış stop altında geçersiz.",
#         candle_time_utc=c_dt,
#         generated_at_utc=gen_dt,
#         valid_until_utc=gen_dt + timedelta(minutes=45),
#     )
#     plan = PositionPlan(
#         quantity=0.011,
#         notional_usd=entry * 0.011,
#         margin_usd=(entry * 0.011) / 3.0,
#         planned_risk_usd=10.0,
#         actual_risk_usd=9.9,
#         actual_risk_pct=0.99,
#         leverage=3,
#         effective_account_leverage=0.66,
#         stop_distance_pct=1.5,
#         est_liquidation_price=40300.0,
#         liq_distance_pct=32.8,
#         stop_to_liq_buffer_pct=31.3,
#     )
#     return RiskDecision(approved=True, signal=sig, position_plan=plan)


# def _bars_df(start_dt: datetime, bars: list[tuple[float, float, float, float]]) -> pd.DataFrame:
#     step_ms = 15 * 60 * 1000
#     rows = []
#     for i, (o, h, l, c) in enumerate(bars):
#         dt = start_dt + timedelta(minutes=15 * i)
#         o_ms = utc_to_ms(dt)
#         rows.append(
#             {
#                 "open_time_ms": o_ms,
#                 "open_time": dt,
#                 "open": o,
#                 "high": h,
#                 "low": l,
#                 "close": c,
#                 "volume": 1000.0,
#                 "close_time_ms": o_ms + step_ms - 1,
#             }
#         )
#     return pd.DataFrame(rows)


# def test_paper_broker_persists_positions_across_restarts(tmp_path: Path) -> None:
#     """Açılan paper pozisyon ve düşülen giriş komisyonu SQLite'ta kalıcı olmalıdır."""
#     db_file = tmp_path / "paper.db"
#     cfg = PaperTradingSettings(initial_equity_usd=1000.0, taker_fee_rate=0.0005, slippage_bps=0.0)

#     store1 = PaperTradingStore(db_path=db_file, initial_equity_usd=1000.0)
#     broker1 = PaperBroker(store=store1, cfg=cfg)

#     t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
#     dec = _make_sample_decision(entry=60000.0, candle_dt=t0)
#     broker1.open_position(dec, candle_open_ms=utc_to_ms(t0), now_utc=t0 + timedelta(minutes=15))

#     store2 = PaperTradingStore(db_path=db_file, initial_equity_usd=1000.0)
#     broker2 = PaperBroker(store=store2, cfg=cfg)
#     portfolio = broker2.get_portfolio_state(now_utc=t0 + timedelta(minutes=15))

#     expected_comm = 60000.0 * 0.011 * 0.0005
#     assert len(portfolio.open_positions) == 1
#     assert portfolio.open_positions[0].asset == "BTC"
#     assert portfolio.equity_usd == pytest.approx(1000.0 - expected_comm)
#     assert portfolio.free_margin_usd < portfolio.equity_usd


# def test_paper_broker_partial_tp1_then_breakeven_stop(tmp_path: Path) -> None:
#     """TP1 vurulunca %40 kapanmalı, stop başabaşa çekilmeli ve geri dönüşte BREAKEVEN_STOP olmalıdır."""
#     db_file = tmp_path / "paper_tp.db"
#     cfg = PaperTradingSettings(
#         initial_equity_usd=1000.0,
#         tp1_close_ratio=0.40,
#         tp2_close_ratio=0.30,
#         tp3_close_ratio=0.30,
#         move_sl_to_breakeven_after_tp1=True,
#         taker_fee_rate=0.0005,
#         maker_fee_rate=0.0002,
#         slippage_bps=0.0,
#     )
#     store = PaperTradingStore(db_path=db_file, initial_equity_usd=1000.0)
#     broker = PaperBroker(store=store, cfg=cfg)

#     t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
#     dec = _make_sample_decision(
#         entry=100.0, stop_loss=98.0, tp1=103.0, tp2=105.0, tp3=107.0, candle_dt=t0
#     )
#     broker.open_position(dec, candle_open_ms=utc_to_ms(t0), now_utc=t0 + timedelta(minutes=15))

#     df_15m = _bars_df(
#         t0,
#         [
#             (100.0, 100.2, 99.8, 100.0),
#             (100.0, 103.5, 99.8, 103.0),
#             (102.5, 102.6, 99.5, 99.6),
#         ],
#     )

#     closed = broker.update_open_positions({"BTC": df_15m}, now_utc=t0 + timedelta(minutes=45))
#     assert len(closed) == 1
#     assert closed[0].exit_reason == "BREAKEVEN_STOP"
#     assert closed[0].net_pnl_usd > 0.0
#     assert len(store.get_open_positions()) == 0


# def test_next_15m_schedule_calculation() -> None:
#     """15 dakikalık mum kapanış zamanlayıcısının bir sonraki çeyrek saati doğru bulduğunu test eder."""
#     dt = datetime(2026, 12, 2, 14, 17, 20, tzinfo=timezone.utc)
#     nxt = compute_next_15m_run_utc(dt, buffer_seconds=3)
#     assert nxt == datetime(2026, 12, 2, 14, 30, 3, tzinfo=timezone.utc)


# def test_runner_executes_cycle_notifies_once_and_respects_kill_switch(tmp_path: Path) -> None:
#     """Runner onaylı sinyalde paper pozisyon açmalı, 1 kez sinyal + 1 kez günlük özet atmalı ve tekrarlamamalıdır."""
#     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
#     cfg.settings.app.data_dir = str(tmp_path / "data")
#     cfg.settings.safety.kill_switch_file = str(tmp_path / "data" / "KILL_SWITCH")
#     cfg.env.telegram_chat_id = "999888777"

#     sent_messages: list[str] = []

#     class DummyTelegram:
#         is_configured = True

#         def send_message(self, text: str, chat_id: str | None = None, **kwargs) -> int:
#             sent_messages.append(text)
#             return len(sent_messages)

#         def get_updates(self, offset=None, timeout_seconds=1):
#             return []

#     runner = PaperTradingRunner(
#         config=cfg,
#         project_root=tmp_path,
#         sync_market_data=False,
#         refresh_news=False,
#         telegram_client=DummyTelegram(),  # type: ignore[arg-type]
#     )

#     start_15m = datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc)
#     idx = np.arange(220, dtype=float)
#     closes = 60000.0 + idx * 10.0
#     open_ms = [utc_to_ms(start_15m + timedelta(minutes=15 * int(i))) for i in idx]
#     df_15m = pd.DataFrame(
#         {
#             "open_time_ms": open_ms,
#             "open_time": [start_15m + timedelta(minutes=15 * int(i)) for i in idx],
#             "open": closes - 5.0,
#             "high": closes + 20.0,
#             "low": closes - 20.0,
#             "close": closes,
#             "volume": np.full(220, 500.0),
#             "close_time_ms": [m + 15 * 60 * 1000 - 1 for m in open_ms],
#         }
#     )

#     prior = start_15m - timedelta(days=5)
#     for tf, step_m in (("15m", 15), ("1h", 60), ("4h", 240), ("1d", 1440)):
#         df_tf = df_15m if tf == "15m" else _bars_df(prior, [(60000.0, 61000.0, 59500.0, 60800.0)])
#         if tf != "15m":
#             df_tf["close_time_ms"] = df_tf["open_time_ms"] + step_m * 60 * 1000 - 1
#         runner.market_storage.upsert_ohlcv("BTCUSDT", tf, df_tf)

#     last_candle_dt = start_15m + timedelta(minutes=15 * 219)
#     forced_dec = _make_sample_decision(
#         asset="BTC",
#         symbol="BTCUSDT",
#         direction=SignalDirection.LONG,
#         entry=float(closes[-1]),
#         stop_loss=float(closes[-1]) - 600.0,
#         tp1=float(closes[-1]) + 1000.0,
#         tp2=float(closes[-1]) + 1600.0,
#         tp3=float(closes[-1]) + 2200.0,
#         candle_dt=last_candle_dt,
#     )

#     neutral_gemini = GeminiSentimentAssessment(
#         asset="BTC",
#         sentiment="NEUTRAL",
#         confidence=0.5,
#         veto_trade=False,
#         veto_reason="",
#         summary_tr="Piyasa sakin.",
#         analyzed_headlines_count=1,
#         evaluated_at_utc=last_candle_dt + timedelta(minutes=15),
#     )

#     with (
#         patch.object(SignalEngine, "evaluate_snapshot", return_value=forced_dec.signal),
#         patch.object(GeminiNewsAnalyzer, "analyze_asset_news", return_value=neutral_gemini),
#     ):
#         # 1. Tur: 1 günlük özet + 1 BTC LONG sinyal kartı = toplam 2 mesaj gitmeli
#         sum1 = runner.run_once(now_utc=last_candle_dt + timedelta(minutes=15, seconds=5))
#         assert sum1.opened_positions_count == 1
#         assert sum1.signals_sent_count == 1
#         assert sum1.daily_summary_sent is True
#         assert len(sent_messages) == 2
#         assert any("LONG SİNYALİ" in m for m in sent_messages)
#         assert any("Günlük Sistem" in m for m in sent_messages)
#         assert len(runner.paper_store.get_open_positions()) == 1

#         # 2. Tur (aynı mum ve aynı gün): Ne sinyal ne günlük özet tekrarlanmalı
#         sum2 = runner.run_once(now_utc=last_candle_dt + timedelta(minutes=16))
#         assert sum2.opened_positions_count == 0
#         assert sum2.signals_sent_count == 0
#         assert sum2.daily_summary_sent is False
#         assert len(sent_messages) == 2

#     # 3. Kill switch aktifken run_once anında güvenli biçimde yeni taramayı durdurmalı
#     activate_kill_switch(runner.kill_switch_path, reason="Test kill")
#     sum3 = runner.run_once(now_utc=last_candle_dt + timedelta(minutes=31))
#     assert sum3.kill_switch_active is True
#     assert sum3.opened_positions_count == 0














"""Faz 9 + H1b Paper Trading deposu, limit yürütme, TP2 kâr kilidi ve 15m döngü testleri."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from src.core.config import PaperTradingSettings, load_config
from src.core.time_utils import utc_to_ms
from src.execution.paper_broker import PaperBroker
from src.execution.runner import PaperTradingRunner, compute_next_15m_run_utc
from src.execution.store import PaperTradingStore
from src.news.models import GeminiSentimentAssessment
from src.news.sentiment_gemini import GeminiNewsAnalyzer
from src.risk.limits import activate_kill_switch
from src.risk.manager import RiskManager
from src.risk.models import PositionPlan, RiskDecision
from src.strategy.models import MTFAlignment, SignalDirection, TradeSignal
from src.strategy.signal_engine import SignalEngine

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_sample_decision(
    asset: str = "BTC",
    symbol: str = "BTCUSDT",
    direction: SignalDirection = SignalDirection.LONG,
    entry: float = 60000.0,
    stop_loss: float = 59100.0,
    tp1: float = 61485.0,
    tp2: float = 62385.0,
    tp3: float = 63285.0,
    candle_dt: datetime | None = None,
    entry_zone_low: float | None = None,
    entry_zone_high: float | None = None,
) -> RiskDecision:
    c_dt = candle_dt or datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    gen_dt = c_dt + timedelta(minutes=15)
    mtf = MTFAlignment(
        1, 1, 1, 1,
        "TREND_UP", "TREND_UP", "TREND_UP", "TREND_UP",
        direction, "FULL_ALIGN", "Test MTF",
    )
    sig = TradeSignal(
        asset=asset,
        symbol=symbol,
        asset_class="crypto",
        direction=direction,
        score=82.0,
        confidence_label="STRONG",
        mtf_alignment=mtf,
        category_scores={},
        entry_price=entry,
        entry_zone_low=entry * 0.999 if entry_zone_low is None else entry_zone_low,
        entry_zone_high=entry * 1.001 if entry_zone_high is None else entry_zone_high,
        stop_loss=stop_loss,
        tp1=tp1,
        tp2=tp2,
        tp3=tp3,
        stop_distance_pct=1.5,
        rr_tp1=1.65,
        rr_tp2=2.65,
        rr_tp3=3.65,
        risk_per_trade_pct=1.0,
        max_leverage_cap=5,
        recommended_leverage=3,
        position_size=0.011,
        reasons=["Test gerekçe"],
        invalidation_condition="15m kapanış stop altında geçersiz.",
        candle_time_utc=c_dt,
        generated_at_utc=gen_dt,
        valid_until_utc=gen_dt + timedelta(minutes=60),
    )
    plan = PositionPlan(
        quantity=0.011,
        notional_usd=entry * 0.011,
        margin_usd=(entry * 0.011) / 3.0,
        planned_risk_usd=10.0,
        actual_risk_usd=9.9,
        actual_risk_pct=0.99,
        leverage=3,
        effective_account_leverage=0.66,
        stop_distance_pct=1.5,
        est_liquidation_price=40300.0,
        liq_distance_pct=32.8,
        stop_to_liq_buffer_pct=31.3,
    )
    return RiskDecision(approved=True, signal=sig, position_plan=plan)


def _bars_df(start_dt: datetime, bars: list[tuple[float, float, float, float]]) -> pd.DataFrame:
    step_ms = 15 * 60 * 1000
    rows = []
    for i, (o, h, l, c) in enumerate(bars):
        dt = start_dt + timedelta(minutes=15 * i)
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
                "close_time_ms": o_ms + step_ms - 1,
            }
        )
    return pd.DataFrame(rows)


def test_paper_broker_persists_positions_across_restarts(tmp_path: Path) -> None:
    """Açılan paper pozisyon ve düşülen giriş komisyonu SQLite'ta kalıcı olmalıdır."""
    db_file = tmp_path / "paper.db"
    cfg = PaperTradingSettings(initial_equity_usd=1000.0, taker_fee_rate=0.0005, slippage_bps=0.0)

    store1 = PaperTradingStore(db_path=db_file, initial_equity_usd=1000.0)
    broker1 = PaperBroker(store=store1, cfg=cfg)

    t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    dec = _make_sample_decision(entry=60000.0, candle_dt=t0)
    broker1.open_position(dec, candle_open_ms=utc_to_ms(t0), now_utc=t0 + timedelta(minutes=15))

    store2 = PaperTradingStore(db_path=db_file, initial_equity_usd=1000.0)
    broker2 = PaperBroker(store=store2, cfg=cfg)
    portfolio = broker2.get_portfolio_state(now_utc=t0 + timedelta(minutes=15))

    expected_comm = 60000.0 * 0.011 * 0.0005
    assert len(portfolio.open_positions) == 1
    assert portfolio.open_positions[0].asset == "BTC"
    assert portfolio.equity_usd == pytest.approx(1000.0 - expected_comm)
    assert portfolio.free_margin_usd < portfolio.equity_usd


def test_paper_broker_partial_tp1_then_breakeven_stop(tmp_path: Path) -> None:
    """TP1 vurulunca %40 kapanmalı, stop başabaşa çekilmeli ve geri dönüşte BREAKEVEN_STOP olmalıdır."""
    db_file = tmp_path / "paper_tp.db"
    cfg = PaperTradingSettings(
        initial_equity_usd=1000.0,
        tp1_close_ratio=0.40,
        tp2_close_ratio=0.30,
        tp3_close_ratio=0.30,
        move_sl_to_breakeven_after_tp1=True,
        taker_fee_rate=0.0005,
        maker_fee_rate=0.0002,
        slippage_bps=0.0,
    )
    store = PaperTradingStore(db_path=db_file, initial_equity_usd=1000.0)
    broker = PaperBroker(store=store, cfg=cfg)

    t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    dec = _make_sample_decision(
        entry=100.0, stop_loss=98.0, tp1=103.0, tp2=105.0, tp3=107.0, candle_dt=t0
    )
    broker.open_position(dec, candle_open_ms=utc_to_ms(t0), now_utc=t0 + timedelta(minutes=15))

    df_15m = _bars_df(
        t0,
        [
            (100.0, 100.2, 99.8, 100.0),
            (100.0, 103.5, 99.8, 103.0),
            (102.5, 102.6, 99.5, 99.6),
        ],
    )

    closed = broker.update_open_positions({"BTC": df_15m}, now_utc=t0 + timedelta(minutes=45))
    assert len(closed) == 1
    assert closed[0].exit_reason == "BREAKEVEN_STOP"
    assert closed[0].net_pnl_usd > 0.0
    assert len(store.get_open_positions()) == 0


def test_paper_broker_limit_order_persists_fills_as_maker_and_locks_tp2_profit(tmp_path: Path) -> None:
    """H1b: Limit emri restart sonrası kalıcı olmalı, Maker (0 slippage) dolmalı ve TP2 sonrası TP1'de kâr kilitlemelidir."""
    app_cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    db_file = tmp_path / "paper_h1b.db"
    pt_cfg = PaperTradingSettings(
        initial_equity_usd=1000.0,
        entry_order_type="limit",
        limit_expiry_bars_15m=4,
        move_sl_to_breakeven_after_tp1=True,
        move_sl_to_tp1_after_tp2=True,
        maker_fee_rate=0.0002,
        taker_fee_rate=0.0005,
        slippage_bps=3.0,
    )

    t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    dec = _make_sample_decision(
        entry=100.0,
        entry_zone_low=99.5,
        entry_zone_high=100.5,
        stop_loss=98.0,
        tp1=102.4,
        tp2=103.9,
        tp3=105.7,
        candle_dt=t0,
    )

    store1 = PaperTradingStore(db_path=db_file, initial_equity_usd=1000.0)
    broker1 = PaperBroker(store=store1, cfg=pt_cfg)
    broker1.place_pending_limit(dec.signal, candle_open_ms=utc_to_ms(t0), now_utc=t0 + timedelta(minutes=15))

    # Restart simülasyonu: yeni store + broker ile devam et
    store2 = PaperTradingStore(db_path=db_file, initial_equity_usd=1000.0)
    broker2 = PaperBroker(store=store2, cfg=pt_cfg)
    assert len(store2.get_pending_limits()) == 1

    risk_mgr = RiskManager(
        risk_cfg=app_cfg.settings.risk,
        safety_cfg=app_cfg.settings.safety,
        kill_switch_path=tmp_path / "NO_KILL",
    )

    # Bar 1: geri çekilme (open=100.1 > 99.5, low=99.4 <= 99.5) -> Maker dolum (99.50, 0 slippage), aynı mumda TP sayılmaz
    df_step1 = _bars_df(
        t0,
        [
            (100.0, 100.2, 99.8, 100.0),
            (100.1, 103.0, 99.4, 100.3),  # High=103 > TP1 olsa bile dolum mumunda TP sayılmamalı!
        ],
    )
    filled = broker2.process_pending_limits(
        latest_15m_by_asset={"BTC": df_step1},
        asset_profiles=app_cfg.assets.assets,
        risk_manager=risk_mgr,
        now_utc=t0 + timedelta(minutes=30),
    )
    assert len(filled) == 1
    assert filled[0].entry_price == pytest.approx(99.5)
    assert filled[0].total_slippage_usd == pytest.approx(0.0)
    assert filled[0].entered_via_limit is True
    assert len(store2.get_pending_limits()) == 0

    closed_step1 = broker2.update_open_positions({"BTC": df_step1}, now_utc=t0 + timedelta(minutes=30))
    assert len(closed_step1) == 0
    open_pos = store2.get_open_positions()[0]
    assert open_pos.tp1_hit is False  # Dolum mumunda TP sayılmadı

    # Bar 2: TP1 (102.4) ve TP2 (103.9) vurulur -> SL artık TP1 (102.4) olur
    # Bar 3: Fiyat 102.0'ye iner -> PROFIT_LOCK_STOP ile kârlı kapanış
    df_step2 = _bars_df(
        t0,
        [
            (100.0, 100.2, 99.8, 100.0),
            (100.1, 103.0, 99.4, 100.3),
            (100.3, 104.2, 100.2, 104.0),
            (103.8, 103.9, 102.0, 102.1),
        ],
    )
    closed_step2 = broker2.update_open_positions({"BTC": df_step2}, now_utc=t0 + timedelta(minutes=60))
    assert len(closed_step2) == 1
    assert closed_step2[0].exit_reason == "PROFIT_LOCK_STOP"
    assert closed_step2[0].net_pnl_usd > 0.0
    assert len(store2.get_open_positions()) == 0


def test_paper_broker_limit_order_expires_after_limit_bars_without_fill(tmp_path: Path) -> None:
    """Fiyat 4 mum boyunca geri çekilmezse bekleyen limit emri otomatik iptal edilmelidir."""
    app_cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    pt_cfg = PaperTradingSettings(entry_order_type="limit", limit_expiry_bars_15m=2)
    store = PaperTradingStore(db_path=tmp_path / "exp.db", initial_equity_usd=1000.0)
    broker = PaperBroker(store=store, cfg=pt_cfg)
    risk_mgr = RiskManager(app_cfg.settings.risk, app_cfg.settings.safety, tmp_path / "NO_KILL")

    t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    dec = _make_sample_decision(
        entry=100.0, entry_zone_low=99.0, stop_loss=98.0, tp1=103.5, tp2=105.0, tp3=107.0, candle_dt=t0
    )
    broker.place_pending_limit(dec.signal, candle_open_ms=utc_to_ms(t0), now_utc=t0 + timedelta(minutes=15))

    # 2 mum boyunca fiyat 99.0'a hiç inmiyor ve TP1'i (103.5) geçmiyor
    df_15m = _bars_df(
        t0,
        [
            (100.0, 100.2, 99.8, 100.0),
            (100.5, 101.2, 100.1, 101.0),
            (101.0, 102.0, 100.8, 101.5),
        ],
    )
    filled = broker.process_pending_limits(
        {"BTC": df_15m}, app_cfg.assets.assets, risk_mgr, now_utc=t0 + timedelta(minutes=45)
    )
    assert len(filled) == 0
    assert len(store.get_pending_limits()) == 0
    assert len(store.get_open_positions()) == 0


def test_paper_broker_limit_gap_through_fills_conservatively_as_taker(tmp_path: Path) -> None:
    """Açılış doğrudan limit fiyatının altına boşlukla girerse muhafazakâr Taker + slippage uygulanmalıdır."""
    app_cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    pt_cfg = PaperTradingSettings(
        entry_order_type="limit",
        limit_expiry_bars_15m=4,
        maker_fee_rate=0.0002,
        taker_fee_rate=0.0005,
        slippage_bps=5.0,
    )
    store = PaperTradingStore(db_path=tmp_path / "gap.db", initial_equity_usd=1000.0)
    broker = PaperBroker(store=store, cfg=pt_cfg)
    risk_mgr = RiskManager(app_cfg.settings.risk, app_cfg.settings.safety, tmp_path / "NO_KILL")

    t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    dec = _make_sample_decision(
        entry=100.0, entry_zone_low=99.5, stop_loss=98.0, tp1=103.5, tp2=105.0, tp3=107.0, candle_dt=t0
    )
    broker.place_pending_limit(dec.signal, candle_open_ms=utc_to_ms(t0), now_utc=t0 + timedelta(minutes=15))

    # Bar 1 open=99.2 <= 99.5 (boşlukla aşağı açıldı) -> Taker + 5 bps slippage (99.2 * 1.0005)
    df_15m = _bars_df(
        t0,
        [
            (100.0, 100.2, 99.8, 100.0),
            (99.2, 99.8, 99.0, 99.6),
        ],
    )
    filled = broker.process_pending_limits(
        {"BTC": df_15m}, app_cfg.assets.assets, risk_mgr, now_utc=t0 + timedelta(minutes=30)
    )
    assert len(filled) == 1
    assert filled[0].entered_via_limit is False
    assert filled[0].entry_price == pytest.approx(99.2 * 1.0005)
    assert filled[0].total_slippage_usd > 0.0


def test_next_15m_schedule_calculation() -> None:
    """15 dakikalık mum kapanış zamanlayıcısının bir sonraki çeyrek saati doğru bulduğunu test eder."""
    dt = datetime(2026, 12, 2, 14, 17, 20, tzinfo=timezone.utc)
    nxt = compute_next_15m_run_utc(dt, buffer_seconds=3)
    assert nxt == datetime(2026, 12, 2, 14, 30, 3, tzinfo=timezone.utc)


def test_runner_executes_cycle_notifies_once_and_respects_kill_switch(tmp_path: Path) -> None:
    """Market modunda Runner onaylı sinyalde anında paper pozisyon açmalı, 1 kez bildirip tekrarlamamalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    cfg.settings.app.data_dir = str(tmp_path / "data")
    cfg.settings.safety.kill_switch_file = str(tmp_path / "data" / "KILL_SWITCH")
    cfg.settings.paper_trading.entry_order_type = "market"
    cfg.env.telegram_chat_id = "999888777"

    sent_messages: list[str] = []

    class DummyTelegram:
        is_configured = True

        def send_message(self, text: str, chat_id: str | None = None, **kwargs) -> int:
            sent_messages.append(text)
            return len(sent_messages)

        def get_updates(self, offset=None, timeout_seconds=1):
            return []

    runner = PaperTradingRunner(
        config=cfg,
        project_root=tmp_path,
        sync_market_data=False,
        refresh_news=False,
        telegram_client=DummyTelegram(),  # type: ignore[arg-type]
    )

    start_15m = datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc)
    idx = np.arange(220, dtype=float)
    closes = 60000.0 + idx * 10.0
    open_ms = [utc_to_ms(start_15m + timedelta(minutes=15 * int(i))) for i in idx]
    df_15m = pd.DataFrame(
        {
            "open_time_ms": open_ms,
            "open_time": [start_15m + timedelta(minutes=15 * int(i)) for i in idx],
            "open": closes - 5.0,
            "high": closes + 20.0,
            "low": closes - 20.0,
            "close": closes,
            "volume": np.full(220, 500.0),
            "close_time_ms": [m + 15 * 60 * 1000 - 1 for m in open_ms],
        }
    )

    prior = start_15m - timedelta(days=5)
    for tf, step_m in (("15m", 15), ("1h", 60), ("4h", 240), ("1d", 1440)):
        df_tf = df_15m if tf == "15m" else _bars_df(prior, [(60000.0, 61000.0, 59500.0, 60800.0)])
        if tf != "15m":
            df_tf["close_time_ms"] = df_tf["open_time_ms"] + step_m * 60 * 1000 - 1
        runner.market_storage.upsert_ohlcv("BTCUSDT", tf, df_tf)

    last_candle_dt = start_15m + timedelta(minutes=15 * 219)
    forced_dec = _make_sample_decision(
        asset="BTC",
        symbol="BTCUSDT",
        direction=SignalDirection.LONG,
        entry=float(closes[-1]),
        stop_loss=float(closes[-1]) - 600.0,
        tp1=float(closes[-1]) + 1000.0,
        tp2=float(closes[-1]) + 1600.0,
        tp3=float(closes[-1]) + 2200.0,
        candle_dt=last_candle_dt,
    )

    neutral_gemini = GeminiSentimentAssessment(
        asset="BTC",
        sentiment="NEUTRAL",
        confidence=0.5,
        veto_trade=False,
        veto_reason="",
        summary_tr="Piyasa sakin.",
        analyzed_headlines_count=1,
        evaluated_at_utc=last_candle_dt + timedelta(minutes=15),
    )

    with (
        patch.object(SignalEngine, "evaluate_snapshot", return_value=forced_dec.signal),
        patch.object(GeminiNewsAnalyzer, "analyze_asset_news", return_value=neutral_gemini),
    ):
        sum1 = runner.run_once(now_utc=last_candle_dt + timedelta(minutes=15, seconds=5))
        assert sum1.opened_positions_count == 1
        assert sum1.signals_sent_count == 1
        assert sum1.daily_summary_sent is True
        assert len(sent_messages) == 3  # Gunluk Ozet + Gunluk Nabiz Karti + Sinyal
        assert any("LONG SİNYALİ" in m for m in sent_messages)
        assert any("Günlük Sistem" in m for m in sent_messages)
        assert len(runner.paper_store.get_open_positions()) == 1

        sum2 = runner.run_once(now_utc=last_candle_dt + timedelta(minutes=16))
        assert sum2.opened_positions_count == 0
        assert sum2.signals_sent_count == 0
        assert sum2.daily_summary_sent is False
        assert len(sent_messages) == 3  # Gunluk Ozet + Gunluk Nabiz Karti + Sinyal

    activate_kill_switch(runner.kill_switch_path, reason="Test kill")
    sum3 = runner.run_once(now_utc=last_candle_dt + timedelta(minutes=31))
    assert sum3.kill_switch_active is True
    assert sum3.opened_positions_count == 0


def test_runner_h1b_limit_mode_queues_then_fills_on_next_bar_pullback(tmp_path: Path) -> None:
    """Varsayılan H1b limit modunda Runner 1. turda limit koymalı, 2. turda geri çekilmede Maker doldurmalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    cfg.settings.app.data_dir = str(tmp_path / "data")
    cfg.settings.safety.kill_switch_file = str(tmp_path / "data" / "KILL_SWITCH")
    cfg.env.telegram_chat_id = "999888777"
    assert cfg.settings.paper_trading.entry_order_type == "limit"

    sent_messages: list[str] = []

    class DummyTelegram:
        is_configured = True

        def send_message(self, text: str, chat_id: str | None = None, **kwargs) -> int:
            sent_messages.append(text)
            return len(sent_messages)

        def get_updates(self, offset=None, timeout_seconds=1):
            return []

    runner = PaperTradingRunner(
        config=cfg,
        project_root=tmp_path,
        sync_market_data=False,
        refresh_news=False,
        telegram_client=DummyTelegram(),  # type: ignore[arg-type]
    )

    start_15m = datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc)
    idx = np.arange(220, dtype=float)
    closes = 60000.0 + idx * 10.0
    open_ms = [utc_to_ms(start_15m + timedelta(minutes=15 * int(i))) for i in idx]
    df_15m = pd.DataFrame(
        {
            "open_time_ms": open_ms,
            "open_time": [start_15m + timedelta(minutes=15 * int(i)) for i in idx],
            "open": closes - 5.0,
            "high": closes + 20.0,
            "low": closes - 20.0,
            "close": closes,
            "volume": np.full(220, 500.0),
            "close_time_ms": [m + 15 * 60 * 1000 - 1 for m in open_ms],
        }
    )
    prior = start_15m - timedelta(days=5)
    for tf, step_m in (("15m", 15), ("1h", 60), ("4h", 240), ("1d", 1440)):
        df_tf = df_15m if tf == "15m" else _bars_df(prior, [(60000.0, 61000.0, 59500.0, 60800.0)])
        if tf != "15m":
            df_tf["close_time_ms"] = df_tf["open_time_ms"] + step_m * 60 * 1000 - 1
        runner.market_storage.upsert_ohlcv("BTCUSDT", tf, df_tf)

    last_dt = start_15m + timedelta(minutes=15 * 219)
    last_px = float(closes[-1])
    lim_px = last_px - 30.0
    forced_dec = _make_sample_decision(
        asset="BTC",
        symbol="BTCUSDT",
        direction=SignalDirection.LONG,
        entry=last_px,
        entry_zone_low=lim_px,
        entry_zone_high=last_px + 30.0,
        stop_loss=last_px - 600.0,
        tp1=last_px + 1000.0,
        tp2=last_px + 1600.0,
        tp3=last_px + 2200.0,
        candle_dt=last_dt,
    )
    no_trade_sig = TradeSignal(
        asset="BTC", symbol="BTCUSDT", asset_class="crypto", direction=SignalDirection.NO_TRADE,
        score=0.0, confidence_label="NONE", mtf_alignment=forced_dec.signal.mtf_alignment, category_scores={},
        entry_price=None, entry_zone_low=None, entry_zone_high=None, stop_loss=None,
        tp1=None, tp2=None, tp3=None, stop_distance_pct=None, rr_tp1=None, rr_tp2=None, rr_tp3=None,
        risk_per_trade_pct=1.0, max_leverage_cap=5, recommended_leverage=None, position_size=None,
    )
    neutral_gemini = GeminiSentimentAssessment(
        asset="BTC", sentiment="NEUTRAL", confidence=0.5, veto_trade=False, veto_reason="",
        summary_tr="Sakin.", analyzed_headlines_count=1, evaluated_at_utc=last_dt + timedelta(minutes=15),
    )

    # 1. Tur: Bekleyen limit emri konur (henüz açık pozisyon yok)
    with (
        patch.object(SignalEngine, "evaluate_snapshot", return_value=forced_dec.signal),
        patch.object(GeminiNewsAnalyzer, "analyze_asset_news", return_value=neutral_gemini),
    ):
        s1 = runner.run_once(now_utc=last_dt + timedelta(minutes=15, seconds=5))
        assert s1.pending_limits_placed_count == 1
        assert s1.opened_positions_count == 0
        assert len(runner.paper_store.get_pending_limits()) == 1
        assert len(runner.paper_store.get_open_positions()) == 0

    # 2. Tur: Yeni 15m mumu lim_px seviyesine geri çekilir -> Maker dolum + Telegram dolum bildirimi
    next_dt = last_dt + timedelta(minutes=15)
    next_ms = utc_to_ms(next_dt)
    pullback_bar = pd.DataFrame(
        [
            {
                "open_time_ms": next_ms,
                "open_time": next_dt,
                "open": last_px,
                "high": last_px + 10.0,
                "low": lim_px - 5.0,
                "close": last_px + 5.0,
                "volume": 600.0,
                "close_time_ms": next_ms + 15 * 60 * 1000 - 1,
            }
        ]
    )
    runner.market_storage.upsert_ohlcv("BTCUSDT", "15m", pullback_bar)

    with (
        patch.object(SignalEngine, "evaluate_snapshot", return_value=no_trade_sig),
        patch.object(GeminiNewsAnalyzer, "analyze_asset_news", return_value=neutral_gemini),
    ):
        s2 = runner.run_once(now_utc=next_dt + timedelta(minutes=15, seconds=5))
        assert s2.opened_positions_count == 1
        assert len(runner.paper_store.get_pending_limits()) == 0
        open_pos = runner.paper_store.get_open_positions()
        assert len(open_pos) == 1
        assert open_pos[0].entry_price == pytest.approx(lim_px)
        assert any("LİMİT EMİR DOLDU" in m for m in sent_messages)