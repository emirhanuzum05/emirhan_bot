# # """Beyin #2 (Intraday Mean-Reversion / Bounce Scalp) birim testleri."""

# # from __future__ import annotations

# # from datetime import datetime, timedelta, timezone
# # from pathlib import Path

# # import numpy as np
# # import pandas as pd
# # import pytest

# # from src.core.config import load_config
# # from src.core.time_utils import utc_to_ms
# # from src.strategy.models import SignalDirection
# # from src.strategy.scalp_engine import ScalpMeanReversionEngine

# # PROJECT_ROOT = Path(__file__).resolve().parents[1]


# # def _make_scalp_row(
# #     open_px: float,
# #     high_px: float,
# #     low_px: float,
# #     close_px: float,
# #     rsi: float,
# #     vwap: float,
# #     ema20: float,
# #     atr: float = 200.0,
# #     rel_volume: float = 2.6,
# #     bb_pct_b: float = -0.15,
# #     dt_utc: datetime | None = None,
# # ) -> pd.Series:
# #     ts = dt_utc or datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc)
# #     o_ms = utc_to_ms(ts)
# #     return pd.Series(
# #         {
# #             "open_time_ms": o_ms,
# #             "close_time_ms": o_ms + 15 * 60 * 1000 - 1,
# #             "open_time": ts,
# #             "open": open_px,
# #             "high": high_px,
# #             "low": low_px,
# #             "close": close_px,
# #             "volume": 5000.0,
# #             "atr": atr,
# #             "rsi": rsi,
# #             "ema_20": ema20,
# #             "vwap": vwap,
# #             "rel_volume": rel_volume,
# #             "bb_percent_b": bb_pct_b,
# #             "regime": "HIGH_VOLATILITY",
# #             "funding_zscore": -1.2,
# #             "oi_change_pct": -1.5,
# #         }
# #     )


# # def test_scalp_engine_detects_capitulation_bounce_long() -> None:
# #     """%4 sert düşüş + VWAP kopuşu + yüksek hacimli alt fitil reddinde LONG scalp üretmelidir."""
# #     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
# #     engine = ScalpMeanReversionEngine(scalp_cfg=cfg.strategy.scalp, risk_cfg=cfg.settings.risk)
# #     profile = cfg.assets.assets["BTC"]

# #     # 24s zirve 62.500 -> fiyat 60.000 (%4 düşüş), dipte 59.300'e fitil atıp 60.000 kapamış
# #     row = _make_scalp_row(
# #         open_px=60100.0,
# #         high_px=60200.0,
# #         low_px=59300.0,
# #         close_px=60000.0,
# #         rsi=21.0,
# #         vwap=61200.0,
# #         ema20=60900.0,
# #         atr=220.0,
# #         rel_volume=2.8,
# #         bb_pct_b=-0.20,
# #     )
# #     prev = _make_scalp_row(
# #         open_px=60600.0,
# #         high_px=60650.0,
# #         low_px=60050.0,
# #         close_px=60100.0,
# #         rsi=25.0,
# #         vwap=61250.0,
# #         ema20=61000.0,
# #     )

# #     sig = engine.evaluate_snapshot(
# #         asset="BTC",
# #         profile=profile,
# #         row_15m=row,
# #         prev_15m=prev,
# #         rolling_high_24h=62500.0,
# #         rolling_low_24h=59300.0,
# #     )

# #     assert sig.direction == SignalDirection.LONG
# #     assert sig.is_actionable is True
# #     assert sig.score >= cfg.strategy.scalp.min_signal_score
# #     assert sig.stop_loss is not None and sig.stop_loss < 59300.0
# #     assert sig.tp1 is not None and sig.tp1 > sig.entry_price  # type: ignore[operator]
# #     assert "[SCALP TEPKİ]" in sig.reasons[0]


# # def test_scalp_engine_blocks_falling_knife_without_wick_or_volume() -> None:
# #     """Fiyat %4 düşse bile fitil reddi ve hacim patlaması yoksa (düşen bıçak) NO_TRADE dönmelidir."""
# #     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
# #     engine = ScalpMeanReversionEngine(scalp_cfg=cfg.strategy.scalp, risk_cfg=cfg.settings.risk)
# #     profile = cfg.assets.assets["BTC"]

# #     # Tam gövde kırmızı mum (fitil yok, hacim düşük 0.9x)
# #     knife_row = _make_scalp_row(
# #         open_px=60800.0,
# #         high_px=60820.0,
# #         low_px=60000.0,
# #         close_px=60010.0,
# #         rsi=20.0,
# #         vwap=61400.0,
# #         ema20=61100.0,
# #         rel_volume=0.9,
# #     )

# #     sig = engine.evaluate_snapshot(
# #         asset="BTC",
# #         profile=profile,
# #         row_15m=knife_row,
# #         rolling_high_24h=62600.0,
# #         rolling_low_24h=60000.0,
# #     )

# #     assert sig.direction == SignalDirection.NO_TRADE
# #     assert sig.is_actionable is False


# # def test_scalp_engine_detects_blowoff_top_fade_short() -> None:
# #     """Dikey +4% yükseliş sonrası üst fitil reddi + aşırı alım RSI'da SHORT scalp üretmelidir."""
# #     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
# #     engine = ScalpMeanReversionEngine(scalp_cfg=cfg.strategy.scalp, risk_cfg=cfg.settings.risk)
# #     profile = cfg.assets.assets["ETH"]

# #     row = _make_scalp_row(
# #         open_px=2075.0,
# #         high_px=2115.0,
# #         low_px=2070.0,
# #         close_px=2080.0,
# #         rsi=79.0,
# #         vwap=2030.0,
# #         ema20=2045.0,
# #         atr=10.0,
# #         rel_volume=2.7,
# #         bb_pct_b=1.22,
# #     )

# #     sig = engine.evaluate_snapshot(
# #         asset="ETH",
# #         profile=profile,
# #         row_15m=row,
# #         rolling_high_24h=2115.0,
# #         rolling_low_24h=2000.0,
# #     )

# #     assert sig.direction == SignalDirection.SHORT
# #     assert sig.stop_loss is not None and sig.stop_loss > 2115.0
# #     assert sig.tp1 is not None and sig.tp1 < sig.entry_price  # type: ignore[operator]


# # def test_scalp_cooldown_prevents_repeated_entries() -> None:
# #     """Aynı yönde scalp cooldown süresi dolmadan ikinci sinyal üretilmemelidir."""
# #     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
# #     engine = ScalpMeanReversionEngine(scalp_cfg=cfg.strategy.scalp, risk_cfg=cfg.settings.risk)
# #     profile = cfg.assets.assets["BTC"]

# #     t0 = datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc)
# #     row = _make_scalp_row(
# #         open_px=60100.0, high_px=60200.0, low_px=59300.0, close_px=60000.0,
# #         rsi=21.0, vwap=61200.0, ema20=60900.0, dt_utc=t0,
# #     )

# #     sig = engine.evaluate_snapshot(
# #         asset="BTC",
# #         profile=profile,
# #         row_15m=row,
# #         rolling_high_24h=62500.0,
# #         rolling_low_24h=59300.0,
# #         last_scalp_time_by_dir={SignalDirection.LONG: t0 - timedelta(minutes=20)},
# #     )
# #     assert sig.direction == SignalDirection.NO_TRADE
# #     assert any("cooldown" in r.lower() for r in sig.veto_reasons)


# # def test_scalp_historical_scan_has_zero_lookahead_bias() -> None:
# #     """Gelecek mumlara eklenen dev şok geçmişteki scalp kararlarını değiştirmemelidir."""
# #     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
# #     engine = ScalpMeanReversionEngine(scalp_cfg=cfg.strategy.scalp, risk_cfg=cfg.settings.risk)
# #     profile = cfg.assets.assets["BTC"]

# #     n = 150
# #     start = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
# #     open_ms = [utc_to_ms(start + timedelta(minutes=15 * i)) for i in range(n)]
# #     closes = np.full(n, 60000.0)
# #     df = pd.DataFrame(
# #         {
# #             "open_time_ms": open_ms,
# #             "open_time": [start + timedelta(minutes=15 * i) for i in range(n)],
# #             "open": closes,
# #             "high": closes + 50.0,
# #             "low": closes - 50.0,
# #             "close": closes,
# #             "volume": np.full(n, 1000.0),
# #             "close_time_ms": [m + 15 * 60 * 1000 - 1 for m in open_ms],
# #             "atr": np.full(n, 100.0),
# #             "rsi": np.full(n, 50.0),
# #             "ema_20": closes,
# #             "vwap": closes,
# #             "rel_volume": np.full(n, 1.0),
# #             "bb_percent_b": np.full(n, 0.5),
# #             "regime": ["RANGING"] * n,
# #         }
# #     )

# #     cut = 120
# #     df_clean = df.iloc[: cut + 1].copy()
# #     df_shocked = df.copy()
# #     df_shocked.loc[cut + 1 :, ["open", "high", "low", "close"]] *= 10.0

# #     s_clean = engine.scan_historical("BTC", profile, df_clean, start_pos=100, end_pos=cut + 1)
# #     s_shocked = engine.scan_historical("BTC", profile, df_shocked, start_pos=100, end_pos=cut + 1)

# #     assert len(s_clean) == len(s_shocked)
# #     assert s_clean[-1].direction == s_shocked[-1].direction
# #     assert s_clean[-1].score == pytest.approx(s_shocked[-1].score)






# """Beyin #2 (Intraday Mean-Reversion / Bounce Scalp) birim testleri."""

# from __future__ import annotations

# from datetime import datetime, timedelta, timezone
# from pathlib import Path

# import numpy as np
# import pandas as pd
# import pytest

# from src.core.config import load_config
# from src.core.time_utils import utc_to_ms
# from src.strategy.models import SignalDirection
# from src.strategy.scalp_engine import ScalpMeanReversionEngine

# PROJECT_ROOT = Path(__file__).resolve().parents[1]


# def _make_scalp_row(
#     open_px: float,
#     high_px: float,
#     low_px: float,
#     close_px: float,
#     rsi: float,
#     vwap: float,
#     ema20: float,
#     atr: float = 200.0,
#     rel_volume: float = 2.6,
#     bb_pct_b: float = -0.15,
#     dt_utc: datetime | None = None,
# ) -> pd.Series:
#     ts = dt_utc or datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc)
#     o_ms = utc_to_ms(ts)
#     return pd.Series(
#         {
#             "open_time_ms": o_ms,
#             "close_time_ms": o_ms + 15 * 60 * 1000 - 1,
#             "open_time": ts,
#             "open": open_px,
#             "high": high_px,
#             "low": low_px,
#             "close": close_px,
#             "volume": 5000.0,
#             "atr": atr,
#             "rsi": rsi,
#             "ema_20": ema20,
#             "vwap": vwap,
#             "rel_volume": rel_volume,
#             "bb_percent_b": bb_pct_b,
#             "regime": "HIGH_VOLATILITY",
#             "funding_zscore": -1.2,
#             "oi_change_pct": -1.5,
#         }
#     )


# def test_scalp_engine_detects_capitulation_bounce_long() -> None:
#     """%4 sert düşüş + VWAP kopuşu + yüksek hacimli alt fitil reddinde LONG scalp üretmelidir."""
#     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
#     cfg.strategy.scalp.allowed_assets = ["BTC", "ETH", "BRENT"]
#     engine = ScalpMeanReversionEngine(scalp_cfg=cfg.strategy.scalp, risk_cfg=cfg.settings.risk)
#     profile = cfg.assets.assets["BTC"]

#     row = _make_scalp_row(
#         open_px=60100.0,
#         high_px=60200.0,
#         low_px=59300.0,
#         close_px=60000.0,
#         rsi=21.0,
#         vwap=61200.0,
#         ema20=60900.0,
#         atr=220.0,
#         rel_volume=2.8,
#         bb_pct_b=-0.20,
#     )
#     prev = _make_scalp_row(
#         open_px=60600.0,
#         high_px=60650.0,
#         low_px=60050.0,
#         close_px=60100.0,
#         rsi=25.0,
#         vwap=61250.0,
#         ema20=61000.0,
#     )

#     sig = engine.evaluate_snapshot(
#         asset="BTC",
#         profile=profile,
#         row_15m=row,
#         prev_15m=prev,
#         rolling_high_24h=62500.0,
#         rolling_low_24h=59300.0,
#     )

#     assert sig.direction == SignalDirection.LONG
#     assert sig.is_actionable is True
#     assert sig.score >= cfg.strategy.scalp.min_signal_score
#     assert sig.stop_loss is not None and sig.stop_loss < 59300.0
#     assert sig.tp1 is not None and sig.tp1 > sig.entry_price  # type: ignore[operator]
#     assert "[SCALP TEPKİ]" in sig.reasons[0]


# def test_scalp_engine_blocks_falling_knife_without_wick_or_volume() -> None:
#     """Fiyat %4 düşse bile fitil reddi ve hacim patlaması yoksa (düşen bıçak) NO_TRADE dönmelidir."""
#     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
#     engine = ScalpMeanReversionEngine(scalp_cfg=cfg.strategy.scalp, risk_cfg=cfg.settings.risk)
#     profile = cfg.assets.assets["ETH"]

#     knife_row = _make_scalp_row(
#         open_px=2080.0,
#         high_px=2082.0,
#         low_px=2000.0,
#         close_px=2001.0,
#         rsi=20.0,
#         vwap=2140.0,
#         ema20=2110.0,
#         atr=12.0,
#         rel_volume=0.9,
#     )

#     sig = engine.evaluate_snapshot(
#         asset="ETH",
#         profile=profile,
#         row_15m=knife_row,
#         rolling_high_24h=2200.0,
#         rolling_low_24h=2000.0,
#     )

#     assert sig.direction == SignalDirection.NO_TRADE
#     assert sig.is_actionable is False


# def test_scalp_engine_detects_blowoff_top_fade_short() -> None:
#     """Dikey +4% yükseliş sonrası üst fitil reddi + aşırı alım RSI'da SHORT scalp üretmelidir."""
#     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
#     engine = ScalpMeanReversionEngine(scalp_cfg=cfg.strategy.scalp, risk_cfg=cfg.settings.risk)
#     profile = cfg.assets.assets["ETH"]

#     row = _make_scalp_row(
#         open_px=2075.0,
#         high_px=2115.0,
#         low_px=2070.0,
#         close_px=2080.0,
#         rsi=79.0,
#         vwap=2030.0,
#         ema20=2045.0,
#         atr=10.0,
#         rel_volume=2.7,
#         bb_pct_b=1.22,
#     )

#     sig = engine.evaluate_snapshot(
#         asset="ETH",
#         profile=profile,
#         row_15m=row,
#         rolling_high_24h=2115.0,
#         rolling_low_24h=2000.0,
#     )

#     assert sig.direction == SignalDirection.SHORT
#     assert sig.stop_loss is not None and sig.stop_loss > 2115.0
#     assert sig.tp1 is not None and sig.tp1 < sig.entry_price  # type: ignore[operator]


# def test_scalp_cooldown_prevents_repeated_entries() -> None:
#     """Aynı yönde scalp cooldown süresi dolmadan ikinci sinyal üretilmemelidir."""
#     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
#     engine = ScalpMeanReversionEngine(scalp_cfg=cfg.strategy.scalp, risk_cfg=cfg.settings.risk)
#     profile = cfg.assets.assets["ETH"]

#     t0 = datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc)
#     row = _make_scalp_row(
#         open_px=2010.0,
#         high_px=2020.0,
#         low_px=1930.0,
#         close_px=2000.0,
#         rsi=21.0,
#         vwap=2120.0,
#         ema20=2090.0,
#         atr=12.0,
#         dt_utc=t0,
#     )

#     sig = engine.evaluate_snapshot(
#         asset="ETH",
#         profile=profile,
#         row_15m=row,
#         rolling_high_24h=2250.0,
#         rolling_low_24h=1930.0,
#         last_scalp_time_by_dir={SignalDirection.LONG: t0 - timedelta(minutes=20)},
#     )
#     assert sig.direction == SignalDirection.NO_TRADE
#     assert any("cooldown" in r.lower() for r in sig.veto_reasons)


# def test_scalp_historical_scan_has_zero_lookahead_bias() -> None:
#     """Gelecek mumlara eklenen dev şok geçmişteki scalp kararlarını değiştirmemelidir."""
#     cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
#     engine = ScalpMeanReversionEngine(scalp_cfg=cfg.strategy.scalp, risk_cfg=cfg.settings.risk)
#     profile = cfg.assets.assets["ETH"]

#     n = 150
#     start = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
#     open_ms = [utc_to_ms(start + timedelta(minutes=15 * i)) for i in range(n)]
#     closes = np.full(n, 2000.0)
#     df = pd.DataFrame(
#         {
#             "open_time_ms": open_ms,
#             "open_time": [start + timedelta(minutes=15 * i) for i in range(n)],
#             "open": closes,
#             "high": closes + 5.0,
#             "low": closes - 5.0,
#             "close": closes,
#             "volume": np.full(n, 1000.0),
#             "close_time_ms": [m + 15 * 60 * 1000 - 1 for m in open_ms],
#             "atr": np.full(n, 10.0),
#             "rsi": np.full(n, 50.0),
#             "ema_20": closes,
#             "vwap": closes,
#             "rel_volume": np.full(n, 1.0),
#             "bb_percent_b": np.full(n, 0.5),
#             "regime": ["RANGING"] * n,
#         }
#     )

#     cut = 120
#     df_clean = df.iloc[: cut + 1].copy()
#     df_shocked = df.copy()
#     df_shocked.loc[cut + 1 :, ["open", "high", "low", "close"]] *= 10.0

#     s_clean = engine.scan_historical("ETH", profile, df_clean, start_pos=100, end_pos=cut + 1)
#     s_shocked = engine.scan_historical("ETH", profile, df_shocked, start_pos=100, end_pos=cut + 1)

#     assert len(s_clean) == len(s_shocked)
#     assert s_clean[-1].direction == s_shocked[-1].direction
#     assert s_clean[-1].score == pytest.approx(s_shocked[-1].score)


























"""Beyin #2 (Intraday Mean-Reversion / Bounce Scalp) birim testleri."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.core.config import load_config
from src.core.time_utils import utc_to_ms
from src.strategy.models import SignalDirection
from src.strategy.scalp_engine import ScalpMeanReversionEngine

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_scalp_row(
    open_px: float,
    high_px: float,
    low_px: float,
    close_px: float,
    rsi: float,
    vwap: float,
    ema20: float,
    atr: float = 200.0,
    rel_volume: float = 2.6,
    bb_pct_b: float = -0.15,
    dt_utc: datetime | None = None,
) -> pd.Series:
    ts = dt_utc or datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc)
    o_ms = utc_to_ms(ts)
    return pd.Series(
        {
            "open_time_ms": o_ms,
            "close_time_ms": o_ms + 15 * 60 * 1000 - 1,
            "open_time": ts,
            "open": open_px,
            "high": high_px,
            "low": low_px,
            "close": close_px,
            "volume": 5000.0,
            "atr": atr,
            "rsi": rsi,
            "ema_20": ema20,
            "vwap": vwap,
            "rel_volume": rel_volume,
            "bb_percent_b": bb_pct_b,
            "regime": "HIGH_VOLATILITY",
            "funding_zscore": -1.2,
            "oi_change_pct": -1.5,
        }
    )


def test_scalp_engine_detects_capitulation_bounce_long() -> None:
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    cfg.strategy.scalp.enabled = True
    cfg.strategy.scalp.allowed_assets = ["BTC", "ETH", "BRENT"]
    engine = ScalpMeanReversionEngine(scalp_cfg=cfg.strategy.scalp, risk_cfg=cfg.settings.risk)
    profile = cfg.assets.assets["BTC"]

    row = _make_scalp_row(
        open_px=60100.0, high_px=60200.0, low_px=59300.0, close_px=60000.0,
        rsi=21.0, vwap=61200.0, ema20=60900.0, atr=220.0, rel_volume=2.8, bb_pct_b=-0.20,
    )
    prev = _make_scalp_row(
        open_px=60600.0, high_px=60650.0, low_px=60050.0, close_px=60100.0,
        rsi=25.0, vwap=61250.0, ema20=61000.0,
    )

    sig = engine.evaluate_snapshot(
        asset="BTC", profile=profile, row_15m=row, prev_15m=prev,
        rolling_high_24h=62500.0, rolling_low_24h=59300.0,
    )

    assert sig.direction == SignalDirection.LONG
    assert sig.is_actionable is True
    assert sig.score >= cfg.strategy.scalp.min_signal_score
    assert sig.stop_loss is not None and sig.stop_loss < 59300.0
    assert sig.tp1 is not None and sig.tp1 > sig.entry_price  # type: ignore[operator]
    assert "[SCALP TEPKİ]" in sig.reasons[0]


def test_scalp_engine_blocks_falling_knife_without_wick_or_volume() -> None:
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    cfg.strategy.scalp.enabled = True
    engine = ScalpMeanReversionEngine(scalp_cfg=cfg.strategy.scalp, risk_cfg=cfg.settings.risk)
    profile = cfg.assets.assets["ETH"]

    knife_row = _make_scalp_row(
        open_px=2080.0, high_px=2082.0, low_px=2000.0, close_px=2001.0,
        rsi=20.0, vwap=2140.0, ema20=2110.0, atr=12.0, rel_volume=0.9,
    )

    sig = engine.evaluate_snapshot(
        asset="ETH", profile=profile, row_15m=knife_row,
        rolling_high_24h=2200.0, rolling_low_24h=2000.0,
    )

    assert sig.direction == SignalDirection.NO_TRADE
    assert sig.is_actionable is False


def test_scalp_engine_detects_blowoff_top_fade_short() -> None:
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    cfg.strategy.scalp.enabled = True
    engine = ScalpMeanReversionEngine(scalp_cfg=cfg.strategy.scalp, risk_cfg=cfg.settings.risk)
    profile = cfg.assets.assets["ETH"]

    row = _make_scalp_row(
        open_px=2075.0, high_px=2115.0, low_px=2070.0, close_px=2080.0,
        rsi=79.0, vwap=2030.0, ema20=2045.0, atr=10.0, rel_volume=2.7, bb_pct_b=1.22,
    )

    sig = engine.evaluate_snapshot(
        asset="ETH", profile=profile, row_15m=row,
        rolling_high_24h=2115.0, rolling_low_24h=2000.0,
    )

    assert sig.direction == SignalDirection.SHORT
    assert sig.stop_loss is not None and sig.stop_loss > 2115.0
    assert sig.tp1 is not None and sig.tp1 < sig.entry_price  # type: ignore[operator]


def test_scalp_cooldown_prevents_repeated_entries() -> None:
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    cfg.strategy.scalp.enabled = True
    engine = ScalpMeanReversionEngine(scalp_cfg=cfg.strategy.scalp, risk_cfg=cfg.settings.risk)
    profile = cfg.assets.assets["ETH"]

    t0 = datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc)
    row = _make_scalp_row(
        open_px=2010.0, high_px=2020.0, low_px=1930.0, close_px=2000.0,
        rsi=21.0, vwap=2120.0, ema20=2090.0, atr=12.0, dt_utc=t0,
    )

    sig = engine.evaluate_snapshot(
        asset="ETH", profile=profile, row_15m=row,
        rolling_high_24h=2250.0, rolling_low_24h=1930.0,
        last_scalp_time_by_dir={SignalDirection.LONG: t0 - timedelta(minutes=20)},
    )
    assert sig.direction == SignalDirection.NO_TRADE
    assert any("cooldown" in r.lower() for r in sig.veto_reasons)


def test_scalp_historical_scan_has_zero_lookahead_bias() -> None:
    cfg = load_config(config_dir=PROJECT_ROOT / "config", env_file=None)
    cfg.strategy.scalp.enabled = True
    engine = ScalpMeanReversionEngine(scalp_cfg=cfg.strategy.scalp, risk_cfg=cfg.settings.risk)
    profile = cfg.assets.assets["ETH"]

    n = 150
    start = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    open_ms = [utc_to_ms(start + timedelta(minutes=15 * i)) for i in range(n)]
    closes = np.full(n, 2000.0)
    df = pd.DataFrame(
        {
            "open_time_ms": open_ms,
            "open_time": [start + timedelta(minutes=15 * i) for i in range(n)],
            "open": closes,
            "high": closes + 5.0,
            "low": closes - 5.0,
            "close": closes,
            "volume": np.full(n, 1000.0),
            "close_time_ms": [m + 15 * 60 * 1000 - 1 for m in open_ms],
            "atr": np.full(n, 10.0),
            "rsi": np.full(n, 50.0),
            "ema_20": closes,
            "vwap": closes,
            "rel_volume": np.full(n, 1.0),
            "bb_percent_b": np.full(n, 0.5),
            "regime": ["RANGING"] * n,
        }
    )

    cut = 120
    df_clean = df.iloc[: cut + 1].copy()
    df_shocked = df.copy()
    df_shocked.loc[cut + 1 :, ["open", "high", "low", "close"]] *= 10.0

    s_clean = engine.scan_historical("ETH", profile, df_clean, start_pos=100, end_pos=cut + 1)
    s_shocked = engine.scan_historical("ETH", profile, df_shocked, start_pos=100, end_pos=cut + 1)

    assert len(s_clean) == len(s_shocked)
    assert s_clean[-1].direction == s_shocked[-1].direction
    assert s_clean[-1].score == pytest.approx(s_shocked[-1].score)