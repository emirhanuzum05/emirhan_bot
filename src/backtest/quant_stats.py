from __future__ import annotations

import math
from typing import Any, Sequence

import numpy as np
import pandas as pd

EULER_GAMMA = 0.5772156649015329


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(float(x) / math.sqrt(2.0)))


def norm_ppf(p: float) -> float:
    """Acklam rasyonel yaklasimi ile standart normal ters CDF (scipy gerektirmez)."""
    p = min(max(float(p), 1e-12), 1.0 - 1e-12)
    a = [-3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02,
         1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00]
    b = [-5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02,
         6.680131188771972e01, -1.328068155288572e01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00,
         -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00,
         3.754408661907416e00]
    plow, phigh = 0.02425, 1.0 - 0.02425
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q) + 1.0
        )
    if p > phigh:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q) + 1.0
        )
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
        (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r) + 1.0
    )


def effective_sample_size_clusters(entry_times_ms: Sequence[int], cluster_hours: float = 24.0) -> int:
    """Eszamanli/yakin korelasyonlu islemleri bagimsiz olay kumelerine indirger."""
    if not entry_times_ms:
        return 0
    ts = sorted(int(t) for t in entry_times_ms)
    window_ms = int(cluster_hours * 3600 * 1000)
    clusters = 1
    anchor = ts[0]
    for t in ts[1:]:
        if t - anchor >= window_ms:
            clusters += 1
            anchor = t
    return clusters


def moving_block_bootstrap_ci(
    daily_returns: np.ndarray,
    *,
    block_len: int = 5,
    n_boot: int = 1000,
    seed: int = 42,
    annual_factor: float = 365.0,
) -> dict[str, tuple[float, float]]:
    """Zaman bagimliligini ve capraz-varlik korelasyonunu koruyan %95 blok bootstrap CI."""
    arr = np.asarray(daily_returns, dtype=float)
    arr = arr[np.isfinite(arr)]
    n = len(arr)
    if n < max(10, block_len + 1):
        return {"sharpe_ci95": (0.0, 0.0), "daily_bps_ci95": (0.0, 0.0)}

    rng = np.random.default_rng(seed)
    n_blocks = int(math.ceil(n / block_len))
    max_start = n - block_len + 1
    sharpes = np.empty(n_boot, dtype=float)
    means_bps = np.empty(n_boot, dtype=float)

    for i in range(n_boot):
        starts = rng.integers(0, max_start, size=n_blocks)
        sample = np.concatenate([arr[s : s + block_len] for s in starts])[:n]
        mu = float(np.mean(sample))
        sd = float(np.std(sample, ddof=1))
        means_bps[i] = mu * 10_000.0
        sharpes[i] = (mu / sd) * math.sqrt(annual_factor) if sd > 1e-12 else 0.0

    return {
        "sharpe_ci95": (float(np.percentile(sharpes, 2.5)), float(np.percentile(sharpes, 97.5))),
        "daily_bps_ci95": (float(np.percentile(means_bps, 2.5)), float(np.percentile(means_bps, 97.5))),
    }


def deflated_sharpe_ratio(
    daily_returns: np.ndarray,
    *,
    n_trials: int = 1,
    annual_factor: float = 365.0,
) -> float:
    """Bailey & Lopez de Prado (2014) Deflated Sharpe Ratio olasiligi [0..1]."""
    arr = np.asarray(daily_returns, dtype=float)
    arr = arr[np.isfinite(arr)]
    t = len(arr)
    if t < 15:
        return 0.0
    mu = float(np.mean(arr))
    sd = float(np.std(arr, ddof=1))
    if sd <= 1e-12:
        return 0.0

    sr_daily = mu / sd
    # Carpiklik ve basiklik (non-normal Sharpe varyans duzeltmesi)
    z = (arr - mu) / sd
    skew = float(np.mean(z ** 3))
    kurt = float(np.mean(z ** 4))

    if n_trials <= 1:
        sr_star_daily = 0.0
    else:
        # Gunluk olcekte deneme sayisi bazli beklenen maksimum Sharpe
        sr_var = max(1e-8, (1.0 / (t - 1)))
        sr_star_daily = math.sqrt(sr_var) * (
            (1.0 - EULER_GAMMA) * norm_ppf(1.0 - 1.0 / n_trials)
            + EULER_GAMMA * norm_ppf(1.0 - 1.0 / (n_trials * math.e))
        )

    denom_sq = 1.0 - skew * sr_daily + ((kurt - 1.0) / 4.0) * (sr_daily ** 2)
    denom = math.sqrt(max(1e-9, denom_sq))
    z_stat = ((sr_daily - sr_star_daily) * math.sqrt(t - 1)) / denom
    return float(norm_cdf(z_stat))


def compute_quant_report_metrics(
    trades: list[dict[str, Any]],
    equity_points: list[tuple[int, float]],
    *,
    initial_equity: float = 1000.0,
    n_trials: int = 1,
    bootstrap_seed: int = 42,
    bar_hours: float = 4.0,
) -> dict[str, Any]:
    """Bolum 9 tum istatistiksel dogrulama metriklerini gunluk mark-to-market equity ile hesaplar."""
    if not equity_points:
        return {
            "total_return_pct": 0.0, "cagr_pct": 0.0, "daily_sharpe": 0.0, "daily_sortino": 0.0,
            "calmar": 0.0, "max_dd_pct": 0.0, "profit_factor": 0.0, "win_rate_pct": 0.0,
            "avg_r": 0.0, "median_r": 0.0, "net_expectancy_usd": 0.0, "gross_bps": 0.0,
            "net_bps": 0.0, "comm_to_gross_pct": 0.0, "slip_to_gross_pct": 0.0,
            "funding_usd": 0.0, "raw_trades": 0, "effective_n": 0, "avg_hold_h": 0.0,
            "boot_sharpe_ci95": (0.0, 0.0), "boot_daily_bps_ci95": (0.0, 0.0), "dsr_prob": 0.0,
            "final_equity": initial_equity, "total_net_r": 0.0,
        }

    eq_df = pd.DataFrame(equity_points, columns=["ts_ms", "equity"]).sort_values("ts_ms")
    eq_df["dt"] = pd.to_datetime(eq_df["ts_ms"], unit="ms", utc=True)
    # Bar bazli gercek mark-to-market MaxDD
    peaks = eq_df["equity"].cummax()
    dd_series = ((peaks - eq_df["equity"]) / peaks.replace(0.0, np.nan)).fillna(0.0) * 100.0
    max_dd_pct = float(dd_series.max())

    # Gunluk UTC kapanis sermayesi -> gunluk getiriler
    daily_eq = eq_df.set_index("dt")["equity"].resample("1D").last().ffill().dropna()
    daily_rets = daily_eq.pct_change().dropna().to_numpy(dtype=float)

    final_eq = float(eq_df["equity"].iloc[-1])
    total_ret_pct = ((final_eq - initial_equity) / initial_equity) * 100.0
    days_span = max(1.0, (eq_df["dt"].iloc[-1] - eq_df["dt"].iloc[0]).total_seconds() / 86400.0)
    years = days_span / 365.0
    cagr_pct = (((final_eq / initial_equity) ** (1.0 / years)) - 1.0) * 100.0 if final_eq > 0 and years > 0.05 else total_ret_pct

    if len(daily_rets) >= 2:
        mu_d = float(np.mean(daily_rets))
        sd_d = float(np.std(daily_rets, ddof=1))
        down = daily_rets[daily_rets < 0.0]
        down_sd = float(np.sqrt(np.mean(down ** 2))) if len(down) > 0 else 0.0
        daily_sharpe = (mu_d / sd_d) * math.sqrt(365.0) if sd_d > 1e-12 else 0.0
        daily_sortino = (mu_d / down_sd) * math.sqrt(365.0) if down_sd > 1e-12 else 0.0
    else:
        daily_sharpe = 0.0
        daily_sortino = 0.0

    calmar = (cagr_pct / max_dd_pct) if max_dd_pct > 1e-9 else 0.0
    boot = moving_block_bootstrap_ci(daily_rets, block_len=5, n_boot=1000, seed=bootstrap_seed)
    dsr = deflated_sharpe_ratio(daily_rets, n_trials=n_trials)

    n = len(trades)
    if n == 0:
        return {
            "total_return_pct": total_ret_pct, "cagr_pct": cagr_pct, "daily_sharpe": daily_sharpe,
            "daily_sortino": daily_sortino, "calmar": calmar, "max_dd_pct": max_dd_pct,
            "profit_factor": 0.0, "win_rate_pct": 0.0, "avg_r": 0.0, "median_r": 0.0,
            "net_expectancy_usd": 0.0, "gross_bps": 0.0, "net_bps": 0.0,
            "comm_to_gross_pct": 0.0, "slip_to_gross_pct": 0.0, "funding_usd": 0.0,
            "raw_trades": 0, "effective_n": 0, "avg_hold_h": 0.0,
            "boot_sharpe_ci95": boot["sharpe_ci95"], "boot_daily_bps_ci95": boot["daily_bps_ci95"],
            "dsr_prob": dsr, "final_equity": final_eq, "total_net_r": 0.0,
        }

    rs = np.array([float(t["net_r"]) for t in trades], dtype=float)
    pnls = np.array([float(t["net_pnl_usd"]) for t in trades], dtype=float)
    gross_sum = sum(float(t["gross_pnl_usd"]) for t in trades)
    comm_sum = sum(float(t["commission_usd"]) for t in trades)
    slip_sum = sum(float(t["slippage_usd"]) for t in trades)
    fund_sum = sum(float(t["funding_usd"]) for t in trades)
    wins = pnls[pnls > 0.0]
    losses = -pnls[pnls < 0.0]
    pf = float(wins.sum() / losses.sum()) if losses.sum() > 0 else (99.0 if len(wins) > 0 else 0.0)
    wr = float((pnls > 0.0).mean() * 100.0)

    gross_bps_list = [
        (float(t["gross_pnl_usd"]) / max(1e-9, float(t["notional_usd"]))) * 10_000.0
        for t in trades
    ]
    net_bps_list = [
        (float(t["net_pnl_usd"]) / max(1e-9, float(t["notional_usd"]))) * 10_000.0
        for t in trades
    ]
    comm_to_gross = (comm_sum / abs(gross_sum) * 100.0) if abs(gross_sum) > 1e-9 else 0.0
    slip_to_gross = (slip_sum / abs(gross_sum) * 100.0) if abs(gross_sum) > 1e-9 else 0.0
    eff_n = effective_sample_size_clusters([int(t["entry_ts_ms"]) for t in trades], cluster_hours=24.0)
    avg_hold_h = float(np.mean([float(t["bars_held"]) * float(bar_hours) for t in trades]))

    return {
        "total_return_pct": total_ret_pct,
        "cagr_pct": cagr_pct,
        "daily_sharpe": daily_sharpe,
        "daily_sortino": daily_sortino,
        "calmar": calmar,
        "max_dd_pct": max_dd_pct,
        "profit_factor": pf,
        "win_rate_pct": wr,
        "avg_r": float(np.mean(rs)),
        "median_r": float(np.median(rs)),
        "net_expectancy_usd": float(np.mean(pnls)),
        "gross_bps": float(np.mean(gross_bps_list)),
        "net_bps": float(np.mean(net_bps_list)),
        "comm_to_gross_pct": comm_to_gross,
        "slip_to_gross_pct": slip_to_gross,
        "funding_usd": fund_sum,
        "raw_trades": n,
        "effective_n": eff_n,
        "avg_hold_h": avg_hold_h,
        "boot_sharpe_ci95": boot["sharpe_ci95"],
        "boot_daily_bps_ci95": boot["daily_bps_ci95"],
        "dsr_prob": dsr,
        "final_equity": final_eq,
        "total_net_r": float(np.sum(rs)),
    }
