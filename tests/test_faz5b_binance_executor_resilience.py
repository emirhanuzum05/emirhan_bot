"""Faz 5B: BinanceFuturesExecutor Canli Dayaniklilik Testleri (7 Uctan Uca Senaryo)."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from pydantic import SecretStr

from src.core.config import load_config
from src.execution.binance_executor import (
    BinanceExecutionError,
    BinanceFuturesExecutor,
    build_client_order_id,
)
from src.risk.models import PositionPlan, RiskDecision, SymbolTradingRules
from src.strategy.models import CategoryScore, MTFAlignment, SignalDirection, TradeSignal


class _FakeResp:
    def __init__(self, status_code: int, payload: Any) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> Any:
        return self._payload


class _FakeSession:
    """HTTP GET/POST/DELETE cagrilarini kaydedip onceden tanimli yanitlari donen sahte oturum."""

    def __init__(self, responses: list[_FakeResp]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, str, dict[str, str]]] = []

    def _dispatch(self, method: str, url: str, **kwargs: Any) -> _FakeResp:
        parsed = urlparse(url)
        qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        self.calls.append((method, parsed.path, qs))
        assert self._responses, f"Beklenmeyen HTTP cagrisi: {method} {parsed.path} {qs}"
        return self._responses.pop(0)

    def post(self, url: str, **kwargs: Any) -> _FakeResp:
        return self._dispatch("POST", url, **kwargs)

    def get(self, url: str, **kwargs: Any) -> _FakeResp:
        return self._dispatch("GET", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> _FakeResp:
        return self._dispatch("DELETE", url, **kwargs)


def _make_executor(tmp_path: Path, session: _FakeSession) -> tuple[BinanceFuturesExecutor, Any]:
    cfg = load_config()
    cfg.settings.app.dry_run = False
    cfg.env.dry_run = False
    cfg.env.binance_testnet = True
    cfg.env.binance_api_key = SecretStr("test_api_key_secret_123")
    cfg.env.binance_api_secret = SecretStr("test_api_secret_xyz_999")
    ex = BinanceFuturesExecutor(
        config=cfg,
        kill_switch_path=tmp_path / "KILL_SWITCH",
        allow_live_execution=True,
        session=session,  # type: ignore[arg-type]
    )
    return ex, cfg


def _make_decision(
    *,
    asset: str = "ETH",
    symbol: str = "ETHUSDT",
    direction: SignalDirection = SignalDirection.LONG,
    entry: float = 3000.0,
    sl: float = 2940.0,
    tp1: float = 3120.0,
    tp2: float = 3180.0,
    tp3: float = 3240.0,
    qty: float = 1.0,
    leverage: int = 3,
) -> RiskDecision:
    is_long = direction == SignalDirection.LONG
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
        summary="Test",
    )
    sig = TradeSignal(
        asset=asset,
        symbol=symbol,
        asset_class="crypto",
        direction=direction,
        score=85.0,
        confidence_label="STRONG",
        mtf_alignment=mtf,
        category_scores={"trend": CategoryScore(name="trend", score=85.0, weight=1.0, reasons=["ok"])},
        entry_price=entry,
        entry_zone_low=entry,
        entry_zone_high=entry,
        stop_loss=sl,
        tp1=tp1,
        tp2=tp2,
        tp3=tp3,
        stop_distance_pct=2.0,
        rr_tp1=2.0,
        rr_tp2=3.0,
        rr_tp3=4.0,
        risk_per_trade_pct=1.0,
        max_leverage_cap=5,
        reasons=["test"],
        generated_at_utc=datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc),
    )
    import dataclasses
    _cand = {
        "asset": asset,
        "symbol": symbol,
        "direction": direction,
        "entry_price": entry,
        "stop_loss": sl,
        "stop_distance": abs(entry - sl),
        "stop_distance_pct": 2.0,
        "quantity": qty,
        "notional_usd": entry * qty,
        "leverage": leverage,
        "effective_account_leverage": 1.0,
        "effective_leverage": 1.0,
        "margin_usd": (entry * qty) / leverage,
        "required_margin_usd": (entry * qty) / leverage,
        "planned_risk_usd": abs(entry - sl) * qty,
        "risk_usd": abs(entry - sl) * qty,
        "actual_risk_usd": abs(entry - sl) * qty,
        "planned_risk_pct": 1.0,
        "risk_pct": 1.0,
        "actual_risk_pct": 1.0,
        "estimated_liquidation_price": entry * 0.7 if is_long else entry * 1.3,
        "liquidation_price": entry * 0.7 if is_long else entry * 1.3,
        "liquidation_buffer_pct": 30.0,
        "liquidation_distance_pct": 30.0,
        "rr_tp1": 2.0,
        "rr_tp2": 3.0,
        "rr_tp3": 4.0,
    }
    _plan_kwargs = {}
    for _f in dataclasses.fields(PositionPlan):
        if _f.name in _cand:
            _plan_kwargs[_f.name] = _cand[_f.name]
        elif _f.default is dataclasses.MISSING and _f.default_factory is dataclasses.MISSING:
            _plan_kwargs[_f.name] = 0.0
    plan = PositionPlan(**_plan_kwargs)
    return RiskDecision(approved=True, signal=sig, position_plan=plan)


def test_faz5b_1_place_limit_entry_uses_gtx_and_deterministic_client_id(tmp_path):
    """Senaryo 1: place_limit_entry GTX Post-Only ve deterministik newClientOrderId gondermeli."""
    cid = build_client_order_id("swing_v1", "ETH", 1_766_000_000_000, "E")
    assert cid == "eb_sw_ETH_1766000000_E"
    assert len(cid) <= 36

    sess = _FakeSession([
        _FakeResp(400, {"code": -4046, "msg": "No need to change margin type."}),
        _FakeResp(200, {"leverage": 3}),
        _FakeResp(200, {"orderId": 1001, "clientOrderId": cid, "status": "NEW"}),
    ])
    ex, cfg = _make_executor(tmp_path, sess)
    prof = cfg.assets.assets["ETH"].model_copy(update={"symbol_verified": True})
    dec = _make_decision()
    rules = SymbolTradingRules(step_size=0.001, tick_size=0.1)

    pending = ex.place_limit_entry(
        dec, prof, strategy_id="swing_v1", candle_open_ms=1_766_000_000_000, bars_ttl=4, symbol_rules=rules
    )
    assert pending.status == "NEW"
    assert pending.client_order_id == cid
    assert pending.order_id == 1001
    method, path, qs = sess.calls[2]
    assert (method, path) == ("POST", "/fapi/v1/order")
    assert qs["type"] == "LIMIT"
    assert qs["timeInForce"] == "GTX"
    assert qs["newClientOrderId"] == cid


def test_faz5b_2_sync_pending_partial_fill_on_expiry_protects_filled_qty(tmp_path):
    """Senaryo 2: Kismi dolum (0.4 / 1.0) + sure dolumu -> iptal + tam 0.4 miktarina gore SL ve orantili TP."""
    cid = build_client_order_id("swing_v1", "ETH", 1_766_000_000_000, "E")
    sess = _FakeSession([
        # place_limit_entry
        _FakeResp(200, {}),
        _FakeResp(200, {}),
        _FakeResp(200, {"orderId": 2001, "clientOrderId": cid, "status": "NEW"}),
        # sync_pending_entry (expired=True): GET -> PARTIALLY_FILLED, DELETE -> OK, GET -> final 0.4, POST SL + 3 TP
        _FakeResp(200, {"orderId": 2001, "status": "PARTIALLY_FILLED", "executedQty": "0.400", "avgPrice": "3000.0"}),
        _FakeResp(200, {"orderId": 2001, "status": "CANCELED"}),
        _FakeResp(200, {"orderId": 2001, "status": "CANCELED", "executedQty": "0.400", "avgPrice": "3000.0"}),
        _FakeResp(200, {"orderId": 2002}),  # STOP_MARKET
        _FakeResp(200, {"orderId": 2003}),  # TP1 (0.4 * 0.4 = 0.16)
        _FakeResp(200, {"orderId": 2004}),  # TP2 (0.4 * 0.3 = 0.12)
        _FakeResp(200, {"orderId": 2005}),  # TP3 (kalan = 0.12)
    ])
    ex, cfg = _make_executor(tmp_path, sess)
    prof = cfg.assets.assets["ETH"].model_copy(update={"symbol_verified": True})
    rules = SymbolTradingRules(step_size=0.01, tick_size=0.1)
    pending = ex.place_limit_entry(_make_decision(qty=1.0), prof, candle_open_ms=1_766_000_000_000, symbol_rules=rules)

    res = ex.sync_pending_entry(pending, expired=True, symbol_rules=rules)
    assert res.status == "PARTIAL_CLOSED_AND_PROTECTED"
    assert abs(res.executed_qty - 0.4) < 1e-9
    assert res.receipt is not None
    assert res.receipt.stop_order_id == 2002
    assert res.receipt.tp_order_ids == [2003, 2004, 2005]
    tp_qtys = [float(c[2]["quantity"]) for c in sess.calls[-3:]]
    assert tp_qtys == [0.16, 0.12, 0.12]


def test_faz5b_3_sync_pending_cancel_race_condition_2011_recovers_fill(tmp_path):
    """Senaryo 3: Sure dolup DELETE gonderilirken emir tam o anda dolduysa (-2011) tekrar sorgulay?p SL/TP baglamali."""
    cid = build_client_order_id("swing_v1", "ETH", 1_766_000_900_000, "E")
    sess = _FakeSession([
        _FakeResp(200, {}),
        _FakeResp(200, {}),
        _FakeResp(200, {"orderId": 3001, "clientOrderId": cid, "status": "NEW"}),
        # GET -> NEW, DELETE -> -2011 (o sirada doldu!), GET -> FILLED 1.0, POST SL + 3 TP
        _FakeResp(200, {"orderId": 3001, "status": "NEW", "executedQty": "0", "avgPrice": "0"}),
        _FakeResp(400, {"code": -2011, "msg": "Unknown order sent."}),
        _FakeResp(200, {"orderId": 3001, "status": "FILLED", "executedQty": "1.0", "avgPrice": "3000.0"}),
        _FakeResp(200, {"orderId": 3002}),
        _FakeResp(200, {"orderId": 3003}),
        _FakeResp(200, {"orderId": 3004}),
        _FakeResp(200, {"orderId": 3005}),
    ])
    ex, cfg = _make_executor(tmp_path, sess)
    prof = cfg.assets.assets["ETH"].model_copy(update={"symbol_verified": True})
    rules = SymbolTradingRules(step_size=0.01, tick_size=0.1)
    pending = ex.place_limit_entry(_make_decision(qty=1.0), prof, candle_open_ms=1_766_000_900_000, symbol_rules=rules)

    res = ex.sync_pending_entry(pending, expired=True, symbol_rules=rules)
    assert res.status == "FILLED"
    assert res.executed_qty == 1.0
    assert res.receipt is not None
    assert res.receipt.stop_order_id == 3002


def test_faz5b_4_single_tp_consolidation_for_btc_mr(tmp_path):
    """Senaryo 4: BTC MR (tp1 == tp2 == tp3) 3'e bolunmeden tek %100 TAKE_PROFIT_MARKET gondermeli."""
    sess = _FakeSession([
        _FakeResp(200, {"orderId": 4001}),  # STOP_MARKET
        _FakeResp(200, {"orderId": 4002}),  # Tek TAKE_PROFIT_MARKET
    ])
    ex, _ = _make_executor(tmp_path, sess)
    rules = SymbolTradingRules(step_size=0.001, tick_size=0.1)

    receipt = ex.attach_protective_orders(
        symbol="BTCUSDT",
        direction="LONG",
        leverage=3,
        entry_order_id=4000,
        executed_qty=0.05,
        avg_fill_price=90000.0,
        stop_loss=88200.0,
        tp1=92700.0,
        tp2=92700.0,
        tp3=92700.0,
        symbol_rules=rules,
    )
    assert receipt.tp_order_ids == [4002]
    assert len(sess.calls) == 2
    assert sess.calls[1][2]["type"] == "TAKE_PROFIT_MARKET"
    assert float(sess.calls[1][2]["quantity"]) == 0.05
    assert sess.calls[1][2]["reduceOnly"] == "true"


def test_faz5b_5_stop_loss_failure_triggers_emergency_market_close(tmp_path):
    """Senaryo 5: STOP_MARKET 2 denemede de reddedilirse pozisyon ciplak kalmadan MARKET reduceOnly ile kapatilmali."""
    sess = _FakeSession([
        _FakeResp(400, {"code": -2021, "msg": "Order would immediately trigger."}),
        _FakeResp(400, {"code": -2021, "msg": "Order would immediately trigger."}),
        _FakeResp(200, {"orderId": 5999, "status": "FILLED"}),  # Acil MARKET reduceOnly kapatma
    ])
    ex, _ = _make_executor(tmp_path, sess)
    rules = SymbolTradingRules(step_size=0.01, tick_size=0.1)

    with pytest.raises(BinanceExecutionError, match="acil kapatma tetiklendi"):
        ex.attach_protective_orders(
            symbol="ETHUSDT",
            direction="LONG",
            leverage=3,
            entry_order_id=5000,
            executed_qty=0.5,
            avg_fill_price=3000.0,
            stop_loss=2940.0,
            tp1=3120.0,
            tp2=3180.0,
            tp3=3240.0,
            symbol_rules=rules,
        )
    assert len(sess.calls) == 3
    m, p, qs = sess.calls[2]
    assert (m, p) == ("POST", "/fapi/v1/order")
    assert qs["type"] == "MARKET"
    assert qs["side"] == "SELL"
    assert qs["reduceOnly"] == "true"
    assert float(qs["quantity"]) == 0.5


def test_faz5b_6_move_stop_loss_places_new_before_canceling_old(tmp_path):
    """Senaryo 6: TP1->BE SL tasimada ONCE yeni STOP_MARKET konmali, SONRA eski SL iptal edilmeli."""
    sess = _FakeSession([
        _FakeResp(200, {"orderId": 6002}),  # Yeni SL
        _FakeResp(200, {"orderId": 6001, "status": "CANCELED"}),  # Eski SL iptal
    ])
    ex, _ = _make_executor(tmp_path, sess)
    rules = SymbolTradingRules(step_size=0.01, tick_size=0.1)

    new_id = ex.move_stop_loss(
        symbol="ETHUSDT",
        direction="LONG",
        new_stop_price=3000.0,
        old_stop_order_id=6001,
        symbol_rules=rules,
    )
    assert new_id == 6002
    assert sess.calls[0][0] == "POST"
    assert sess.calls[0][2]["type"] == "STOP_MARKET"
    assert float(sess.calls[0][2]["stopPrice"]) == 3000.0
    assert sess.calls[1][0] == "DELETE"
    assert sess.calls[1][2]["orderId"] == "6001"


def test_faz5b_7_reconcile_cancels_orphan_orders_and_flags_naked_position(tmp_path):
    """Senaryo 7: Pozisyon sifirken yetim TP/SL iptal edilmeli; pozisyon acikken SL yoksa naked_position=True donmeli."""
    sess = _FakeSession([
        # Durum A: Pozisyon 0, bekleyen LIMIT yok, 2 yetim TP/SL acik -> ikisi de iptal edilmeli
        _FakeResp(200, [{"symbol": "ETHUSDT", "positionAmt": "0.0"}]),
        _FakeResp(200, [
            {"orderId": 7001, "type": "TAKE_PROFIT_MARKET", "reduceOnly": True},
            {"orderId": 7002, "type": "STOP_MARKET", "closePosition": True},
        ]),
        _FakeResp(200, {"orderId": 7001, "status": "CANCELED"}),
        _FakeResp(200, {"orderId": 7002, "status": "CANCELED"}),
        # Durum B: Pozisyon 0.5 acik ama STOP_MARKET yok -> naked_position=True
        _FakeResp(200, [{"symbol": "ETHUSDT", "positionAmt": "0.5"}]),
        _FakeResp(200, [{"orderId": 7010, "type": "TAKE_PROFIT_MARKET", "reduceOnly": True}]),
    ])
    ex, _ = _make_executor(tmp_path, sess)

    rep_a = ex.reconcile_symbol("ETHUSDT")
    assert rep_a.position_amt == 0.0
    assert rep_a.canceled_orphan_ids == [7001, 7002]
    assert not rep_a.naked_position

    rep_b = ex.reconcile_symbol("ETHUSDT")
    assert rep_b.position_amt == 0.5
    assert rep_b.naked_position is True
    assert rep_b.has_stop_order is False
    assert rep_b.canceled_orphan_ids == []
