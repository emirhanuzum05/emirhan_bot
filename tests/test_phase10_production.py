# # """Faz 10 üretim altyapısı testleri: takvim cache, watchdog/günlük özet ve Binance emir köprüsü."""

# # from __future__ import annotations

# # from datetime import datetime, timedelta, timezone
# # from pathlib import Path
# # from typing import Any

# # import pandas as pd
# # import pytest

# # from src.core.config import MonitoringSettings, load_config
# # from src.core.time_utils import utc_to_ms
# # from src.execution.binance_executor import (
# #     BinanceExecutionError,
# #     BinanceFuturesExecutor,
# #     round_price_to_tick,
# # )
# # from src.monitoring.watchdog import BotWatchdog
# # from src.news.calendar import EconomicCalendarProvider
# # from src.risk.models import PositionPlan, RiskDecision, SymbolTradingRules
# # from src.strategy.models import MTFAlignment, SignalDirection, TradeSignal
# # from src.telegram.store import TelegramStateStore

# # PROJECT_ROOT = Path(__file__).resolve().parents[1]


# # class FakeHTTPResponse:
# #     def __init__(self, status_code: int, payload: Any) -> None:
# #         self.status_code = status_code
# #         self._payload = payload

# #     def json(self) -> Any:
# #         return self._payload


# # class FakeHTTPSession:
# #     def __init__(self, responses: list[FakeHTTPResponse]) -> None:
# #         self.responses = list(responses)
# #         self.calls: list[dict[str, Any]] = []

# #     def get(self, url: str, **kwargs: Any) -> FakeHTTPResponse:
# #         self.calls.append({"method": "GET", "url": url, **kwargs})
# #         return self.responses.pop(0)

# #     def post(self, url: str, **kwargs: Any) -> FakeHTTPResponse:
# #         self.calls.append({"method": "POST", "url": url, **kwargs})
# #         return self.responses.pop(0)


# # def test_calendar_provider_caches_feed_and_avoids_duplicate_http_calls(tmp_path: Path) -> None:
# #     """Takvim beslemesi önbelleğe yazılmalı ve TTL içinde ikinci HTTP isteği atılmamalıdır."""
# #     cache_file = tmp_path / "cal_cache.json"
# #     fake_feed = [
# #         {
# #             "title": "CPI m/m",
# #             "country": "USD",
# #             "date": "2026-12-03T13:30:00+00:00",
# #             "impact": "High",
# #         }
# #     ]
# #     session = FakeHTTPSession([FakeHTTPResponse(200, payload=fake_feed)])
# #     provider = EconomicCalendarProvider(
# #         enable_auto_eia=False,
# #         enable_public_feed=True,
# #         manual_events_path=tmp_path / "none.json",
# #         session=session,  # type: ignore[arg-type]
# #         cache_path=cache_file,
# #         cache_ttl_minutes=60,
# #     )

# #     t0 = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
# #     ev1 = provider.get_upcoming_and_recent_events(now_utc=t0)
# #     assert len(ev1) == 1
# #     assert len(session.calls) == 1

# #     # 15 dk sonra ikinci çağrı önbellekten gelmeli (HTTP 429 riski sıfır)
# #     ev2 = provider.get_upcoming_and_recent_events(now_utc=t0 + timedelta(minutes=15))
# #     assert len(ev2) == 1
# #     assert len(session.calls) == 1


# # def test_watchdog_daily_summary_idempotency_and_stale_data_detection(tmp_path: Path) -> None:
# #     """Günlük UTC özeti günde yalnız 1 kez tetiklenmeli; eski veri uyarısı doğru çalışmalıdır."""
# #     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
# #     store = TelegramStateStore(db_path=tmp_path / "tg.db")
# #     wd = BotWatchdog(
# #         store=store,
# #         cfg=MonitoringSettings(
# #             daily_summary_hour_utc=0,
# #             daily_summary_minute_utc=5,
# #             stale_data_max_minutes=45,
# #         ),
# #     )

# #     t_before = datetime(2026, 12, 3, 0, 2, tzinfo=timezone.utc)
# #     t_after = datetime(2026, 12, 3, 0, 6, tzinfo=timezone.utc)

# #     assert wd.should_send_daily_summary(t_before) is False
# #     assert wd.should_send_daily_summary(t_after) is True

# #     wd.mark_daily_summary_sent(t_after)
# #     assert wd.should_send_daily_summary(t_after + timedelta(hours=2)) is False

# #     # Stale data check: BTC mumu 60 dk eski -> uyarı vermeli
# #     old_close = t_after - timedelta(minutes=60)
# #     df_stale = pd.DataFrame({"close_time_ms": [utc_to_ms(old_close)]})
# #     warnings = wd.check_data_freshness(
# #         latest_15m_by_asset={"BTC": df_stale},
# #         profiles={"BTC": cfg.assets.assets["BTC"]},
# #         now_utc=t_after,
# #     )
# #     assert len(warnings) == 1
# #     assert "BTC" in warnings[0]


# # def test_binance_executor_enforces_double_lock_safety(tmp_path: Path) -> None:
# #     """DRY_RUN=True iken veya allow_live_execution=False iken emir köprüsü kesinlikle reddedilmelidir."""
# #     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
# #     cfg.env.binance_api_key = "test_key"  # type: ignore[assignment]
# #     cfg.env.binance_api_secret = "test_secret"  # type: ignore[assignment]

# #     # 1. DRY_RUN aktifken hata vermeli
# #     with pytest.raises(BinanceExecutionError, match="DRY_RUN"):
# #         BinanceFuturesExecutor(
# #             config=cfg,
# #             kill_switch_path=tmp_path / "KS",
# #             allow_live_execution=True,
# #         )

# #     # 2. DRY_RUN kapalı olsa bile allow_live_execution=False iken hata vermeli
# #     cfg.settings.app.dry_run = False
# #     cfg.env.dry_run = False
# #     with pytest.raises(BinanceExecutionError, match="allow_live_execution"):
# #         BinanceFuturesExecutor(
# #             config=cfg,
# #             kill_switch_path=tmp_path / "KS",
# #             allow_live_execution=False,
# #         )


# # def test_binance_executor_places_isolated_entry_sl_and_tp_orders(tmp_path: Path) -> None:
# #     """Çift kilit açıldığında izole marjin, kaldıraç, MARKET giriş, STOP_MARKET ve 3 TP emri gönderilmelidir."""
# #     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
# #     cfg.settings.app.dry_run = False
# #     cfg.env.dry_run = False
# #     cfg.env.binance_testnet = True
# #     cfg.env.binance_api_key = "my_secret_key"  # type: ignore[assignment]
# #     cfg.env.binance_api_secret = "my_secret_val"  # type: ignore[assignment]

# #     session = FakeHTTPSession(
# #         [
# #             FakeHTTPResponse(200, {"code": 200, "msg": "success"}),  # marginType
# #             FakeHTTPResponse(200, {"leverage": 3}),  # leverage
# #             FakeHTTPResponse(200, {"orderId": 1001, "executedQty": "0.010", "avgPrice": "60000.0"}),  # entry
# #             FakeHTTPResponse(200, {"orderId": 1002}),  # STOP_MARKET
# #             FakeHTTPResponse(200, {"orderId": 1003}),  # TP1 (0.004)
# #             FakeHTTPResponse(200, {"orderId": 1004}),  # TP2 (0.003)
# #             FakeHTTPResponse(200, {"orderId": 1005}),  # TP3 (0.003)
# #         ]
# #     )

# #     executor = BinanceFuturesExecutor(
# #         config=cfg,
# #         kill_switch_path=tmp_path / "KS",
# #         allow_live_execution=True,
# #         session=session,  # type: ignore[arg-type]
# #     )

# #     now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
# #     mtf = MTFAlignment(1, 1, 1, 1, "TREND_UP", "TREND_UP", "TREND_UP", "TREND_UP", SignalDirection.LONG, "FULL_ALIGN", "OK")
# #     sig = TradeSignal(
# #         asset="BTC",
# #         symbol="BTCUSDT",
# #         asset_class="crypto",
# #         direction=SignalDirection.LONG,
# #         score=82.0,
# #         confidence_label="STRONG",
# #         mtf_alignment=mtf,
# #         category_scores={},
# #         entry_price=60000.0,
# #         entry_zone_low=59950.0,
# #         entry_zone_high=60050.0,
# #         stop_loss=59100.0,
# #         tp1=61485.0,
# #         tp2=62385.0,
# #         tp3=63285.0,
# #         stop_distance_pct=1.5,
# #         rr_tp1=1.65,
# #         rr_tp2=2.65,
# #         rr_tp3=3.65,
# #         risk_per_trade_pct=1.0,
# #         max_leverage_cap=5,
# #         recommended_leverage=3,
# #         position_size=0.010,
# #         generated_at_utc=now,
# #     )
# #     plan = PositionPlan(
# #         quantity=0.010,
# #         notional_usd=600.0,
# #         margin_usd=200.0,
# #         planned_risk_usd=9.0,
# #         actual_risk_usd=9.0,
# #         actual_risk_pct=0.90,
# #         leverage=3,
# #         effective_account_leverage=0.60,
# #         stop_distance_pct=1.5,
# #         est_liquidation_price=40300.0,
# #         liq_distance_pct=32.8,
# #         stop_to_liq_buffer_pct=31.3,
# #     )
# #     decision = RiskDecision(approved=True, signal=sig, position_plan=plan)
# #     rules = SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=50.0, tick_size=0.1)

# #     receipt = executor.execute_approved_decision(
# #         decision=decision,
# #         profile=cfg.assets.assets["BTC"],
# #         symbol_rules=rules,
# #     )

# #     assert receipt.testnet is True
# #     assert receipt.entry_order_id == 1001
# #     assert receipt.stop_order_id == 1002
# #     assert receipt.tp_order_ids == [1003, 1004, 1005]
# #     assert len(session.calls) == 7
# #     assert all("testnet.binancefuture.com" in c["url"] for c in session.calls)
# #     assert round_price_to_tick(61485.17, 0.1) == pytest.approx(61485.1)












# """Faz 10 üretim altyapısı testleri: takvim cache, watchdog/günlük özet ve Binance emir köprüsü."""

# from __future__ import annotations

# from datetime import datetime, timedelta, timezone
# from pathlib import Path
# from typing import Any

# import pandas as pd
# import pytest
# from pydantic import SecretStr

# from src.core.config import MonitoringSettings, load_config
# from src.core.time_utils import utc_to_ms
# from src.execution.binance_executor import (
#     BinanceExecutionError,
#     BinanceFuturesExecutor,
#     round_price_to_tick,
# )
# from src.monitoring.watchdog import BotWatchdog
# from src.news.calendar import EconomicCalendarProvider
# from src.risk.models import PositionPlan, RiskDecision, SymbolTradingRules
# from src.strategy.models import MTFAlignment, SignalDirection, TradeSignal
# from src.telegram.store import TelegramStateStore

# PROJECT_ROOT = Path(__file__).resolve().parents[1]


# class FakeHTTPResponse:
#     def __init__(self, status_code: int, payload: Any) -> None:
#         self.status_code = status_code
#         self._payload = payload

#     def json(self) -> Any:
#         return self._payload


# class FakeHTTPSession:
#     def __init__(self, responses: list[FakeHTTPResponse]) -> None:
#         self.responses = list(responses)
#         self.calls: list[dict[str, Any]] = []

#     def get(self, url: str, **kwargs: Any) -> FakeHTTPResponse:
#         self.calls.append({"method": "GET", "url": url, **kwargs})
#         return self.responses.pop(0)

#     def post(self, url: str, **kwargs: Any) -> FakeHTTPResponse:
#         self.calls.append({"method": "POST", "url": url, **kwargs})
#         return self.responses.pop(0)


# def test_calendar_provider_caches_feed_and_avoids_duplicate_http_calls(tmp_path: Path) -> None:
#     """Takvim beslemesi önbelleğe yazılmalı ve TTL içinde ikinci HTTP isteği atılmamalıdır."""
#     cache_file = tmp_path / "cal_cache.json"
#     fake_feed = [
#         {
#             "title": "CPI m/m",
#             "country": "USD",
#             "date": "2026-12-03T13:30:00+00:00",
#             "impact": "High",
#         }
#     ]
#     session = FakeHTTPSession([FakeHTTPResponse(200, payload=fake_feed)])
#     provider = EconomicCalendarProvider(
#         enable_auto_eia=False,
#         enable_public_feed=True,
#         manual_events_path=tmp_path / "none.json",
#         session=session,  # type: ignore[arg-type]
#         cache_path=cache_file,
#         cache_ttl_minutes=60,
#     )

#     t0 = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
#     ev1 = provider.get_upcoming_and_recent_events(now_utc=t0)
#     assert len(ev1) == 1
#     assert len(session.calls) == 1

#     # 15 dk sonra ikinci çağrı önbellekten gelmeli (HTTP 429 riski sıfır)
#     ev2 = provider.get_upcoming_and_recent_events(now_utc=t0 + timedelta(minutes=15))
#     assert len(ev2) == 1
#     assert len(session.calls) == 1


# def test_watchdog_daily_summary_idempotency_and_stale_data_detection(tmp_path: Path) -> None:
#     """Günlük UTC özeti günde yalnız 1 kez tetiklenmeli; eski veri uyarısı doğru çalışmalıdır."""
#     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
#     store = TelegramStateStore(db_path=tmp_path / "tg.db")
#     wd = BotWatchdog(
#         store=store,
#         cfg=MonitoringSettings(
#             daily_summary_hour_utc=0,
#             daily_summary_minute_utc=5,
#             stale_data_max_minutes=45,
#         ),
#     )

#     t_before = datetime(2026, 12, 3, 0, 2, tzinfo=timezone.utc)
#     t_after = datetime(2026, 12, 3, 0, 6, tzinfo=timezone.utc)

#     assert wd.should_send_daily_summary(t_before) is False
#     assert wd.should_send_daily_summary(t_after) is True

#     wd.mark_daily_summary_sent(t_after)
#     assert wd.should_send_daily_summary(t_after + timedelta(hours=2)) is False

#     old_close = t_after - timedelta(minutes=60)
#     df_stale = pd.DataFrame({"close_time_ms": [utc_to_ms(old_close)]})
#     warnings = wd.check_data_freshness(
#         latest_15m_by_asset={"BTC": df_stale},
#         profiles={"BTC": cfg.assets.assets["BTC"]},
#         now_utc=t_after,
#     )
#     assert len(warnings) == 1
#     assert "BTC" in warnings[0]


# def test_binance_executor_enforces_double_lock_safety(tmp_path: Path) -> None:
#     """DRY_RUN=True iken veya allow_live_execution=False iken emir köprüsü kesinlikle reddedilmelidir."""
#     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
#     cfg.env.binance_api_key = SecretStr("test_key")
#     cfg.env.binance_api_secret = SecretStr("test_secret")

#     with pytest.raises(BinanceExecutionError, match="DRY_RUN"):
#         BinanceFuturesExecutor(
#             config=cfg,
#             kill_switch_path=tmp_path / "KS",
#             allow_live_execution=True,
#         )

#     cfg.settings.app.dry_run = False
#     cfg.env.dry_run = False
#     with pytest.raises(BinanceExecutionError, match="allow_live_execution"):
#         BinanceFuturesExecutor(
#             config=cfg,
#             kill_switch_path=tmp_path / "KS",
#             allow_live_execution=False,
#         )


# def test_binance_executor_places_isolated_entry_sl_and_tp_orders(tmp_path: Path) -> None:
#     """Çift kilit açıldığında izole marjin, kaldıraç, MARKET giriş, STOP_MARKET ve 3 TP emri gönderilmelidir."""
#     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
#     cfg.settings.app.dry_run = False
#     cfg.env.dry_run = False
#     cfg.env.binance_testnet = True
#     cfg.env.binance_api_key = SecretStr("my_secret_key")
#     cfg.env.binance_api_secret = SecretStr("my_secret_val")

#     session = FakeHTTPSession(
#         [
#             FakeHTTPResponse(200, {"code": 200, "msg": "success"}),
#             FakeHTTPResponse(200, {"leverage": 3}),
#             FakeHTTPResponse(200, {"orderId": 1001, "executedQty": "0.010", "avgPrice": "60000.0"}),
#             FakeHTTPResponse(200, {"orderId": 1002}),
#             FakeHTTPResponse(200, {"orderId": 1003}),
#             FakeHTTPResponse(200, {"orderId": 1004}),
#             FakeHTTPResponse(200, {"orderId": 1005}),
#         ]
#     )

#     executor = BinanceFuturesExecutor(
#         config=cfg,
#         kill_switch_path=tmp_path / "KS",
#         allow_live_execution=True,
#         session=session,  # type: ignore[arg-type]
#     )

#     now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
#     mtf = MTFAlignment(1, 1, 1, 1, "TREND_UP", "TREND_UP", "TREND_UP", "TREND_UP", SignalDirection.LONG, "FULL_ALIGN", "OK")
#     sig = TradeSignal(
#         asset="BTC",
#         symbol="BTCUSDT",
#         asset_class="crypto",
#         direction=SignalDirection.LONG,
#         score=82.0,
#         confidence_label="STRONG",
#         mtf_alignment=mtf,
#         category_scores={},
#         entry_price=60000.0,
#         entry_zone_low=59950.0,
#         entry_zone_high=60050.0,
#         stop_loss=59100.0,
#         tp1=61485.0,
#         tp2=62385.0,
#         tp3=63285.0,
#         stop_distance_pct=1.5,
#         rr_tp1=1.65,
#         rr_tp2=2.65,
#         rr_tp3=3.65,
#         risk_per_trade_pct=1.0,
#         max_leverage_cap=5,
#         recommended_leverage=3,
#         position_size=0.010,
#         generated_at_utc=now,
#     )
#     plan = PositionPlan(
#         quantity=0.010,
#         notional_usd=600.0,
#         margin_usd=200.0,
#         planned_risk_usd=9.0,
#         actual_risk_usd=9.0,
#         actual_risk_pct=0.90,
#         leverage=3,
#         effective_account_leverage=0.60,
#         stop_distance_pct=1.5,
#         est_liquidation_price=40300.0,
#         liq_distance_pct=32.8,
#         stop_to_liq_buffer_pct=31.3,
#     )
#     decision = RiskDecision(approved=True, signal=sig, position_plan=plan)
#     rules = SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=50.0, tick_size=0.1)

#     receipt = executor.execute_approved_decision(
#         decision=decision,
#         profile=cfg.assets.assets["BTC"],
#         symbol_rules=rules,
#     )

#     assert receipt.testnet is True
#     assert receipt.entry_order_id == 1001
#     assert receipt.stop_order_id == 1002
#     assert receipt.tp_order_ids == [1003, 1004, 1005]
#     assert len(session.calls) == 7
#     assert all("testnet.binancefuture.com" in c["url"] for c in session.calls)
#     assert round_price_to_tick(61485.17, 0.1) == pytest.approx(61485.1)









"""Faz 10 üretim altyapısı testleri: takvim cache, watchdog, yaşam döngüsü bildirimleri ve Binance emir köprüsü."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pandas as pd
import pytest
from pydantic import SecretStr

from src.core.config import MonitoringSettings, load_config
from src.core.time_utils import utc_to_ms
from src.execution.binance_executor import (
    BinanceExecutionError,
    BinanceFuturesExecutor,
    round_price_to_tick,
)
from src.execution.runner import PaperTradingRunner
from src.monitoring.watchdog import BotWatchdog
from src.news.calendar import EconomicCalendarProvider
from src.risk.models import PositionPlan, RiskDecision, SymbolTradingRules
from src.strategy.models import MTFAlignment, SignalDirection, TradeSignal
from src.telegram.client import TelegramIncomingMessage
from src.telegram.store import TelegramStateStore

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class FakeHTTPResponse:
    def __init__(self, status_code: int, payload: Any) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> Any:
        return self._payload


class FakeHTTPSession:
    def __init__(self, responses: list[FakeHTTPResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, **kwargs: Any) -> FakeHTTPResponse:
        self.calls.append({"method": "GET", "url": url, **kwargs})
        return self.responses.pop(0)

    def post(self, url: str, **kwargs: Any) -> FakeHTTPResponse:
        self.calls.append({"method": "POST", "url": url, **kwargs})
        return self.responses.pop(0)


def test_calendar_provider_caches_feed_and_avoids_duplicate_http_calls(tmp_path: Path) -> None:
    """Takvim beslemesi önbelleğe yazılmalı ve TTL içinde ikinci HTTP isteği atılmamalıdır."""
    cache_file = tmp_path / "cal_cache.json"
    fake_feed = [
        {
            "title": "CPI m/m",
            "country": "USD",
            "date": "2026-12-03T13:30:00+00:00",
            "impact": "High",
        }
    ]
    session = FakeHTTPSession([FakeHTTPResponse(200, payload=fake_feed)])
    provider = EconomicCalendarProvider(
        enable_auto_eia=False,
        enable_public_feed=True,
        manual_events_path=tmp_path / "none.json",
        session=session,  # type: ignore[arg-type]
        cache_path=cache_file,
        cache_ttl_minutes=60,
    )

    t0 = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    ev1 = provider.get_upcoming_and_recent_events(now_utc=t0)
    assert len(ev1) == 1
    assert len(session.calls) == 1

    ev2 = provider.get_upcoming_and_recent_events(now_utc=t0 + timedelta(minutes=15))
    assert len(ev2) == 1
    assert len(session.calls) == 1


def test_watchdog_daily_summary_idempotency_and_stale_data_detection(tmp_path: Path) -> None:
    """Günlük UTC özeti günde yalnız 1 kez tetiklenmeli; eski veri uyarısı doğru çalışmalıdır."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    store = TelegramStateStore(db_path=tmp_path / "tg.db")
    wd = BotWatchdog(
        store=store,
        cfg=MonitoringSettings(
            daily_summary_hour_utc=0,
            daily_summary_minute_utc=5,
            stale_data_max_minutes=45,
        ),
    )

    t_before = datetime(2026, 12, 3, 0, 2, tzinfo=timezone.utc)
    t_after = datetime(2026, 12, 3, 0, 6, tzinfo=timezone.utc)

    assert wd.should_send_daily_summary(t_before) is False
    assert wd.should_send_daily_summary(t_after) is True

    wd.mark_daily_summary_sent(t_after)
    assert wd.should_send_daily_summary(t_after + timedelta(hours=2)) is False

    old_close = t_after - timedelta(minutes=60)
    df_stale = pd.DataFrame({"close_time_ms": [utc_to_ms(old_close)]})
    warnings = wd.check_data_freshness(
        latest_15m_by_asset={"BTC": df_stale},
        profiles={"BTC": cfg.assets.assets["BTC"]},
        now_utc=t_after,
    )
    assert len(warnings) == 1
    assert "BTC" in warnings[0]


def test_runner_sends_lifecycle_reconnect_and_scan_command(tmp_path: Path) -> None:
    """Başlangıç, Ctrl+C kapanış, bağlantı dönüşü ve /tara komutu Telegram'a mesaj göndermelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    cfg.settings.app.data_dir = str(tmp_path / "data")
    cfg.settings.safety.kill_switch_file = str(tmp_path / "data" / "KILL_SWITCH")
    cfg.env.telegram_chat_id = "111222333"

    sent: list[str] = []

    class DummyTG:
        is_configured = True

        def send_message(self, text: str, chat_id: str | None = None, **kwargs: Any) -> int:
            sent.append(text)
            return len(sent)

        def get_updates(self, offset: int | None = None, timeout_seconds: int = 1) -> list[Any]:
            return []

    runner = PaperTradingRunner(
        config=cfg,
        project_root=tmp_path,
        sync_market_data=True,
        refresh_news=False,
        telegram_client=DummyTG(),  # type: ignore[arg-type]
    )

    # 1. İnternet kesintisi (0 mum) -> ardından bağlantı dönüşü (221 mum)
    with patch.object(
        runner.market_syncer,
        "sync_all_enabled",
        side_effect=[
            {"BTC": 0, "ETH": 0, "GOLD": 0, "BRENT": 0},
            {"BTC": 221, "ETH": 221, "GOLD": 221, "BRENT": 221},
        ],
    ):
        runner.run_once(now_utc=datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc))
        assert runner._network_offline is True
        runner.run_once(now_utc=datetime(2026, 12, 3, 10, 15, tzinfo=timezone.utc))
        assert runner._network_offline is False
        assert any("Bağlantı Yeniden Sağlandı" in m for m in sent)

    # 2. /tara komutu yanıt vermeli
    runner._last_scan_at = datetime(2026, 12, 3, 10, 15, tzinfo=timezone.utc)
    runner._last_scan_decisions = {"BTC": "NO_TRADE (RANGING)"}
    scan_reply = runner.command_router.handle_message(
        TelegramIncomingMessage(update_id=1, chat_id="111222333", sender_username="u", text="/tara")
    )
    assert scan_reply is not None and "Son 15m Piyasa Taraması" in scan_reply and "BTC" in scan_reply

    # 3. run_forever başlangıçta ve Ctrl+C kapanışında Telegram'a mesaj atmalı
    sent.clear()
    with patch.object(runner, "_safe_cycle", side_effect=KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            runner.run_forever()

    assert any("QuantSignalBot Başlatıldı" in m for m in sent)
    assert any("QuantSignalBot Durduruldu" in m for m in sent)


def test_binance_executor_enforces_double_lock_safety(tmp_path: Path) -> None:
    """DRY_RUN=True iken veya allow_live_execution=False iken emir köprüsü kesinlikle reddedilmelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    cfg.env.binance_api_key = SecretStr("test_key")
    cfg.env.binance_api_secret = SecretStr("test_secret")

    with pytest.raises(BinanceExecutionError, match="DRY_RUN"):
        BinanceFuturesExecutor(
            config=cfg,
            kill_switch_path=tmp_path / "KS",
            allow_live_execution=True,
        )

    cfg.settings.app.dry_run = False
    cfg.env.dry_run = False
    with pytest.raises(BinanceExecutionError, match="allow_live_execution"):
        BinanceFuturesExecutor(
            config=cfg,
            kill_switch_path=tmp_path / "KS",
            allow_live_execution=False,
        )


def test_binance_executor_places_isolated_entry_sl_and_tp_orders(tmp_path: Path) -> None:
    """Çift kilit açıldığında izole marjin, kaldıraç, MARKET giriş, STOP_MARKET ve 3 TP emri gönderilmelidir."""
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    cfg.settings.app.dry_run = False
    cfg.env.dry_run = False
    cfg.env.binance_testnet = True
    cfg.env.binance_api_key = SecretStr("my_secret_key")
    cfg.env.binance_api_secret = SecretStr("my_secret_val")

    session = FakeHTTPSession(
        [
            FakeHTTPResponse(200, {"code": 200, "msg": "success"}),
            FakeHTTPResponse(200, {"leverage": 3}),
            FakeHTTPResponse(200, {"orderId": 1001, "executedQty": "0.010", "avgPrice": "60000.0"}),
            FakeHTTPResponse(200, {"orderId": 1002}),
            FakeHTTPResponse(200, {"orderId": 1003}),
            FakeHTTPResponse(200, {"orderId": 1004}),
            FakeHTTPResponse(200, {"orderId": 1005}),
        ]
    )

    executor = BinanceFuturesExecutor(
        config=cfg,
        kill_switch_path=tmp_path / "KS",
        allow_live_execution=True,
        session=session,  # type: ignore[arg-type]
    )

    now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    mtf = MTFAlignment(1, 1, 1, 1, "TREND_UP", "TREND_UP", "TREND_UP", "TREND_UP", SignalDirection.LONG, "FULL_ALIGN", "OK")
    sig = TradeSignal(
        asset="BTC",
        symbol="BTCUSDT",
        asset_class="crypto",
        direction=SignalDirection.LONG,
        score=82.0,
        confidence_label="STRONG",
        mtf_alignment=mtf,
        category_scores={},
        entry_price=60000.0,
        entry_zone_low=59950.0,
        entry_zone_high=60050.0,
        stop_loss=59100.0,
        tp1=61485.0,
        tp2=62385.0,
        tp3=63285.0,
        stop_distance_pct=1.5,
        rr_tp1=1.65,
        rr_tp2=2.65,
        rr_tp3=3.65,
        risk_per_trade_pct=1.0,
        max_leverage_cap=5,
        recommended_leverage=3,
        position_size=0.010,
        generated_at_utc=now,
    )
    plan = PositionPlan(
        quantity=0.010,
        notional_usd=600.0,
        margin_usd=200.0,
        planned_risk_usd=9.0,
        actual_risk_usd=9.0,
        actual_risk_pct=0.90,
        leverage=3,
        effective_account_leverage=0.60,
        stop_distance_pct=1.5,
        est_liquidation_price=40300.0,
        liq_distance_pct=32.8,
        stop_to_liq_buffer_pct=31.3,
    )
    decision = RiskDecision(approved=True, signal=sig, position_plan=plan)
    rules = SymbolTradingRules(step_size=0.001, min_qty=0.001, min_notional=50.0, tick_size=0.1)

    receipt = executor.execute_approved_decision(
        decision=decision,
        profile=cfg.assets.assets["BTC"],
        symbol_rules=rules,
    )

    assert receipt.testnet is True
    assert receipt.entry_order_id == 1001
    assert receipt.stop_order_id == 1002
    assert receipt.tp_order_ids == [1003, 1004, 1005]
    assert len(session.calls) == 7
    assert all("testnet.binancefuture.com" in c["url"] for c in session.calls)
    assert round_price_to_tick(61485.17, 0.1) == pytest.approx(61485.1)