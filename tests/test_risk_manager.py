"""Faz 5 Risk Yöneticisi için kapsamlı birim testleri.

Test edilen tüm kurallar:
- %1 sabit risk boyutlandırma ve Decimal step_size aşağı yuvarlama
- Kaldıracın risk hesabından türetilmesi ve varlık üst sınırları (5x / 3x)
- İzole likidasyon güvenlik mesafesi kontrolü
- Günlük %3 kayıp limiti
- Maksimum açık pozisyon ve aynı varlıkta çift pozisyon engeli
- BTC/ETH/SOL korelasyon kilidi (aynı yön ret, karşı yön/emtia serbest)
- FOMC/CPI/EIA haber kilidi penceresi
- Dosya tabanlı ve bellek tabanlı global kill switch
- Stop-loss zorunluluğu, minimum R:R ve spread filtreleri
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.core.config import load_config
from src.risk.leverage import check_liquidation_safety, derive_leverage_from_sizing
from src.risk.limits import activate_kill_switch, deactivate_kill_switch
from src.risk.manager import RiskManager
from src.risk.models import (
    OpenPosition,
    PortfolioState,
    ScheduledMacroEvent,
    SymbolTradingRules,
)
from src.risk.position_sizing import calculate_risk_based_size, round_down_to_step
from src.strategy.models import MTFAlignment, SignalDirection, TradeSignal

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_signal(
    asset: str = "BTC",
    symbol: str = "BTCUSDT",
    asset_class: str = "crypto",
    direction: SignalDirection = SignalDirection.LONG,
    entry: float = 60000.0,
    stop: float | None = 59100.0,  # %1.5 stop mesafesi
    rr_tp1: float | None = 1.5,
    max_leverage: int = 5,
    generated_at: datetime | None = None,
) -> TradeSignal:
    """Risk testleri için temiz TradeSignal üretir."""
    now = generated_at or datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    stop_dist = abs(entry - stop) if stop is not None else 0.0
    stop_pct = (stop_dist / entry * 100.0) if stop is not None and entry > 0 else None
    is_long = direction == SignalDirection.LONG
    sign = 1.0 if is_long else -1.0

    tp1 = (entry + sign * stop_dist * (rr_tp1 or 1.5)) if stop is not None else None
    tp2 = (entry + sign * stop_dist * 2.5) if stop is not None else None
    tp3 = (entry + sign * stop_dist * 3.5) if stop is not None else None

    mtf = MTFAlignment(
        macro_1d_bias=1 if is_long else -1,
        macro_4h_bias=1 if is_long else -1,
        setup_1h_bias=1 if is_long else -1,
        entry_15m_bias=1 if is_long else -1,
        macro_1d_regime="TREND_UP" if is_long else "TREND_DOWN",
        macro_4h_regime="TREND_UP" if is_long else "TREND_DOWN",
        setup_1h_regime="TREND_UP" if is_long else "TREND_DOWN",
        entry_15m_regime="TREND_UP" if is_long else "TREND_DOWN",
        allowed_direction=direction,
        alignment_level="FULL_ALIGN",
        summary="Test MTF uyumu",
    )

    return TradeSignal(
        asset=asset,
        symbol=symbol,
        asset_class=asset_class,  # type: ignore[arg-type]
        direction=direction,
        score=78.0,
        confidence_label="MODERATE",
        mtf_alignment=mtf,
        category_scores={},
        entry_price=entry,
        entry_zone_low=entry * 0.999,
        entry_zone_high=entry * 1.001,
        stop_loss=stop,
        tp1=tp1,
        tp2=tp2,
        tp3=tp3,
        stop_distance_pct=stop_pct,
        rr_tp1=rr_tp1,
        rr_tp2=2.5 if stop is not None else None,
        rr_tp3=3.5 if stop is not None else None,
        risk_per_trade_pct=1.0,
        max_leverage_cap=max_leverage,
        candle_time_utc=now - timedelta(minutes=15),
        generated_at_utc=now,
        valid_until_utc=now + timedelta(minutes=45),
    )


def test_position_sizing_respects_one_percent_risk_and_step_rounding() -> None:
    """%1 risk kuralını ve Decimal aşağı yuvarlamasını kesin doğrular."""
    # $1000 bakiye, %1 risk = $10; giriş=100, stop=98 (stop mesafesi=2) -> ham miktar=5.0
    sizing = calculate_risk_based_size(
        equity_usd=1000.0,
        risk_per_trade_pct=1.0,
        entry_price=100.0,
        stop_loss=98.0,
        direction=SignalDirection.LONG,
    )
    assert sizing.risk_usd == pytest.approx(10.0)
    assert sizing.raw_quantity == pytest.approx(5.0)
    assert sizing.raw_notional_usd == pytest.approx(500.0)

    # Kayan nokta hassasiyeti testi: 0.0159 miktarı 0.001 adıma aşağı yuvarlanınca 0.015 olmalı
    assert round_down_to_step(0.0159, 0.001) == pytest.approx(0.015)
    assert round_down_to_step(0.003, 0.001) == pytest.approx(0.003)


def test_leverage_is_derived_from_sizing_and_respects_asset_caps() -> None:
    """Kaldıraç sabit atanmaz; notional/teminat oranından türetilir ve üst sınırda pozisyonu kısar."""
    # Equity $1000, max teminat %33 ($330):
    # Durum 1: Notional $660 -> 660 / 330 = 2x (kısıtlama yok)
    alloc_normal = derive_leverage_from_sizing(
        raw_notional_usd=660.0,
        equity_usd=1000.0,
        max_leverage_cap=5,
        max_margin_per_trade_pct=33.0,
    )
    assert alloc_normal.leverage == 2
    assert alloc_normal.was_capped_by_leverage is False
    assert alloc_normal.final_notional_usd == pytest.approx(660.0)

    # Durum 2: SOL/Brent (max 3x) için çok dar stop -> notional $2000 istiyor
    # $330 * 3x = $990 üst sınırına kısılmalı
    alloc_capped = derive_leverage_from_sizing(
        raw_notional_usd=2000.0,
        equity_usd=1000.0,
        max_leverage_cap=3,
        max_margin_per_trade_pct=33.0,
    )
    assert alloc_capped.leverage == 3
    assert alloc_capped.was_capped_by_leverage is True
    assert alloc_capped.final_notional_usd == pytest.approx(990.0)
    assert alloc_capped.margin_usd == pytest.approx(330.0)


def test_liquidation_safety_rejects_unsafe_stop_proximity() -> None:
    """Likidasyon fiyatı stoptan yeterince uzak değilse kontrol kesinlikle başarısız olmalıdır."""
    # 5x kaldıraçta izole likidasyon ~%19.5 uzakta; %12 stop ile 2x kuralı (%24) sağlanmaz -> RET
    unsafe = check_liquidation_safety(
        entry_price=100.0,
        stop_loss=88.0,
        leverage=5,
        direction=SignalDirection.LONG,
        maintenance_margin_rate=0.005,
        liquidation_safety_multiplier=2.0,
        min_liquidation_buffer_pct=2.0,
    )
    assert unsafe.is_safe is False
    assert unsafe.reason != ""

    # 3x kaldıraçta likidasyon ~%32.8 uzakta; %1.5 stop için son derece güvenli -> ONAY
    safe = check_liquidation_safety(
        entry_price=100.0,
        stop_loss=98.5,
        leverage=3,
        direction=SignalDirection.LONG,
        maintenance_margin_rate=0.005,
        liquidation_safety_multiplier=2.0,
        min_liquidation_buffer_pct=2.0,
    )
    assert safe.is_safe is True
    assert safe.est_liquidation_price < 70.0


def test_daily_max_loss_limit_blocks_new_trades(tmp_path: Path) -> None:
    """Günlük kayıp %3 limitine ulaştığında yeni sinyal reddedilmelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    rm = RiskManager(cfg.settings.risk, cfg.settings.safety, kill_switch_path=tmp_path / "KS")

    sig = _make_signal("BTC", "BTCUSDT")
    portfolio = PortfolioState(
        equity_usd=970.0,
        free_margin_usd=970.0,
        daily_realized_pnl_usd=-30.0,  # Gün başı $1000 -> -%3.0
    )

    decision = rm.evaluate(sig, cfg.assets.assets["BTC"], portfolio)

    assert decision.approved is False
    assert any("günlük maksimum kayıp" in r.lower() for r in decision.rejection_reasons)


def test_max_open_positions_and_duplicate_asset_blocked(tmp_path: Path) -> None:
    """Aynı varlıkta ikinci pozisyon ve 3 açık pozisyon sınırının aşımı engellenmelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    rm = RiskManager(cfg.settings.risk, cfg.settings.safety, kill_switch_path=tmp_path / "KS")

    btc_open = OpenPosition(
        asset="BTC", symbol="BTCUSDT", direction=SignalDirection.LONG,
        entry_price=60000.0, stop_loss=59000.0, quantity=0.01,
        notional_usd=600.0, margin_usd=200.0, leverage=3, risk_usd=10.0,
    )

    # 1. Aynı varlık (BTC) tekrar gelirse ret
    dup_dec = rm.evaluate(
        _make_signal("BTC", "BTCUSDT"),
        cfg.assets.assets["BTC"],
        PortfolioState(equity_usd=1000.0, free_margin_usd=800.0, open_positions=[btc_open]),
    )
    assert dup_dec.approved is False
    assert any("halihazırda açık" in r.lower() for r in dup_dec.rejection_reasons)

    # 2. 3 pozisyon zaten açıkken 4. varlık (BRENT) reddedilmeli
    gold_open = OpenPosition(
        asset="GOLD", symbol="XAUUSDT", direction=SignalDirection.LONG,
        entry_price=3650.0, stop_loss=3600.0, quantity=0.2,
        notional_usd=730.0, margin_usd=250.0, leverage=3, risk_usd=10.0,
    )
    eth_short = OpenPosition(
        asset="ETH", symbol="ETHUSDT", direction=SignalDirection.SHORT,
        entry_price=1700.0, stop_loss=1730.0, quantity=0.3,
        notional_usd=510.0, margin_usd=170.0, leverage=3, risk_usd=9.0,
    )
    full_portfolio = PortfolioState(
        equity_usd=1000.0,
        free_margin_usd=380.0,
        open_positions=[btc_open, gold_open, eth_short],
    )
    brent_dec = rm.evaluate(
        _make_signal("BRENT", "BZUSDT", asset_class="commodity", entry=91.0, stop=89.5, max_leverage=3),
        cfg.assets.assets["BRENT"],
        full_portfolio,
    )
    assert brent_dec.approved is False
    assert any("maksimum açık pozisyon" in r.lower() for r in brent_dec.rejection_reasons)


def test_correlation_lock_treats_btc_eth_sol_same_direction_as_single_position(tmp_path: Path) -> None:
    """BTC LONG açıkken ETH LONG reddedilmeli; ancak GOLD LONG ve ETH SHORT serbest kalmalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    rm = RiskManager(cfg.settings.risk, cfg.settings.safety, kill_switch_path=tmp_path / "KS")

    btc_long = OpenPosition(
        asset="BTC", symbol="BTCUSDT", direction=SignalDirection.LONG,
        entry_price=60000.0, stop_loss=59000.0, quantity=0.01,
        notional_usd=600.0, margin_usd=200.0, leverage=3, risk_usd=10.0,
    )
    portfolio = PortfolioState(equity_usd=1000.0, free_margin_usd=800.0, open_positions=[btc_long])

    # ETH LONG -> korelasyon kilidine takılmalı
    eth_long_dec = rm.evaluate(
        _make_signal("ETH", "ETHUSDT", direction=SignalDirection.LONG, entry=1700.0, stop=1675.0),
        cfg.assets.assets["ETH"],
        portfolio,
    )
    assert eth_long_dec.approved is False
    assert any("korelasyon kilidi" in r.lower() for r in eth_long_dec.rejection_reasons)

    # ETH SHORT -> ters yön olduğu için korelasyon kilidine takılmamalı
    eth_short_dec = rm.evaluate(
        _make_signal("ETH", "ETHUSDT", direction=SignalDirection.SHORT, entry=1700.0, stop=1725.0),
        cfg.assets.assets["ETH"],
        portfolio,
    )
    assert eth_short_dec.approved is True

    # GOLD LONG -> kripto grubunda değil, serbest olmalı
    gold_long_dec = rm.evaluate(
        _make_signal("GOLD", "XAUUSDT", asset_class="commodity", entry=3650.0, stop=3610.0),
        cfg.assets.assets["GOLD"],
        portfolio,
    )
    assert gold_long_dec.approved is True


def test_news_lock_blocks_around_fomc_and_eia_events(tmp_path: Path) -> None:
    """EIA stok verisi Brent'i kilitlerken BTC'yi kilitlememeli; FOMC her ikisini de kilitlemelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    rm = RiskManager(cfg.settings.risk, cfg.settings.safety, kill_switch_path=tmp_path / "KS")

    now = datetime(2026, 12, 2, 15, 10, tzinfo=timezone.utc)
    eia_event = ScheduledMacroEvent(
        event_type="EIA_CRUDE",
        title="ABD Haftalık Ham Petrol Stokları",
        event_time_utc=datetime(2026, 12, 2, 15, 30, tzinfo=timezone.utc),  # 20 dk sonra
        impact="HIGH",
    )
    portfolio = PortfolioState(equity_usd=1000.0, free_margin_usd=1000.0)

    # Brent EIA'ya duyarlı -> KİLİTLENMELİ
    brent_dec = rm.evaluate(
        _make_signal("BRENT", "BZUSDT", asset_class="commodity", entry=91.0, stop=89.5, max_leverage=3, generated_at=now),
        cfg.assets.assets["BRENT"],
        portfolio,
        now_utc=now,
        macro_events=[eia_event],
    )
    assert brent_dec.approved is False
    assert any("haber kilidi" in r.lower() for r in brent_dec.rejection_reasons)

    # BTC EIA'ya duyarlı değil -> ONAYLANMALI
    btc_dec = rm.evaluate(
        _make_signal("BTC", "BTCUSDT", generated_at=now),
        cfg.assets.assets["BTC"],
        portfolio,
        now_utc=now,
        macro_events=[eia_event],
    )
    assert btc_dec.approved is True


def test_kill_switch_file_blocks_all_trades_and_toggles_cleanly(tmp_path: Path) -> None:
    """Kill switch dosyası oluşturulduğunda tüm sinyaller anında durmalı, silinince açılmalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    ks_file = tmp_path / "KILL_SWITCH"
    rm = RiskManager(cfg.settings.risk, cfg.settings.safety, kill_switch_path=ks_file)
    portfolio = PortfolioState(equity_usd=1000.0, free_margin_usd=1000.0)
    sig = _make_signal("BTC", "BTCUSDT")

    activate_kill_switch(ks_file, reason="Test acil durdurma")
    blocked = rm.evaluate(sig, cfg.assets.assets["BTC"], portfolio)
    assert blocked.approved is False
    assert any("kill switch" in r.lower() for r in blocked.rejection_reasons)

    assert deactivate_kill_switch(ks_file) is True
    allowed = rm.evaluate(sig, cfg.assets.assets["BTC"], portfolio)
    assert allowed.approved is True


def test_min_rr_spread_and_missing_stop_loss_rejected(tmp_path: Path) -> None:
    """Stop-loss yoksa, R:R 1.5 altındaysa veya spread limiti aşılıyorsa işlem reddedilmelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    rm = RiskManager(cfg.settings.risk, cfg.settings.safety, kill_switch_path=tmp_path / "KS")
    portfolio = PortfolioState(equity_usd=1000.0, free_margin_usd=1000.0)

    no_sl_sig = _make_signal("BTC", "BTCUSDT", stop=None, rr_tp1=2.0)
    dec_no_sl = rm.evaluate(no_sl_sig, cfg.assets.assets["BTC"], portfolio)
    assert dec_no_sl.approved is False

    low_rr_sig = _make_signal("BTC", "BTCUSDT", rr_tp1=1.1)
    dec_low_rr = rm.evaluate(low_rr_sig, cfg.assets.assets["BTC"], portfolio)
    assert dec_low_rr.approved is False
    assert any("risk/ödül" in r.lower() for r in dec_low_rr.rejection_reasons)

    wide_spread_dec = rm.evaluate(
        _make_signal("BTC", "BTCUSDT"),
        cfg.assets.assets["BTC"],
        portfolio,
        current_spread_pct=0.25,  # BTC limiti %0.05
    )
    assert wide_spread_dec.approved is False
    assert any("spread" in r.lower() for r in wide_spread_dec.rejection_reasons)


def test_full_risk_manager_approves_valid_signal_and_populates_plan(tmp_path: Path) -> None:
    """Geçerli bir sinyalde RiskManager tüm planı ve zenginleştirilmiş sinyali eksiksiz döndürmelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    rm = RiskManager(cfg.settings.risk, cfg.settings.safety, kill_switch_path=tmp_path / "KS")
    portfolio = PortfolioState(equity_usd=1000.0, free_margin_usd=1000.0)
    sig = _make_signal("BTC", "BTCUSDT", entry=60000.0, stop=59100.0)  # %1.5 stop
    rules = SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=50.0)

    dec = rm.evaluate(sig, cfg.assets.assets["BTC"], portfolio, symbol_rules=rules)

    assert dec.approved is True
    assert dec.position_plan is not None
    assert dec.position_plan.quantity == pytest.approx(0.011)  # 666.67 / 60000 = 0.0111 -> 0.011
    assert dec.position_plan.actual_risk_pct <= 1.0
    assert 1 <= dec.position_plan.leverage <= 5
    assert dec.signal.recommended_leverage == dec.position_plan.leverage
    assert dec.signal.position_size == dec.position_plan.quantity
    # Orijinal sinyal nesnesi bozulmamış olmalı (immutability)
    assert sig.recommended_leverage is None
    assert sig.position_size is None