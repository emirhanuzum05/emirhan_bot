from __future__ import annotations

import numpy as np
import pandas as pd

from scripts.run_p1_mean_rev_ablation import _prepare_4h_frame
from src.backtest.quant_stats import (
    deflated_sharpe_ratio,
    effective_sample_size_clusters,
    moving_block_bootstrap_ci,
    norm_cdf,
    norm_ppf,
)


def test_quant_stats_normal_inverse_and_dsr():
    assert abs(norm_cdf(norm_ppf(0.975)) - 0.975) < 1e-6
    assert abs(norm_cdf(norm_ppf(0.05)) - 0.05) < 1e-6
    rng = np.random.default_rng(7)
    strong = rng.normal(0.004, 0.005, size=250)
    noise = rng.normal(0.0, 0.01, size=250)
    assert deflated_sharpe_ratio(strong, n_trials=5) > deflated_sharpe_ratio(noise, n_trials=5)


def test_effective_sample_size_clusters_merges_same_day_crypto_trades():
    t0 = 1_700_000_000_000
    # 3 korelasyonlu coin ayni 4h barda girerse = 1 bagimsiz kume; 2 gun sonra 1 tane daha = toplam 2 kume
    ts = [t0, t0 + 1000, t0 + 3600_000, t0 + 48 * 3600_000]
    assert effective_sample_size_clusters(ts, cluster_hours=24.0) == 2


def test_block_bootstrap_ci_ordered():
    rng = np.random.default_rng(12)
    rets = rng.normal(0.001, 0.01, size=120)
    ci = moving_block_bootstrap_ci(rets, block_len=5, n_boot=300, seed=42)
    assert ci["sharpe_ci95"][0] < ci["sharpe_ci95"][1]
    assert ci["daily_bps_ci95"][0] < ci["daily_bps_ci95"][1]


def test_prepare_4h_frame_causal_mean_and_funding_no_lookahead():
    n = 160
    t0 = 1_700_000_000_000
    step = 4 * 3600 * 1000
    rng = np.random.default_rng(99)
    closes = 100.0 + np.cumsum(rng.normal(0, 0.5, size=n))
    df = pd.DataFrame(
        {
            "open_time_ms": [t0 + i * step for i in range(n)],
            "close_time_ms": [t0 + (i + 1) * step - 1 for i in range(n)],
            "open": closes,
            "high": closes + 1.0,
            "low": closes - 1.0,
            "close": closes,
            "volume": np.full(n, 1000.0),
        }
    )
    f_df = pd.DataFrame(
        {
            "funding_time_ms": [t0 + i * 2 * step for i in range(n // 2)],
            "funding_rate": rng.normal(0.0001, 0.0002, size=n // 2),
        }
    )
    full = _prepare_4h_frame(df, f_df, None)

    # Gelecek 20 mumu ve funding kayitlarini bozdugumuzda gecmis bar 130 birebir ayni kalmali
    df_mut = df.copy()
    df_mut.loc[135:, ["open", "high", "low", "close"]] *= 5.0
    f_mut = f_df.copy()
    f_mut.loc[70:, "funding_rate"] = 0.99
    mut = _prepare_4h_frame(df_mut, f_mut, None)

    for col in ("mean20", "zscore20", "funding_latest", "funding_p05_90d", "funding_p95_90d"):
        a = full.loc[130, col]
        b = mut.loc[130, col]
        assert (pd.isna(a) and pd.isna(b)) or np.isclose(float(a), float(b), equal_nan=True)
