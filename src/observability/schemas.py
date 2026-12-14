from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Direction = Literal["LONG", "SHORT"]
ShadowSource = Literal["signal", "near_miss", "challenger"]
ShadowStatus = Literal["OPEN", "CLOSED_TP", "CLOSED_SL", "CLOSED_TIME", "EXPIRED"]
RegimeLabel = Literal["TRENDING_UP", "TRENDING_DOWN", "RANGING", "HIGH_VOL_SHOCK", "UNKNOWN"]
DecisionAction = Literal[
    "NO_TRADE",
    "OPEN_LONG",
    "OPEN_SHORT",
    "CLOSE",
    "BLOCKED_RISK",
    "BLOCKED_SESSION",
    "BLOCKED_REGIME",
    "SHADOW_ONLY",
]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class _StrictUTCModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GateEvent(_StrictUTCModel):
    """Her mumda her strateji kapısının (filtre) geçti/kaldı kaydı."""

    ts_utc: datetime = Field(default_factory=_utc_now)
    candle_ts_utc: datetime
    symbol: str = Field(min_length=2, max_length=20)
    timeframe: str = Field(min_length=2, max_length=10)
    strategy_id: str = Field(min_length=2, max_length=64)
    gate_name: str = Field(min_length=1, max_length=64)
    passed: bool
    metric_value: float | None = None
    threshold_value: float | None = None
    reason: str = Field(default="", max_length=256)
    git_sha: str = Field(default="unknown", max_length=32)
    config_hash: str = Field(default="unknown", max_length=32)

    @field_validator("ts_utc", "candle_ts_utc")
    @classmethod
    def normalize_dt(cls, v: datetime) -> datetime:
        return _ensure_utc(v)


class NearMissRecord(_StrictUTCModel):
    """Neredeyse sinyal üretecek (ör. kapıların çoğunu geçen) aday kurulumların özeti."""

    ts_utc: datetime = Field(default_factory=_utc_now)
    candle_ts_utc: datetime
    symbol: str = Field(min_length=2, max_length=20)
    timeframe: str = Field(min_length=2, max_length=10)
    strategy_id: str = Field(min_length=2, max_length=64)
    direction: Direction
    passed_gates: int = Field(ge=0)
    total_gates: int = Field(ge=1)
    near_miss_score: float = Field(ge=0.0, le=1.0)
    blocking_gate: str = Field(min_length=1, max_length=64)
    close_price: float = Field(gt=0.0)
    atr: float = Field(gt=0.0)
    details: dict[str, Any] = Field(default_factory=dict)
    git_sha: str = Field(default="unknown", max_length=32)
    config_hash: str = Field(default="unknown", max_length=32)

    @field_validator("ts_utc", "candle_ts_utc")
    @classmethod
    def normalize_dt(cls, v: datetime) -> datetime:
        return _ensure_utc(v)

    @model_validator(mode="after")
    def validate_gate_counts(self) -> NearMissRecord:
        if self.passed_gates > self.total_gates:
            raise ValueError("passed_gates cannot exceed total_gates")
        return self


class ShadowTrade(_StrictUTCModel):
    """Sermayesiz üçlü bariyer (TP/SL/Süre) ile izlenen gölge işlem kaydı."""

    created_ts_utc: datetime = Field(default_factory=_utc_now)
    candle_ts_utc: datetime
    symbol: str = Field(min_length=2, max_length=20)
    timeframe: str = Field(min_length=2, max_length=10)
    strategy_id: str = Field(min_length=2, max_length=64)
    variant_id: str = Field(default="champion", max_length=64)
    source_type: ShadowSource
    direction: Direction
    entry_price: float = Field(gt=0.0)
    sl_price: float = Field(gt=0.0)
    tp_price: float = Field(gt=0.0)
    max_bars: int = Field(ge=1, le=2000)
    atr_at_entry: float = Field(gt=0.0)
    cost_bps: float = Field(ge=0.0, le=500.0)
    status: ShadowStatus = "OPEN"
    exit_ts_utc: datetime | None = None
    exit_price: float | None = Field(default=None, gt=0.0)
    gross_r: float | None = None
    net_r: float | None = None
    cost_to_atr: float | None = Field(default=None, ge=0.0)
    regime_label: RegimeLabel = "UNKNOWN"
    git_sha: str = Field(default="unknown", max_length=32)
    config_hash: str = Field(default="unknown", max_length=32)

    @field_validator("created_ts_utc", "candle_ts_utc")
    @classmethod
    def normalize_dt(cls, v: datetime) -> datetime:
        return _ensure_utc(v)

    @field_validator("exit_ts_utc")
    @classmethod
    def normalize_exit_dt(cls, v: datetime | None) -> datetime | None:
        return _ensure_utc(v) if v is not None else None

    @model_validator(mode="after")
    def validate_barriers(self) -> ShadowTrade:
        if self.direction == "LONG" and not (self.sl_price < self.entry_price < self.tp_price):
            raise ValueError("LONG shadow trade must satisfy sl_price < entry_price < tp_price")
        if self.direction == "SHORT" and not (self.tp_price < self.entry_price < self.sl_price):
            raise ValueError("SHORT shadow trade must satisfy tp_price < entry_price < sl_price")
        return self


class RegimeSnapshot(_StrictUTCModel):
    """Histerezisli piyasa rejimi kaydı (rejim × strateji performans matrisi için)."""

    ts_utc: datetime = Field(default_factory=_utc_now)
    candle_ts_utc: datetime
    symbol: str = Field(min_length=2, max_length=20)
    timeframe: str = Field(min_length=2, max_length=10)
    regime_label: RegimeLabel
    prev_regime_label: RegimeLabel = "UNKNOWN"
    bars_in_regime: int = Field(ge=1)
    adx_or_er: float | None = None
    vol_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    bb_width_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    htf_slope: float | None = None
    raw_metrics: dict[str, Any] = Field(default_factory=dict)

    @field_validator("ts_utc", "candle_ts_utc")
    @classmethod
    def normalize_dt(cls, v: datetime) -> datetime:
        return _ensure_utc(v)


class DecisionJournalEntry(_StrictUTCModel):
    """Strateji / portföy yöneticisi tarafından verilen her nihai kararın denetim izi."""

    ts_utc: datetime = Field(default_factory=_utc_now)
    candle_ts_utc: datetime
    symbol: str = Field(min_length=2, max_length=20)
    timeframe: str = Field(min_length=2, max_length=10)
    strategy_id: str = Field(min_length=2, max_length=64)
    action: DecisionAction
    intent_size_r: float = Field(default=0.0, ge=0.0, le=10.0)
    fill_price: float | None = Field(default=None, gt=0.0)
    cost_bps: float | None = Field(default=None, ge=0.0)
    cost_to_atr: float | None = Field(default=None, ge=0.0)
    regime_label: RegimeLabel = "UNKNOWN"
    reason: str = Field(default="", max_length=512)
    git_sha: str = Field(default="unknown", max_length=32)
    config_hash: str = Field(default="unknown", max_length=32)
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("ts_utc", "candle_ts_utc")
    @classmethod
    def normalize_dt(cls, v: datetime) -> datetime:
        return _ensure_utc(v)