from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

import pandas as pd

from src.data.data_hub import DataHub
from src.observability.schemas import Direction, RegimeLabel
from src.strategy.base import BaseStrategy, StrategyContext, StrategyIntent
from src.strategy.regime_hysteresis import HysteresisConfig, classify_regime_series


@dataclass(frozen=True)
class MeanRev4hConfig:
    zscore_period: int = 20
    zscore_threshold: float = 2.0
    sl_atr_mult: float = 2.0
    tp_atr_mult: float = 2.0
    max_hold_bars_4h: int = 24
    risk_r: float = 0.75
    tail_bars: int = 240
    min_bars: int = 130
    # --- Adim 2/4 SHADOW varyant genisletmeleri (default eski baseline davranisi) ---
    tp_mode: Literal["fixed_atr", "mean20"] = "fixed_atr"
    partial_zscore_exit: float | None = None
    require_funding_extreme: bool = False
    funding_lookback_records: int = 270
    funding_min_records: int = 90
    funding_low_quantile: float = 0.05
    funding_high_quantile: float = 0.95
    expected_net_edge_r: float | None = None
    edge_uncertainty_r: float = 0.0
    edge_sample_size: int = 0
    estimated_cost_r: float = 0.0


class CryptoMeanReversion4hStrategy(BaseStrategy):
    """Kripto varliklar icin RANGING rejiminde 4h Z-score donus (Mean-Reversion) stratejisi."""

    strategy_id: str = "mean_rev_4h_v1"
    variant_id: str = "crypto_v1"
    allowed_regimes: tuple[RegimeLabel, ...] = ("RANGING",)
    required_timeframes: tuple[str, ...] = ("4h",)

    def __init__(
        self,
        cfg: MeanRev4hConfig | None = None,
        hyst_cfg: HysteresisConfig | None = None,
    ) -> None:
        self.cfg = cfg or MeanRev4hConfig()
        self.hyst_cfg = hyst_cfg or HysteresisConfig()

    def evaluate(self, hub: DataHub, ctx: StrategyContext) -> StrategyIntent | None:
        # Event study kaniti: yalnizca kripto (BTC/ETH/SOL) + RANGING rejimi
        if ctx.asset_class.lower() != "crypto":
            return None
        if ctx.external_vetoes:
            return None

        df_4h = hub.get_closed(
            ctx.symbol,
            "4h",
            as_of_ms=ctx.as_of_ms,
            limit=self.cfg.tail_bars,
        )
        if df_4h.empty or len(df_4h) < self.cfg.min_bars:
            return None

        feat = classify_regime_series(df_4h, cfg=self.hyst_cfg)
        last = feat.iloc[-1]
        if str(last["hyst_regime"]) != "RANGING":
            return None

        close_s = feat["close"].astype(float)
        mean_w = close_s.rolling(self.cfg.zscore_period, min_periods=self.cfg.zscore_period).mean()
        std_w = close_s.rolling(self.cfg.zscore_period, min_periods=self.cfg.zscore_period).std(ddof=0)

        last_mean = float(mean_w.iloc[-1]) if pd.notna(mean_w.iloc[-1]) else math.nan
        last_std = float(std_w.iloc[-1]) if pd.notna(std_w.iloc[-1]) else math.nan
        entry = float(last["close"])
        atr = float(last["atr"]) if pd.notna(last.get("atr")) else math.nan
        bar_close_ms = int(last["close_time_ms"])

        if not (math.isfinite(last_mean) and math.isfinite(last_std) and last_std > 0 and math.isfinite(atr) and atr > 0):
            return None

        zscore = (entry - last_mean) / last_std
        direction: Direction | None = None
        if zscore <= -self.cfg.zscore_threshold:
            direction = "LONG"
        elif zscore >= self.cfg.zscore_threshold:
            direction = "SHORT"
        else:
            return None

        # Opsiyonel EXP-C1: Nedensel 90 gunluk %5/%95 Funding filtresi (sifir look-ahead)
        funding_meta: dict[str, float] = {}
        if self.cfg.require_funding_extreme:
            f_as_of = min(int(ctx.as_of_ms), bar_close_ms)
            f_df = hub.get_funding(ctx.symbol, as_of_ms=f_as_of)
            if f_df is None or len(f_df) < self.cfg.funding_min_records:
                return None
            f_rates = f_df.tail(self.cfg.funding_lookback_records)["funding_rate"].astype(float)
            latest_f = float(f_rates.iloc[-1])
            q_low = float(f_rates.quantile(self.cfg.funding_low_quantile))
            q_high = float(f_rates.quantile(self.cfg.funding_high_quantile))
            if not (math.isfinite(latest_f) and math.isfinite(q_low) and math.isfinite(q_high)):
                return None
            if direction == "LONG" and latest_f > q_low:
                return None
            if direction == "SHORT" and latest_f < q_high:
                return None
            funding_meta = {
                "funding_latest": round(latest_f, 8),
                "funding_q_low": round(q_low, 8),
                "funding_q_high": round(q_high, 8),
            }

        sl_dist = self.cfg.sl_atr_mult * atr
        if direction == "LONG":
            sl = entry - sl_dist
            tp1 = last_mean if self.cfg.tp_mode == "mean20" else (entry + self.cfg.tp_atr_mult * atr)
            if not (sl < entry < tp1):
                return None
        else:
            sl = entry + sl_dist
            tp1 = last_mean if self.cfg.tp_mode == "mean20" else (entry - self.cfg.tp_atr_mult * atr)
            if not (tp1 < entry < sl):
                return None

        if sl <= 0.0 or tp1 <= 0.0:
            return None

        # Z-score asirisi arttikca deterministik skor artar (70..95)
        score = round(min(95.0, 70.0 + (abs(zscore) - self.cfg.zscore_threshold) * 15.0), 2)

        reasons_list = [
            f"4h RANGING Z-score={zscore:+.2f} (esik +/-{self.cfg.zscore_threshold:.1f})",
            (
                f"SL={self.cfg.sl_atr_mult}xATR, TP1=mean20({last_mean:.4f}), partial_z={self.cfg.partial_zscore_exit}"
                if self.cfg.tp_mode == "mean20"
                else f"SL={self.cfg.sl_atr_mult}xATR, TP={self.cfg.tp_atr_mult}xATR (Maker Limit)"
            ),
        ]
        if funding_meta:
            reasons_list.append(
                f"EXP-C1 Funding={funding_meta['funding_latest']:.6f} "
                f"(P05={funding_meta['funding_q_low']:.6f}, P95={funding_meta['funding_q_high']:.6f})"
            )

        meta = {
            "asset_class": ctx.asset_class,
            "zscore20": round(zscore, 4),
            "mean20": round(last_mean, 6),
            "atr_4h": round(atr, 6),
            "bb_width_pct": float(last["regime_bb_width_pct"]) if pd.notna(last.get("regime_bb_width_pct")) else None,
            "tp_mode": self.cfg.tp_mode,
        }
        if self.cfg.partial_zscore_exit is not None:
            meta["partial_z_trigger"] = float(self.cfg.partial_zscore_exit)
        if funding_meta:
            meta.update(funding_meta)

        return StrategyIntent(
            strategy_id=self.strategy_id,
            variant_id=self.variant_id,
            asset=ctx.asset,
            symbol=ctx.symbol.upper(),
            timeframe="4h",
            direction=direction,
            entry_price=round(entry, 6),
            stop_loss=round(sl, 6),
            tp1=round(tp1, 6),
            score=score,
            risk_r=self.cfg.risk_r,
            order_type="LIMIT",
            regime_label="RANGING",
            candle_open_ms=int(last["open_time_ms"]),
            max_hold_bars=self.cfg.max_hold_bars_4h,
            reasons=tuple(reasons_list),
            metadata=meta,
            expected_net_edge_r=self.cfg.expected_net_edge_r,
            edge_uncertainty_r=self.cfg.edge_uncertainty_r,
            edge_sample_size=self.cfg.edge_sample_size,
            estimated_cost_r=self.cfg.estimated_cost_r,
        )


class CryptoMeanRev4hFundingShadowStrategy(CryptoMeanReversion4hStrategy):
    """P1 EXP-C1 (SHADOW): 4h RANGING Z-score + 90 gunluk %5/%95 nedensel Funding filtresi."""

    strategy_id: str = "mean_rev_4h_v1"
    variant_id: str = "exp_c1_funding_shadow"

    def __init__(
        self,
        cfg: MeanRev4hConfig | None = None,
        hyst_cfg: HysteresisConfig | None = None,
    ) -> None:
        default_cfg = MeanRev4hConfig(
            require_funding_extreme=True,
            funding_lookback_records=270,
            funding_min_records=90,
            funding_low_quantile=0.05,
            funding_high_quantile=0.95,
            expected_net_edge_r=0.307,
            edge_uncertainty_r=0.08,
            edge_sample_size=33,
            estimated_cost_r=0.02,
        )
        super().__init__(cfg=cfg or default_cfg, hyst_cfg=hyst_cfg)


class CryptoMeanRev4hPartialZShadowStrategy(CryptoMeanReversion4hStrategy):
    """P1 EXP-B (SHADOW): 4h RANGING Z-score + %50 Z=+-0.5 kismi cikis / %50 giris mean20 hedefi."""

    strategy_id: str = "mean_rev_4h_v1"
    variant_id: str = "exp_b_partial_z_shadow"

    def __init__(
        self,
        cfg: MeanRev4hConfig | None = None,
        hyst_cfg: HysteresisConfig | None = None,
    ) -> None:
        default_cfg = MeanRev4hConfig(
            tp_mode="mean20",
            partial_zscore_exit=0.5,
            expected_net_edge_r=0.090,
            edge_uncertainty_r=0.06,
            edge_sample_size=116,
            estimated_cost_r=0.03,
        )
        super().__init__(cfg=cfg or default_cfg, hyst_cfg=hyst_cfg)
