"""A?ama C / Faz 5B: ?ift g?venlik kilitli ve dayan?kl? Binance USD-M Futures emir y?r?t?c? (Testnet / Live).

G?VENL?K M?MAR?S?:
1. DRY_RUN = true oldu?u s?rece bu s?n?f ba?lat?lamaz ve emir g?nderemez.
2. Ba?latma s?ras?nda allow_live_execution=True parametresi a??k?a verilmelidir.
3. Yeni giri? emirlerinden ?nce KILL_SWITCH dosyas? kontrol edilir.
4. ?zole marjin (ISOLATED), deterministik clientOrderId, GTX Post-Only pasif limit giri?,
   k?smi dolum korumas?, s?f?r-bo?luklu SL ta??ma ve yetim emir reconciliation desteklenir.
5. API key ve secret hi?bir hata mesaj?nda veya log sat?r?nda g?r?nmez.
"""

from __future__ import annotations

import hashlib
import hmac
import re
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

_PROTECTIVE_ORDER_TYPES = {"STOP_MARKET", "TAKE_PROFIT_MARKET", "STOP", "TAKE_PROFIT"}


class BinanceExecutionError(Exception):
    """Binance Futures emir g?nderimi veya g?venlik kilidi hatas?."""


@dataclass(frozen=True)
class LiveExecutionReceipt:
    """Borsaya iletilen giri? + SL + TP emirlerinin ?zet makbuzu."""

    symbol: str
    direction: str
    leverage: int
    entry_order_id: int | str
    executed_qty: float
    avg_fill_price: float
    stop_order_id: int | str
    tp_order_ids: list[int | str]
    testnet: bool


@dataclass(frozen=True)
class PendingLiveOrder:
    """Borsada bekleyen pasif Post-Only (GTX) limit giri? emri."""

    symbol: str
    direction: str
    leverage: int
    client_order_id: str
    order_id: int | str
    limit_price: float
    planned_qty: float
    stop_loss: float
    tp1: float
    tp2: float
    tp3: float
    bars_ttl: int
    testnet: bool
    status: str = "NEW"


@dataclass(frozen=True)
class EntrySyncResult:
    """Bekleyen limit emrinin senkronizasyon / k?smi dolum / s?re dolumu sonucu."""

    status: str
    executed_qty: float
    avg_fill_price: float
    receipt: LiveExecutionReceipt | None = None


@dataclass(frozen=True)
class ReconciliationReport:
    """Tek sembol i?in borsa pozisyon ve a??k emir mutabakat raporu."""

    symbol: str
    position_amt: float
    open_order_count: int
    canceled_orphan_ids: list[int | str]
    naked_position: bool
    has_stop_order: bool
    has_pending_entry: bool


def round_price_to_tick(price: float, tick_size: float) -> float:
    """Fiyat? borsan?n izin verdi?i tick_size ad?m?na yuvarlar."""
    if price <= 0.0:
        return 0.0
    if tick_size <= 0.0:
        return round(float(price), 4)
    p_dec = Decimal(str(price))
    t_dec = Decimal(str(tick_size))
    ticks = (p_dec / t_dec).to_integral_value(rounding=ROUND_DOWN)
    return float(ticks * t_dec)


def build_client_order_id(
    strategy_id: str,
    asset: str,
    candle_open_ms: int,
    leg: str = "E",
) -> str:
    """Deterministik, idempotent ve Binance 36-karakter s?n?r?na uyumlu newClientOrderId ?retir."""
    s_clean = re.sub(r"[^a-zA-Z0-9]", "", strategy_id.lower())
    s_tag = "mr" if "mean" in s_clean else ("sw" if "swing" in s_clean else (s_clean[:4] or "st"))
    a_tag = re.sub(r"[^A-Z0-9]", "", asset.upper())[:8] or "AST"
    ts_sec = int(candle_open_ms // 1000) if candle_open_ms > 10_000_000_000 else int(candle_open_ms)
    leg_tag = re.sub(r"[^A-Za-z0-9]", "", leg.upper())[:4] or "E"
    cid = f"eb_{s_tag}_{a_tag}_{ts_sec}_{leg_tag}"
    return cid[:36]


class BinanceFuturesExecutor:
    """Binance USD-M Futures Testnet/Live emir k?pr?s? (varsay?lan olarak kilitlidir)."""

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
                "G?VENL?K ENGEL?: DRY_RUN aktif! Ger?ek/Testnet emir g?nderilemez."
            )
        if not allow_live_execution:
            raise BinanceExecutionError(
                "G?VENL?K ENGEL?: allow_live_execution=True a??k onay? verilmedi."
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
                "BINANCE_API_KEY ve BINANCE_API_SECRET tan?ml? olmadan emir k?pr?s? ba?lat?lamaz."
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
        self._time_offset_ms: int = 0

    def _sanitize(self, text: str) -> str:
        cleaned = text
        for secret in (self._api_key, self._api_secret):
            if secret and secret in cleaned:
                cleaned = cleaned.replace(secret, "***MASKED***")
        return cleaned

    def sync_server_time(self) -> int:
        """Binance Futures sunucu saatiyle yerel saat fark?n? (ms) kalibre eder."""
        url = f"{self.base_url}/fapi/v1/time"
        try:
            resp = self._session.get(url, timeout=self.timeout_seconds)
            data = resp.json()
            server_ms = int(data["serverTime"])
            local_ms = int(time.time() * 1000)
            self._time_offset_ms = server_ms - local_ms
            return self._time_offset_ms
        except Exception as exc:  # noqa: BLE001
            raise BinanceExecutionError(
                f"Binance sunucu saati senkronize edilemedi: {self._sanitize(str(exc))}"
            ) from None

    def _sign_params(self, params: dict[str, Any]) -> str:
        """Parametreleri sorgu dizisine ?evirir ve HMAC-SHA256 imzas? ekler."""
        clean_params = {k: v for k, v in params.items() if v is not None}
        clean_params["timestamp"] = int(time.time() * 1000) + self._time_offset_ms
        clean_params["recvWindow"] = 5000
        query_str = urlencode(clean_params)
        signature = hmac.new(
            self._api_secret.encode("utf-8"),
            query_str.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return f"{query_str}&signature={signature}"

    def _signed_request(
        self,
        method: str,
        endpoint: str,
        params: dict[str, Any] | None = None,
        allow_error_codes: set[int] | None = None,
    ) -> Any:
        signed_query = self._sign_params(params or {})
        url = f"{self.base_url}{endpoint}?{signed_query}"
        headers = {"X-MBX-APIKEY": self._api_key}
        method_u = method.upper()

        try:
            if method_u == "POST":
                resp = self._session.post(url, headers=headers, timeout=self.timeout_seconds)
            elif method_u == "GET":
                resp = self._session.get(url, headers=headers, timeout=self.timeout_seconds)
            elif method_u == "DELETE":
                resp = self._session.delete(url, headers=headers, timeout=self.timeout_seconds)
            else:
                raise BinanceExecutionError(f"Desteklenmeyen HTTP metodu: {method_u}")
        except requests.RequestException as exc:
            raise BinanceExecutionError(
                f"Binance emir a?? hatas? ({method_u} {endpoint}): {self._sanitize(str(exc))}"
            ) from None

        try:
            data = resp.json()
        except ValueError:
            raise BinanceExecutionError(
                f"Binance ge?ersiz JSON yan?t? (HTTP {resp.status_code})."
            ) from None

        if resp.status_code == 200:
            return data

        err_code = int(data.get("code", 0)) if isinstance(data, dict) else 0
        if allow_error_codes and err_code in allow_error_codes:
            return data

        err_msg = self._sanitize(str(data.get("msg", f"HTTP {resp.status_code}"))) if isinstance(data, dict) else f"HTTP {resp.status_code}"
        raise BinanceExecutionError(
            f"Binance API reddi ({method_u} {endpoint}, code={err_code}): {err_msg}"
        )

    def _signed_post(
        self,
        endpoint: str,
        params: dict[str, Any],
        allow_error_codes: set[int] | None = None,
    ) -> dict[str, Any]:
        data = self._signed_request("POST", endpoint, params, allow_error_codes=allow_error_codes)
        return data if isinstance(data, dict) else {}

    def _assert_new_entry_allowed(
        self,
        decision: RiskDecision,
        profile: AssetProfile,
    ) -> None:
        ks_active, ks_reason = is_kill_switch_active(self.kill_switch_path)
        if ks_active:
            raise BinanceExecutionError(f"KILL SWITCH AKT?F: {ks_reason}")

        if not profile.symbol_verified:
            raise BinanceExecutionError(
                f"{profile.symbol} sembol? do?rulanmam?? (symbol_verified=false)."
            )

        if not decision.approved or decision.position_plan is None:
            raise BinanceExecutionError("Onaylanmam?? sinyal i?in borsa emri g?nderilemez.")

        sig = decision.signal
        if sig.stop_loss is None or sig.tp1 is None or sig.tp2 is None or sig.tp3 is None:
            raise BinanceExecutionError("Stop-loss veya TP seviyeleri eksik; emir reddedildi.")

    def _prepare_margin_and_leverage(self, symbol: str, leverage: int) -> None:
        self._signed_post(
            "/fapi/v1/marginType",
            {"symbol": symbol, "marginType": "ISOLATED"},
            allow_error_codes={-4046},
        )
        self._signed_post(
            "/fapi/v1/leverage",
            {"symbol": symbol, "leverage": int(leverage)},
        )

    def _emergency_close_position(
        self,
        *,
        symbol: str,
        exit_side: str,
        quantity: float,
        step_size: float,
    ) -> None:
        close_qty = round_down_to_step(quantity, step_size)
        if close_qty <= 0.0:
            return
        try:
            self._signed_post(
                "/fapi/v1/order",
                {
                    "symbol": symbol,
                    "side": exit_side,
                    "type": "MARKET",
                    "quantity": close_qty,
                    "reduceOnly": "true",
                },
            )
            logger.critical(
                "AC?L KAPATMA UYGULANDI | {} {} miktar={} (SL yerle?tirilemedi?i i?in pozisyon ??plak b?rak?lmad?)",
                symbol,
                exit_side,
                close_qty,
            )
        except Exception as close_exc:  # noqa: BLE001
            logger.critical(
                "AC?L KAPATMA BA?ARISIZ | {} {} miktar={} | Hata: {}",
                symbol,
                exit_side,
                close_qty,
                self._sanitize(str(close_exc)),
            )

    def attach_protective_orders(
        self,
        *,
        symbol: str,
        direction: str,
        leverage: int,
        entry_order_id: int | str,
        executed_qty: float,
        avg_fill_price: float,
        stop_loss: float,
        tp1: float,
        tp2: float,
        tp3: float,
        symbol_rules: SymbolTradingRules | None = None,
    ) -> LiveExecutionReceipt:
        """Dolan miktar kadar sunucu tarafl? SL (acil kapatma sigortal?) ve tek/kademeli TP ba?lar."""
        sym = symbol.upper()
        rules = symbol_rules or SymbolTradingRules()
        dir_u = direction.upper()
        is_long = dir_u == SignalDirection.LONG.value
        exit_side = "SELL" if is_long else "BUY"

        # 1. Sunucu tarafl? Stop-Loss (2 deneme; ikisi de ba?ar?s?zsa acil MARKET reduceOnly kapatma)
        sl_price = round_price_to_tick(stop_loss, rules.tick_size)
        sl_res: dict[str, Any] | None = None
        last_sl_err: Exception | None = None
        for _attempt in range(2):
            try:
                sl_res = self._signed_post(
                    "/fapi/v1/order",
                    {
                        "symbol": sym,
                        "side": exit_side,
                        "type": "STOP_MARKET",
                        "stopPrice": sl_price,
                        "closePosition": "true",
                        "workingType": "MARK_PRICE",
                    },
                )
                break
            except BinanceExecutionError as sl_exc:
                last_sl_err = sl_exc

        if sl_res is None:
            self._emergency_close_position(
                symbol=sym,
                exit_side=exit_side,
                quantity=executed_qty,
                step_size=rules.step_size,
            )
            raise BinanceExecutionError(
                f"STOP_MARKET yerle?tirilemedi ({sym}); acil kapatma tetiklendi. Sebep: {last_sl_err}"
            )

        stop_order_id = sl_res.get("orderId", "unknown")

        # 2. Tek-TP birle?tirme (?rn. BTC MR: tp1 == tp2 == tp3) vs 3 kademeli TP
        tp_tol = max(1e-9, rules.tick_size * 0.5)
        is_single_tp = (abs(tp1 - tp2) <= tp_tol) and (abs(tp1 - tp3) <= tp_tol)

        tp_order_ids: list[int | str] = []
        if is_single_tp:
            leg_qty = round_down_to_step(executed_qty, rules.step_size)
            if leg_qty > 0.0:
                tp_price = round_price_to_tick(tp1, rules.tick_size)
                tp_res = self._signed_post(
                    "/fapi/v1/order",
                    {
                        "symbol": sym,
                        "side": exit_side,
                        "type": "TAKE_PROFIT_MARKET",
                        "stopPrice": tp_price,
                        "quantity": leg_qty,
                        "reduceOnly": "true",
                        "workingType": "MARK_PRICE",
                    },
                )
                tp_order_ids.append(tp_res.get("orderId", "unknown"))
        else:
            tp_targets = [
                (tp1, self.tp_ratios[0]),
                (tp2, self.tp_ratios[1]),
                (tp3, self.tp_ratios[2]),
            ]
            allocated_qty = 0.0
            for idx, (raw_tp, ratio) in enumerate(tp_targets):
                if idx < 2:
                    leg_qty = round_down_to_step(executed_qty * ratio, rules.step_size)
                else:
                    leg_qty = round_down_to_step(max(0.0, executed_qty - allocated_qty), rules.step_size)

                if leg_qty <= 0.0:
                    continue

                allocated_qty += leg_qty
                tp_price = round_price_to_tick(raw_tp, rules.tick_size)
                tp_res = self._signed_post(
                    "/fapi/v1/order",
                    {
                        "symbol": sym,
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
            "KORUMA EM?RLER? BA?LANDI ({}) | {} {} | Miktar={} | SL={} | TP Emirleri={}",
            "TESTNET" if self.testnet else "LIVE",
            sym,
            dir_u,
            executed_qty,
            sl_price,
            len(tp_order_ids),
        )

        return LiveExecutionReceipt(
            symbol=sym,
            direction=dir_u,
            leverage=int(leverage),
            entry_order_id=entry_order_id,
            executed_qty=executed_qty,
            avg_fill_price=avg_fill_price,
            stop_order_id=stop_order_id,
            tp_order_ids=tp_order_ids,
            testnet=self.testnet,
        )

    def place_limit_entry(
        self,
        decision: RiskDecision,
        profile: AssetProfile,
        *,
        strategy_id: str = "swing_v1",
        candle_open_ms: int = 0,
        bars_ttl: int = 4,
        limit_price: float | None = None,
        symbol_rules: SymbolTradingRules | None = None,
    ) -> PendingLiveOrder:
        """Deterministik clientOrderId ile Post-Only (GTX) pasif limit giri? emri yerle?tirir."""
        self._assert_new_entry_allowed(decision, profile)
        sig = decision.signal
        plan = decision.position_plan
        assert plan is not None
        assert sig.stop_loss is not None and sig.tp1 is not None and sig.tp2 is not None and sig.tp3 is not None

        symbol = profile.symbol.upper()
        rules = symbol_rules or SymbolTradingRules()
        is_long = sig.direction == SignalDirection.LONG
        entry_side = "BUY" if is_long else "SELL"

        raw_lim = float(limit_price if limit_price is not None else (sig.entry_price or 0.0))
        lim_px = round_price_to_tick(raw_lim, rules.tick_size)
        qty = round_down_to_step(float(plan.quantity), rules.step_size)
        if lim_px <= 0.0 or qty <= 0.0:
            raise BinanceExecutionError(f"Ge?ersiz limit fiyat ({lim_px}) veya miktar ({qty}).")

        self._prepare_margin_and_leverage(symbol, int(plan.leverage))

        cid = build_client_order_id(
            strategy_id=strategy_id,
            asset=sig.asset,
            candle_open_ms=candle_open_ms if candle_open_ms > 0 else int(time.time() * 1000),
            leg="E",
        )
        res = self._signed_post(
            "/fapi/v1/order",
            {
                "symbol": symbol,
                "side": entry_side,
                "type": "LIMIT",
                "timeInForce": "GTX",
                "price": lim_px,
                "quantity": qty,
                "newClientOrderId": cid,
            },
            allow_error_codes={-5022},
        )
        if int(res.get("code", 0) or 0) == -5022:
            logger.info("GTX POST-ONLY RED (-5022) | {} {} Limit={} (Taker dolum engellendi)", symbol, entry_side, lim_px)
            return PendingLiveOrder(
                symbol=symbol,
                direction=sig.direction.value,
                leverage=int(plan.leverage),
                client_order_id=cid,
                order_id="rejected_gtx",
                limit_price=lim_px,
                planned_qty=qty,
                stop_loss=float(sig.stop_loss),
                tp1=float(sig.tp1),
                tp2=float(sig.tp2),
                tp3=float(sig.tp3),
                bars_ttl=int(bars_ttl),
                testnet=self.testnet,
                status="REJECTED_POST_ONLY",
            )

        return PendingLiveOrder(
            symbol=symbol,
            direction=sig.direction.value,
            leverage=int(plan.leverage),
            client_order_id=str(res.get("clientOrderId") or cid),
            order_id=res.get("orderId", "unknown"),
            limit_price=lim_px,
            planned_qty=qty,
            stop_loss=float(sig.stop_loss),
            tp1=float(sig.tp1),
            tp2=float(sig.tp2),
            tp3=float(sig.tp3),
            bars_ttl=int(bars_ttl),
            testnet=self.testnet,
            status=str(res.get("status", "NEW")).upper(),
        )

    def sync_pending_entry(
        self,
        pending: PendingLiveOrder,
        *,
        expired: bool = False,
        symbol_rules: SymbolTradingRules | None = None,
    ) -> EntrySyncResult:
        """Bekleyen limit emrini sorgular; tam/k?smi dolumda koruma ba?lar, s?re dolduysa iptal eder."""
        if pending.status == "REJECTED_POST_ONLY":
            return EntrySyncResult(status="REJECTED_POST_ONLY", executed_qty=0.0, avg_fill_price=0.0)

        def _query_order() -> dict[str, Any]:
            res = self._signed_request(
                "GET",
                "/fapi/v1/order",
                {"symbol": pending.symbol, "origClientOrderId": pending.client_order_id},
            )
            return res if isinstance(res, dict) else {}

        info = _query_order()
        status = str(info.get("status", "NEW")).upper()
        exec_qty = float(info.get("executedQty") or 0.0)
        avg_px = float(info.get("avgPrice") or pending.limit_price)
        oid = info.get("orderId", pending.order_id)

        if status == "FILLED":
            receipt = self.attach_protective_orders(
                symbol=pending.symbol,
                direction=pending.direction,
                leverage=pending.leverage,
                entry_order_id=oid,
                executed_qty=exec_qty,
                avg_fill_price=avg_px,
                stop_loss=pending.stop_loss,
                tp1=pending.tp1,
                tp2=pending.tp2,
                tp3=pending.tp3,
                symbol_rules=symbol_rules,
            )
            return EntrySyncResult(
                status="FILLED",
                executed_qty=exec_qty,
                avg_fill_price=avg_px,
                receipt=receipt,
            )

        if status in ("NEW", "PARTIALLY_FILLED"):
            if not expired:
                return EntrySyncResult(
                    status="PENDING",
                    executed_qty=exec_qty,
                    avg_fill_price=avg_px if exec_qty > 0.0 else 0.0,
                )

            # S?re doldu: kalan a??k emri iptal et (-2011 iptal yar???na dayan?kl?)
            cancel_res = self._signed_request(
                "DELETE",
                "/fapi/v1/order",
                {"symbol": pending.symbol, "origClientOrderId": pending.client_order_id},
                allow_error_codes={-2011},
            )
            cancel_code = int(cancel_res.get("code", 0) or 0) if isinstance(cancel_res, dict) else 0

            # K?smi dolum veya -2011 yar??? varsa nihai executedQty'yi tekrar do?rula
            if status == "PARTIALLY_FILLED" or cancel_code == -2011:
                final_info = _query_order()
                final_status = str(final_info.get("status", status)).upper()
                final_qty = float(final_info.get("executedQty") or 0.0)
                final_px = float(final_info.get("avgPrice") or pending.limit_price)
                final_oid = final_info.get("orderId", oid)
                if final_qty > 0.0:
                    receipt = self.attach_protective_orders(
                        symbol=pending.symbol,
                        direction=pending.direction,
                        leverage=pending.leverage,
                        entry_order_id=final_oid,
                        executed_qty=final_qty,
                        avg_fill_price=final_px,
                        stop_loss=pending.stop_loss,
                        tp1=pending.tp1,
                        tp2=pending.tp2,
                        tp3=pending.tp3,
                        symbol_rules=symbol_rules,
                    )
                    out_st = "FILLED" if final_status == "FILLED" else "PARTIAL_CLOSED_AND_PROTECTED"
                    return EntrySyncResult(
                        status=out_st,
                        executed_qty=final_qty,
                        avg_fill_price=final_px,
                        receipt=receipt,
                    )

            return EntrySyncResult(status="EXPIRED_CANCELED", executed_qty=0.0, avg_fill_price=0.0)

        # CANCELED / EXPIRED ama ?ncesinde k?smi dolum ger?ekle?mi?se pozisyonu korumas?z b?rakma
        if exec_qty > 0.0:
            receipt = self.attach_protective_orders(
                symbol=pending.symbol,
                direction=pending.direction,
                leverage=pending.leverage,
                entry_order_id=oid,
                executed_qty=exec_qty,
                avg_fill_price=avg_px,
                stop_loss=pending.stop_loss,
                tp1=pending.tp1,
                tp2=pending.tp2,
                tp3=pending.tp3,
                symbol_rules=symbol_rules,
            )
            return EntrySyncResult(
                status="PARTIAL_CLOSED_AND_PROTECTED",
                executed_qty=exec_qty,
                avg_fill_price=avg_px,
                receipt=receipt,
            )

        return EntrySyncResult(status="CANCELED", executed_qty=0.0, avg_fill_price=0.0)

    def move_stop_loss(
        self,
        *,
        symbol: str,
        direction: str,
        new_stop_price: float,
        old_stop_order_id: int | str,
        symbol_rules: SymbolTradingRules | None = None,
    ) -> int | str:
        """S?f?r-bo?luklu SL ta??ma: ?NCE yeni STOP_MARKET koyar, onaydan SONRA eski SL'yi iptal eder."""
        sym = symbol.upper()
        rules = symbol_rules or SymbolTradingRules()
        is_long = direction.upper() == SignalDirection.LONG.value
        exit_side = "SELL" if is_long else "BUY"
        sl_px = round_price_to_tick(new_stop_price, rules.tick_size)
        if sl_px <= 0.0:
            raise BinanceExecutionError(f"Ge?ersiz yeni SL fiyat?: {new_stop_price}")

        new_res = self._signed_post(
            "/fapi/v1/order",
            {
                "symbol": sym,
                "side": exit_side,
                "type": "STOP_MARKET",
                "stopPrice": sl_px,
                "closePosition": "true",
                "workingType": "MARK_PRICE",
            },
        )
        new_id = new_res.get("orderId", "unknown")

        self._signed_request(
            "DELETE",
            "/fapi/v1/order",
            {"symbol": sym, "orderId": old_stop_order_id},
            allow_error_codes={-2011},
        )
        logger.info("SL TA?INDI | {} {} | Yeni SL={} (id={}) | Eski SL iptal (id={})", sym, direction, sl_px, new_id, old_stop_order_id)
        return new_id

    def reconcile_symbol(self, symbol: str) -> ReconciliationReport:
        """Borsadaki ger?ek pozisyon ve a??k emirleri kar??la?t?r?r; yetim SL/TP temizler, ??plak pozisyonu i?aretler."""
        sym = symbol.upper()
        pos_data = self._signed_request("GET", "/fapi/v2/positionRisk", {"symbol": sym})
        pos_list = pos_data if isinstance(pos_data, list) else ([pos_data] if isinstance(pos_data, dict) else [])
        pos_amt = 0.0
        for row in pos_list:
            if str(row.get("symbol", "")).upper() == sym:
                pos_amt = float(row.get("positionAmt") or 0.0)
                break

        orders_data = self._signed_request("GET", "/fapi/v1/openOrders", {"symbol": sym})
        open_orders = orders_data if isinstance(orders_data, list) else []

        has_pending_entry = any(
            str(o.get("type", "")).upper() == "LIMIT"
            and not bool(o.get("reduceOnly", False))
            and not bool(o.get("closePosition", False))
            for o in open_orders
        )
        has_stop_order = any(
            str(o.get("type", "")).upper() in ("STOP_MARKET", "STOP")
            for o in open_orders
        )
        protective_orders = [
            o for o in open_orders
            if (
                str(o.get("type", "")).upper() in _PROTECTIVE_ORDER_TYPES
                or bool(o.get("reduceOnly", False))
                or bool(o.get("closePosition", False))
            )
        ]

        canceled_orphans: list[int | str] = []
        if abs(pos_amt) == 0.0 and not has_pending_entry and protective_orders:
            for ord_row in protective_orders:
                oid = ord_row.get("orderId")
                if oid is None:
                    continue
                self._signed_request(
                    "DELETE",
                    "/fapi/v1/order",
                    {"symbol": sym, "orderId": oid},
                    allow_error_codes={-2011},
                )
                canceled_orphans.append(oid)
            if canceled_orphans:
                logger.warning("YET?M EM?RLER TEM?ZLEND? | {} | ?ptal edilen ID'ler={}", sym, canceled_orphans)

        naked_position = (abs(pos_amt) > 0.0) and (not has_stop_order)
        if naked_position:
            logger.critical("?IPLAK POZ?SYON TESP?T? | {} | positionAmt={} | STOP_MARKET YOK!", sym, pos_amt)

        return ReconciliationReport(
            symbol=sym,
            position_amt=pos_amt,
            open_order_count=len(open_orders),
            canceled_orphan_ids=canceled_orphans,
            naked_position=naked_position,
            has_stop_order=has_stop_order,
            has_pending_entry=has_pending_entry,
        )

    def execute_approved_decision(
        self,
        decision: RiskDecision,
        profile: AssetProfile,
        symbol_rules: SymbolTradingRules | None = None,
    ) -> LiveExecutionReceipt:
        """RiskManager onayl? i?lemi izole marjin, MARKET giri?, SL ve kademeli TP ile borsaya iletir (geriye uyumlu)."""
        self._assert_new_entry_allowed(decision, profile)
        sig = decision.signal
        plan = decision.position_plan
        assert plan is not None
        assert sig.stop_loss is not None and sig.tp1 is not None and sig.tp2 is not None and sig.tp3 is not None

        symbol = profile.symbol.upper()
        is_long = sig.direction == SignalDirection.LONG
        entry_side = "BUY" if is_long else "SELL"

        self._prepare_margin_and_leverage(symbol, int(plan.leverage))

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

        return self.attach_protective_orders(
            symbol=symbol,
            direction=sig.direction.value,
            leverage=int(plan.leverage),
            entry_order_id=entry_order_id,
            executed_qty=exec_qty,
            avg_fill_price=avg_price,
            stop_loss=float(sig.stop_loss),
            tp1=float(sig.tp1),
            tp2=float(sig.tp2),
            tp3=float(sig.tp3),
            symbol_rules=symbol_rules,
        )
