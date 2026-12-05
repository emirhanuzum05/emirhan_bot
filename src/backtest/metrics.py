"""Backtest performans metrikleri ve kırılım analizi modülü.

Hesaplanan temel metrikler:
- İşlem sayısı, win rate, profit factor, expectancy ($ ve R), payoff oranı
- Günlük UTC getiriler üzerinden Sharpe ve Sortino oranları
- Max drawdown (% ve $), ardışık kazanç/kayıp serisi
- Brüt PnL -> Komisyon + Slippage + Funding -> Net PnL maliyet dökümü
- Varlık, yön, MTF uyum seviyesi ve 1h piyasa rejimi kırılımları
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import numpy as np

from src.backtest.engine import BacktestResult, CompletedTrade, EquityPoint


@dataclass(frozen=True)
class BreakdownStats:
    """Belirli bir alt grubun (varlık, yön, rejim vb.) özet performansı."""

    label: str
    trades: int
    win_rate_pct: float
    profit_factor: float
    net_pnl_usd: float
    avg_r: float


@dataclass(frozen=True)
class PerformanceMetrics:
    """Tam ve dürüst backtest performans özet nesnesi."""

    total_trades: int
    winning_trades: int
    losing_trades: int
    breakeven_trades: int
    win_rate_pct: float
    profit_factor: float
    expectancy_usd: float
    expectancy_r: float
    avg_win_usd: float
    avg_loss_usd: float
    avg_win_r: float
    avg_loss_r: float
    payoff_ratio: float
    gross_pnl_usd: float
    net_pnl_usd: float
    total_return_pct: float
    total_commission_usd: float
    total_slippage_usd: float
    total_funding_usd: float
    total_costs_usd: float
    sharpe_ratio: float
    sortino_ratio: float
    max_drawdown_pct: float
    max_drawdown_usd: float
    max_consecutive_wins: int
    max_consecutive_losses: int
    avg_holding_hours: float
    by_asset: dict[str, BreakdownStats] = field(default_factory=dict)
    by_direction: dict[str, BreakdownStats] = field(default_factory=dict)
    by_mtf_alignment: dict[str, BreakdownStats] = field(default_factory=dict)
    by_regime: dict[str, BreakdownStats] = field(default_factory=dict)


def _compute_profit_factor(pnls: list[float]) -> float:
    gross_profit = sum(p for p in pnls if p > 0.0)
    gross_loss = abs(sum(p for p in pnls if p < 0.0))
    if gross_loss == 0.0:
        return float("inf") if gross_profit > 0.0 else 0.0
    return gross_profit / gross_loss


def _compute_streaks(pnls: list[float]) -> tuple[int, int]:
    """En uzun ardışık kazanç ve ardışık kayıp serilerini hesaplar."""
    max_wins = 0
    max_losses = 0
    cur_wins = 0
    cur_losses = 0

    for p in pnls:
        if p > 1e-9:
            cur_wins += 1
            cur_losses = 0
            max_wins = max(max_wins, cur_wins)
        elif p < -1e-9:
            cur_losses += 1
            cur_wins = 0
            max_losses = max(max_losses, cur_losses)
        else:
            cur_wins = 0
            cur_losses = 0

    return max_wins, max_losses


def _compute_daily_sharpe_sortino(equity_curve: list[EquityPoint]) -> tuple[float, float]:
    """Günlük UTC kapanış sermayesi getirileri üzerinden yıllıklandırılmış Sharpe ve Sortino hesaplar."""
    if len(equity_curve) < 2:
        return 0.0, 0.0

    daily_equity: dict[date, float] = {}
    for pt in equity_curve:
        daily_equity[pt.timestamp_utc.date()] = pt.equity_usd

    ordered_days = sorted(daily_equity.keys())
    if len(ordered_days) < 3:
        return 0.0, 0.0

    eq_arr = np.array([daily_equity[d] for d in ordered_days], dtype=float)
    prev = eq_arr[:-1]
    curr = eq_arr[1:]
    valid = prev > 0.0
    if not np.any(valid):
        return 0.0, 0.0

    returns = (curr[valid] - prev[valid]) / prev[valid]
    if len(returns) < 2:
        return 0.0, 0.0

    mean_ret = float(np.mean(returns))
    std_ret = float(np.std(returns, ddof=1))
    ann_factor = float(np.sqrt(365.0))

    sharpe = (mean_ret / std_ret) * ann_factor if std_ret > 1e-12 else 0.0

    downside = np.minimum(returns, 0.0)
    downside_dev = float(np.sqrt(np.mean(downside ** 2)))
    if downside_dev > 1e-12:
        sortino = (mean_ret / downside_dev) * ann_factor
    else:
        sortino = float("inf") if mean_ret > 0.0 else 0.0

    return sharpe, sortino


def _compute_max_drawdown(equity_curve: list[EquityPoint]) -> tuple[float, float]:
    """Sermaye eğrisindeki maksimum yüzdesel ve dolar bazlı düşüşü hesaplar."""
    if not equity_curve:
        return 0.0, 0.0

    peak = equity_curve[0].equity_usd
    max_dd_usd = 0.0
    max_dd_pct = 0.0

    for pt in equity_curve:
        if pt.equity_usd > peak:
            peak = pt.equity_usd
        dd_usd = peak - pt.equity_usd
        dd_pct = (dd_usd / peak * 100.0) if peak > 0.0 else 0.0
        if dd_usd > max_dd_usd:
            max_dd_usd = dd_usd
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct

    return max_dd_pct, max_dd_usd


def _build_breakdown(
    trades: list[CompletedTrade],
    key_fn,
) -> dict[str, BreakdownStats]:
    """İşlemleri verilen anahtara göre gruplayıp BreakdownStats sözlüğü oluşturur."""
    buckets: dict[str, list[CompletedTrade]] = {}
    for t in trades:
        label = str(key_fn(t))
        buckets.setdefault(label, []).append(t)

    result: dict[str, BreakdownStats] = {}
    for label, group in sorted(buckets.items()):
        pnls = [t.net_pnl_usd for t in group]
        wins = sum(1 for p in pnls if p > 1e-9)
        result[label] = BreakdownStats(
            label=label,
            trades=len(group),
            win_rate_pct=(wins / len(group) * 100.0) if group else 0.0,
            profit_factor=_compute_profit_factor(pnls),
            net_pnl_usd=sum(pnls),
            avg_r=float(np.mean([t.r_multiple for t in group])) if group else 0.0,
        )
    return result


def compute_performance_metrics(result: BacktestResult) -> PerformanceMetrics:
    """BacktestResult nesnesinden tüm performans ve risk metriklerini hesaplar."""
    trades = result.trades
    total_trades = len(trades)
    max_dd_pct, max_dd_usd = _compute_max_drawdown(result.equity_curve)
    sharpe, sortino = _compute_daily_sharpe_sortino(result.equity_curve)

    total_return_pct = (
        ((result.final_equity_usd - result.initial_equity_usd) / result.initial_equity_usd) * 100.0
        if result.initial_equity_usd > 0.0
        else 0.0
    )

    if total_trades == 0:
        return PerformanceMetrics(
            total_trades=0,
            winning_trades=0,
            losing_trades=0,
            breakeven_trades=0,
            win_rate_pct=0.0,
            profit_factor=0.0,
            expectancy_usd=0.0,
            expectancy_r=0.0,
            avg_win_usd=0.0,
            avg_loss_usd=0.0,
            avg_win_r=0.0,
            avg_loss_r=0.0,
            payoff_ratio=0.0,
            gross_pnl_usd=0.0,
            net_pnl_usd=0.0,
            total_return_pct=total_return_pct,
            total_commission_usd=0.0,
            total_slippage_usd=0.0,
            total_funding_usd=0.0,
            total_costs_usd=0.0,
            sharpe_ratio=sharpe,
            sortino_ratio=sortino,
            max_drawdown_pct=max_dd_pct,
            max_drawdown_usd=max_dd_usd,
            max_consecutive_wins=0,
            max_consecutive_losses=0,
            avg_holding_hours=0.0,
        )

    net_pnls = [t.net_pnl_usd for t in trades]
    r_vals = [t.r_multiple for t in trades]

    wins = [t for t in trades if t.net_pnl_usd > 1e-9]
    losses = [t for t in trades if t.net_pnl_usd < -1e-9]
    breakevens = total_trades - len(wins) - len(losses)

    win_rate_pct = (len(wins) / total_trades) * 100.0
    profit_factor = _compute_profit_factor(net_pnls)
    expectancy_usd = float(np.mean(net_pnls))
    expectancy_r = float(np.mean(r_vals))

    avg_win_usd = float(np.mean([t.net_pnl_usd for t in wins])) if wins else 0.0
    avg_loss_usd = float(np.mean([t.net_pnl_usd for t in losses])) if losses else 0.0
    avg_win_r = float(np.mean([t.r_multiple for t in wins])) if wins else 0.0
    avg_loss_r = float(np.mean([t.r_multiple for t in losses])) if losses else 0.0
    payoff_ratio = (avg_win_usd / abs(avg_loss_usd)) if avg_loss_usd < 0.0 else 0.0

    gross_pnl = sum(t.gross_pnl_usd for t in trades)
    net_pnl = sum(net_pnls)
    tot_comm = sum(t.commission_usd for t in trades)
    tot_slip = sum(t.slippage_usd for t in trades)
    tot_fund = sum(t.funding_usd for t in trades)
    tot_costs = tot_comm + tot_slip + tot_fund

    max_con_wins, max_con_losses = _compute_streaks(net_pnls)
    avg_hold_hours = float(np.mean([t.bars_held * 0.25 for t in trades]))

    return PerformanceMetrics(
        total_trades=total_trades,
        winning_trades=len(wins),
        losing_trades=len(losses),
        breakeven_trades=breakevens,
        win_rate_pct=win_rate_pct,
        profit_factor=profit_factor,
        expectancy_usd=expectancy_usd,
        expectancy_r=expectancy_r,
        avg_win_usd=avg_win_usd,
        avg_loss_usd=avg_loss_usd,
        avg_win_r=avg_win_r,
        avg_loss_r=avg_loss_r,
        payoff_ratio=payoff_ratio,
        gross_pnl_usd=gross_pnl,
        net_pnl_usd=net_pnl,
        total_return_pct=total_return_pct,
        total_commission_usd=tot_comm,
        total_slippage_usd=tot_slip,
        total_funding_usd=tot_fund,
        total_costs_usd=tot_costs,
        sharpe_ratio=sharpe,
        sortino_ratio=sortino,
        max_drawdown_pct=max_dd_pct,
        max_drawdown_usd=max_dd_usd,
        max_consecutive_wins=max_con_wins,
        max_consecutive_losses=max_con_losses,
        avg_holding_hours=avg_hold_hours,
        by_asset=_build_breakdown(trades, lambda t: t.asset),
        by_direction=_build_breakdown(trades, lambda t: t.direction.value),
        by_mtf_alignment=_build_breakdown(trades, lambda t: t.mtf_alignment_level),
        by_regime=_build_breakdown(trades, lambda t: t.entry_regime_1h),
    )