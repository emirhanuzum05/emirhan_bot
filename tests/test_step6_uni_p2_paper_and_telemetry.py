from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from src.core.config import load_config
from src.execution.runner import PaperTradingRunner
from src.observability.limit_telemetry import LimitOrderTelemetryStore
from tests.test_p3_part3_integration import _StubTelegramClient, _make_ranging_4h_drop


def test_step6_limit_telemetry_fill_rate_and_adverse_selection_bps(tmp_path):
    store = LimitOrderTelemetryStore(tmp_path / "tel.db")
    t0 = 1_700_000_000_000
    step = 15 * 60 * 1000

    # 1. LONG limit emri: 100.0'da doluyor; 15dk sonra 99.80 (+20 bps adverse), 60dk sonra 100.30 (-30 bps favorable)
    store.record_placed(
        placed_ts_ms=t0,
        asset="ETH",
        symbol="ETHUSDT",
        strategy_id="swing_v1",
        variant_id="champion",
        direction="LONG",
        limit_price=100.0,
        stop_loss=96.0,
        tp1=106.0,
        bars_ttl=4,
    )
    store.record_filled(asset="ETH", fill_price=100.0, filled_ts_ms=t0 + step, wait_bars=1)

    # 2. SOL emri suresi dolup iptal oluyor
    store.record_placed(
        placed_ts_ms=t0,
        asset="SOL",
        symbol="SOLUSDT",
        strategy_id="mean_rev_4h_v1",
        variant_id="exp_c1_funding_shadow",
        direction="SHORT",
        limit_price=200.0,
        stop_loss=208.0,
        tp1=192.0,
        bars_ttl=16,
    )
    store.record_expired(asset="SOL", status="EXPIRED")

    df_15m = pd.DataFrame(
        [
            {"close_time_ms": t0 + 2 * step, "close": 99.80},  # +15dk sonra
            {"close_time_ms": t0 + 5 * step, "close": 100.30}, # +60dk sonra
        ]
    )
    updated = store.update_adverse_selection({"ETH": df_15m})
    assert updated == 1

    s = store.get_summary()
    assert s.total_placed == 2
    assert s.filled == 1
    assert s.expired == 1
    assert s.fill_rate_pct == 50.0
    assert s.avg_wait_bars == 1.0
    assert s.avg_adv_sel_15m_bps == 20.0
    assert s.avg_adv_sel_1h_bps == -30.0
    store.close()


def test_step6_uni_p2_routes_exp_c1_to_paper_broker_only_when_enabled(tmp_path):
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
        observability_db_path=tmp_path / "obs_s6.db",
        healthcheck_url="",
    )
    df_4h = _make_ranging_4h_drop(160, drop_at_end=-3.2)
    as_of_ms = int(df_4h["close_time_ms"].iloc[-1])
    ref_utc = datetime.fromtimestamp((as_of_ms + 2000) / 1000.0, tz=timezone.utc)

    # EXP-C1 tetiklensin diye asiri negatif funding verisi koy
    step_8h = 8 * 3600 * 1000
    f_df = pd.DataFrame(
        {
            "funding_time_ms": [as_of_ms - (120 - i) * step_8h for i in range(120)],
            "funding_rate": list(np.linspace(-0.0001, 0.0001, 119)) + [-0.0020],
        }
    )
    with patch.object(runner.market_storage, "load_funding_rates", return_value=f_df):
        # 1. Kapali durum (enabled=False) -> PaperBroker'a limit emri KONMAMALI
        runner.uni_p2_paper_cfg["enabled"] = False
        _ = runner._evaluate_challengers_shadow(
            ref_utc=ref_utc,
            frames_by_asset={"BTC": {"4h": df_4h}},
            ks_active=False,
        )
        assert runner.paper_store.get_pending_limits() == []

        # 2. UNI_P2 aktif (enabled=True, DRY_RUN=True) -> EXP-C1 PaperBroker'a limit emri koymali + telemetriye yazmali
        runner.uni_p2_paper_cfg["enabled"] = True
        _ = runner._evaluate_challengers_shadow(
            ref_utc=ref_utc,
            frames_by_asset={"BTC": {"4h": df_4h}},
            ks_active=False,
        )
    pend = runner.paper_store.get_pending_limits()
    assert len(pend) == 1
    assert pend[0].asset == "BTC"
    assert pend[0].bars_remaining == 16
    assert pend[0].risk_per_trade_pct == 0.75
    tel_sum = runner.limit_telemetry.get_summary()
    assert tel_sum.total_placed == 1
    assert tel_sum.pending == 1
    report_html = runner.build_shadow_report_html()
    assert "Pasif Limit Telemetrisi" in report_html
    assert "Toplam: <b>1</b>" in report_html

    runner.limit_telemetry.close()
    runner.cursor_store.close()
    runner.obs_store.close()
