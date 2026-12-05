"""Aşama C: Çift güvenlik kilitli Binance USD-M Futures emir yürütücü (Testnet / Live).

GÜVENLİK MİMARİSİ:
1. DRY_RUN = true olduğu sürece bu sınıf başlatılamaz ve emir gönderemez.
2. Başlatma sırasında allow_live_execution=True parametresi açıkça verilmelidir.
3. Her emirden önce KILL_SWITCH dosyası kontrol edilir.
4. İzole marjin (ISOLATED) ve risk bazlı kaldıraç ayarlanır; giriş emriyle birlikte
   borsanın kendi sunucusuna STOP_MARKET ve kademeli TAKE_PROFIT_MARKET (reduceOnly)
   emirleri yerleştirilir.
5. API key ve secret hiçbir hata mesajında veya log satırında görünmez.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests
from loguru import logger

from src.core.config import AppConfig, AssetProfile
from src.risk.limits import is_kill_switch_active
from src.risk.models import RiskDecision, SymbolTradingRules
from src.risk.position_sizing import round_down_to_step
from src.strategy.models import SignalDirection

BINANCE_LIVE_FAPI = "https://fapi.binance.com"
BINANCE_TESTNET_FAPI = "https://testnet.binancefuture.com"


class BinanceExecutionError(Exception):
    """Binance Futures emir gönderimi veya güvenlik kilidi hatası."""


@dataclass(frozen=True)
class LiveExecutionReceipt:
    """Borsaya iletilen giriş + SL + TP emirlerinin özet makbuzu."""

    symbol: str
    direction: str
    leverage: int
    entry_order_id: int | str
    executed_qty: float
    avg_fill_price: float
    stop_order_id: int | str
    tp_order_ids: list[int | str]
    testnet: bool


def round_price_to_tick(price: float, tick_size: float) -> float:
    """Fiyatı borsanın izin verdiği tick_size adımına yuvarlar."""
    if price <= 0.0:
        return 0.0
    if tick_size <= 0.0:
        return round(float(price), 4)
    p_dec = Decimal(str(price))
    t_dec = Decimal(str(tick_size))
    ticks = (p_dec / t_dec).to_integral_value(rounding=ROUND_DOWN)
    return float(ticks * t_dec)


class BinanceFuturesExecutor:
    """Binance USD-M Futures Testnet/Live emir köprüsü (varsayılan olarak kilitlidir)."""

    def __init__(
        self,
        config: AppConfig,
        kill_switch_path: Path | str,
        allow_live_execution: bool = False,
        timeout_seconds: float = 10.0,
        session: requests.Session | None = None,
    ) -> None:
        if config.is_dry_run:
            raise BinanceExecutionError(
                "GÜVENLİK ENGELİ: DRY_RUN aktif! Gerçek/Testnet emir gönderilemez."
            )
        if not allow_live_execution:
            raise BinanceExecutionError(
                "GÜVENLİK ENGELİ: allow_live_execution=True açık onayı verilmedi."
            )

        api_key = (
            config.env.binance_api_key.get_secret_value().strip()
            if config.env.binance_api_key
            else ""
        )
        api_secret = (
            config.env.binance_api_secret.get_secret_value().strip()
            if config.env.binance_api_secret
            else ""
        )
        if not api_key or not api_secret:
            raise BinanceExecutionError(
                "BINANCE_API_KEY ve BINANCE_API_SECRET tanımlı olmadan emir köprüsü başlatılamaz."
            )

        self._api_key = api_key
        self._api_secret = api_secret
        self.testnet = bool(config.env.binance_testnet)
        self.base_url = BINANCE_TESTNET_FAPI if self.testnet else BINANCE_LIVE_FAPI
        self.kill_switch_path = Path(kill_switch_path)
        self.tp_ratios = (
            config.settings.paper_trading.tp1_close_ratio,
            config.settings.paper_trading.tp2_close_ratio,
            config.settings.paper_trading.tp3_close_ratio,
        )
        self.timeout_seconds = timeout_seconds
        self._session = session or requests.Session()

    def _sanitize(self, text: str) -> str:
        cleaned = text
        for secret in (self._api_key, self._api_secret):
            if secret and secret in cleaned:
                cleaned = cleaned.replace(secret, "***MASKED***")
        return cleaned

    def _sign_params(self, params: dict[str, Any]) -> str:
        """Parametreleri sorgu dizisine çevirir ve HMAC-SHA256 imzası ekler."""
        clean_params = {k: v for k, v in params.items() if v is not None}
        clean_params["timestamp"] = int(time.time() * 1000)
        clean_params["recvWindow"] = 5000
        query_str = urlencode(clean_params)
        signature = hmac.new(
            self._api_secret.encode("utf-8"),
            query_str.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return f"{query_str}&signature={signature}"

    def _signed_post(
        self,
        endpoint: str,
        params: dict[str, Any],
        allow_error_codes: set[int] | None = None,
    ) -> dict[str, Any]:
        signed_query = self._sign_params(params)
        url = f"{self.base_url}{endpoint}?{signed_query}"
        headers = {"X-MBX-APIKEY": self._api_key}

        try:
            resp = self._session.post(url, headers=headers, timeout=self.timeout_seconds)
        except requests.RequestException as exc:
            raise BinanceExecutionError(
                f"Binance emir ağı hatası ({endpoint}): {self._sanitize(str(exc))}"
            ) from None

        try:
            data = resp.json()
        except ValueError:
            raise BinanceExecutionError(
                f"Binance geçersiz JSON yanıtı (HTTP {resp.status_code})."
            ) from None

        if resp.status_code == 200:
            return data if isinstance(data, dict) else {}

        err_code = int(data.get("code", 0)) if isinstance(data, dict) else 0
        if allow_error_codes and err_code in allow_error_codes:
            return data

        err_msg = self._sanitize(str(data.get("msg", f"HTTP {resp.status_code}")))
        raise BinanceExecutionError(
            f"Binance API reddi ({endpoint}, code={err_code}): {err_msg}"
        )

    def execute_approved_decision(
        self,
        decision: RiskDecision,
        profile: AssetProfile,
        symbol_rules: SymbolTradingRules | None = None,
    ) -> LiveExecutionReceipt:
        """RiskManager onaylı işlemi izole marjin, SL ve kademeli TP ile borsaya iletir."""
        ks_active, ks_reason = is_kill_switch_active(self.kill_switch_path)
        if ks_active:
            raise BinanceExecutionError(f"KILL SWITCH AKTİF: {ks_reason}")

        if not profile.symbol_verified:
            raise BinanceExecutionError(
                f"{profile.symbol} sembolü doğrulanmamış (symbol_verified=false)."
            )

        if not decision.approved or decision.position_plan is None:
            raise BinanceExecutionError("Onaylanmamış sinyal için borsa emri gönderilemez.")

        sig = decision.signal
        plan = decision.position_plan
        if sig.stop_loss is None or sig.tp1 is None or sig.tp2 is None or sig.tp3 is None:
            raise BinanceExecutionError("Stop-loss veya TP seviyeleri eksik; emir reddedildi.")

        symbol = profile.symbol.upper()
        rules = symbol_rules or SymbolTradingRules()
        is_long = sig.direction == SignalDirection.LONG
        entry_side = "BUY" if is_long else "SELL"
        exit_side = "SELL" if is_long else "BUY"

        # 1. İzole marjin modu (-4046: zaten ISOLATED ise hata sayma)
        self._signed_post(
            "/fapi/v1/marginType",
            {"symbol": symbol, "marginType": "ISOLATED"},
            allow_error_codes={-4046},
        )

        # 2. Kaldıraç ayarla
        self._signed_post(
            "/fapi/v1/leverage",
            {"symbol": symbol, "leverage": int(plan.leverage)},
        )

        # 3. Piyasa giriş emri
        entry_res = self._signed_post(
            "/fapi/v1/order",
            {
                "symbol": symbol,
                "side": entry_side,
                "type": "MARKET",
                "quantity": plan.quantity,
            },
        )
        entry_order_id = entry_res.get("orderId", "unknown")
        exec_qty = float(entry_res.get("executedQty") or plan.quantity)
        avg_price = float(entry_res.get("avgPrice") or sig.entry_price or 0.0)

        # 4. Sunucu taraflı Stop-Loss emri (closePosition=true)
        sl_price = round_price_to_tick(sig.stop_loss, rules.tick_size)
        sl_res = self._signed_post(
            "/fapi/v1/order",
            {
                "symbol": symbol,
                "side": exit_side,
                "type": "STOP_MARKET",
                "stopPrice": sl_price,
                "closePosition": "true",
                "workingType": "MARK_PRICE",
            },
        )
        stop_order_id = sl_res.get("orderId", "unknown")

        # 5. Kademeli Take-Profit emirleri (reduceOnly=true)
        tp_targets = [
            (sig.tp1, self.tp_ratios[0]),
            (sig.tp2, self.tp_ratios[1]),
            (sig.tp3, self.tp_ratios[2]),
        ]
        tp_order_ids: list[int | str] = []
        allocated_qty = 0.0

        for idx, (raw_tp, ratio) in enumerate(tp_targets):
            if idx < 2:
                leg_qty = round_down_to_step(exec_qty * ratio, rules.step_size)
            else:
                # Son parçada kalan tüm miktarı yuvarla ki küsürat açık kalmasın
                leg_qty = round_down_to_step(max(0.0, exec_qty - allocated_qty), rules.step_size)

            if leg_qty <= 0.0:
                continue

            allocated_qty += leg_qty
            tp_price = round_price_to_tick(raw_tp, rules.tick_size)
            tp_res = self._signed_post(
                "/fapi/v1/order",
                {
                    "symbol": symbol,
                    "side": exit_side,
                    "type": "TAKE_PROFIT_MARKET",
                    "stopPrice": tp_price,
                    "quantity": leg_qty,
                    "reduceOnly": "true",
                    "workingType": "MARK_PRICE",
                },
            )
            tp_order_ids.append(tp_res.get("orderId", "unknown"))

        logger.info(
            "CANLI/TESTNET EMİR İLETİLDİ ({}) | {} {} | Miktar={} | SL={} | TP Emirleri={}",
            "TESTNET" if self.testnet else "LIVE",
            symbol,
            entry_side,
            exec_qty,
            sl_price,
            len(tp_order_ids),
        )

        return LiveExecutionReceipt(
            symbol=symbol,
            direction=sig.direction.value,
            leverage=plan.leverage,
            entry_order_id=entry_order_id,
            executed_qty=exec_qty,
            avg_fill_price=avg_price,
            stop_order_id=stop_order_id,
            tp_order_ids=tp_order_ids,
            testnet=self.testnet,
        )