# """Walk-forward (örneklem dışı / out-of-sample) doğrulama ve overfitting uyarı modülü.

# Neden Walk-Forward?
# Tüm geçmiş veri üzerinde tek seferde parametre ayarlamak (curve fitting / overfitting),
# backtest'te harika görünüp canlıda para kaybeden botların bir numaralı sebebidir.
# Burada veri ardışık dilimlere bölünür:
# - Parametre (ör. min_signal_score) YALNIZCA eğitim (IS) diliminde seçilir.
# - Gerçek performans YALNIZCA görülmemiş test (OOS) diliminde ölçülür.
# """

# from __future__ import annotations

# from dataclasses import dataclass, field
# from datetime import datetime

# import pandas as pd

# from src.backtest.engine import (
#     BacktestConfig,
#     BacktestEngine,
#     BacktestResult,
#     CompletedTrade,
#     EquityPoint,
# )
# from src.backtest.metrics import PerformanceMetrics, compute_performance_metrics
# from src.core.config import AssetProfile, RiskSettings, SafetySettings, StrategyConfig
# from src.core.time_utils import ms_to_utc
# from src.risk.models import SymbolTradingRules


# @dataclass(frozen=True)
# class WalkForwardFold:
#     """Tek bir Walk-Forward katmanının (IS seçim + OOS test) sonuçları."""

#     fold_index: int
#     is_start_utc: datetime
#     is_end_utc: datetime
#     oos_start_utc: datetime
#     oos_end_utc: datetime
#     selected_min_score: float
#     is_metrics: PerformanceMetrics
#     oos_metrics: PerformanceMetrics


# @dataclass(frozen=True)
# class WalkForwardReport:
#     """Tüm Walk-Forward katmanlarının birleşik OOS performansı ve overfitting uyarıları."""

#     folds: list[WalkForwardFold]
#     combined_oos_metrics: PerformanceMetrics
#     combined_oos_trades: list[CompletedTrade]
#     overfitting_warnings: list[str] = field(default_factory=list)


# def _with_min_score(strategy_cfg: StrategyConfig, min_score: float) -> StrategyConfig:
#     """Orijinal StrategyConfig'i bozmadan yalnızca min_signal_score eşiğini günceller."""
#     strong_score = max(strategy_cfg.thresholds.strong_signal_score, min_score)
#     new_thresholds = strategy_cfg.thresholds.model_copy(
#         update={
#             "min_signal_score": min_score,
#             "strong_signal_score": strong_score,
#         }
#     )
#     return strategy_cfg.model_copy(update={"thresholds": new_thresholds})


# def _collect_sorted_timeline(
#     assets_frames: dict[str, dict[str, pd.DataFrame]],
#     warmup_bars: int,
# ) -> list[int]:
#     """Tüm varlıkların ısınma sonrası 15m zaman damgalarını sıralı liste olarak toplar."""
#     ts_set: set[int] = set()
#     for frames in assets_frames.values():
#         df_15m = frames["15m"]
#         if len(df_15m) <= warmup_bars:
#             continue
#         for ts in df_15m["open_time_ms"].iloc[warmup_bars:].to_numpy():
#             ts_set.add(int(ts))
#     return sorted(ts_set)


# def run_walk_forward_validation(
#     assets_frames: dict[str, dict[str, pd.DataFrame]],
#     asset_profiles: dict[str, AssetProfile],
#     strategy_cfg: StrategyConfig,
#     risk_cfg: RiskSettings,
#     safety_cfg: SafetySettings,
#     backtest_cfg: BacktestConfig | None = None,
#     funding_by_asset: dict[str, pd.DataFrame] | None = None,
#     symbol_rules: dict[str, SymbolTradingRules] | None = None,
#     n_folds: int = 3,
#     candidate_min_scores: list[float] | None = None,
#     min_is_trades_for_selection: int = 3,
# ) -> WalkForwardReport:
#     """Kayan pencereli (rolling) Walk-Forward doğrulaması çalıştırır ve overfitting analizi yapar.

#     Dilimleme mantığı (n_folds=3 için 5 eşit blok):
#         - Fold 1: IS = [Blok 0..1], OOS = [Blok 2]
#         - Fold 2: IS = [Blok 1..2], OOS = [Blok 3]
#         - Fold 3: IS = [Blok 2..3], OOS = [Blok 4]
#     """
#     cfg = backtest_cfg or BacktestConfig()
#     candidates = candidate_min_scores or [60.0, 65.0, 70.0]

#     timeline = _collect_sorted_timeline(assets_frames, warmup_bars=cfg.warmup_bars_15m)
#     total_blocks = n_folds + 2  # 2 blok IS + 1 blok OOS kayan pencere

#     if len(timeline) < total_blocks * 20:
#         empty_res = BacktestResult(
#             trades=[],
#             equity_curve=[],
#             initial_equity_usd=cfg.initial_equity_usd,
#             final_equity_usd=cfg.initial_equity_usd,
#             start_utc=None,
#             end_utc=None,
#             signals_generated=0,
#             signals_approved=0,
#             signals_rejected_by_risk=0,
#             signals_skipped_gap=0,
#             rejection_counts={},
#             bias_audit_notes=[],
#         )
#         return WalkForwardReport(
#             folds=[],
#             combined_oos_metrics=compute_performance_metrics(empty_res),
#             combined_oos_trades=[],
#             overfitting_warnings=[
#                 "Walk-forward doğrulama için yeterli 15m geçmiş verisi yok."
#             ],
#         )

#     block_size = len(timeline) // total_blocks
#     folds: list[WalkForwardFold] = []
#     combined_oos_trades: list[CompletedTrade] = []
#     combined_oos_curve: list[EquityPoint] = []
#     chained_equity = float(cfg.initial_equity_usd)
#     chained_peak = chained_equity

#     for fold_idx in range(n_folds):
#         is_start_idx = fold_idx * block_size
#         is_end_idx = (fold_idx + 2) * block_size - 1
#         oos_start_idx = (fold_idx + 2) * block_size
#         oos_end_idx = (
#             len(timeline) - 1 if fold_idx == n_folds - 1 else (fold_idx + 3) * block_size - 1
#         )

#         is_start_ms = timeline[is_start_idx]
#         is_end_ms = timeline[is_end_idx]
#         oos_start_ms = timeline[oos_start_idx]
#         oos_end_ms = timeline[oos_end_idx]

#         # 1. Yalnızca In-Sample (IS) diliminde en sağlıklı eşiği seç
#         best_score = strategy_cfg.thresholds.min_signal_score
#         best_is_metrics: PerformanceMetrics | None = None
#         best_objective = -float("inf")

#         for cand in candidates:
#             cand_strategy = _with_min_score(strategy_cfg, cand)
#             is_engine = BacktestEngine(
#                 strategy_cfg=cand_strategy,
#                 risk_cfg=risk_cfg,
#                 safety_cfg=safety_cfg,
#                 backtest_cfg=cfg,
#                 symbol_rules=symbol_rules,
#             )
#             is_res = is_engine.run(
#                 assets_frames=assets_frames,
#                 asset_profiles=asset_profiles,
#                 funding_by_asset=funding_by_asset,
#                 start_time_ms=is_start_ms,
#                 end_time_ms=is_end_ms,
#             )
#             is_m = compute_performance_metrics(is_res)

#             # Yeterli işlem sayısı olmayan adayı birincil seçme (overfitting önlemi)
#             if is_m.total_trades >= min_is_trades_for_selection:
#                 objective = is_m.expectancy_r
#                 if objective > best_objective:
#                     best_objective = objective
#                     best_score = cand
#                     best_is_metrics = is_m
#             elif best_is_metrics is None and cand == strategy_cfg.thresholds.min_signal_score:
#                 best_is_metrics = is_m

#         if best_is_metrics is None:
#             # Hiçbir aday yeterli işlem üretmediyse varsayılan eşikle IS metriğini kaydet
#             fallback_engine = BacktestEngine(
#                 strategy_cfg=strategy_cfg,
#                 risk_cfg=risk_cfg,
#                 safety_cfg=safety_cfg,
#                 backtest_cfg=cfg,
#                 symbol_rules=symbol_rules,
#             )
#             fallback_res = fallback_engine.run(
#                 assets_frames=assets_frames,
#                 asset_profiles=asset_profiles,
#                 funding_by_asset=funding_by_asset,
#                 start_time_ms=is_start_ms,
#                 end_time_ms=is_end_ms,
#             )
#             best_is_metrics = compute_performance_metrics(fallback_res)
#             best_score = strategy_cfg.thresholds.min_signal_score

#         # 2. Seçilen parametre ile görülmemiş Out-of-Sample (OOS) dilimini test et
#         oos_strategy = _with_min_score(strategy_cfg, best_score)
#         oos_cfg = BacktestConfig(
#             initial_equity_usd=chained_equity,
#             tp1_close_ratio=cfg.tp1_close_ratio,
#             tp2_close_ratio=cfg.tp2_close_ratio,
#             tp3_close_ratio=cfg.tp3_close_ratio,
#             move_sl_to_breakeven_after_tp1=cfg.move_sl_to_breakeven_after_tp1,
#             max_holding_bars_15m=cfg.max_holding_bars_15m,
#             warmup_bars_15m=cfg.warmup_bars_15m,
#             costs=cfg.costs,
#         )
#         oos_engine = BacktestEngine(
#             strategy_cfg=oos_strategy,
#             risk_cfg=risk_cfg,
#             safety_cfg=safety_cfg,
#             backtest_cfg=oos_cfg,
#             symbol_rules=symbol_rules,
#         )
#         oos_res = oos_engine.run(
#             assets_frames=assets_frames,
#             asset_profiles=asset_profiles,
#             funding_by_asset=funding_by_asset,
#             start_time_ms=oos_start_ms,
#             end_time_ms=oos_end_ms,
#         )
#         oos_metrics = compute_performance_metrics(oos_res)

#         folds.append(
#             WalkForwardFold(
#                 fold_index=fold_idx + 1,
#                 is_start_utc=ms_to_utc(is_start_ms),
#                 is_end_utc=ms_to_utc(is_end_ms),
#                 oos_start_utc=ms_to_utc(oos_start_ms),
#                 oos_end_utc=ms_to_utc(oos_end_ms),
#                 selected_min_score=best_score,
#                 is_metrics=best_is_metrics,
#                 oos_metrics=oos_metrics,
#             )
#         )

#         combined_oos_trades.extend(oos_res.trades)
#         for pt in oos_res.equity_curve:
#             if pt.equity_usd > chained_peak:
#                 chained_peak = pt.equity_usd
#             dd = ((chained_peak - pt.equity_usd) / chained_peak * 100.0) if chained_peak > 0 else 0.0
#             combined_oos_curve.append(
#                 EquityPoint(
#                     timestamp_utc=pt.timestamp_utc,
#                     equity_usd=pt.equity_usd,
#                     realized_equity_usd=pt.realized_equity_usd,
#                     unrealized_pnl_usd=pt.unrealized_pnl_usd,
#                     open_positions_count=pt.open_positions_count,
#                     drawdown_pct=dd,
#                 )
#             )

#         chained_equity = max(1.0, oos_res.final_equity_usd)

#     combined_res = BacktestResult(
#         trades=combined_oos_trades,
#         equity_curve=combined_oos_curve,
#         initial_equity_usd=cfg.initial_equity_usd,
#         final_equity_usd=chained_equity,
#         start_utc=folds[0].oos_start_utc if folds else None,
#         end_utc=folds[-1].oos_end_utc if folds else None,
#         signals_generated=0,
#         signals_approved=len(combined_oos_trades),
#         signals_rejected_by_risk=0,
#         signals_skipped_gap=0,
#         rejection_counts={},
#         bias_audit_notes=[],
#     )
#     combined_metrics = compute_performance_metrics(combined_res)

#     # 3. Dürüst overfitting ve istatistiksel güvenilirlik uyarıları
#     warnings: list[str] = []

#     if combined_metrics.total_trades < 30:
#         warnings.append(
#             f"Düşük örneklem uyarısı: Birleşik OOS işlem sayısı {combined_metrics.total_trades} "
#             "(istatistiksel güven için en az 30-50 OOS işlem gerekir; daha uzun 15m geçmişi indirin)."
#         )

#     avg_is_r = (
#         sum(f.is_metrics.expectancy_r for f in folds) / len(folds) if folds else 0.0
#     )
#     if avg_is_r > 0.15 and combined_metrics.expectancy_r < 0.0:
#         warnings.append(
#             f"OVERFITTING ŞÜPHESİ: Eğitim (IS) ortalama beklentisi pozitif ({avg_is_r:+.2f}R) iken "
#             f"görülmemiş test (OOS) negatif ({combined_metrics.expectancy_r:+.2f}R)!"
#         )

#     avg_is_wr = (
#         sum(f.is_metrics.win_rate_pct for f in folds) / len(folds) if folds else 0.0
#     )
#     if combined_metrics.total_trades >= 5 and (avg_is_wr - combined_metrics.win_rate_pct) > 12.0:
#         warnings.append(
#             f"Performans erimesi: IS win rate (%{avg_is_wr:.1f}) ile OOS win rate "
#             f"(%{combined_metrics.win_rate_pct:.1f}) arasında >12 puan düşüş var."
#         )

#     distinct_scores = {f.selected_min_score for f in folds}
#     if len(distinct_scores) == len(folds) and len(folds) >= 3:
#         warnings.append(
#             "Parametre kararsızlığı: Her katmanda farklı min_signal_score seçildi "
#             f"({[f.selected_min_score for f in folds]}). Eşiği sabitlemek daha sağlıklı olabilir."
#         )

#     if (
#         combined_metrics.gross_pnl_usd > 0.0
#         and combined_metrics.total_costs_usd > combined_metrics.gross_pnl_usd * 0.35
#     ):
#         warnings.append(
#             f"Yüksek maliyet baskısı: Komisyon+slippage+funding (${combined_metrics.total_costs_usd:.2f}), "
#             f"brüt kârın (${combined_metrics.gross_pnl_usd:.2f}) %35'inden fazlasını tüketiyor."
#         )

#     return WalkForwardReport(
#         folds=folds,
#         combined_oos_metrics=combined_metrics,
#         combined_oos_trades=combined_oos_trades,
#         overfitting_warnings=warnings,
#     )






















"""Walk-forward (örneklem dışı / out-of-sample) doğrulama ve overfitting uyarı modülü."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime

import pandas as pd

from src.backtest.engine import (
    BacktestConfig,
    BacktestEngine,
    BacktestResult,
    CompletedTrade,
    EquityPoint,
)
from src.backtest.metrics import PerformanceMetrics, compute_performance_metrics
from src.core.config import AssetProfile, RiskSettings, SafetySettings, StrategyConfig
from src.core.time_utils import ms_to_utc
from src.risk.models import SymbolTradingRules


@dataclass(frozen=True)
class WalkForwardFold:
    """Tek bir Walk-Forward katmanının (IS seçim + OOS test) sonuçları."""

    fold_index: int
    is_start_utc: datetime
    is_end_utc: datetime
    oos_start_utc: datetime
    oos_end_utc: datetime
    selected_min_score: float
    is_metrics: PerformanceMetrics
    oos_metrics: PerformanceMetrics


@dataclass(frozen=True)
class WalkForwardReport:
    """Tüm Walk-Forward katmanlarının birleşik OOS performansı ve overfitting uyarıları."""

    folds: list[WalkForwardFold]
    combined_oos_metrics: PerformanceMetrics
    combined_oos_trades: list[CompletedTrade]
    overfitting_warnings: list[str] = field(default_factory=list)


def _with_min_score(strategy_cfg: StrategyConfig, min_score: float) -> StrategyConfig:
    """Orijinal StrategyConfig'i bozmadan yalnızca min_signal_score eşiğini günceller."""
    strong_score = max(strategy_cfg.thresholds.strong_signal_score, min_score)
    new_thresholds = strategy_cfg.thresholds.model_copy(
        update={
            "min_signal_score": min_score,
            "strong_signal_score": strong_score,
        }
    )
    return strategy_cfg.model_copy(update={"thresholds": new_thresholds})


def _collect_sorted_timeline(
    assets_frames: dict[str, dict[str, pd.DataFrame]],
    warmup_bars: int,
) -> list[int]:
    """Tüm varlıkların ısınma sonrası 15m zaman damgalarını sıralı liste olarak toplar."""
    ts_set: set[int] = set()
    for frames in assets_frames.values():
        df_15m = frames["15m"]
        if len(df_15m) <= warmup_bars:
            continue
        for ts in df_15m["open_time_ms"].iloc[warmup_bars:].to_numpy():
            ts_set.add(int(ts))
    return sorted(ts_set)


def run_walk_forward_validation(
    assets_frames: dict[str, dict[str, pd.DataFrame]],
    asset_profiles: dict[str, AssetProfile],
    strategy_cfg: StrategyConfig,
    risk_cfg: RiskSettings,
    safety_cfg: SafetySettings,
    backtest_cfg: BacktestConfig | None = None,
    funding_by_asset: dict[str, pd.DataFrame] | None = None,
    symbol_rules: dict[str, SymbolTradingRules] | None = None,
    n_folds: int = 3,
    candidate_min_scores: list[float] | None = None,
    min_is_trades_for_selection: int = 3,
    embargo_bars_15m: int = 0,
) -> WalkForwardReport:
    """Kayan pencereli (rolling) Walk-Forward doğrulaması çalıştırır ve overfitting analizi yapar."""
    cfg = backtest_cfg or BacktestConfig()
    candidates = candidate_min_scores or [60.0, 65.0, 70.0]

    timeline = _collect_sorted_timeline(assets_frames, warmup_bars=cfg.warmup_bars_15m)
    total_blocks = n_folds + 2  # 2 blok IS + 1 blok OOS kayan pencere

    if len(timeline) < total_blocks * 20:
        empty_res = BacktestResult(
            trades=[],
            equity_curve=[],
            initial_equity_usd=cfg.initial_equity_usd,
            final_equity_usd=cfg.initial_equity_usd,
            start_utc=None,
            end_utc=None,
            signals_generated=0,
            signals_approved=0,
            signals_rejected_by_risk=0,
            signals_skipped_gap=0,
            rejection_counts={},
            bias_audit_notes=[],
        )
        return WalkForwardReport(
            folds=[],
            combined_oos_metrics=compute_performance_metrics(empty_res),
            combined_oos_trades=[],
            overfitting_warnings=[
                "Walk-forward doğrulama için yeterli 15m geçmiş verisi yok."
            ],
        )

    block_size = len(timeline) // total_blocks
    folds: list[WalkForwardFold] = []
    combined_oos_trades: list[CompletedTrade] = []
    combined_oos_curve: list[EquityPoint] = []
    chained_equity = float(cfg.initial_equity_usd)
    chained_peak = chained_equity

    for fold_idx in range(n_folds):
        is_start_idx = fold_idx * block_size
        is_end_idx = (fold_idx + 2) * block_size - 1
        oos_start_idx = min(len(timeline) - 1, (fold_idx + 2) * block_size + max(0, int(embargo_bars_15m)))
        oos_end_idx = (
            len(timeline) - 1 if fold_idx == n_folds - 1 else (fold_idx + 3) * block_size - 1
        )

        is_start_ms = timeline[is_start_idx]
        is_end_ms = timeline[is_end_idx]
        oos_start_ms = timeline[oos_start_idx]
        oos_end_ms = timeline[oos_end_idx]

        # 1. Yalnızca In-Sample (IS) diliminde en sağlıklı eşiği seç
        best_score = strategy_cfg.thresholds.min_signal_score
        best_is_metrics: PerformanceMetrics | None = None
        best_objective = -float("inf")

        for cand in candidates:
            cand_strategy = _with_min_score(strategy_cfg, cand)
            is_engine = BacktestEngine(
                strategy_cfg=cand_strategy,
                risk_cfg=risk_cfg,
                safety_cfg=safety_cfg,
                backtest_cfg=cfg,
                symbol_rules=symbol_rules,
            )
            is_res = is_engine.run(
                assets_frames=assets_frames,
                asset_profiles=asset_profiles,
                funding_by_asset=funding_by_asset,
                start_time_ms=is_start_ms,
                end_time_ms=is_end_ms,
            )
            is_m = compute_performance_metrics(is_res)

            if is_m.total_trades >= min_is_trades_for_selection:
                objective = is_m.expectancy_r
                if objective > best_objective:
                    best_objective = objective
                    best_score = cand
                    best_is_metrics = is_m
            elif best_is_metrics is None and cand == strategy_cfg.thresholds.min_signal_score:
                best_is_metrics = is_m

        if best_is_metrics is None:
            fallback_engine = BacktestEngine(
                strategy_cfg=strategy_cfg,
                risk_cfg=risk_cfg,
                safety_cfg=safety_cfg,
                backtest_cfg=cfg,
                symbol_rules=symbol_rules,
            )
            fallback_res = fallback_engine.run(
                assets_frames=assets_frames,
                asset_profiles=asset_profiles,
                funding_by_asset=funding_by_asset,
                start_time_ms=is_start_ms,
                end_time_ms=is_end_ms,
            )
            best_is_metrics = compute_performance_metrics(fallback_res)
            best_score = strategy_cfg.thresholds.min_signal_score

        # 2. Seçilen parametre ile görülmemiş Out-of-Sample (OOS) dilimini test et
        # KRİTİK: replace() tüm yürütme alanlarını (entry_order_type, limit_expiry, tp2_lock vb.) eksiksiz korur
        oos_strategy = _with_min_score(strategy_cfg, best_score)
        oos_cfg = replace(cfg, initial_equity_usd=chained_equity)
        oos_engine = BacktestEngine(
            strategy_cfg=oos_strategy,
            risk_cfg=risk_cfg,
            safety_cfg=safety_cfg,
            backtest_cfg=oos_cfg,
            symbol_rules=symbol_rules,
        )
        oos_res = oos_engine.run(
            assets_frames=assets_frames,
            asset_profiles=asset_profiles,
            funding_by_asset=funding_by_asset,
            start_time_ms=oos_start_ms,
            end_time_ms=oos_end_ms,
        )
        oos_metrics = compute_performance_metrics(oos_res)

        folds.append(
            WalkForwardFold(
                fold_index=fold_idx + 1,
                is_start_utc=ms_to_utc(is_start_ms),
                is_end_utc=ms_to_utc(is_end_ms),
                oos_start_utc=ms_to_utc(oos_start_ms),
                oos_end_utc=ms_to_utc(oos_end_ms),
                selected_min_score=best_score,
                is_metrics=best_is_metrics,
                oos_metrics=oos_metrics,
            )
        )

        combined_oos_trades.extend(oos_res.trades)
        for pt in oos_res.equity_curve:
            if pt.equity_usd > chained_peak:
                chained_peak = pt.equity_usd
            dd = ((chained_peak - pt.equity_usd) / chained_peak * 100.0) if chained_peak > 0 else 0.0
            combined_oos_curve.append(
                EquityPoint(
                    timestamp_utc=pt.timestamp_utc,
                    equity_usd=pt.equity_usd,
                    realized_equity_usd=pt.realized_equity_usd,
                    unrealized_pnl_usd=pt.unrealized_pnl_usd,
                    open_positions_count=pt.open_positions_count,
                    drawdown_pct=dd,
                )
            )

        chained_equity = max(1.0, oos_res.final_equity_usd)

    combined_res = BacktestResult(
        trades=combined_oos_trades,
        equity_curve=combined_oos_curve,
        initial_equity_usd=cfg.initial_equity_usd,
        final_equity_usd=chained_equity,
        start_utc=folds[0].oos_start_utc if folds else None,
        end_utc=folds[-1].oos_end_utc if folds else None,
        signals_generated=0,
        signals_approved=len(combined_oos_trades),
        signals_rejected_by_risk=0,
        signals_skipped_gap=0,
        rejection_counts={},
        bias_audit_notes=[],
    )
    combined_metrics = compute_performance_metrics(combined_res)

    warnings: list[str] = []

    if combined_metrics.total_trades < 30:
        warnings.append(
            f"Düşük örneklem uyarısı: Birleşik OOS işlem sayısı {combined_metrics.total_trades} "
            "(istatistiksel güven için en az 30-50 OOS işlem gerekir)."
        )

    avg_is_r = (
        sum(f.is_metrics.expectancy_r for f in folds) / len(folds) if folds else 0.0
    )
    if avg_is_r > 0.15 and combined_metrics.expectancy_r < 0.0:
        warnings.append(
            f"OVERFITTING ŞÜPHESİ: Eğitim (IS) ortalama beklentisi pozitif ({avg_is_r:+.2f}R) iken "
            f"görülmemiş test (OOS) negatif ({combined_metrics.expectancy_r:+.2f}R)!"
        )

    avg_is_wr = (
        sum(f.is_metrics.win_rate_pct for f in folds) / len(folds) if folds else 0.0
    )
    if combined_metrics.total_trades >= 5 and (avg_is_wr - combined_metrics.win_rate_pct) > 12.0:
        warnings.append(
            f"Performans erimesi: IS win rate (%{avg_is_wr:.1f}) ile OOS win rate "
            f"(%{combined_metrics.win_rate_pct:.1f}) arasında >12 puan düşüş var."
        )

    distinct_scores = {f.selected_min_score for f in folds}
    if len(distinct_scores) == len(folds) and len(folds) >= 3:
        warnings.append(
            "Parametre kararsızlığı: Her katmanda farklı min_signal_score seçildi "
            f"({[f.selected_min_score for f in folds]}). Eşiği sabitlemek daha sağlıklı olabilir."
        )

    if (
        combined_metrics.gross_pnl_usd > 0.0
        and combined_metrics.total_costs_usd > combined_metrics.gross_pnl_usd * 0.35
    ):
        warnings.append(
            f"Yüksek maliyet baskısı: Komisyon+slippage+funding (${combined_metrics.total_costs_usd:.2f}), "
            f"brüt kârın (${combined_metrics.gross_pnl_usd:.2f}) %35'inden fazlasını tüketiyor."
        )

    return WalkForwardReport(
        folds=folds,
        combined_oos_metrics=combined_metrics,
        combined_oos_trades=combined_oos_trades,
        overfitting_warnings=warnings,
    )