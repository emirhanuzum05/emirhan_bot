from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from scripts.run_step4_edge3_and_portfolio import _enrich_edge3_frame
from src.core.config import load_config
from src.execution.runner import PaperTradingRunner
from tests.test_p3_part3_integration import _StubTelegramClient, _make_ranging_4h_drop


def test_step4_swing_symbol_isolation_keeps_btc_active_for_mean_rev(tmp_path):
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
        observability_db_path=tmp_path / "obs_s4.db",
        healthcheck_url="",
    )
    # UNI_P2 aktif varsayilani -> ("ETH", "SOL")
    assert runner.swing_allowed_assets == ("ETH", "SOL")

    # Strateji-bazli izolasyon acildiginda swing_v1 BTC'yi pasif eder ama challenger mean_rev_4h_v1 BTC'yi calistirir
    runner.swing_allowed_assets = ("ETH", "SOL")
    df_4h = _make_ranging_4h_drop(160, drop_at_end=-3.2)
    ref_utc = datetime.fromtimestamp((int(df_4h["close_time_ms"].iloc[-1]) + 2000) / 1000.0, tz=timezone.utc)
    shadows = runner._evaluate_challengers_shadow(
        ref_utc=ref_utc,
        frames_by_asset={"BTC": {"4h": df_4h}},
        ks_active=False,
    )
    assert any(s.symbol == "BTCUSDT" and s.strategy_id == "mean_rev_4h_v1" for s in shadows)

    runner.cursor_store.close()
    runner.obs_store.close()


def test_step4_edge3_features_strictly_causal_no_lookahead():
    n = 180
    t0 = 1_700_000_000_000
    step = 4 * 3600 * 1000
    rng = np.random.default_rng(17)
    closes = 100.0 + np.cumsum(rng.normal(0.0, 0.5, size=n))
    df = pd.DataFrame(
        {
            "open_time_ms": [t0 + i * step for i in range(n)],
            "close_time_ms": [t0 + (i + 1) * step - 1 for i in range(n)],
            "open": closes,
            "high": closes + 0.8,
            "low": closes - 0.8,
            "close": closes,
            "volume": np.full(n, 1000.0),
        }
    )
    full = _enrich_edge3_frame(df, None)
    df_mut = df.copy()
    df_mut.loc[151:, ["open", "high", "low", "close"]] *= 4.0
    mut = _enrich_edge3_frame(df_mut, None)

    for col in ("atr14", "bb_width_pct", "recent_squeeze", "don_high_20", "don_low_20", "ema50", "roc_42", "xsec_score"):
        a, b = full.loc[150, col], mut.loc[150, col]
        if isinstance(a, (bool, np.bool_)):
            assert bool(a) == bool(b)
        else:
            assert (pd.isna(a) and pd.isna(b)) or np.isclose(float(a), float(b), equal_nan=True)
