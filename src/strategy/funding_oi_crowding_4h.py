from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

from src.data.data_hub import DataHub
from src.observability.schemas import Direction, RegimeLabel
from src.strategy.base import BaseStrategy, StrategyContext, StrategyIntent


@dataclass(frozen=True)
class FundingOICrowdingConfig:
    """YAML tabanli Funding + OI Crowding 4h strateji ayarlari (varsayilan SHADOW / pasif)."""

    enabled: bool = False
    mode: str = "SHADOW"
    allowed_symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    risk_r: float = 0.35
    max_hold_bars_4h: int = 24
    funding_lookback_records: int = 270   # 90 gun x 3 adet 8h funding
    funding_min_records: int = 90         # En az 30 gunluk gercek funding dagilimi
    funding_low_quantile: float = 0.05
    funding_high_quantile: float = 0.95
    oi_period: str = "1h"
    oi_lookback_hours: int = 24
    oi_max_staleness_hours: int = 6
    min_oi_change_pct: float = 0.0
    atr_period: int = 14
    sl_atr_mult: float = 2.0
    tp_atr_mult: float = 2.5
    tail_bars_4h: int = 120

    @classmethod
    def from_yaml(cls, strategy_yaml_path: str | Path = "config/strategy.yaml") -> "FundingOICrowdingConfig":
        p = Path(strategy_yaml_path)
        if not p.exists():
            return cls()
        raw = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
        sec: dict[str, Any] = raw.get("funding_oi_crowding_4h") or {}
        if not isinstance(sec, dict) or not sec:
            return cls()
        syms = sec.get("allowed_symbols", cls.allowed_symbols)
        return cls(
            enabled=bool(sec.get("enabled", cls.enabled)),
            mode=str(sec.get("mode", cls.mode)).upper(),
            allowed_symbols=tuple(str(s).upper() for s in syms),
            risk_r=float(sec.get("risk_r", cls.risk_r)),
            max_hold_bars_4h=int(sec.get("max_hold_bars_4h", cls.max_hold_bars_4h)),
            funding_lookback_records=int(sec.get("funding_lookback_records", cls.funding_lookback_records)),
            funding_min_records=int(sec.get("funding_min_records", cls.funding_min_records)),
            funding_low_quantile=float(sec.get("funding_low_quantile", cls.funding_low_quantile)),
            funding_high_quantile=float(sec.get("funding_high_quantile", cls.funding_high_quantile)),
            oi_period=str(sec.get("oi_period", cls.oi_period)),
            oi_lookback_hours=int(sec.get("oi_lookback_hours", cls.oi_lookback_hours)),
            oi_max_staleness_hours=int(sec.get("oi_max_staleness_hours", cls.oi_max_staleness_hours)),
            min_oi_change_pct=float(sec.get("min_oi_change_pct", cls.min_oi_change_pct)),
            atr_period=int(sec.get("atr_period", cls.atr_period)),
            sl_atr_mult=float(sec.get("sl_atr_mult", cls.sl_atr_mult)),
            tp_atr_mult=float(sec.get("tp_atr_mult", cls.tp_atr_mult)),
            tail_bars_4h=int(sec.get("tail_bars_4h", cls.tail_bars_4h)),
        )


def _compute_atr(df: pd.DataFrame, period: int) -> float:
    if len(df) < period + 2:
        return math.nan
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    prev_close = df["close"].astype(float).shift(1)
    tr = pd.concat(
        [(high - low).abs(), (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    atr_s = tr.rolling(period, min_periods=period).mean()
    val = float(atr_s.iloc[-1]) if pd.notna(atr_s.iloc[-1]) else math.nan
    return val


class FundingOICrowding4hStrategy(BaseStrategy):
    """
    Ucuncu strateji (P2 - SHADOW):
    Asiri funding + artan Open Interest + tamamlanmis 4h yapisal kirilim (onceki 4h high/low kirilimi).
    Fiyat Z-score mean-reversion motorundan tamamen ayridir.
    """

    strategy_id: str = "funding_oi_crowding_4h_v1"
    variant_id: str = "shadow_v1"
    allowed_regimes: tuple[RegimeLabel, ...] = ("TRENDING_UP", "TRENDING_DOWN", "RANGING", "HIGH_VOL", "UNKNOWN")
    required_timeframes: tuple[str, ...] = ("4h",)

    def __init__(self, cfg: FundingOICrowdingConfig | None = None) -> None:
        self.cfg = cfg or FundingOICrowdingConfig.from_yaml()

    def evaluate(self, hub: DataHub, ctx: StrategyContext) -> StrategyIntent | None:
        sym = ctx.symbol.upper()
        if sym not in self.cfg.allowed_symbols:
            return None
        if ctx.external_vetoes:
            return None

        # 1. Kapanmis 4h mumlari (sifir look-ahead: close_time_ms <= as_of_ms)
        df_4h = hub.get_closed(sym, "4h", as_of_ms=ctx.as_of_ms, limit=self.cfg.tail_bars_4h)
        if df_4h.empty or len(df_4h) < max(30, self.cfg.atr_period + 3):
            return None

        last_bar = df_4h.iloc[-1]
        prev_bar = df_4h.iloc[-2]
        close_now = float(last_bar["close"])
        prev_high = float(prev_bar["high"])
        prev_low = float(prev_bar["low"])
        bar_close_ms = int(last_bar["close_time_ms"])
        bar_open_ms = int(last_bar["open_time_ms"])

        # 2. Nedensel Funding gecmisi (yalnizca bar_close_ms oncesi ve esiti)
        f_df = hub.get_funding(sym, as_of_ms=min(int(ctx.as_of_ms), bar_close_ms))
        if f_df is None or len(f_df) < self.cfg.funding_min_records:
            return None
        f_win = f_df.tail(self.cfg.funding_lookback_records)
        f_rates = f_win["funding_rate"].astype(float)
        latest_funding = float(f_rates.iloc[-1])
        q_low = float(f_rates.quantile(self.cfg.funding_low_quantile))
        q_high = float(f_rates.quantile(self.cfg.funding_high_quantile))

        # 3. Nedensel OI gecmisi (yalnizca erisilebilir timestamp_ms <= bar_close_ms; uydurma veri YOK)
        oi_df = hub.get_derivatives(sym, period=self.cfg.oi_period, as_of_ms=min(int(ctx.as_of_ms), bar_close_ms))
        if oi_df is None or len(oi_df) < 2:
            return None

        oi_ts = oi_df["timestamp_ms"].to_numpy(dtype=np.int64)
        oi_val = oi_df["open_interest"].to_numpy(dtype=float)
        latest_oi_ts = int(oi_ts[-1])
        # Veri bayatlik korumasi
        if (bar_close_ms - latest_oi_ts) > self.cfg.oi_max_staleness_hours * 3600 * 1000:
            return None

        target_prev_ts = latest_oi_ts - self.cfg.oi_lookback_hours * 3600 * 1000
        prev_idx = int(np.searchsorted(oi_ts, target_prev_ts, side="right")) - 1
        if prev_idx < 0 or oi_val[prev_idx] <= 0.0:
            return None

        oi_change_pct = ((oi_val[-1] - oi_val[prev_idx]) / oi_val[prev_idx]) * 100.0
        if oi_change_pct <= self.cfg.min_oi_change_pct:
            return None

        # 4. Yapisal kirilim + Crowding yonu
        direction: Direction | None = None
        crowd_tag = ""
        if latest_funding >= q_high and close_now < prev_low:
            direction = "SHORT"
            crowd_tag = "CROWDED_LONG_BREAKDOWN"
        elif latest_funding <= q_low and close_now > prev_high:
            direction = "LONG"
            crowd_tag = "CROWDED_SHORT_BREAKOUT"
        else:
            return None

        atr = _compute_atr(df_4h, self.cfg.atr_period)
        if not (math.isfinite(atr) and atr > 0.0 and close_now > 0.0):
            return None

        if direction == "LONG":
            sl = close_now - self.cfg.sl_atr_mult * atr
            tp1 = close_now + self.cfg.tp_atr_mult * atr
        else:
            sl = close_now + self.cfg.sl_atr_mult * atr
            tp1 = close_now - self.cfg.tp_atr_mult * atr

        if sl <= 0.0 or tp1 <= 0.0:
            return None

        # Deterministik skor (70..92 arasi)
        oi_boost = min(12.0, max(0.0, oi_change_pct * 1.5))
        score = round(min(92.0, 72.0 + oi_boost), 2)

        return StrategyIntent(
            strategy_id=self.strategy_id,
            variant_id=self.variant_id,
            asset=ctx.asset,
            symbol=sym,
            timeframe="4h",
            direction=direction,
            entry_price=round(close_now, 6),
            stop_loss=round(sl, 6),
            tp1=round(tp1, 6),
            score=score,
            risk_r=self.cfg.risk_r,
            order_type="LIMIT",
            regime_label=ctx.regime_label,
            candle_open_ms=bar_open_ms,
            max_hold_bars=self.cfg.max_hold_bars_4h,
            reasons=(
                f"{crowd_tag}: funding={latest_funding:.6f} (P05={q_low:.6f}, P95={q_high:.6f})",
                f"OI 24h={oi_change_pct:+.2f}%, 4h close={close_now:.4f} vs prev H/L=({prev_high:.4f}/{prev_low:.4f})",
            ),
            metadata={
                "asset_class": ctx.asset_class,
                "mode": self.cfg.mode,
                "crowding_signal": crowd_tag,
                "funding_rate": latest_funding,
                "oi_change_24h_pct": round(oi_change_pct, 4),
                "atr_4h": round(atr, 6),
            },
        )
