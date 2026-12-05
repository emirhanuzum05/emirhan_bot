"""Backtest metin raporu, CSV dışa aktarımı ve equity curve grafiği modülü."""

from __future__ import annotations

import csv
import math
from pathlib import Path

from src.backtest.engine import BacktestResult, CompletedTrade
from src.backtest.metrics import BreakdownStats, PerformanceMetrics
from src.backtest.walk_forward import WalkForwardReport


def _fmt_ratio(val: float) -> str:
    if math.isinf(val):
        return "INF (kayıp yok)"
    return f"{val:.2f}"


def _format_breakdown_section(title: str, stats: dict[str, BreakdownStats]) -> list[str]:
    lines = [f"--- {title} ---"]
    if not stats:
        lines.append("  Veri yok.")
        return lines
    for st in stats.values():
        lines.append(
            f"  {st.label:<16} | İşlem: {st.trades:<3} | WinRate: %{st.win_rate_pct:>5.1f} | "
            f"PF: {_fmt_ratio(st.profit_factor):<6} | Net PnL: ${st.net_pnl_usd:>+8.2f} | "
            f"Ort R: {st.avg_r:>+5.2f}R"
        )
    return lines


def _build_honest_diagnosis(
    metrics: PerformanceMetrics,
    wf_report: WalkForwardReport | None,
) -> list[str]:
    """Sonuçları makyajlamadan dürüstçe değerlendiren otomatik tanı bölümü."""
    notes: list[str] = []

    if metrics.total_trades == 0:
        notes.append(
            "Bu pencerede hiç işlem açılmadı. MTF ve skor filtreleri mevcut piyasa "
            "koşullarında çok sıkı kalmış veya veri penceresi kısa olabilir."
        )
        return notes

    if metrics.net_pnl_usd < 0.0 or metrics.profit_factor < 1.0:
        notes.append(
            f"DÜRÜST DEĞERLENDİRME: Strateji bu dönemde NET ZARAR (${metrics.net_pnl_usd:+.2f}, "
            f"PF={_fmt_ratio(metrics.profit_factor)}) üretmiştir. Mevcut haliyle canlı sermaye "
            "ile çalıştırılmaya UYGUN DEĞİLDİR."
        )
        if metrics.gross_pnl_usd > 0.0 and metrics.net_pnl_usd < 0.0:
            notes.append(
                f"  -> Kök neden ipucu: Brüt kâr pozitif (${metrics.gross_pnl_usd:+.2f}) ama "
                f"maliyetler (${metrics.total_costs_usd:.2f}) kârı silmiş. Daha seçici giriş veya "
                "daha geniş hedef (R:R) gerekir."
            )
    elif metrics.profit_factor < 1.25:
        notes.append(
            f"DÜRÜST DEĞERLENDİRME: Strateji kârlı (${metrics.net_pnl_usd:+.2f}) ancak kenar "
            f"(edge) ince (PF={_fmt_ratio(metrics.profit_factor)}). Canlıdaki ekstra sürtünmeler "
            "bu marjı kolayca eritebilir; paper trading ve daha uzun veri testi şarttır."
        )
    else:
        notes.append(
            f"DÜRÜST DEĞERLENDİRME: Strateji bu örneklemde pozitif beklenti "
            f"({metrics.expectancy_r:+.2f}R, PF={_fmt_ratio(metrics.profit_factor)}) üretti. "
            "Ancak geçmiş performans gelecek kârı garanti etmez; uzun süreli OOS ve paper trading zorunludur."
        )

    # En çok zarar yazan varlığı özellikle işaretle
    if metrics.by_asset:
        worst_asset = min(metrics.by_asset.values(), key=lambda s: s.net_pnl_usd)
        if worst_asset.net_pnl_usd < 0.0:
            notes.append(
                f"  -> En zayıf varlık: {worst_asset.label} ({worst_asset.trades} işlem, "
                f"Net: ${worst_asset.net_pnl_usd:+.2f}, WinRate: %{worst_asset.win_rate_pct:.1f})."
            )

    if wf_report is not None and wf_report.overfitting_warnings:
        notes.append("  -> Walk-Forward / İstatistik Uyarıları:")
        for w in wf_report.overfitting_warnings:
            notes.append(f"     * {w}")

    return notes


def format_backtest_report(
    result: BacktestResult,
    metrics: PerformanceMetrics,
    wf_report: WalkForwardReport | None = None,
) -> str:
    """Tüm backtest sonuçlarını okunaklı, şeffaf Türkçe rapor metnine dönüştürür."""
    start_str = result.start_utc.strftime("%Y-%m-%d %H:%M UTC") if result.start_utc else "-"
    end_str = result.end_utc.strftime("%Y-%m-%d %H:%M UTC") if result.end_utc else "-"

    lines: list[str] = [
        "====================================================================",
        "FAZ 6 BACKTEST PERFORMANS RAPORU (MALİYETLİ & LOOK-AHEAD'SİZ)",
        "====================================================================",
        f"Dönem (UTC)          : {start_str} -> {end_str}",
        f"Başlangıç -> Bitiş   : ${result.initial_equity_usd:.2f} -> ${result.final_equity_usd:.2f} "
        f"(Net Getiri: %{metrics.total_return_pct:+.2f})",
        f"Sinyal Hunisi        : Üretilen={result.signals_generated} | "
        f"Risk Onaylı={result.signals_approved} | Risk Ret={result.signals_rejected_by_risk} | "
        f"Açılış Boşluğu Atlanan={result.signals_skipped_gap}",
        "--------------------------------------------------------------------",
        f"Toplam İşlem         : {metrics.total_trades} "
        f"(Kazanan: {metrics.winning_trades}, Kaybeden: {metrics.losing_trades}, Başabaş: {metrics.breakeven_trades})",
        f"Win Rate             : %{metrics.win_rate_pct:.2f}",
        f"Profit Factor        : {_fmt_ratio(metrics.profit_factor)}",
        f"Expectancy (Beklenti): ${metrics.expectancy_usd:+.2f} / işlem ({metrics.expectancy_r:+.3f}R)",
        f"Ort. Kazanç / Kayıp  : ${metrics.avg_win_usd:+.2f} ({metrics.avg_win_r:+.2f}R) / "
        f"${metrics.avg_loss_usd:+.2f} ({metrics.avg_loss_r:+.2f}R) | Payoff: {metrics.payoff_ratio:.2f}",
        f"Sharpe / Sortino     : {_fmt_ratio(metrics.sharpe_ratio)} / {_fmt_ratio(metrics.sortino_ratio)} (günlük UTC getiri)",
        f"Max Drawdown         : %{metrics.max_drawdown_pct:.2f} (${metrics.max_drawdown_usd:.2f})",
        f"Ardışık Seri         : Max Kazanç={metrics.max_consecutive_wins} | Max Kayıp={metrics.max_consecutive_losses}",
        f"Ort. Taşıma Süresi   : {metrics.avg_holding_hours:.1f} saat",
        "--------------------------------------------------------------------",
        "MALİYET DÖKÜMÜ (ŞEFFAF MUHASEBE)",
        f"  Brüt PnL (slippage öncesi) : ${metrics.gross_pnl_usd:+.2f}",
        f"  (-) Komisyon               : -${metrics.total_commission_usd:.2f}",
        f"  (-) Slippage               : -${metrics.total_slippage_usd:.2f}",
        f"  (-) Funding (net)          : ${-metrics.total_funding_usd:+.2f}",
        f"  (=) NET PnL                : ${metrics.net_pnl_usd:+.2f}",
        "--------------------------------------------------------------------",
    ]

    if result.rejection_counts:
        lines.append("--- Risk Yöneticisi Ret Kırılımı ---")
        for reason, count in sorted(
            result.rejection_counts.items(), key=lambda item: -item[1]
        ):
            lines.append(f"  {reason:<34} : {count}")

    lines.extend(_format_breakdown_section("Varlık Bazlı Kırılım", metrics.by_asset))
    lines.extend(_format_breakdown_section("Yön Bazlı Kırılım", metrics.by_direction))
    lines.extend(_format_breakdown_section("MTF Uyum Kırılımı", metrics.by_mtf_alignment))
    lines.extend(_format_breakdown_section("1h Piyasa Rejimi Kırılımı", metrics.by_regime))

    if wf_report is not None:
        lines.append("--------------------------------------------------------------------")
        lines.append("WALK-FORWARD (OUT-OF-SAMPLE) DOĞRULAMA")
        for f in wf_report.folds:
            lines.append(
                f"  Katman {f.fold_index} | Seçilen min_score={f.selected_min_score:.0f} | "
                f"IS: {f.is_metrics.total_trades} işlem ({f.is_metrics.expectancy_r:+.2f}R, PF={_fmt_ratio(f.is_metrics.profit_factor)}) | "
                f"OOS ({f.oos_start_utc.strftime('%m-%d')}..{f.oos_end_utc.strftime('%m-%d')}): "
                f"{f.oos_metrics.total_trades} işlem ({f.oos_metrics.expectancy_r:+.2f}R, "
                f"Net=${f.oos_metrics.net_pnl_usd:+.2f}, PF={_fmt_ratio(f.oos_metrics.profit_factor)})"
            )
        cm = wf_report.combined_oos_metrics
        lines.append(
            f"  BİRLEŞİK OOS TOPLAM  : {cm.total_trades} işlem | WinRate: %{cm.win_rate_pct:.1f} | "
            f"PF: {_fmt_ratio(cm.profit_factor)} | Beklenti: {cm.expectancy_r:+.3f}R | "
            f"Net: ${cm.net_pnl_usd:+.2f} | MaxDD: %{cm.max_drawdown_pct:.2f}"
        )

    lines.append("--------------------------------------------------------------------")
    lines.append("DENETİM VE YORUM")
    for note in result.bias_audit_notes:
        lines.append(f"  [Denetim] {note}")
    lines.extend(_build_honest_diagnosis(metrics, wf_report))
    lines.append("====================================================================")

    return "\n".join(lines)


def export_trades_csv(trades: list[CompletedTrade], output_path: Path | str) -> Path:
    """Tüm kapanmış işlemleri satır satır incelemek için CSV dosyasına kaydeder."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    fieldnames = [
        "asset",
        "symbol",
        "direction",
        "entry_time_utc",
        "exit_time_utc",
        "ideal_entry_price",
        "entry_price",
        "avg_exit_price",
        "initial_stop_loss",
        "quantity",
        "notional_usd",
        "leverage",
        "planned_risk_usd",
        "gross_pnl_usd",
        "commission_usd",
        "slippage_usd",
        "funding_usd",
        "net_pnl_usd",
        "r_multiple",
        "exit_reason",
        "tp1_hit",
        "tp2_hit",
        "tp3_hit",
        "bars_held",
        "signal_score",
        "mtf_alignment_level",
        "entry_regime_1h",
    ]

    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for t in trades:
            writer.writerow(
                {
                    "asset": t.asset,
                    "symbol": t.symbol,
                    "direction": t.direction.value,
                    "entry_time_utc": t.entry_time_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
                    "exit_time_utc": t.exit_time_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
                    "ideal_entry_price": round(t.ideal_entry_price, 6),
                    "entry_price": round(t.entry_price, 6),
                    "avg_exit_price": round(t.avg_exit_price, 6),
                    "initial_stop_loss": round(t.initial_stop_loss, 6),
                    "quantity": t.quantity,
                    "notional_usd": round(t.notional_usd, 4),
                    "leverage": t.leverage,
                    "planned_risk_usd": round(t.planned_risk_usd, 4),
                    "gross_pnl_usd": round(t.gross_pnl_usd, 4),
                    "commission_usd": round(t.commission_usd, 4),
                    "slippage_usd": round(t.slippage_usd, 4),
                    "funding_usd": round(t.funding_usd, 4),
                    "net_pnl_usd": round(t.net_pnl_usd, 4),
                    "r_multiple": round(t.r_multiple, 4),
                    "exit_reason": t.exit_reason,
                    "tp1_hit": t.tp1_hit,
                    "tp2_hit": t.tp2_hit,
                    "tp3_hit": t.tp3_hit,
                    "bars_held": t.bars_held,
                    "signal_score": t.signal_score,
                    "mtf_alignment_level": t.mtf_alignment_level,
                    "entry_regime_1h": t.entry_regime_1h,
                }
            )

    return path


def save_equity_curve_chart(
    result: BacktestResult,
    metrics: PerformanceMetrics,
    output_path: Path | str,
) -> Path | None:
    """Equity Curve ve Drawdown grafiğini headless PNG dosyası olarak kaydeder.

    Not: 'Agg' backend kullanıldığı için hem Windows'ta hem ekransız Linux VPS'te
    pencere açmadan sorunsuz çalışır.
    """
    if not result.equity_curve:
        return None

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    times = [pt.timestamp_utc for pt in result.equity_curve]
    equities = [pt.equity_usd for pt in result.equity_curve]
    drawdowns = [-pt.drawdown_pct for pt in result.equity_curve]

    fig, (ax1, ax2) = plt.subplots(
        2, 1, figsize=(12, 7), sharex=True, gridspec_kw={"height_ratios": [3, 1]}
    )

    ax1.plot(times, equities, color="#1f77b4", linewidth=1.6, label="Portföy Sermayesi ($)")
    ax1.axhline(
        result.initial_equity_usd,
        color="#888888",
        linestyle="--",
        linewidth=1.0,
        label=f"Başlangıç (${result.initial_equity_usd:.0f})",
    )
    ax1.set_title(
        f"Backtest Equity Curve | Net: ${metrics.net_pnl_usd:+.2f} "
        f"(%{metrics.total_return_pct:+.2f}) | İşlem: {metrics.total_trades} | "
        f"PF: {_fmt_ratio(metrics.profit_factor)} | MaxDD: %{metrics.max_drawdown_pct:.2f}"
    )
    ax1.set_ylabel("Sermaye (USD)")
    ax1.grid(True, alpha=0.3)
    ax1.legend(loc="best")

    ax2.fill_between(times, drawdowns, 0.0, color="#d62728", alpha=0.35)
    ax2.plot(times, drawdowns, color="#d62728", linewidth=1.0)
    ax2.set_ylabel("Drawdown (%)")
    ax2.set_xlabel("Zaman (UTC)")
    ax2.grid(True, alpha=0.3)

    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)

    return path