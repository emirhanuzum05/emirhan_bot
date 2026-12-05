"""Faz 6 Backtest Motoru, maliyet modeli, metrikler ve walk-forward birim testleri."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from src.backtest.costs import (
    CostModelConfig,
    apply_slippage,
    calculate_commission,
    calculate_funding_cost,
    funding_timestamps_crossed,
)
from src.backtest.engine import (
    BacktestConfig,
    BacktestEngine,
    BacktestResult,
    CompletedTrade,
    EquityPoint,
)
from src.backtest.metrics import compute_performance_metrics
from src.backtest.report import (
    export_trades_csv,
    format_backtest_report,
    save_equity_curve_chart,
)
from src.backtest.walk_forward import run_walk_forward_validation
from src.core.config import load_config
from src.core.time_utils import ms_to_utc, utc_to_ms
from src.strategy.models import MTFAlignment, SignalDirection, TradeSignal
from src.strategy.signal_engine import SignalEngine

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_minimal_frame(
    start_dt: datetime,
    bars: list[tuple[float, float, float, float]],
    step_minutes: int = 15,
) -> pd.DataFrame:
    """Test senaryoları için açıkça kontrol edilen OHLC barlarından DataFrame üretir."""
    step_ms = step_minutes * 60 * 1000
    rows = []
    for i, (o, h, l, c) in enumerate(bars):
        dt = start_dt + timedelta(minutes=step_minutes * i)
        o_ms = utc_to_ms(dt)
        rows.append(
            {
                "open_time_ms": o_ms,
                "close_time_ms": o_ms + step_ms - 1,
                "open_time": dt,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": 1000.0,
            }
        )
    return pd.DataFrame(rows)


def _make_forced_signal(
    asset: str,
    symbol: str,
    direction: SignalDirection,
    entry: float,
    stop_loss: float,
    tp1: float,
    tp2: float,
    tp3: float,
    candle_open_ms: int,
    score: float = 80.0,
) -> TradeSignal:
    """Backtest yürütme mekaniğini izole test etmek için kesin sinyal nesnesi üretir."""
    gen_dt = ms_to_utc(candle_open_ms + 15 * 60 * 1000)
    mtf = MTFAlignment(
        macro_1d_bias=1 if direction == SignalDirection.LONG else -1,
        macro_4h_bias=1 if direction == SignalDirection.LONG else -1,
        setup_1h_bias=1 if direction == SignalDirection.LONG else -1,
        entry_15m_bias=1 if direction == SignalDirection.LONG else -1,
        macro_1d_regime="TREND_UP",
        macro_4h_regime="TREND_UP",
        setup_1h_regime="TREND_UP",
        entry_15m_regime="TREND_UP",
        allowed_direction=direction,
        alignment_level="FULL_ALIGN",
        summary="Test sinyali",
    )
    stop_pct = abs(entry - stop_loss) / entry * 100.0
    rr1 = abs(tp1 - entry) / abs(entry - stop_loss)
    return TradeSignal(
        asset=asset,
        symbol=symbol,
        asset_class="crypto",
        direction=direction,
        score=score,
        confidence_label="STRONG",
        mtf_alignment=mtf,
        category_scores={},
        entry_price=entry,
        entry_zone_low=entry * 0.999,
        entry_zone_high=entry * 1.001,
        stop_loss=stop_loss,
        tp1=tp1,
        tp2=tp2,
        tp3=tp3,
        stop_distance_pct=stop_pct,
        rr_tp1=rr1,
        rr_tp2=2.5,
        rr_tp3=3.5,
        risk_per_trade_pct=1.0,
        max_leverage_cap=5,
        candle_time_utc=ms_to_utc(candle_open_ms),
        generated_at_utc=gen_dt,
        valid_until_utc=gen_dt + timedelta(minutes=45),
    )


def _no_trade_signal(asset: str, symbol: str, candle_open_ms: int) -> TradeSignal:
    gen_dt = ms_to_utc(candle_open_ms + 15 * 60 * 1000)
    mtf = MTFAlignment(
        0, 0, 0, 0,
        "RANGING", "RANGING", "RANGING", "RANGING",
        SignalDirection.NO_TRADE, "NEUTRAL", "Nötr",
    )
    return TradeSignal(
        asset=asset,
        symbol=symbol,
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
        candle_time_utc=ms_to_utc(candle_open_ms),
        generated_at_utc=gen_dt,
        valid_until_utc=gen_dt,
    )


def test_cost_model_slippage_fees_and_funding_boundaries() -> None:
    """Slippage yönünü, komisyon hesabını ve 8 saatlik UTC funding geçişlerini doğrular."""
    assert apply_slippage(100.0, SignalDirection.LONG, is_entry=True, slippage_bps=10.0) == pytest.approx(100.10)
    assert apply_slippage(100.0, SignalDirection.LONG, is_entry=False, slippage_bps=10.0) == pytest.approx(99.90)
    assert apply_slippage(100.0, SignalDirection.SHORT, is_entry=True, slippage_bps=10.0) == pytest.approx(99.90)
    assert apply_slippage(100.0, SignalDirection.SHORT, is_entry=False, slippage_bps=10.0) == pytest.approx(100.10)

    assert calculate_commission(1000.0, 0.0005) == pytest.approx(0.50)

    # Pozitif funding: LONG öder (+), SHORT alır (-)
    assert calculate_funding_cost(1000.0, SignalDirection.LONG, 0.0001) == pytest.approx(0.10)
    assert calculate_funding_cost(1000.0, SignalDirection.SHORT, 0.0001) == pytest.approx(-0.10)

    # 07:45 UTC -> 08:00 UTC geçişinde tam 1 funding sınırı (08:00) yakalanmalı
    t_prev = utc_to_ms(datetime(2026, 12, 1, 7, 45, tzinfo=timezone.utc))
    t_curr = utc_to_ms(datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc))
    crossed = funding_timestamps_crossed(t_prev, t_curr)
    assert crossed == [t_curr]


def test_next_bar_open_execution_and_conservative_sl_priority() -> None:
    """Sinyal bar t'de üretilip t+1 açılışında girmeli; aynı mumda hem SL hem TP görülürse SL kazanmalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    start = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)

    # Bar 0 (warmup): 100
    # Bar 1: sinyal üretilir (close=100, SL=98, TP1=104.5 -> gap+slippage sonrası R:R ~1.55 >= 1.50)
    # Bar 2: giriş open=100.5 -> aynı mumda low=97.0 (SL!) VE high=105.0 (TP1!) -> MUHAFAZAKÂR SL VURMALI
    bars_15m = [
        (100.0, 100.5, 99.5, 100.0),
        (100.0, 100.5, 99.5, 100.0),
        (100.5, 105.0, 97.0, 104.0),
        (104.0, 105.0, 103.0, 104.5),
    ]
    df_15m = _make_minimal_frame(start, bars_15m, step_minutes=15)
    prior = start - timedelta(days=2)
    frames = {
        "BTC": {
            "1d": _make_minimal_frame(prior, [(100.0, 101.0, 99.0, 100.0)], step_minutes=1440),
            "4h": _make_minimal_frame(prior, [(100.0, 101.0, 99.0, 100.0)], step_minutes=240),
            "1h": _make_minimal_frame(prior, [(100.0, 101.0, 99.0, 100.0)], step_minutes=60),
            "15m": df_15m,
        }
    }

    target_signal_open_ms = int(df_15m["open_time_ms"].iloc[1])

    def fake_eval(self, asset, profile, row_1d, row_4h, row_1h, row_15m, **kwargs):
        o_ms = int(row_15m["open_time_ms"])
        if o_ms == target_signal_open_ms:
            return _make_forced_signal(
                "BTC", "BTCUSDT", SignalDirection.LONG,
                entry=100.0, stop_loss=98.0, tp1=104.5, tp2=107.0, tp3=109.5,
                candle_open_ms=o_ms,
            )
        return _no_trade_signal("BTC", "BTCUSDT", o_ms)

    bt_cfg = BacktestConfig(
        initial_equity_usd=1000.0,
        warmup_bars_15m=1,
        costs=CostModelConfig(taker_fee_rate=0.0005, slippage_bps=5.0),
    )
    engine = BacktestEngine(
        strategy_cfg=cfg.strategy,
        risk_cfg=cfg.settings.risk,
        safety_cfg=cfg.settings.safety,
        backtest_cfg=bt_cfg,
        symbol_rules={},
    )

    with patch.object(SignalEngine, "evaluate_snapshot", fake_eval):
        res = engine.run(frames, {"BTC": cfg.assets.assets["BTC"]})

    assert len(res.trades) == 1
    trade = res.trades[0]
    # Giriş Bar 2'nin açılışından (100.5 + %0.05 slippage) yapılmalı
    assert trade.entry_time_utc == ms_to_utc(int(df_15m["open_time_ms"].iloc[2]))
    assert trade.ideal_entry_price == pytest.approx(100.5)
    assert trade.entry_price == pytest.approx(100.5 * 1.0005)
    # Aynı mumda TP1 de görüldüğü halde muhafazakâr kural gereği STOP_LOSS kazanmalı
    assert trade.exit_reason == "STOP_LOSS"
    assert trade.tp1_hit is False
    assert trade.net_pnl_usd < 0.0
    # Muhasebe özdeşliği: net = gross - slippage - commission - funding
    expected_net = trade.gross_pnl_usd - trade.slippage_usd - trade.commission_usd - trade.funding_usd
    assert trade.net_pnl_usd == pytest.approx(expected_net, abs=1e-6)
    assert res.final_equity_usd == pytest.approx(1000.0 + trade.net_pnl_usd, abs=1e-6)


def test_partial_tp1_then_breakeven_stop_protects_profits() -> None:
    """TP1 vurulduktan sonra stop başabaşa çekilmeli ve geri dönüşte kalan pozisyon BREAKEVEN_STOP ile kapanmalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    start = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)

    bars_15m = [
        (100.0, 100.5, 99.5, 100.0),  # Bar 0 warmup
        (100.0, 100.5, 99.5, 100.0),  # Bar 1 sinyal (entry~100, SL=98, TP1=103, TP2=105, TP3=107)
        (100.0, 103.5, 99.5, 103.0),  # Bar 2 giriş=100, TP1(103) vurulur -> SL başabaşa (100) çekilir
        (102.5, 102.8, 99.0, 99.5),   # Bar 3 fiyat 100 altına iner -> kalan %60 başabaşta kapanır
    ]
    df_15m = _make_minimal_frame(start, bars_15m, step_minutes=15)
    prior = start - timedelta(days=2)
    frames = {
        "ETH": {
            "1d": _make_minimal_frame(prior, [(100.0, 101.0, 99.0, 100.0)], step_minutes=1440),
            "4h": _make_minimal_frame(prior, [(100.0, 101.0, 99.0, 100.0)], step_minutes=240),
            "1h": _make_minimal_frame(prior, [(100.0, 101.0, 99.0, 100.0)], step_minutes=60),
            "15m": df_15m,
        }
    }

    sig_open_ms = int(df_15m["open_time_ms"].iloc[1])

    def fake_eval(self, asset, profile, row_1d, row_4h, row_1h, row_15m, **kwargs):
        o_ms = int(row_15m["open_time_ms"])
        if o_ms == sig_open_ms:
            return _make_forced_signal(
                "ETH", "ETHUSDT", SignalDirection.LONG,
                entry=100.0, stop_loss=98.0, tp1=103.0, tp2=105.0, tp3=107.0,
                candle_open_ms=o_ms,
            )
        return _no_trade_signal("ETH", "ETHUSDT", o_ms)

    bt_cfg = BacktestConfig(
        initial_equity_usd=1000.0,
        warmup_bars_15m=1,
        move_sl_to_breakeven_after_tp1=True,
        costs=CostModelConfig(taker_fee_rate=0.0005, maker_fee_rate=0.0002, slippage_bps=0.0),
    )
    engine = BacktestEngine(
        strategy_cfg=cfg.strategy,
        risk_cfg=cfg.settings.risk,
        safety_cfg=cfg.settings.safety,
        backtest_cfg=bt_cfg,
        symbol_rules={},
    )

    with patch.object(SignalEngine, "evaluate_snapshot", fake_eval):
        res = engine.run(frames, {"ETH": cfg.assets.assets["ETH"]})

    assert len(res.trades) == 1
    trade = res.trades[0]
    assert trade.tp1_hit is True
    assert trade.tp2_hit is False
    assert trade.exit_reason == "BREAKEVEN_STOP"
    # İlk %40 kârla (+3 puan) kapandığı, kalan %60 başabaş kapandığı için net kâr pozitif olmalı
    assert trade.net_pnl_usd > 0.0


def test_backtest_enforces_correlation_lock_across_btc_and_eth() -> None:
    """Aynı anda BTC ve ETH LONG sinyali geldiğinde yüksek skorlu onaylanıp diğeri korelasyon kilidine takılmalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    start = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    bars = [
        (100.0, 100.5, 99.5, 100.0),
        (100.0, 100.5, 99.5, 100.0),
        (100.0, 101.0, 99.5, 100.8),
        (100.8, 101.5, 100.2, 101.2),
    ]
    prior = start - timedelta(days=2)
    df_15m = _make_minimal_frame(start, bars, step_minutes=15)
    frames = {
        "BTC": {
            "1d": _make_minimal_frame(prior, [(100.0, 101.0, 99.0, 100.0)], 1440),
            "4h": _make_minimal_frame(prior, [(100.0, 101.0, 99.0, 100.0)], 240),
            "1h": _make_minimal_frame(prior, [(100.0, 101.0, 99.0, 100.0)], 60),
            "15m": df_15m,
        },
        "ETH": {
            "1d": _make_minimal_frame(prior, [(100.0, 101.0, 99.0, 100.0)], 1440),
            "4h": _make_minimal_frame(prior, [(100.0, 101.0, 99.0, 100.0)], 240),
            "1h": _make_minimal_frame(prior, [(100.0, 101.0, 99.0, 100.0)], 60),
            "15m": df_15m.copy(),
        },
    }
    sig_open_ms = int(df_15m["open_time_ms"].iloc[1])

    def fake_eval(self, asset, profile, row_1d, row_4h, row_1h, row_15m, **kwargs):
        o_ms = int(row_15m["open_time_ms"])
        if o_ms == sig_open_ms:
            score = 88.0 if asset == "BTC" else 72.0
            return _make_forced_signal(
                asset, profile.symbol, SignalDirection.LONG,
                entry=100.0, stop_loss=98.0, tp1=104.0, tp2=106.0, tp3=108.0,
                candle_open_ms=o_ms, score=score,
            )
        return _no_trade_signal(asset, profile.symbol, o_ms)

    engine = BacktestEngine(
        strategy_cfg=cfg.strategy,
        risk_cfg=cfg.settings.risk,
        safety_cfg=cfg.settings.safety,
        backtest_cfg=BacktestConfig(initial_equity_usd=1000.0, warmup_bars_15m=1),
        symbol_rules={},
    )
    with patch.object(SignalEngine, "evaluate_snapshot", fake_eval):
        res = engine.run(
            frames,
            {"BTC": cfg.assets.assets["BTC"], "ETH": cfg.assets.assets["ETH"]},
        )

    assert res.signals_generated == 2
    assert res.signals_approved == 1
    assert res.signals_rejected_by_risk == 1
    assert len(res.trades) == 1
    assert res.trades[0].asset == "BTC"  # Yüksek skorlu BTC seçilmeli
    assert res.rejection_counts.get("Korelasyon Kilidi (BTC/ETH/SOL)") == 1


def test_metrics_report_csv_and_chart_generation(tmp_path: Path) -> None:
    """Metrik hesaplamalarını (PF, win rate, drawdown, seri) ve CSV/PNG üretimini doğrular."""
    t0 = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    trades = [
        CompletedTrade(
            asset="BTC", symbol="BTCUSDT", direction=SignalDirection.LONG,
            entry_time_utc=t0, exit_time_utc=t0 + timedelta(hours=2),
            ideal_entry_price=100.0, entry_price=100.0, avg_exit_price=104.0,
            initial_stop_loss=98.0, quantity=5.0, notional_usd=500.0, leverage=2,
            planned_risk_usd=10.0, gross_pnl_usd=21.0, commission_usd=0.5,
            slippage_usd=0.3, funding_usd=0.2, net_pnl_usd=20.0, r_multiple=2.0,
            exit_reason="TP3_FULL", tp1_hit=True, tp2_hit=True, tp3_hit=True,
            bars_held=8, signal_score=82.0, mtf_alignment_level="FULL_ALIGN",
            entry_regime_1h="TREND_UP",
        ),
        CompletedTrade(
            asset="GOLD", symbol="XAUUSDT", direction=SignalDirection.SHORT,
            entry_time_utc=t0 + timedelta(days=1), exit_time_utc=t0 + timedelta(days=1, hours=1),
            ideal_entry_price=200.0, entry_price=200.0, avg_exit_price=202.0,
            initial_stop_loss=202.0, quantity=5.0, notional_usd=1000.0, leverage=3,
            planned_risk_usd=10.0, gross_pnl_usd=-9.5, commission_usd=0.3,
            slippage_usd=0.2, funding_usd=0.0, net_pnl_usd=-10.0, r_multiple=-1.0,
            exit_reason="STOP_LOSS", tp1_hit=False, tp2_hit=False, tp3_hit=False,
            bars_held=4, signal_score=70.0, mtf_alignment_level="PARTIAL_ALIGN",
            entry_regime_1h="TREND_DOWN",
        ),
    ]
    curve = [
        EquityPoint(t0, 1000.0, 1000.0, 0.0, 0, 0.0),
        EquityPoint(t0 + timedelta(days=1), 1020.0, 1020.0, 0.0, 0, 0.0),
        EquityPoint(t0 + timedelta(days=2), 1010.0, 1010.0, 0.0, 0, 0.9804),
        EquityPoint(t0 + timedelta(days=3), 1010.0, 1010.0, 0.0, 0, 0.9804),
    ]
    res = BacktestResult(
        trades=trades,
        equity_curve=curve,
        initial_equity_usd=1000.0,
        final_equity_usd=1010.0,
        start_utc=t0,
        end_utc=t0 + timedelta(days=3),
        signals_generated=2,
        signals_approved=2,
        signals_rejected_by_risk=0,
        signals_skipped_gap=0,
        rejection_counts={},
        bias_audit_notes=["Test denetim notu."],
    )

    m = compute_performance_metrics(res)
    assert m.total_trades == 2
    assert m.win_rate_pct == pytest.approx(50.0)
    assert m.profit_factor == pytest.approx(2.0)
    assert m.expectancy_usd == pytest.approx(5.0)
    assert m.expectancy_r == pytest.approx(0.5)
    assert m.max_drawdown_usd == pytest.approx(10.0)
    assert m.max_consecutive_losses == 1
    assert set(m.by_asset.keys()) == {"BTC", "GOLD"}

    report_txt = format_backtest_report(res, m)
    assert "FAZ 6 BACKTEST PERFORMANS RAPORU" in report_txt
    assert "BTC" in report_txt

    csv_file = export_trades_csv(trades, tmp_path / "trades.csv")
    assert csv_file.exists()
    assert len(csv_file.read_text(encoding="utf-8").splitlines()) == 3

    png_file = save_equity_curve_chart(res, m, tmp_path / "eq.png")
    assert png_file is not None and png_file.exists() and png_file.stat().st_size > 0


def test_walk_forward_splits_folds_and_emits_low_sample_warning() -> None:
    """Walk-forward doğrulamanın 3 katman üretip düşük örneklem uyarısı verdiğini test eder."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    start = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    bars = [(100.0, 100.5, 99.5, 100.0)] * 160
    df_15m = _make_minimal_frame(start, bars, step_minutes=15)
    prior = start - timedelta(days=2)
    frames = {
        "BTC": {
            "1d": _make_minimal_frame(prior, [(100.0, 101.0, 99.0, 100.0)], 1440),
            "4h": _make_minimal_frame(prior, [(100.0, 101.0, 99.0, 100.0)], 240),
            "1h": _make_minimal_frame(prior, [(100.0, 101.0, 99.0, 100.0)], 60),
            "15m": df_15m,
        }
    }

    with patch.object(
        SignalEngine,
        "evaluate_snapshot",
        lambda self, asset, profile, row_1d, row_4h, row_1h, row_15m, **kw: _no_trade_signal(
            asset, profile.symbol, int(row_15m["open_time_ms"])
        ),
    ):
        wf = run_walk_forward_validation(
            assets_frames=frames,
            asset_profiles={"BTC": cfg.assets.assets["BTC"]},
            strategy_cfg=cfg.strategy,
            risk_cfg=cfg.settings.risk,
            safety_cfg=cfg.settings.safety,
            backtest_cfg=BacktestConfig(initial_equity_usd=1000.0, warmup_bars_15m=10),
            n_folds=3,
            candidate_min_scores=[60.0, 65.0],
        )

    assert len(wf.folds) == 3
    assert any("düşük örneklem" in w.lower() for w in wf.overfitting_warnings)