from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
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

        sl_dist = self.cfg.sl_atr_mult * atr
        tp_dist = self.cfg.tp_atr_mult * atr
        if direction == "LONG":
            sl = entry - sl_dist
            tp1 = entry + tp_dist
        else:
            sl = entry + sl_dist
            tp1 = entry - tp_dist

        if sl <= 0.0 or tp1 <= 0.0:
            return None

        # Z-score asirisi arttikca deterministik skor artar (70..95)
        score = round(min(95.0, 70.0 + (abs(zscore) - self.cfg.zscore_threshold) * 15.0), 2)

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
            reasons=(
                f"4h RANGING Z-score={zscore:+.2f} (esik +/-{self.cfg.zscore_threshold:.1f})",
                f"SL={self.cfg.sl_atr_mult}xATR, TP={self.cfg.tp_atr_mult}xATR (Maker Limit)",
            ),
            metadata={
                "asset_class": ctx.asset_class,
                "zscore20": round(zscore, 4),
                "atr_4h": round(atr, 6),
                "bb_width_pct": float(last["regime_bb_width_pct"]) if pd.notna(last.get("regime_bb_width_pct")) else None,
            },
        )
