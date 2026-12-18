from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.core.config import load_config
from src.execution.runner import PaperTradingRunner
from src.strategy.models import SignalDirection
from tests.test_p3_part3_integration import _StubTelegramClient, _make_ranging_4h_drop


def _make_runner(tmp_path: Path) -> PaperTradingRunner:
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
        observability_db_path=tmp_path / "obs_step3.db",
        healthcheck_url="",
    )


def test_step3_correlated_group_heat_150r_allows_two_and_blocks_third_and_caches_corr(tmp_path):
    runner = _make_runner(tmp_path)
    df_4h = _make_ranging_4h_drop(160, drop_at_end=-3.2)
    ref_utc = datetime.fromtimestamp((int(df_4h["close_time_ms"].iloc[-1]) + 2000) / 1000.0, tz=timezone.utc)

    # BTC, ETH, SOL ayni 4h seriyi gordugu icin korelasyon=1.0 (>0.70) ve 3'u de 0.75R LONG uretir.
    # 1.50R korelasyon grubu heat limiti -> tam 2 kripto onaylanmali (1.50R), 3. reddedilmeli!
    shadows = runner._evaluate_challengers_shadow(
        ref_utc=ref_utc,
        frames_by_asset={"BTC": {"4h": df_4h}, "ETH": {"4h": df_4h}, "SOL": {"4h": df_4h}},
        ks_active=False,
    )
    v1_shadows = [s for s in shadows if s.variant_id == "crypto_v1"]
    assert len(v1_shadows) == 2
    assert runner.correlation_tracker.last_computed_ms is not None
    first_computed = runner.correlation_tracker.last_computed_ms

    # 15 dk sonra tekrar cagrildiginda korelasyon cache'i yeniden hesaplanmamali (24s TTL)
    ref_15m_later = datetime.fromtimestamp(ref_utc.timestamp() + 15 * 60, tz=timezone.utc)
    _ = runner._evaluate_challengers_shadow(
        ref_utc=ref_15m_later,
        frames_by_asset={"BTC": {"4h": df_4h}, "ETH": {"4h": df_4h}, "SOL": {"4h": df_4h}},
        ks_active=False,
    )
    assert runner.correlation_tracker.last_computed_ms == first_computed

    runner.cursor_store.close()
    runner.obs_store.close()


def test_step3_pending_limit_orders_reserve_heat_and_block_over_2r(tmp_path):
    runner = _make_runner(tmp_path)
    df_4h = _make_ranging_4h_drop(160, drop_at_end=-3.2)
    ref_utc = datetime.fromtimestamp((int(df_4h["close_time_ms"].iloc[-1]) + 2000) / 1000.0, tz=timezone.utc)

    fake_pending = [
        SimpleNamespace(asset="ETH", symbol="ETHUSDT", direction=SignalDirection.LONG, risk_r=1.0),
        SimpleNamespace(asset="SOL", symbol="SOLUSDT", direction=SignalDirection.SHORT, risk_r=1.0),
    ]
    # 2.0R bekleyen limit emri varken yeni 0.75R BTC challenger sinyali 2.0R heat tavanindan veto edilmeli
    with patch.object(runner.paper_store, "get_pending_limits", return_value=fake_pending):
        shadows = runner._evaluate_challengers_shadow(
            ref_utc=ref_utc,
            frames_by_asset={"BTC": {"4h": df_4h}},
            ks_active=False,
        )
    assert shadows == []

    runner.cursor_store.close()
    runner.obs_store.close()
