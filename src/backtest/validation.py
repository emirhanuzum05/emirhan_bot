"""Kantitatif doğrulama laboratuvarı: Genişletilmiş metrikler, Monte Carlo,
Maliyet/Slippage Stres Testi, Kronolojik Train/Validation/Test ve Rejim Kıyaslaması.

Amaç: Tek bir 1 yıllık backtest rakamına güvenmeden stratejinin gerçek istatistiksel
üstünlüğünü (edge), sürtünme dayanıklılığını ve örneklem dışı istikrarını ölçmektir.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from typing import Any

import numpy as np
import pandas as pd

from src.backtest.engine import BacktestConfig, BacktestEngine, BacktestResult, CompletedTrade
from src.core.config import AssetProfile, RiskSettings, SafetySettings, StrategyConfig
from src.core.time_utils import ms_to_utc
from src.risk.models import SymbolTradingRules
from src.strategy.models import SignalDirection


@dataclass(frozen=True)
class GroupStats:
    """Belirli bir alt kırılım (varlık, yön, çıkış nedeni, rejim) istatistiği."""

    label: str
    trades: int
    win_rate_pct: float
    profit_factor: float
    gross_pnl_usd: float
    total_fees_usd: float
    total_slippage_usd: float
    net_pnl_usd: float
    expectancy_r: float
    avg_bars_held: float


@dataclass(frozen=True)
class ExtendedMetrics:
    """Master Prompt kapsamındaki 14 temel kantitatif performans metriği."""

    initial_equity_usd: float
    final_equity_usd: float
    net_profit_usd: float
    net_return_pct: float
    gross_pnl_usd: float
    total_fees_usd: float
    total_slippage_usd: float
    total_funding_usd: float
    total_costs_usd: float
    fee_to_gross_pct: float | None
    cost_to_gross_pct: float | None
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate_pct: float
    profit_factor: float
    sharpe_ratio: float
    sortino_ratio: float
    max_drawdown_pct: float
    max_drawdown_usd: float
    recovery_factor: float
    avg_win_usd: float
    avg_loss_usd: float
    avg_win_r: float
    avg_loss_r: float
    payoff_ratio: float
    expectancy_usd: float
    expectancy_r: float
    by_direction: dict[str, GroupStats] = field(default_factory=dict)
    by_asset: dict[str, GroupStats] = field(default_factory=dict)
    by_exit_reason: dict[str, GroupStats] = field(default_factory=dict)
    by_regime_1h: dict[str, GroupStats] = field(default_factory=dict)


@dataclass(frozen=True)
class MonteCarloResult:
    """Sıra değiştirme (shuffle) ve yeniden örnekleme (bootstrap) Monte Carlo sonuçları."""

    n_simulations: int
    n_trades: int
    shuffle_dd_median_pct: float
    shuffle_dd_p95_pct: float
    shuffle_dd_p99_pct: float
    prob_dd_over_20_pct: float
    prob_dd_over_30_pct: float
    prob_profitable_pct: float
    bootstrap_return_p05_pct: float
    bootstrap_return_median_pct: float
    bootstrap_return_p95_pct: float
    bootstrap_pf_p05: float
    bootstrap_pf_median: float
    bootstrap_pf_p95: float


@dataclass(frozen=True)
class StressScenarioResult:
    """Tek bir komisyon + slippage stres senaryosu çıktısı."""

    name: str
    maker_fee_bps: float
    taker_fee_bps: float
    slippage_bps: float
    metrics: ExtendedMetrics


@dataclass(frozen=True)
class SplitSegmentResult:
    """Kronolojik Train / Validation / Test dilimlerinden birinin performansı."""

    name: str
    start_utc: datetime
    end_utc: datetime
    metrics: ExtendedMetrics


@dataclass(frozen=True)
class AssetBenchmark:
    """Varlık bazlı Buy-and-Hold getirisi, çekilmesi ve rejim dağılımı."""

    asset: str
    symbol: str
    start_utc: datetime
    end_utc: datetime
    bars_15m: int
    buy_hold_return_pct: float
    buy_hold_max_dd_pct: float
    regime_4h_pct: dict[str, float]
    regime_1h_pct: dict[str, float]


def _compute_group_stats(label: str, trades: list[CompletedTrade]) -> GroupStats:
    n = len(trades)
    if n == 0:
        return GroupStats(label, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    wins = [t for t in trades if t.net_pnl_usd > 1e-9]
    losses = [t for t in trades if t.net_pnl_usd < -1e-9]
    sum_w = sum(t.net_pnl_usd for t in wins)
    sum_l = abs(sum(t.net_pnl_usd for t in losses))
    pf = (sum_w / sum_l) if sum_l > 1e-9 else (math.inf if sum_w > 0.0 else 0.0)

    return GroupStats(
        label=label,
        trades=n,
        win_rate_pct=(len(wins) / n) * 100.0,
        profit_factor=pf,
        gross_pnl_usd=sum(t.gross_pnl_usd for t in trades),
        total_fees_usd=sum(t.commission_usd for t in trades),
        total_slippage_usd=sum(t.slippage_usd for t in trades),
        net_pnl_usd=sum(t.net_pnl_usd for t in trades),
        expectancy_r=sum(t.r_multiple for t in trades) / n,
        avg_bars_held=sum(t.bars_held for t in trades) / n,
    )


def compute_extended_metrics(result: BacktestResult) -> ExtendedMetrics:
    """BacktestResult üzerinden tüm kantitatif metrikleri ve alt kırılımları hesaplar."""
    trades = result.trades
    init_eq = float(result.initial_equity_usd)
    final_eq = float(result.final_equity_usd)
    net_profit = final_eq - init_eq
    net_ret_pct = (net_profit / init_eq * 100.0) if init_eq > 0.0 else 0.0

    n = len(trades)
    wins = [t for t in trades if t.net_pnl_usd > 1e-9]
    losses = [t for t in trades if t.net_pnl_usd < -1e-9]

    gross_pnl = sum(t.gross_pnl_usd for t in trades)
    total_fees = sum(t.commission_usd for t in trades)
    total_slip = sum(t.slippage_usd for t in trades)
    total_fund = sum(t.funding_usd for t in trades)
    total_costs = total_fees + total_slip + total_fund

    fee_to_gross = (total_fees / gross_pnl * 100.0) if gross_pnl > 1e-9 else None
    cost_to_gross = (total_costs / gross_pnl * 100.0) if gross_pnl > 1e-9 else None

    sum_w = sum(t.net_pnl_usd for t in wins)
    sum_l = abs(sum(t.net_pnl_usd for t in losses))
    pf = (sum_w / sum_l) if sum_l > 1e-9 else (math.inf if sum_w > 0.0 else 0.0)
    win_rate = (len(wins) / n * 100.0) if n > 0 else 0.0

    avg_win_usd = (sum_w / len(wins)) if wins else 0.0
    avg_loss_usd = (sum(t.net_pnl_usd for t in losses) / len(losses)) if losses else 0.0
    avg_win_r = (sum(t.r_multiple for t in wins) / len(wins)) if wins else 0.0
    avg_loss_r = (sum(t.r_multiple for t in losses) / len(losses)) if losses else 0.0
    payoff = (avg_win_usd / abs(avg_loss_usd)) if abs(avg_loss_usd) > 1e-9 else 0.0
    exp_usd = (sum(t.net_pnl_usd for t in trades) / n) if n > 0 else 0.0
    exp_r = (sum(t.r_multiple for t in trades) / n) if n > 0 else 0.0

    # Max Drawdown ($ ve %) + günlük UTC getiri serisi (Sharpe & Sortino)
    peak_eq = init_eq
    max_dd_usd = 0.0
    max_dd_pct = 0.0
    daily_eq: dict[str, float] = {}

    for pt in result.equity_curve:
        eq = float(pt.equity_usd)
        if eq > peak_eq:
            peak_eq = eq
        dd_u = peak_eq - eq
        dd_p = (dd_u / peak_eq * 100.0) if peak_eq > 0.0 else 0.0
        if dd_u > max_dd_usd:
            max_dd_usd = dd_u
        if dd_p > max_dd_pct:
            max_dd_pct = dd_p
        daily_eq[pt.timestamp_utc.strftime("%Y-%m-%d")] = eq

    # Equity curve boşsa işlemlerden kümülatif seri oluştur
    if not result.equity_curve and trades:
        running = init_eq
        for tr in trades:
            running += tr.net_pnl_usd
            if running > peak_eq:
                peak_eq = running
            dd_u = peak_eq - running
            dd_p = (dd_u / peak_eq * 100.0) if peak_eq > 0.0 else 0.0
            max_dd_usd = max(max_dd_usd, dd_u)
            max_dd_pct = max(max_dd_pct, dd_p)

    recovery_factor = (
        (net_profit / max_dd_usd)
        if max_dd_usd > 1e-9
        else (math.inf if net_profit > 0.0 else 0.0)
    )

    sharpe = 0.0
    sortino = 0.0
    if len(daily_eq) >= 2:
        eq_vals = np.array([daily_eq[d] for d in sorted(daily_eq.keys())], dtype=float)
        prev = eq_vals[:-1]
        valid = prev > 1e-9
        if np.any(valid):
            rets = (eq_vals[1:][valid] - prev[valid]) / prev[valid]
            if len(rets) >= 2:
                mean_r = float(np.mean(rets))
                std_r = float(np.std(rets, ddof=1))
                if std_r > 1e-12:
                    sharpe = (mean_r / std_r) * math.sqrt(365.0)
                downside_dev = float(np.sqrt(np.mean(np.minimum(rets, 0.0) ** 2)))
                if downside_dev > 1e-12:
                    sortino = (mean_r / downside_dev) * math.sqrt(365.0)

    by_direction = {
        d.value: _compute_group_stats(d.value, [t for t in trades if t.direction == d])
        for d in (SignalDirection.LONG, SignalDirection.SHORT)
    }
    by_asset = {
        a: _compute_group_stats(a, [t for t in trades if t.asset == a])
        for a in sorted({t.asset for t in trades})
    }
    by_exit = {
        r: _compute_group_stats(r, [t for t in trades if t.exit_reason == r])
        for r in sorted({t.exit_reason for t in trades})
    }
    by_regime = {
        reg: _compute_group_stats(reg, [t for t in trades if t.entry_regime_1h == reg])
        for reg in sorted({t.entry_regime_1h for t in trades})
    }

    return ExtendedMetrics(
        initial_equity_usd=init_eq,
        final_equity_usd=final_eq,
        net_profit_usd=net_profit,
        net_return_pct=net_ret_pct,
        gross_pnl_usd=gross_pnl,
        total_fees_usd=total_fees,
        total_slippage_usd=total_slip,
        total_funding_usd=total_fund,
        total_costs_usd=total_costs,
        fee_to_gross_pct=fee_to_gross,
        cost_to_gross_pct=cost_to_gross,
        total_trades=n,
        winning_trades=len(wins),
        losing_trades=len(losses),
        win_rate_pct=win_rate,
        profit_factor=pf,
        sharpe_ratio=sharpe,
        sortino_ratio=sortino,
        max_drawdown_pct=max_dd_pct,
        max_drawdown_usd=max_dd_usd,
        recovery_factor=recovery_factor,
        avg_win_usd=avg_win_usd,
        avg_loss_usd=avg_loss_usd,
        avg_win_r=avg_win_r,
        avg_loss_r=avg_loss_r,
        payoff_ratio=payoff,
        expectancy_usd=exp_usd,
        expectancy_r=exp_r,
        by_direction=by_direction,
        by_asset=by_asset,
        by_exit_reason=by_exit,
        by_regime_1h=by_regime,
    )


def run_monte_carlo_simulation(
    trades: list[CompletedTrade],
    initial_equity_usd: float = 1000.0,
    n_simulations: int = 1000,
    seed: int = 42,
) -> MonteCarloResult:
    """İşlem sırası karıştırma (shuffle) ve bootstrap yeniden örneklemesiyle risk/üstünlük testi."""
    n = len(trades)
    if n == 0 or n_simulations <= 0 or initial_equity_usd <= 0.0:
        return MonteCarloResult(
            n_simulations=n_simulations,
            n_trades=n,
            shuffle_dd_median_pct=0.0,
            shuffle_dd_p95_pct=0.0,
            shuffle_dd_p99_pct=0.0,
            prob_dd_over_20_pct=0.0,
            prob_dd_over_30_pct=0.0,
            prob_profitable_pct=0.0,
            bootstrap_return_p05_pct=0.0,
            bootstrap_return_median_pct=0.0,
            bootstrap_return_p95_pct=0.0,
            bootstrap_pf_p05=0.0,
            bootstrap_pf_median=0.0,
            bootstrap_pf_p95=0.0,
        )

    rng = np.random.default_rng(seed)
    pnls = np.array([t.net_pnl_usd for t in trades], dtype=float)

    shuffle_dds = np.empty(n_simulations, dtype=float)
    boot_returns = np.empty(n_simulations, dtype=float)
    boot_pfs = np.empty(n_simulations, dtype=float)

    for i in range(n_simulations):
        # 1. Sıra riski (permutation -> aynı işlemler farklı sırada gelirse max DD ne olur?)
        perm = rng.permutation(pnls)
        curve = np.empty(n + 1, dtype=float)
        curve[0] = initial_equity_usd
        curve[1:] = initial_equity_usd + np.cumsum(perm)
        peaks = np.maximum.accumulate(curve)
        dds = (peaks - curve) / np.maximum(peaks, 1e-9) * 100.0
        shuffle_dds[i] = float(np.max(dds))

        # 2. İstatistiksel kenar güven aralığı (bootstrap with replacement)
        sample = rng.choice(pnls, size=n, replace=True)
        boot_returns[i] = float(np.sum(sample) / initial_equity_usd * 100.0)
        w_sum = float(np.sum(sample[sample > 0.0]))
        l_sum = float(abs(np.sum(sample[sample < 0.0])))
        boot_pfs[i] = (w_sum / l_sum) if l_sum > 1e-9 else (10.0 if w_sum > 0.0 else 0.0)

    return MonteCarloResult(
        n_simulations=n_simulations,
        n_trades=n,
        shuffle_dd_median_pct=float(np.percentile(shuffle_dds, 50)),
        shuffle_dd_p95_pct=float(np.percentile(shuffle_dds, 95)),
        shuffle_dd_p99_pct=float(np.percentile(shuffle_dds, 99)),
        prob_dd_over_20_pct=float(np.mean(shuffle_dds >= 20.0) * 100.0),
        prob_dd_over_30_pct=float(np.mean(shuffle_dds >= 30.0) * 100.0),
        prob_profitable_pct=float(np.mean(boot_returns > 0.0) * 100.0),
        bootstrap_return_p05_pct=float(np.percentile(boot_returns, 5)),
        bootstrap_return_median_pct=float(np.percentile(boot_returns, 50)),
        bootstrap_return_p95_pct=float(np.percentile(boot_returns, 95)),
        bootstrap_pf_p05=float(np.percentile(boot_pfs, 5)),
        bootstrap_pf_median=float(np.percentile(boot_pfs, 50)),
        bootstrap_pf_p95=float(np.percentile(boot_pfs, 95)),
    )


def run_chronological_tvt_split(
    assets_frames: dict[str, dict[str, pd.DataFrame]],
    asset_profiles: dict[str, AssetProfile],
    strategy_cfg: StrategyConfig,
    risk_cfg: RiskSettings,
    safety_cfg: SafetySettings,
    backtest_cfg: BacktestConfig,
    funding_by_asset: dict[str, pd.DataFrame] | None = None,
    symbol_rules: dict[str, SymbolTradingRules] | None = None,
    train_ratio: float = 0.50,
    val_ratio: float = 0.25,
) -> list[SplitSegmentResult]:
    """Zaman çizelgesini kesin kronolojik Train / Validation / Test (50/25/25) dilimlerine böler."""
    ts_set: set[int] = set()
    for frames in assets_frames.values():
        df_15m = frames["15m"]
        if len(df_15m) > backtest_cfg.warmup_bars_15m:
            for ts in df_15m["open_time_ms"].iloc[backtest_cfg.warmup_bars_15m :].to_numpy():
                ts_set.add(int(ts))

    timeline = sorted(ts_set)
    if len(timeline) < 30:
        return []

    n = len(timeline)
    idx_train_end = max(1, int(n * train_ratio) - 1)
    idx_val_end = max(idx_train_end + 1, int(n * (train_ratio + val_ratio)) - 1)
    idx_val_end = min(idx_val_end, n - 2)

    segments = [
        ("TRAIN (50%)", timeline[0], timeline[idx_train_end]),
        ("VALIDATION (25%)", timeline[idx_train_end + 1], timeline[idx_val_end]),
        ("TEST / HOLDOUT (25%)", timeline[idx_val_end + 1], timeline[-1]),
    ]

    results: list[SplitSegmentResult] = []
    for seg_name, s_ms, e_ms in segments:
        engine = BacktestEngine(
            strategy_cfg=strategy_cfg,
            risk_cfg=risk_cfg,
            safety_cfg=safety_cfg,
            backtest_cfg=backtest_cfg,
            symbol_rules=symbol_rules,
        )
        res = engine.run(
            assets_frames=assets_frames,
            asset_profiles=asset_profiles,
            funding_by_asset=funding_by_asset,
            start_time_ms=s_ms,
            end_time_ms=e_ms,
        )
        results.append(
            SplitSegmentResult(
                name=seg_name,
                start_utc=ms_to_utc(s_ms),
                end_utc=ms_to_utc(e_ms),
                metrics=compute_extended_metrics(res),
            )
        )

    return results


def run_cost_and_slippage_stress_test(
    assets_frames: dict[str, dict[str, pd.DataFrame]],
    asset_profiles: dict[str, AssetProfile],
    strategy_cfg: StrategyConfig,
    risk_cfg: RiskSettings,
    safety_cfg: SafetySettings,
    base_cfg: BacktestConfig,
    funding_by_asset: dict[str, pd.DataFrame] | None = None,
    symbol_rules: dict[str, SymbolTradingRules] | None = None,
) -> list[StressScenarioResult]:
    """Komisyon ve slippage artışlarına karşı stratejinin hayatta kalma testini çalıştırır."""
    base_costs = base_cfg.costs
    scenarios = [
        ("Baz Senaryo (1.0x Fee, 3 bps Slip)", 1.0, base_costs.slippage_bps),
        ("Yüksek Kayma (1.0x Fee, 6 bps Slip)", 1.0, max(6.0, base_costs.slippage_bps * 2.0)),
        ("Orta Stres (1.5x Fee, 6 bps Slip)", 1.5, max(6.0, base_costs.slippage_bps * 2.0)),
        ("Ağır Stres (2.0x Fee, 10 bps Slip)", 2.0, max(10.0, base_costs.slippage_bps * 3.0)),
    ]

    out: list[StressScenarioResult] = []
    for name, fee_mult, slip_bps in scenarios:
        stressed_costs = replace(
            base_costs,
            maker_fee_rate=base_costs.maker_fee_rate * fee_mult,
            taker_fee_rate=base_costs.taker_fee_rate * fee_mult,
            slippage_bps=slip_bps,
        )
        stressed_cfg = replace(base_cfg, costs=stressed_costs)
        engine = BacktestEngine(
            strategy_cfg=strategy_cfg,
            risk_cfg=risk_cfg,
            safety_cfg=safety_cfg,
            backtest_cfg=stressed_cfg,
            symbol_rules=symbol_rules,
        )
        res = engine.run(
            assets_frames=assets_frames,
            asset_profiles=asset_profiles,
            funding_by_asset=funding_by_asset,
        )
        out.append(
            StressScenarioResult(
                name=name,
                maker_fee_bps=stressed_costs.maker_fee_rate * 10_000.0,
                taker_fee_bps=stressed_costs.taker_fee_rate * 10_000.0,
                slippage_bps=slip_bps,
                metrics=compute_extended_metrics(res),
            )
        )
    return out


def compute_buy_and_hold_benchmark(
    assets_frames: dict[str, dict[str, pd.DataFrame]],
    asset_profiles: dict[str, AssetProfile],
    warmup_bars_15m: int = 210,
) -> list[AssetBenchmark]:
    """Her varlığın test penceresindeki Buy-and-Hold getirisini ve 4h/1h rejim dağılımını hesaplar."""
    benchmarks: list[AssetBenchmark] = []

    for asset_name in sorted(assets_frames.keys()):
        frames = assets_frames[asset_name]
        df_15m = frames["15m"]
        if len(df_15m) <= warmup_bars_15m + 1:
            continue

        eval_15m = df_15m.iloc[warmup_bars_15m:]
        start_ms = int(eval_15m["open_time_ms"].iloc[0])
        end_ms = int(eval_15m["close_time_ms"].iloc[-1])

        closes = eval_15m["close"].to_numpy(dtype=float)
        bh_ret = ((closes[-1] - closes[0]) / closes[0] * 100.0) if closes[0] > 0.0 else 0.0
        peaks = np.maximum.accumulate(closes)
        bh_dd = float(np.max((peaks - closes) / np.maximum(peaks, 1e-9) * 100.0))

        def _regime_dist(df_tf: pd.DataFrame) -> dict[str, float]:
            sub = df_tf[
                (df_tf["close_time_ms"] >= start_ms) & (df_tf["close_time_ms"] <= end_ms)
            ]
            if sub.empty or "regime" not in sub.columns:
                return {}
            counts = sub["regime"].value_counts(normalize=True) * 100.0
            return {str(k): round(float(v), 1) for k, v in counts.items()}

        benchmarks.append(
            AssetBenchmark(
                asset=asset_name,
                symbol=asset_profiles[asset_name].symbol.upper(),
                start_utc=ms_to_utc(start_ms),
                end_utc=ms_to_utc(end_ms),
                bars_15m=len(eval_15m),
                buy_hold_return_pct=bh_ret,
                buy_hold_max_dd_pct=bh_dd,
                regime_4h_pct=_regime_dist(frames["4h"]),
                regime_1h_pct=_regime_dist(frames["1h"]),
            )
        )

    return benchmarks


def _fmt_pf(pf: float) -> str:
    return "INF" if math.isinf(pf) else f"{pf:.2f}"


def _fmt_rf(rf: float) -> str:
    return "INF" if math.isinf(rf) else f"{rf:.2f}"


def format_validation_lab_report(
    title: str,
    metrics: ExtendedMetrics,
    benchmarks: list[AssetBenchmark],
    tvt_segments: list[SplitSegmentResult],
    monte_carlo: MonteCarloResult,
    stress_results: list[StressScenarioResult],
    wf_summary_lines: list[str] | None = None,
) -> str:
    """Tüm doğrulama laboratuvarı bulgularını okunaklı tek raporda birleştirir."""
    lines: list[str] = [
        "==========================================================================",
        f"KANTİTATİF DOĞRULAMA LABORATUVARI — {title}",
        "==========================================================================",
    ]

    if benchmarks:
        lines.append("1) PİYASA REJİMİ & BUY-AND-HOLD KIYASLAMASI (VERİTABANI GERÇEĞİ)")
        for b in benchmarks:
            r4 = b.regime_4h_pct
            lines.append(
                f"  {b.asset:<6} ({b.symbol:<8}) | {b.start_utc.strftime('%Y-%m-%d')}->{b.end_utc.strftime('%Y-%m-%d')} | "
                f"B&H: %{b.buy_hold_return_pct:+6.1f} (DD:%{b.buy_hold_max_dd_pct:4.1f}) | "
                f"4h: UP=%{r4.get('TREND_UP', 0):4.1f} DN=%{r4.get('TREND_DOWN', 0):4.1f} RNG=%{r4.get('RANGING', 0):4.1f}"
            )
        lines.append("--------------------------------------------------------------------------")

    fee_ratio_txt = f"%{metrics.fee_to_gross_pct:.1f}" if metrics.fee_to_gross_pct is not None else "N/A (Brüt<=0)"
    cost_ratio_txt = f"%{metrics.cost_to_gross_pct:.1f}" if metrics.cost_to_gross_pct is not None else "N/A (Brüt<=0)"

    lines.extend(
        [
            "2) 14 TEMEL PERFORMANS METRİĞİ (REFERANS KOŞU)",
            f"  Net Profit / Getiri  : ${metrics.net_profit_usd:+.2f} (%{metrics.net_return_pct:+.2f}) | Bitiş: ${metrics.final_equity_usd:.2f}",
            f"  Profit Factor        : {_fmt_pf(metrics.profit_factor)} | Recovery Factor: {_fmt_rf(metrics.recovery_factor)}",
            f"  Sharpe / Sortino     : {metrics.sharpe_ratio:.2f} / {metrics.sortino_ratio:.2f}",
            f"  Max Drawdown         : %{metrics.max_drawdown_pct:.2f} (${metrics.max_drawdown_usd:.2f})",
            f"  Total Trades / WR    : {metrics.total_trades} ({metrics.winning_trades}W / {metrics.losing_trades}L) | Win Rate: %{metrics.win_rate_pct:.2f}",
            f"  Avg Win / Avg Loss   : ${metrics.avg_win_usd:+.2f} ({metrics.avg_win_r:+.2f}R) / ${metrics.avg_loss_usd:+.2f} ({metrics.avg_loss_r:+.2f}R) | Payoff: {metrics.payoff_ratio:.2f}",
            f"  Expectancy / Trade   : ${metrics.expectancy_usd:+.2f} ({metrics.expectancy_r:+.3f}R)",
            f"  Brüt PnL / Maliyet   : Brüt=${metrics.gross_pnl_usd:+.2f} | Fee=-${metrics.total_fees_usd:.2f} | Slip=-${metrics.total_slippage_usd:.2f} | Fund=${-metrics.total_funding_usd:+.2f}",
            f"  Fee/Gross & Cost/Grs : Fee/Gross={fee_ratio_txt} | Toplam Maliyet/Gross={cost_ratio_txt}",
            "--------------------------------------------------------------------------",
            "  --- LONG / SHORT Kırılımı ---",
        ]
    )
    for d_key in ("LONG", "SHORT"):
        g = metrics.by_direction.get(d_key)
        if g:
            lines.append(
                f"  {g.label:<8} | İşlem: {g.trades:<3} | WR: %{g.win_rate_pct:5.1f} | PF: {_fmt_pf(g.profit_factor):<5} | "
                f"Brüt: ${g.gross_pnl_usd:+7.2f} | Fee+Slip: -${g.total_fees_usd + g.total_slippage_usd:6.2f} | Net: ${g.net_pnl_usd:+7.2f} | Ort: {g.expectancy_r:+.2f}R"
            )

    lines.append("  --- Varlık Bazlı Kırılım ---")
    for a_key, g in metrics.by_asset.items():
        lines.append(
            f"  {g.label:<8} | İşlem: {g.trades:<3} | WR: %{g.win_rate_pct:5.1f} | PF: {_fmt_pf(g.profit_factor):<5} | "
            f"Brüt: ${g.gross_pnl_usd:+7.2f} | Fee+Slip: -${g.total_fees_usd + g.total_slippage_usd:6.2f} | Net: ${g.net_pnl_usd:+7.2f} | Ort: {g.expectancy_r:+.2f}R"
        )

    lines.append("  --- Çıkış Nedeni & 1h Rejim Kırılımı ---")
    for r_key, g in metrics.by_exit_reason.items():
        lines.append(
            f"  EXIT {g.label:<16} | İşlem: {g.trades:<3} | Net: ${g.net_pnl_usd:+7.2f} | Ort: {g.expectancy_r:+.2f}R | Ort Bar: {g.avg_bars_held:4.1f}"
        )
    for reg_key, g in metrics.by_regime_1h.items():
        lines.append(
            f"  1H   {g.label:<16} | İşlem: {g.trades:<3} | WR: %{g.win_rate_pct:5.1f} | PF: {_fmt_pf(g.profit_factor):<5} | Net: ${g.net_pnl_usd:+7.2f}"
        )

    if tvt_segments:
        lines.append("--------------------------------------------------------------------------")
        lines.append("3) KRONOLOJİK TRAIN (50%) / VALIDATION (25%) / TEST (25%)")
        for seg in tvt_segments:
            m = seg.metrics
            lines.append(
                f"  {seg.name:<22} ({seg.start_utc.strftime('%y-%m-%d')}..{seg.end_utc.strftime('%y-%m-%d')}) | "
                f"N={m.total_trades:<3} | WR=%{m.win_rate_pct:4.1f} | PF={_fmt_pf(m.profit_factor):<4} | "
                f"Net=${m.net_profit_usd:+7.2f} | DD=%{m.max_drawdown_pct:4.1f} | RF={_fmt_rf(m.recovery_factor)}"
            )

    if wf_summary_lines:
        lines.append("--------------------------------------------------------------------------")
        lines.append("4) DÜZELTİLMİŞ WALK-FORWARD (3 KATMANLI OOS)")
        lines.extend(wf_summary_lines)

    lines.extend(
        [
            "--------------------------------------------------------------------------",
            f"5) MONTE CARLO SİMÜLASYONU ({monte_carlo.n_simulations} KOŞU | N={monte_carlo.n_trades} İŞLEM)",
            f"  Sıra Riski (Shuffle) Max DD : Medyan=%{monte_carlo.shuffle_dd_median_pct:.1f} | P95=%{monte_carlo.shuffle_dd_p95_pct:.1f} | P99=%{monte_carlo.shuffle_dd_p99_pct:.1f}",
            f"  Derin Çekilme Olasılığı     : P(DD>=20%)=%{monte_carlo.prob_dd_over_20_pct:.1f} | P(DD>=30%)=%{monte_carlo.prob_dd_over_30_pct:.1f}",
            f"  Bootstrap Kârlılık Olasılığı: P(Net>0)=%{monte_carlo.prob_profitable_pct:.1f}",
            f"  Bootstrap Getiri %90 Aralığı: P05=%{monte_carlo.bootstrap_return_p05_pct:+.1f} | Medyan=%{monte_carlo.bootstrap_return_median_pct:+.1f} | P95=%{monte_carlo.bootstrap_return_p95_pct:+.1f}",
            f"  Bootstrap Profit Factor     : P05={monte_carlo.bootstrap_pf_p05:.2f} | Medyan={monte_carlo.bootstrap_pf_median:.2f} | P95={monte_carlo.bootstrap_pf_p95:.2f}",
        ]
    )

    if stress_results:
        lines.append("--------------------------------------------------------------------------")
        lines.append("6) MALİYET VE SLIPPAGE STRES TESTİ")
        for sc in stress_results:
            m = sc.metrics
            lines.append(
                f"  {sc.name:<36} | N={m.total_trades:<3} | PF={_fmt_pf(m.profit_factor):<4} | "
                f"Net=${m.net_profit_usd:+7.2f} (%{m.net_return_pct:+5.1f}) | DD=%{m.max_drawdown_pct:4.1f} | RF={_fmt_rf(m.recovery_factor)}"
            )

    lines.append("==========================================================================")
    return "\n".join(lines)


def serialize_validation_snapshot(
    title: str,
    metrics: ExtendedMetrics,
    monte_carlo: MonteCarloResult,
    tvt_segments: list[SplitSegmentResult],
    stress_results: list[StressScenarioResult],
) -> dict[str, Any]:
    """Sonraki fazlarla objektif karşılaştırma için JSON-uyumlu özet sözlüğü üretir."""
    def _clean(obj: Any) -> Any:
        if isinstance(obj, float):
            if math.isinf(obj):
                return "INF"
            if math.isnan(obj):
                return None
            return round(obj, 4)
        if isinstance(obj, datetime):
            return obj.isoformat()
        if isinstance(obj, dict):
            return {k: _clean(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_clean(v) for v in obj]
        return obj

    return _clean(
        {
            "title": title,
            "metrics": asdict(metrics),
            "monte_carlo": asdict(monte_carlo),
            "tvt": [
                {
                    "name": s.name,
                    "start_utc": s.start_utc,
                    "end_utc": s.end_utc,
                    "net_profit_usd": s.metrics.net_profit_usd,
                    "profit_factor": s.metrics.profit_factor,
                    "recovery_factor": s.metrics.recovery_factor,
                    "total_trades": s.metrics.total_trades,
                    "win_rate_pct": s.metrics.win_rate_pct,
                    "max_drawdown_pct": s.metrics.max_drawdown_pct,
                }
                for s in tvt_segments
            ],
            "stress": [
                {
                    "name": sc.name,
                    "net_profit_usd": sc.metrics.net_profit_usd,
                    "profit_factor": sc.metrics.profit_factor,
                    "recovery_factor": sc.metrics.recovery_factor,
                    "max_drawdown_pct": sc.metrics.max_drawdown_pct,
                }
                for sc in stress_results
            ],
        }
    )