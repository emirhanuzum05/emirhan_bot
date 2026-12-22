"""Faz 5A: 4A-1 (BTC-only MR) ve RiskManager/PortfolioCoordinator Tek Otorite Parite Testleri."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from src.core.config import load_config
from src.execution.runner import PaperTradingRunner
from src.strategy.models import CategoryScore, MTFAlignment, SignalDirection, TradeSignal
from tests.test_p3_part3_integration import _StubTelegramClient, _make_ranging_4h_drop


def _make_isolated_runner(tmp_path: Path) -> PaperTradingRunner:
    cfg = load_config()
    cfg.settings.app.data_dir = str(tmp_path / "isolated_data")
    cfg.settings.safety.kill_switch_file = str(tmp_path / "KILL_SWITCH")
    cfg.env.telegram_chat_id = "8103842990"
    return PaperTradingRunner(
        config=cfg,
        project_root=Path.cwd(),
        sync_market_data=False,
        refresh_news=False,
        telegram_client=_StubTelegramClient(),
        observability_db_path=tmp_path / "obs_faz5a.db",
        healthcheck_url="",
    )


def _close_runner(runner: PaperTradingRunner) -> None:
    runner.limit_telemetry.close()
    runner.cursor_store.close()
    runner.obs_store.close()


def _make_swing_signal(asset: str, symbol: str, direction: SignalDirection, ref_utc: datetime) -> TradeSignal:
    is_long = direction == SignalDirection.LONG
    entry = 3000.0 if asset == "ETH" else 150.0
    sl = entry * (0.98 if is_long else 1.02)
    tp1 = entry * (1.04 if is_long else 0.96)
    tp2 = entry * (1.06 if is_long else 0.94)
    tp3 = entry * (1.08 if is_long else 0.92)
    mtf = MTFAlignment(
        macro_1d_bias=1 if is_long else -1,
        macro_4h_bias=1 if is_long else -1,
        setup_1h_bias=1 if is_long else -1,
        entry_15m_bias=1 if is_long else -1,
        macro_1d_regime="TREND_UP" if is_long else "TREND_DOWN",
        macro_4h_regime="TREND_UP" if is_long else "TREND_DOWN",
        setup_1h_regime="TREND_UP" if is_long else "TREND_DOWN",
        entry_15m_regime="TREND_UP" if is_long else "TREND_DOWN",
        allowed_direction=direction,
        alignment_level="FULL_ALIGN",
        summary="Test Swing",
    )
    return TradeSignal(
        asset=asset,
        symbol=symbol,
        asset_class="crypto",
        direction=direction,
        score=82.0,
        confidence_label="STRONG",
        mtf_alignment=mtf,
        category_scores={"trend": CategoryScore(name="trend", score=82.0, weight=1.0, reasons=["test"])},
        entry_price=entry,
        entry_zone_low=entry,
        entry_zone_high=entry,
        stop_loss=sl,
        tp1=tp1,
        tp2=tp2,
        tp3=tp3,
        stop_distance_pct=2.0,
        rr_tp1=2.0,
        rr_tp2=3.0,
        rr_tp3=4.0,
        risk_per_trade_pct=1.0,
        max_leverage_cap=5,
        reasons=["test_swing"],
        generated_at_utc=ref_utc,
    )


def test_faz5a_4a1_blocks_eth_sol_mr_and_allows_btc_mr(tmp_path):
    """4A-1 kurali: EXP-C1 PaperBroker yonlendirmesi ETH/SOL icin engellenmeli, yalnizca BTC icin izin vermeli."""
    runner = _make_isolated_runner(tmp_path)
    try:
        assert runner.uni_p2_paper_cfg.get("mean_rev_allowed_assets") == ["BTC"]
        df_4h = _make_ranging_4h_drop(160, drop_at_end=-3.2)
        as_of_ms = int(df_4h["close_time_ms"].iloc[-1])
        ref_utc = datetime.fromtimestamp((as_of_ms + 2000) / 1000.0, tz=timezone.utc)
        step_8h = 8 * 3600 * 1000
        f_df = pd.DataFrame(
            {
                "funding_time_ms": [as_of_ms - (120 - i) * step_8h for i in range(120)],
                "funding_rate": list(np.linspace(-0.0001, 0.0001, 119)) + [-0.0020],
            }
        )

        with patch.object(runner.market_storage, "load_funding_rates", return_value=f_df):
            # 1) ETH ve SOL icin EXP-C1 gelse de PaperBroker'a limit emri KONMAMALI
            runner._evaluate_challengers_shadow(
                ref_utc=ref_utc,
                frames_by_asset={"ETH": {"4h": df_4h}, "SOL": {"4h": df_4h}},
                ks_active=False,
            )
            assert runner.paper_store.get_pending_limits() == []

            # 2) BTC icin EXP-C1 geldiginde 0.75R / 16 bar TTL ile limit emri KONMALI
            runner._evaluate_challengers_shadow(
                ref_utc=ref_utc,
                frames_by_asset={"BTC": {"4h": df_4h}},
                ks_active=False,
            )
        pend = runner.paper_store.get_pending_limits()
        assert len(pend) == 1
        assert pend[0].asset == "BTC"
        assert pend[0].risk_per_trade_pct == 0.75
        assert pend[0].bars_remaining == 16
    finally:
        _close_runner(runner)


def test_faz5a_risk_state_tracks_exact_pending_risk_r_and_daily_loss(tmp_path):
    """PortfolioRiskState bekleyen 0.75R MR emrini 1.0R degil 0.75R okumali ve gunluk zarari -R yansitmali."""
    runner = _make_isolated_runner(tmp_path)
    try:
        ref_utc = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        btc_sig = _make_swing_signal("BTC", "BTCUSDT", SignalDirection.SHORT, ref_utc)
        btc_sig = TradeSignal(**{**btc_sig.__dict__, "risk_per_trade_pct": 0.75})
        runner.paper_broker.place_pending_limit(
            signal=btc_sig,
            candle_open_ms=int(ref_utc.timestamp() * 1000),
            now_utc=ref_utc,
            bars_remaining_override=16,
        )

        # Gunluk realized PnL -30 USD (-3.0% = -3.0R) olacak sekilde hesap guncelle
        acct = runner.paper_store.get_account(now_utc=ref_utc)
        acct.realized_equity_usd = 970.0
        acct.daily_realized_pnl_usd = -30.0
        acct.daily_start_equity_usd = 1000.0
        runner.paper_store.save_account(acct)

        rstate = runner._build_portfolio_risk_state(ref_utc=ref_utc, ks_active=False)
        heat = runner.portfolio_coordinator.compute_heat_snapshot(rstate)
        assert abs(heat.pending_order_heat_r - 0.75) < 1e-6
        assert rstate.daily_realized_r <= -2.99
    finally:
        _close_runner(runner)


def test_faz5a_swing_blocked_when_same_dir_btc_mr_pending_exceeds_corr_heat(tmp_path):
    """Parite kilidi: BTC 0.75R MR LONG beklerken ETH 1.0R Swing LONG (1.75R > 1.50R) Coordinator ile reddedilmeli."""
    runner = _make_isolated_runner(tmp_path)
    try:
        ref_utc = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        btc_mr_long = _make_swing_signal("BTC", "BTCUSDT", SignalDirection.LONG, ref_utc)
        btc_mr_long = TradeSignal(**{**btc_mr_long.__dict__, "risk_per_trade_pct": 0.75})
        runner.paper_broker.place_pending_limit(
            signal=btc_mr_long,
            candle_open_ms=int(ref_utc.timestamp() * 1000),
            now_utc=ref_utc,
            bars_remaining_override=16,
        )

        eth_long = _make_swing_signal("ETH", "ETHUSDT", SignalDirection.LONG, ref_utc)
        ok, reason = runner._check_swing_coordinator_parity(
            asset_name="ETH",
            profile=runner.config.assets.assets["ETH"],
            sig=eth_long,
            entry_px=float(eth_long.entry_price),
            candle_open_ms=int(ref_utc.timestamp() * 1000),
            ref_utc=ref_utc,
            ks_active=False,
            frames_by_asset={},
        )
        assert not ok
        assert "CORRELATED_GROUP_HEAT_CAP" in reason
    finally:
        _close_runner(runner)


def test_faz5a_opposite_dir_btc_mr_allows_eth_swing_within_total_heat(tmp_path):
    """Parite: BTC 0.75R SHORT beklerken ETH 1.0R LONG (ayni yon degil, toplam 1.75R <= 2.00R) onaylanmali."""
    runner = _make_isolated_runner(tmp_path)
    try:
        ref_utc = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        btc_mr_short = _make_swing_signal("BTC", "BTCUSDT", SignalDirection.SHORT, ref_utc)
        btc_mr_short = TradeSignal(**{**btc_mr_short.__dict__, "risk_per_trade_pct": 0.75})
        runner.paper_broker.place_pending_limit(
            signal=btc_mr_short,
            candle_open_ms=int(ref_utc.timestamp() * 1000),
            now_utc=ref_utc,
            bars_remaining_override=16,
        )

        eth_long = _make_swing_signal("ETH", "ETHUSDT", SignalDirection.LONG, ref_utc)
        ok, reason = runner._check_swing_coordinator_parity(
            asset_name="ETH",
            profile=runner.config.assets.assets["ETH"],
            sig=eth_long,
            entry_px=float(eth_long.entry_price),
            candle_open_ms=int(ref_utc.timestamp() * 1000),
            ref_utc=ref_utc,
            ks_active=False,
            frames_by_asset={},
        )
        assert ok, f"Beklenmeyen red: {reason}"
    finally:
        _close_runner(runner)


def test_faz5a_second_crypto_swing_blocked_while_first_pending(tmp_path):
    """Parite kilidi: ETH 1.0R Swing pending iken SOL 1.0R Swing (2.0R > 1.50R) Coordinator ile reddedilmeli."""
    runner = _make_isolated_runner(tmp_path)
    try:
        ref_utc = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        eth_long = _make_swing_signal("ETH", "ETHUSDT", SignalDirection.LONG, ref_utc)
        runner.paper_broker.place_pending_limit(
            signal=eth_long,
            candle_open_ms=int(ref_utc.timestamp() * 1000),
            now_utc=ref_utc,
        )

        sol_long = _make_swing_signal("SOL", "SOLUSDT", SignalDirection.LONG, ref_utc)
        ok, reason = runner._check_swing_coordinator_parity(
            asset_name="SOL",
            profile=runner.config.assets.assets["SOL"],
            sig=sol_long,
            entry_px=float(sol_long.entry_price),
            candle_open_ms=int(ref_utc.timestamp() * 1000),
            ref_utc=ref_utc,
            ks_active=False,
            frames_by_asset={},
        )
        assert not ok
        assert "CORRELATED_GROUP_HEAT_CAP" in reason or "PORTFOLIO_HEAT_CAP" in reason
    finally:
        _close_runner(runner)
