




"""YAML ve .env ayarlarını okuyup Pydantic ile doğrulayan konfigürasyon modülü."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.core.exceptions import ConfigError


class AppSettings(BaseModel):
    name: str = Field(min_length=1)
    environment: Literal["development", "staging", "production"] = "development"
    dry_run: bool = True
    display_timezone: str = "Europe/Istanbul"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_dir: str = "logs"
    data_dir: str = "data"
    candle_close_buffer_seconds: int = Field(default=3, ge=0, le=60)


class TimeframeSettings(BaseModel):
    macro: list[Literal["1d", "4h"]] = Field(min_length=1)
    setup: Literal["1h"] = "1h"
    entry: Literal["15m"] = "15m"


class RiskSettings(BaseModel):
    risk_per_trade_pct: float = Field(gt=0.0, le=5.0)
    daily_max_loss_pct: float = Field(gt=0.0, le=15.0)
    max_open_positions: int = Field(ge=1, le=10)
    min_risk_reward_ratio: float = Field(ge=1.0, le=10.0)
    max_margin_per_trade_pct: float = Field(default=33.0, gt=5.0, le=100.0)
    maintenance_margin_rate: float = Field(default=0.005, gt=0.0, lt=0.1)
    liquidation_safety_multiplier: float = Field(default=2.0, ge=1.2, le=10.0)
    min_liquidation_buffer_pct: float = Field(default=2.0, ge=0.5, le=20.0)
    correlated_crypto_group: list[str] = Field(default_factory=list)
    max_same_direction_correlated: int = Field(default=1, ge=1)
    split_correlated_crypto_risk: bool = False
    news_lock_minutes_before: int = Field(default=30, ge=0)
    news_lock_minutes_after: int = Field(default=30, ge=0)


class NewsSettings(BaseModel):
    cache_ttl_minutes: int = Field(default=20, ge=1, le=240)
    lookback_hours: int = Field(default=12, ge=1, le=72)
    gemini_model: str = Field(default="gemini-2.5-flash", min_length=3)
    gemini_timeout_seconds: float = Field(default=15.0, gt=1.0, le=60.0)
    veto_confidence_threshold: float = Field(default=0.75, ge=0.1, le=1.0)
    enable_auto_eia_schedule: bool = True
    enable_public_calendar_feed: bool = True
    enable_rss_fallback: bool = True


class TelegramSettings(BaseModel):
    enabled: bool = True
    polling_timeout_seconds: int = Field(default=5, ge=1, le=50)
    max_reasons_per_message: int = Field(default=6, ge=1, le=15)
    notify_on_risk_veto: bool = False


class PaperTradingSettings(BaseModel):
    initial_equity_usd: float = Field(default=1000.0, gt=10.0, le=10_000_000.0)
    entry_order_type: Literal["market", "limit"] = "market"
    limit_expiry_bars_15m: int = Field(default=4, ge=1, le=24)
    tp1_close_ratio: float = Field(default=0.40, gt=0.0, lt=1.0)
    tp2_close_ratio: float = Field(default=0.30, gt=0.0, lt=1.0)
    tp3_close_ratio: float = Field(default=0.30, gt=0.0, lt=1.0)
    move_sl_to_breakeven_after_tp1: bool = True
    move_sl_to_tp1_after_tp2: bool = False
    max_holding_bars_15m: int = Field(default=192, ge=0, le=2000)
    taker_fee_rate: float = Field(default=0.0005, ge=0.0, le=0.01)
    maker_fee_rate: float = Field(default=0.0002, ge=0.0, le=0.01)
    slippage_bps: float = Field(default=3.0, ge=0.0, le=100.0)

    @model_validator(mode="after")
    def validate_tp_ratios(self) -> PaperTradingSettings:
        total = self.tp1_close_ratio + self.tp2_close_ratio + self.tp3_close_ratio
        if not math.isclose(total, 1.0, abs_tol=1e-6):
            raise ValueError(
                f"TP kapanış oranlarının toplamı 1.00 olmalıdır (mevcut: {total:.4f})."
            )
        return self


class MonitoringSettings(BaseModel):
    daily_summary_hour_utc: int = Field(default=0, ge=0, le=23)
    daily_summary_minute_utc: int = Field(default=5, ge=0, le=59)
    stale_data_max_minutes: int = Field(default=45, ge=15, le=240)
    calendar_cache_ttl_minutes: int = Field(default=60, ge=5, le=720)
    enable_watchdog_alerts: bool = True


class SafetySettings(BaseModel):
    require_stop_loss: bool = True
    kill_switch_file: str = "data/KILL_SWITCH"


class SettingsConfig(BaseModel):
    app: AppSettings
    timeframes: TimeframeSettings
    risk: RiskSettings
    news: NewsSettings = Field(default_factory=NewsSettings)
    telegram: TelegramSettings = Field(default_factory=TelegramSettings)
    paper_trading: PaperTradingSettings = Field(default_factory=PaperTradingSettings)
    monitoring: MonitoringSettings = Field(default_factory=MonitoringSettings)
    safety: SafetySettings


class AssetProfile(BaseModel):
    symbol: str = Field(min_length=2)
    asset_class: Literal["crypto", "commodity"]
    enabled: bool = True
    symbol_verified: bool = False
    max_leverage: int = Field(ge=1, le=20)
    max_spread_pct: float = Field(gt=0.0, le=5.0)
    gap_tolerance_minutes: int = Field(ge=1)
    uses_derivatives_data: bool = False
    min_score_override: float | None = Field(default=None, ge=0.0, le=100.0)
    sl_atr_mult_override: float | None = Field(default=None, gt=0.2, le=6.0)
    min_stop_pct_override: float | None = Field(default=None, gt=0.0, le=5.0)
    macro_sensitive_events: list[str] = Field(default_factory=list)
    notes: str = ""


class AssetsConfig(BaseModel):
    assets: dict[str, AssetProfile] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_at_least_one_enabled(self) -> AssetsConfig:
        if not any(profile.enabled for profile in self.assets.values()):
            raise ValueError("assets.yaml içinde en az bir varlık enabled=true olmalıdır.")
        return self


class StrategyWeights(BaseModel):
    trend: float = Field(ge=0.0, le=1.0)
    momentum: float = Field(ge=0.0, le=1.0)
    structure: float = Field(ge=0.0, le=1.0)
    volume_derivatives: float = Field(ge=0.0, le=1.0)
    volatility: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_weights_sum_to_one(self) -> StrategyWeights:
        total = (
            self.trend
            + self.momentum
            + self.structure
            + self.volume_derivatives
            + self.volatility
        )
        if not math.isclose(total, 1.0, abs_tol=1e-6):
            raise ValueError(
                f"Strateji ağırlıklarının toplamı 1.00 olmalıdır (mevcut: {total:.4f})."
            )
        return self


class StrategyThresholds(BaseModel):
    min_signal_score: float = Field(ge=0.0, le=100.0)
    strong_signal_score: float = Field(ge=0.0, le=100.0)
    allow_counter_trend: bool = False
    require_1h_trend_regime: bool = True
    require_4h_trend_regime: bool = False
    require_full_alignment: bool = False
    macro_ema200_filter: Literal["none", "4h", "1d"] = "none"
    macro_ema_period: int = Field(default=200, ge=20, le=500)
    scoring_mode: Literal["classic", "pullback_calibrated"] = "classic"

    @model_validator(mode="after")
    def validate_threshold_order(self) -> StrategyThresholds:
        if self.strong_signal_score < self.min_signal_score:
            raise ValueError(
                "strong_signal_score değeri min_signal_score değerinden küçük olamaz."
            )
        return self


class CooldownSettings(BaseModel):
    same_direction_minutes: int = Field(ge=0)
    signal_validity_minutes: int = Field(ge=1)


class IndicatorParams(BaseModel):
    ema_periods: list[int] = Field(min_length=1)
    adx_period: int = Field(ge=2)
    supertrend_period: int = Field(ge=2)
    supertrend_multiplier: float = Field(gt=0.0)
    rsi_period: int = Field(ge=2)
    macd_fast: int = Field(ge=2)
    macd_slow: int = Field(ge=3)
    macd_signal: int = Field(ge=2)
    stoch_rsi_period: int = Field(ge=2)
    atr_period: int = Field(ge=2)
    bollinger_period: int = Field(ge=2)
    bollinger_std: float = Field(gt=0.0)
    volume_ma_period: int = Field(ge=2)

    @model_validator(mode="after")
    def validate_macd_periods(self) -> IndicatorParams:
        if self.macd_fast >= self.macd_slow:
            raise ValueError("macd_fast değeri macd_slow değerinden küçük olmalıdır.")
        return self


class StructureParams(BaseModel):
    swing_left: int = Field(default=3, ge=1, le=20)
    swing_right: int = Field(default=3, ge=1, le=20)
    sr_lookback_bars: int = Field(default=150, ge=20, le=1000)
    sr_cluster_atr_mult: float = Field(default=0.75, gt=0.0, le=5.0)
    sr_zone_padding_atr_mult: float = Field(default=0.25, ge=0.0, le=2.0)
    max_zones_per_side: int = Field(default=5, ge=1, le=20)


class RegimeParams(BaseModel):
    adx_trend_threshold: float = Field(default=22.0, ge=10.0, le=50.0)
    vol_lookback_bars: int = Field(default=100, ge=20, le=500)
    vol_min_periods: int = Field(default=20, ge=5, le=200)
    high_vol_atr_ratio: float = Field(default=2.0, gt=1.0, le=10.0)
    high_vol_bb_ratio: float = Field(default=2.0, gt=1.0, le=10.0)
    squeeze_bb_ratio: float = Field(default=0.65, gt=0.1, lt=1.0)

    @model_validator(mode="after")
    def validate_vol_windows(self) -> RegimeParams:
        if self.vol_min_periods > self.vol_lookback_bars:
            raise ValueError(
                "vol_min_periods değeri vol_lookback_bars değerinden büyük olamaz."
            )
        return self


class SignalLevelParams(BaseModel):
    """Giriş bölgesi, No-Chase filtresi, ATR/yapı bazlı Stop-Loss ve kademeli TP parametreleri."""

    entry_order_type: Literal["market", "limit"] = "limit"
    limit_expiry_bars_15m: int = Field(default=4, ge=1, le=24)
    entry_zone_atr_mult: float = Field(default=0.35, ge=0.0, le=1.5)
    max_ema20_stretch_atr_1h: float = Field(default=1.25, gt=0.2, le=10.0)
    max_entry_rsi_long: float = Field(default=70.0, ge=50.0, le=95.0)
    min_entry_rsi_short: float = Field(default=30.0, ge=5.0, le=50.0)
    sl_atr_mult: float = Field(default=1.70, gt=0.2, le=6.0)
    min_sl_atr_mult: float = Field(default=1.15, gt=0.1, le=5.0)
    max_sl_atr_mult: float = Field(default=2.80, gt=0.5, le=8.0)
    swing_sl_buffer_atr_mult: float = Field(default=0.25, ge=0.0, le=1.5)
    min_stop_pct: float = Field(default=0.75, gt=0.0, le=5.0)
    tp1_rr: float = Field(default=1.60, ge=1.0, le=10.0)
    tp2_rr: float = Field(default=2.60, ge=1.2, le=15.0)
    tp3_rr: float = Field(default=3.80, ge=1.5, le=20.0)
    move_sl_to_tp1_after_tp2: bool = True
    min_sr_clearance_rr: float = Field(default=0.85, ge=0.0, le=5.0)
    block_commodity_weekend_signals: bool = True

    @model_validator(mode="after")
    def validate_level_orders(self) -> SignalLevelParams:
        if self.min_sl_atr_mult > self.max_sl_atr_mult:
            raise ValueError("min_sl_atr_mult değeri max_sl_atr_mult değerinden büyük olamaz.")
        if not (self.tp1_rr < self.tp2_rr < self.tp3_rr):
            raise ValueError("tp1_rr < tp2_rr < tp3_rr sıralaması sağlanmalıdır.")
        return self


class ScalpStrategyConfig(BaseModel):
    """Beyin #2: Gün içi ortalamaya dönüş (Mean Reversion / Bounce Scalp) parametreleri."""

    enabled: bool = True
    allowed_assets: list[str] = Field(default_factory=lambda: ["ETH", "BRENT"])
    risk_per_trade_pct: float = Field(default=0.5, gt=0.05, le=2.0)
    min_signal_score: float = Field(default=70.0, ge=0.0, le=100.0)
    min_intraday_move_pct: float = Field(default=2.2, gt=0.2, le=25.0)
    min_vwap_atr_stretch: float = Field(default=1.8, gt=0.2, le=10.0)
    rsi_oversold: float = Field(default=27.0, ge=5.0, le=45.0)
    rsi_overbought: float = Field(default=73.0, ge=55.0, le=95.0)
    min_rel_volume: float = Field(default=1.75, ge=0.5, le=15.0)
    min_wick_ratio: float = Field(default=0.35, ge=0.05, le=0.90)
    wick_sl_buffer_atr_mult: float = Field(default=0.25, ge=0.0, le=1.5)
    min_sl_atr_mult: float = Field(default=0.6, gt=0.1, le=5.0)
    max_sl_atr_mult: float = Field(default=4.0, gt=0.3, le=10.0)
    tp1_rr: float = Field(default=1.35, ge=1.0, le=10.0)
    tp2_rr: float = Field(default=2.10, ge=1.2, le=15.0)
    tp3_rr: float = Field(default=2.90, ge=1.5, le=20.0)
    max_holding_bars_15m: int = Field(default=24, ge=4, le=200)
    cooldown_minutes: int = Field(default=90, ge=0, le=1440)
    validity_minutes: int = Field(default=20, ge=5, le=120)

    @model_validator(mode="after")
    def validate_scalp_orders(self) -> ScalpStrategyConfig:
        if self.min_sl_atr_mult > self.max_sl_atr_mult:
            raise ValueError("scalp min_sl_atr_mult değeri max_sl_atr_mult değerinden büyük olamaz.")
        if not (self.tp1_rr < self.tp2_rr < self.tp3_rr):
            raise ValueError("scalp tp1_rr < tp2_rr < tp3_rr sıralaması sağlanmalıdır.")
        return self


class StrategyConfig(BaseModel):
    weights: StrategyWeights
    thresholds: StrategyThresholds
    cooldown: CooldownSettings
    indicators: IndicatorParams
    structure: StructureParams = Field(default_factory=StructureParams)
    regime: RegimeParams = Field(default_factory=RegimeParams)
    levels: SignalLevelParams = Field(default_factory=SignalLevelParams)
    scalp: ScalpStrategyConfig = Field(default_factory=ScalpStrategyConfig)


class EnvSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    dry_run: bool = True
    binance_api_key: SecretStr | None = None
    binance_api_secret: SecretStr | None = None
    binance_testnet: bool = True
    twelvedata_api_key: SecretStr | None = None
    finnhub_api_key: SecretStr | None = None
    cryptopanic_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None


class AppConfig(BaseModel):
    settings: SettingsConfig
    assets: AssetsConfig
    strategy: StrategyConfig
    env: EnvSettings

    @property
    def is_dry_run(self) -> bool:
        return self.settings.app.dry_run or self.env.dry_run

    def get_secret_values(self) -> list[str]:
        secret_fields = [
            self.env.binance_api_key,
            self.env.binance_api_secret,
            self.env.twelvedata_api_key,
            self.env.finnhub_api_key,
            self.env.cryptopanic_api_key,
            self.env.gemini_api_key,
            self.env.telegram_bot_token,
        ]
        values: list[str] = []
        for field in secret_fields:
            if field is not None:
                raw_value = field.get_secret_value().strip()
                if raw_value:
                    values.append(raw_value)
        return values


def _read_yaml_file(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"Konfigürasyon dosyası bulunamadı: {path}")

    try:
        with path.open("r", encoding="utf-8") as file_obj:
            data = yaml.safe_load(file_obj)
    except yaml.YAMLError as exc:
        raise ConfigError(f"YAML sözdizimi hatası ({path}): {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"Dosya okunamadı ({path}): {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigError(f"YAML dosyası geçerli bir anahtar-değer yapısı içermiyor: {path}")

    return data


def load_config(
    config_dir: Path | str = Path("config"),
    env_file: Path | str | None = Path(".env"),
) -> AppConfig:
    cfg_path = Path(config_dir)

    settings_raw = _read_yaml_file(cfg_path / "settings.yaml")
    assets_raw = _read_yaml_file(cfg_path / "assets.yaml")
    strategy_raw = _read_yaml_file(cfg_path / "strategy.yaml")

    try:
        settings_cfg = SettingsConfig(**settings_raw)
        assets_cfg = AssetsConfig(**assets_raw)
        strategy_cfg = StrategyConfig(**strategy_raw)
        env_cfg = EnvSettings(_env_file=env_file)
    except ValidationError as exc:
        raise ConfigError(f"Konfigürasyon doğrulama hatası:\n{exc}") from exc

    defined_assets = set(assets_cfg.assets.keys())
    unknown_correlated = [
        asset
        for asset in settings_cfg.risk.correlated_crypto_group
        if asset not in defined_assets
    ]
    if unknown_correlated:
        raise ConfigError(
            "correlated_crypto_group içinde assets.yaml'da tanımlı olmayan varlık(lar) var: "
            f"{', '.join(unknown_correlated)}"
        )

    return AppConfig(
        settings=settings_cfg,
        assets=assets_cfg,
        strategy=strategy_cfg,
        env=env_cfg,
    )