# """Beyin #2 (Scalp / Ortalamaya Dönüş) Bağımsız Maliyetli ve Look-Ahead'siz Backtest Betiği.

# Çalıştırma:
#     python -m scripts.run_scalp_backtest --equity 1000
# """

# from __future__ import annotations

# import argparse
# import math
# import sys
# from dataclasses import dataclass
# from datetime import datetime
# from pathlib import Path

# import numpy as np
# import pandas as pd
# from loguru import logger

# from src.backtest.costs import apply_slippage, calculate_commission
# from src.core.config import load_config
# from src.core.exceptions import ConfigError
# from src.core.logger import setup_logger
# from src.core.time_utils import ms_to_utc
# from src.data.storage import MarketDataStorage
# from src.execution.runner import DEFAULT_SYMBOL_RULES
# from src.risk.manager import RiskManager
# from src.risk.models import OpenPosition, PortfolioState
# from src.strategy.models import SignalDirection, TradeSignal
# from src.strategy.scalp_engine import ScalpMeanReversionEngine
# from src.strategy.signal_engine import prepare_timeframe_frame

# PROJECT_ROOT = Path(__file__).resolve().parents[1]


# @dataclass
# class _SimScalpTrade:
#     asset: str
#     symbol: str
#     direction: SignalDirection
#     entry_time: datetime
#     entry_price: float
#     ideal_entry: float
#     initial_sl: float
#     current_sl: float
#     tp1: float
#     tp2: float
#     tp3: float
#     initial_qty: float
#     rem_qty: float
#     leverage: int
#     margin_usd: float
#     planned_risk_usd: float
#     tp1_hit: bool = False
#     tp2_hit: bool = False
#     bars_held: int = 0
#     ideal_gross_pnl: float = 0.0
#     comm_usd: float = 0.0
#     slip_usd: float = 0.0


# def main() -> int:
#     parser = argparse.ArgumentParser(
#         description="Beyin #2 (Intraday Scalp / Tepki) Maliyetli Backtest Aracı"
#     )
#     parser.add_argument("--equity", type=float, default=1000.0, help="Başlangıç sermayesi (USD)")
#     args = parser.parse_args()

#     try:
#         config = load_config(
#             config_dir=PROJECT_ROOT / "config",
#             env_file=PROJECT_ROOT / ".env",
#         )
#     except ConfigError as exc:
#         print(f"[HATA] Konfigürasyon yüklenemedi:\n{exc}", file=sys.stderr)
#         return 1

#     setup_logger(
#         log_level=config.settings.app.log_level,
#         log_dir=PROJECT_ROOT / config.settings.app.log_dir,
#         secrets=config.get_secret_values(),
#     )

#     data_dir = PROJECT_ROOT / config.settings.app.data_dir
#     storage = MarketDataStorage(db_path=data_dir / "market_data.db")
#     scalp_cfg = config.strategy.scalp
#     paper_cfg = config.settings.paper_trading

#     # Scalp motoru kendi risk oranını (%0.5) kullanır
#     scalp_risk_cfg = config.settings.risk.model_copy(
#         update={
#             "risk_per_trade_pct": scalp_cfg.risk_per_trade_pct,
#             "min_risk_reward_ratio": 1.25,
#             "max_open_positions": 2,
#         }
#     )
#     scalp_engine = ScalpMeanReversionEngine(scalp_cfg=scalp_cfg, risk_cfg=scalp_risk_cfg)
#     risk_manager = RiskManager(
#         risk_cfg=scalp_risk_cfg,
#         safety_cfg=config.settings.safety,
#         kill_switch_path="__scalp_backtest_unused__",
#     )

#     logger.info("Scalp verileri hazırlanıyor (aktif varlıklar)...")
#     frames_15m: dict[str, pd.DataFrame] = {}
#     signals_by_asset_bar: dict[tuple[str, int], TradeSignal] = {}
#     all_open_times: set[int] = set()
#     generated_count = 0

#     for asset_name, profile in config.assets.assets.items():
#         if not profile.enabled:
#             continue
#         symbol = profile.symbol.upper()
#         raw_15m = storage.load_ohlcv(symbol, "15m")
#         raw_1h = storage.load_ohlcv(symbol, "1h")
#         if raw_15m.empty or raw_1h.empty:
#             continue

#         funding_df = storage.load_funding_rates(symbol) if profile.uses_derivatives_data else None
#         deriv_df = storage.load_derivatives_metrics(symbol, period="1h") if profile.uses_derivatives_data else None

#         df_15m = prepare_timeframe_frame(
#             ohlcv_df=raw_15m,
#             strategy_cfg=config.strategy,
#             funding_df=funding_df,
#             derivatives_df=deriv_df,
#             include_derivatives=profile.uses_derivatives_data,
#         )
#         df_1h = prepare_timeframe_frame(ohlcv_df=raw_1h, strategy_cfg=config.strategy)
#         frames_15m[asset_name] = df_15m

#         for ms in df_15m["open_time_ms"].to_numpy(dtype=np.int64):
#             all_open_times.add(int(ms))

#         sigs = scalp_engine.scan_historical(
#             asset=asset_name,
#             profile=profile,
#             df_15m=df_15m,
#             df_1h=df_1h,
#             start_pos=210,
#         )
#         for idx_offset, sig in enumerate(sigs):
#             bar_idx = 210 + idx_offset
#             if sig.is_actionable:
#                 generated_count += 1
#                 bar_ms = int(df_15m["open_time_ms"].iloc[bar_idx])
#                 signals_by_asset_bar[(asset_name, bar_ms)] = sig

#     sorted_times = sorted(all_open_times)
#     bar_lookup: dict[tuple[str, int], tuple[float, float, float, float, int]] = {}
#     for asset_name, df in frames_15m.items():
#         for row in df.itertuples(index=False):
#             bar_lookup[(asset_name, int(row.open_time_ms))] = (
#                 float(row.open),
#                 float(row.high),
#                 float(row.low),
#                 float(row.close),
#                 int(row.close_time_ms),
#             )

#     init_eq = float(args.equity)
#     realized_eq = init_eq
#     peak_eq = init_eq
#     max_dd_pct = 0.0
#     max_dd_usd = 0.0

#     open_trades: dict[str, _SimScalpTrade] = {}
#     pending_signals: dict[str, TradeSignal] = {}
#     closed_results: list[tuple[str, str, float, float, str]] = []  # (asset, dir, net_pnl, r_mult, reason)
#     approved_count = 0
#     rejected_count = 0
#     total_comm = 0.0
#     total_slip = 0.0

#     for bar_ms in sorted_times:
#         bar_dt = ms_to_utc(bar_ms)

#         # 1. Önceki mum kapanışında üretilen sinyalleri t+1 açılışında yürüt
#         for asset_name in list(pending_signals.keys()):
#             sig = pending_signals.pop(asset_name)
#             bar_data = bar_lookup.get((asset_name, bar_ms))
#             if bar_data is None or asset_name in open_trades:
#                 continue

#             b_open, _, _, _, _ = bar_data
#             profile = config.assets.assets[asset_name]

#             # Açılış boşluğu (gap) koruması: fiyat zaten TP1'e veya SL'ye atladıysa girme
#             if sig.stop_loss is None or sig.tp1 is None or sig.tp2 is None or sig.tp3 is None:
#                 continue
#             is_long = sig.direction == SignalDirection.LONG
#             if (is_long and (b_open <= sig.stop_loss or b_open >= sig.tp1)) or (
#                 (not is_long) and (b_open >= sig.stop_loss or b_open <= sig.tp1)
#             ):
#                 continue

#             # Giriş fiyatını t+1 açılışına güncelleyerek RiskManager onayı al
#             new_sl_dist = abs(b_open - sig.stop_loss)
#             new_stop_pct = (new_sl_dist / b_open) * 100.0
#             adj_sig = sig.model_copy(
#                 update={"entry_price": b_open, "stop_distance_pct": new_stop_pct}
#             ) if hasattr(sig, "model_copy") else sig

#             open_pos_objs = [
#                 OpenPosition(
#                     asset=t.asset,
#                     symbol=t.symbol,
#                     direction=t.direction,
#                     entry_price=t.entry_price,
#                     stop_loss=t.current_sl,
#                     quantity=t.rem_qty,
#                     notional_usd=t.rem_qty * t.entry_price,
#                     margin_usd=t.margin_usd * (t.rem_qty / t.initial_qty),
#                     leverage=t.leverage,
#                     risk_usd=abs(t.entry_price - t.current_sl) * t.rem_qty,
#                     opened_at_utc=t.entry_time,
#                 )
#                 for t in open_trades.values()
#             ]
#             used_margin = sum(p.margin_usd for p in open_pos_objs)
#             portfolio = PortfolioState(
#                 equity_usd=realized_eq,
#                 free_margin_usd=max(0.0, realized_eq - used_margin),
#                 open_positions=open_pos_objs,
#             )

#             decision = risk_manager.evaluate(
#                 signal=adj_sig,
#                 profile=profile,
#                 portfolio=portfolio,
#                 now_utc=bar_dt,
#                 symbol_rules=DEFAULT_SYMBOL_RULES.get(asset_name),
#             )
#             if not decision.approved or decision.position_plan is None:
#                 rejected_count += 1
#                 continue

#             approved_count += 1
#             plan = decision.position_plan
#             exec_entry = apply_slippage(
#                 b_open, sig.direction, is_entry=True, slippage_bps=paper_cfg.slippage_bps
#             )
#             e_slip = abs(exec_entry - b_open) * plan.quantity
#             e_comm = calculate_commission(exec_entry * plan.quantity, paper_cfg.taker_fee_rate)
#             realized_eq -= e_comm
#             total_comm += e_comm
#             total_slip += e_slip

#             open_trades[asset_name] = _SimScalpTrade(
#                 asset=asset_name,
#                 symbol=sig.symbol,
#                 direction=sig.direction,
#                 entry_time=bar_dt,
#                 entry_price=exec_entry,
#                 ideal_entry=b_open,
#                 initial_sl=float(sig.stop_loss),
#                 current_sl=float(sig.stop_loss),
#                 tp1=float(sig.tp1),
#                 tp2=float(sig.tp2),
#                 tp3=float(sig.tp3),
#                 initial_qty=plan.quantity,
#                 rem_qty=plan.quantity,
#                 leverage=plan.leverage,
#                 margin_usd=plan.margin_usd,
#                 planned_risk_usd=plan.actual_risk_usd,
#                 comm_usd=e_comm,
#                 slip_usd=e_slip,
#             )

#         # 2. Açık scalp pozisyonlarını bu mumda güncelle (SL önce, sonra TP1/TP2/TP3, sonra 6s zaman çıkışı)
#         for asset_name in list(open_trades.keys()):
#             tr = open_trades[asset_name]
#             bar_data = bar_lookup.get((asset_name, bar_ms))
#             if bar_data is None:
#                 continue
#             b_open, b_high, b_low, b_close, _ = bar_data
#             tr.bars_held += 1
#             is_long = tr.direction == SignalDirection.LONG

#             def _close_leg(qty: float, ideal_px: float, is_limit: bool) -> None:
#                 nonlocal realized_eq, total_comm, total_slip
#                 q = min(qty, tr.rem_qty)
#                 if q <= 0:
#                     return
#                 if is_limit:
#                     ex_px = ideal_px
#                     fee_r = paper_cfg.maker_fee_rate
#                 else:
#                     ex_px = apply_slippage(
#                         ideal_px, tr.direction, is_entry=False, slippage_bps=paper_cfg.slippage_bps
#                     )
#                     fee_r = paper_cfg.taker_fee_rate

#                 s_usd = abs(ideal_px - ex_px) * q
#                 c_usd = calculate_commission(ex_px * q, fee_r)
#                 gross = (ideal_px - tr.ideal_entry) * q if is_long else (tr.ideal_entry - ideal_px) * q
#                 exec_pnl = (ex_px - tr.entry_price) * q if is_long else (tr.entry_price - ex_px) * q

#                 tr.ideal_gross_pnl += gross
#                 tr.slip_usd += s_usd
#                 tr.comm_usd += c_usd
#                 tr.rem_qty = max(0.0, tr.rem_qty - q)

#                 realized_eq += exec_pnl - c_usd
#                 total_comm += c_usd
#                 total_slip += s_usd

#             sl_hit = (b_low <= tr.current_sl) if is_long else (b_high >= tr.current_sl)
#             if sl_hit:
#                 sl_px = min(b_open, tr.current_sl) if is_long else max(b_open, tr.current_sl)
#                 _close_leg(tr.rem_qty, sl_px, is_limit=False)
#                 net_pnl = tr.ideal_gross_pnl - tr.slip_usd - tr.comm_usd
#                 r_m = net_pnl / tr.planned_risk_usd if tr.planned_risk_usd > 0 else 0.0
#                 reason = "BREAKEVEN_STOP" if tr.tp1_hit else "STOP_LOSS"
#                 closed_results.append((tr.asset, tr.direction.value, net_pnl, r_m, reason))
#                 del open_trades[asset_name]
#                 continue

#             tp1_now = False
#             if not tr.tp1_hit and ((b_high >= tr.tp1) if is_long else (b_low <= tr.tp1)):
#                 _close_leg(tr.initial_qty * paper_cfg.tp1_close_ratio, tr.tp1, is_limit=True)
#                 tr.tp1_hit = True
#                 tp1_now = True

#             if tr.tp1_hit and (not tr.tp2_hit) and tr.rem_qty > 1e-12 and ((b_high >= tr.tp2) if is_long else (b_low <= tr.tp2)):
#                 _close_leg(tr.initial_qty * paper_cfg.tp2_close_ratio, tr.tp2, is_limit=True)
#                 tr.tp2_hit = True

#             if tr.tp2_hit and tr.rem_qty > 1e-12 and ((b_high >= tr.tp3) if is_long else (b_low <= tr.tp3)):
#                 _close_leg(tr.rem_qty, tr.tp3, is_limit=True)

#             if tp1_now and paper_cfg.move_sl_to_breakeven_after_tp1 and tr.rem_qty > 1e-12:
#                 tr.current_sl = tr.entry_price

#             if tr.rem_qty <= 1e-12:
#                 net_pnl = tr.ideal_gross_pnl - tr.slip_usd - tr.comm_usd
#                 r_m = net_pnl / tr.planned_risk_usd if tr.planned_risk_usd > 0 else 0.0
#                 closed_results.append((tr.asset, tr.direction.value, net_pnl, r_m, "TP3_FULL"))
#                 del open_trades[asset_name]
#                 continue

#             if tr.bars_held >= scalp_cfg.max_holding_bars_15m:
#                 _close_leg(tr.rem_qty, b_close, is_limit=False)
#                 net_pnl = tr.ideal_gross_pnl - tr.slip_usd - tr.comm_usd
#                 r_m = net_pnl / tr.planned_risk_usd if tr.planned_risk_usd > 0 else 0.0
#                 closed_results.append((tr.asset, tr.direction.value, net_pnl, r_m, "TIME_EXIT_6H"))
#                 del open_trades[asset_name]

#         # 3. Drawdown takibi ve bu mum kapanışında üretilen sinyalleri sıraya alma
#         if realized_eq > peak_eq:
#             peak_eq = realized_eq
#         dd_usd = peak_eq - realized_eq
#         dd_pct = (dd_usd / peak_eq * 100.0) if peak_eq > 0 else 0.0
#         if dd_pct > max_dd_pct:
#             max_dd_pct = dd_pct
#             max_dd_usd = dd_usd

#         for asset_name in frames_15m:
#             sig = signals_by_asset_bar.get((asset_name, bar_ms))
#             if sig is not None:
#                 pending_signals[asset_name] = sig

#     # Rapor yazdır
#     total_trades = len(closed_results)
#     wins = [x for x in closed_results if x[2] > 1e-9]
#     losses = [x for x in closed_results if x[2] < -1e-9]
#     net_total = realized_eq - init_eq
#     ret_pct = (net_total / init_eq) * 100.0 if init_eq > 0 else 0.0
#     win_rate = (len(wins) / total_trades * 100.0) if total_trades > 0 else 0.0
#     gross_w = sum(x[2] for x in wins)
#     gross_l = abs(sum(x[2] for x in losses))
#     pf = (gross_w / gross_l) if gross_l > 0 else (math.inf if gross_w > 0 else 0.0)
#     avg_r = (sum(x[3] for x in closed_results) / total_trades) if total_trades > 0 else 0.0

#     print("\n====================================================================")
#     print("BEYİN #2: SCALP / TEPKİ BACKTEST RAPORU (MALİYETLİ & LOOK-AHEAD'SİZ)")
#     print("====================================================================")
#     print(f"Başlangıç -> Bitiş   : ${init_eq:.2f} -> ${realized_eq:.2f} (Net Getiri: %{ret_pct:+.2f})")
#     print(f"Sinyal Hunisi        : Üretilen={generated_count} | Risk Onaylı={approved_count} | Risk Ret={rejected_count}")
#     print(f"Toplam Scalp İşlem   : {total_trades} (Kazanan: {len(wins)}, Kaybeden: {len(losses)})")
#     print(f"Win Rate             : %{win_rate:.2f}")
#     print(f"Profit Factor        : {pf:.2f} | Ort. Beklenti: {avg_r:+.3f}R")
#     print(f"Max Drawdown         : %{max_dd_pct:.2f} (${max_dd_usd:.2f})")
#     print(f"Toplam Maliyet       : Komisyon=-${total_comm:.2f} | Slippage=-${total_slip:.2f}")
#     print("--------------------------------------------------------------------")
#     print("--- Varlık Bazlı Scalp Kırılımı ---")
#     for asset_name in sorted(frames_15m.keys()):
#         a_tr = [x for x in closed_results if x[0] == asset_name]
#         a_w = [x for x in a_tr if x[2] > 1e-9]
#         a_net = sum(x[2] for x in a_tr)
#         a_wr = (len(a_w) / len(a_tr) * 100.0) if a_tr else 0.0
#         a_r = (sum(x[3] for x in a_tr) / len(a_tr)) if a_tr else 0.0
#         print(f"  {asset_name:<16} | İşlem: {len(a_tr):<3} | WinRate: %{a_wr:5.1f} | Net PnL: ${a_net:+8.2f} | Ort R: {a_r:+.2f}R")
#     print("--------------------------------------------------------------------")
#     print("--- Yön Bazlı Scalp Kırılımı ---")
#     for d_name in ("LONG", "SHORT"):
#         d_tr = [x for x in closed_results if x[1] == d_name]
#         d_w = [x for x in d_tr if x[2] > 1e-9]
#         d_net = sum(x[2] for x in d_tr)
#         d_wr = (len(d_w) / len(d_tr) * 100.0) if d_tr else 0.0
#         print(f"  {d_name:<16} | İşlem: {len(d_tr):<3} | WinRate: %{d_wr:5.1f} | Net PnL: ${d_net:+8.2f}")
#     print("====================================================================\n")
#     return 0


# if __name__ == "__main__":
#     raise SystemExit(main())









"""Beyin #2 (Scalp / Ortalamaya Dönüş) Bağımsız Maliyetli ve Look-Ahead'siz Backtest Betiği.

Çalıştırma:
    python -m scripts.run_scalp_backtest --equity 1000
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from loguru import logger

from src.backtest.costs import apply_slippage, calculate_commission
from src.core.config import load_config
from src.core.exceptions import ConfigError
from src.core.logger import setup_logger
from src.core.time_utils import ms_to_utc
from src.data.storage import MarketDataStorage
from src.execution.runner import DEFAULT_SYMBOL_RULES
from src.risk.manager import RiskManager
from src.risk.models import OpenPosition, PortfolioState
from src.strategy.models import SignalDirection, TradeSignal
from src.strategy.scalp_engine import ScalpMeanReversionEngine
from src.strategy.signal_engine import prepare_timeframe_frame

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@dataclass
class _SimScalpTrade:
    asset: str
    symbol: str
    direction: SignalDirection
    entry_time: datetime
    entry_price: float
    ideal_entry: float
    initial_sl: float
    current_sl: float
    tp1: float
    tp2: float
    tp3: float
    initial_qty: float
    rem_qty: float
    leverage: int
    margin_usd: float
    planned_risk_usd: float
    tp1_hit: bool = False
    tp2_hit: bool = False
    bars_held: int = 0
    ideal_gross_pnl: float = 0.0
    comm_usd: float = 0.0
    slip_usd: float = 0.0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Beyin #2 (Intraday Scalp / Tepki) Maliyetli Backtest Aracı"
    )
    parser.add_argument("--equity", type=float, default=1000.0, help="Başlangıç sermayesi (USD)")
    args = parser.parse_args()

    try:
        config = load_config(
            config_dir=PROJECT_ROOT / "config",
            env_file=PROJECT_ROOT / ".env",
        )
    except ConfigError as exc:
        print(f"[HATA] Konfigürasyon yüklenemedi:\n{exc}", file=sys.stderr)
        return 1

    setup_logger(
        log_level=config.settings.app.log_level,
        log_dir=PROJECT_ROOT / config.settings.app.log_dir,
        secrets=config.get_secret_values(),
    )

    data_dir = PROJECT_ROOT / config.settings.app.data_dir
    storage = MarketDataStorage(db_path=data_dir / "market_data.db")
    scalp_cfg = config.strategy.scalp
    paper_cfg = config.settings.paper_trading
    allowed_set = {a.upper() for a in scalp_cfg.allowed_assets}

    scalp_risk_cfg = config.settings.risk.model_copy(
        update={
            "risk_per_trade_pct": scalp_cfg.risk_per_trade_pct,
            "min_risk_reward_ratio": 1.25,
            "max_open_positions": 2,
        }
    )
    scalp_engine = ScalpMeanReversionEngine(scalp_cfg=scalp_cfg, risk_cfg=scalp_risk_cfg)
    risk_manager = RiskManager(
        risk_cfg=scalp_risk_cfg,
        safety_cfg=config.settings.safety,
        kill_switch_path="__scalp_backtest_unused__",
    )

    logger.info("Scalp verileri hazırlanıyor (hedef varlıklar: {})...", sorted(allowed_set))
    frames_15m: dict[str, pd.DataFrame] = {}
    signals_by_asset_bar: dict[tuple[str, int], TradeSignal] = {}
    all_open_times: set[int] = set()
    generated_count = 0

    for asset_name, profile in config.assets.assets.items():
        if not profile.enabled:
            continue
        if allowed_set and asset_name.upper() not in allowed_set:
            continue

        symbol = profile.symbol.upper()
        raw_15m = storage.load_ohlcv(symbol, "15m")
        raw_1h = storage.load_ohlcv(symbol, "1h")
        if raw_15m.empty or raw_1h.empty:
            continue

        funding_df = storage.load_funding_rates(symbol) if profile.uses_derivatives_data else None
        deriv_df = storage.load_derivatives_metrics(symbol, period="1h") if profile.uses_derivatives_data else None

        df_15m = prepare_timeframe_frame(
            ohlcv_df=raw_15m,
            strategy_cfg=config.strategy,
            funding_df=funding_df,
            derivatives_df=deriv_df,
            include_derivatives=profile.uses_derivatives_data,
        )
        df_1h = prepare_timeframe_frame(ohlcv_df=raw_1h, strategy_cfg=config.strategy)
        frames_15m[asset_name] = df_15m

        for ms in df_15m["open_time_ms"].to_numpy(dtype=np.int64):
            all_open_times.add(int(ms))

        sigs = scalp_engine.scan_historical(
            asset=asset_name,
            profile=profile,
            df_15m=df_15m,
            df_1h=df_1h,
            start_pos=210,
        )
        for idx_offset, sig in enumerate(sigs):
            bar_idx = 210 + idx_offset
            if sig.is_actionable:
                generated_count += 1
                bar_ms = int(df_15m["open_time_ms"].iloc[bar_idx])
                signals_by_asset_bar[(asset_name, bar_ms)] = sig

    sorted_times = sorted(all_open_times)
    bar_lookup: dict[tuple[str, int], tuple[float, float, float, float, int]] = {}
    for asset_name, df in frames_15m.items():
        for row in df.itertuples(index=False):
            bar_lookup[(asset_name, int(row.open_time_ms))] = (
                float(row.open),
                float(row.high),
                float(row.low),
                float(row.close),
                int(row.close_time_ms),
            )

    init_eq = float(args.equity)
    realized_eq = init_eq
    peak_eq = init_eq
    max_dd_pct = 0.0
    max_dd_usd = 0.0

    open_trades: dict[str, _SimScalpTrade] = {}
    pending_signals: dict[str, TradeSignal] = {}
    closed_results: list[tuple[str, str, float, float, str]] = []
    approved_count = 0
    rejected_count = 0
    total_comm = 0.0
    total_slip = 0.0

    for bar_ms in sorted_times:
        bar_dt = ms_to_utc(bar_ms)

        for asset_name in list(pending_signals.keys()):
            sig = pending_signals.pop(asset_name)
            bar_data = bar_lookup.get((asset_name, bar_ms))
            if bar_data is None or asset_name in open_trades:
                continue

            b_open, _, _, _, _ = bar_data
            profile = config.assets.assets[asset_name]

            if sig.stop_loss is None or sig.tp1 is None or sig.tp2 is None or sig.tp3 is None:
                continue
            is_long = sig.direction == SignalDirection.LONG
            if (is_long and (b_open <= sig.stop_loss or b_open >= sig.tp1)) or (
                (not is_long) and (b_open >= sig.stop_loss or b_open <= sig.tp1)
            ):
                continue

            new_sl_dist = abs(b_open - sig.stop_loss)
            new_stop_pct = (new_sl_dist / b_open) * 100.0
            adj_sig = sig.model_copy(
                update={"entry_price": b_open, "stop_distance_pct": new_stop_pct}
            ) if hasattr(sig, "model_copy") else sig

            open_pos_objs = [
                OpenPosition(
                    asset=t.asset,
                    symbol=t.symbol,
                    direction=t.direction,
                    entry_price=t.entry_price,
                    stop_loss=t.current_sl,
                    quantity=t.rem_qty,
                    notional_usd=t.rem_qty * t.entry_price,
                    margin_usd=t.margin_usd * (t.rem_qty / t.initial_qty),
                    leverage=t.leverage,
                    risk_usd=abs(t.entry_price - t.current_sl) * t.rem_qty,
                    opened_at_utc=t.entry_time,
                )
                for t in open_trades.values()
            ]
            used_margin = sum(p.margin_usd for p in open_pos_objs)
            portfolio = PortfolioState(
                equity_usd=realized_eq,
                free_margin_usd=max(0.0, realized_eq - used_margin),
                open_positions=open_pos_objs,
            )

            decision = risk_manager.evaluate(
                signal=adj_sig,
                profile=profile,
                portfolio=portfolio,
                now_utc=bar_dt,
                symbol_rules=DEFAULT_SYMBOL_RULES.get(asset_name),
            )
            if not decision.approved or decision.position_plan is None:
                rejected_count += 1
                continue

            approved_count += 1
            plan = decision.position_plan
            exec_entry = apply_slippage(
                b_open, sig.direction, is_entry=True, slippage_bps=paper_cfg.slippage_bps
            )
            e_slip = abs(exec_entry - b_open) * plan.quantity
            e_comm = calculate_commission(exec_entry * plan.quantity, paper_cfg.taker_fee_rate)
            realized_eq -= e_comm
            total_comm += e_comm
            total_slip += e_slip

            open_trades[asset_name] = _SimScalpTrade(
                asset=asset_name,
                symbol=sig.symbol,
                direction=sig.direction,
                entry_time=bar_dt,
                entry_price=exec_entry,
                ideal_entry=b_open,
                initial_sl=float(sig.stop_loss),
                current_sl=float(sig.stop_loss),
                tp1=float(sig.tp1),
                tp2=float(sig.tp2),
                tp3=float(sig.tp3),
                initial_qty=plan.quantity,
                rem_qty=plan.quantity,
                leverage=plan.leverage,
                margin_usd=plan.margin_usd,
                planned_risk_usd=plan.actual_risk_usd,
                comm_usd=e_comm,
                slip_usd=e_slip,
            )

        for asset_name in list(open_trades.keys()):
            tr = open_trades[asset_name]
            bar_data = bar_lookup.get((asset_name, bar_ms))
            if bar_data is None:
                continue
            b_open, b_high, b_low, b_close, _ = bar_data
            tr.bars_held += 1
            is_long = tr.direction == SignalDirection.LONG

            def _close_leg(qty: float, ideal_px: float, is_limit: bool) -> None:
                nonlocal realized_eq, total_comm, total_slip
                q = min(qty, tr.rem_qty)
                if q <= 0:
                    return
                if is_limit:
                    ex_px = ideal_px
                    fee_r = paper_cfg.maker_fee_rate
                else:
                    ex_px = apply_slippage(
                        ideal_px, tr.direction, is_entry=False, slippage_bps=paper_cfg.slippage_bps
                    )
                    fee_r = paper_cfg.taker_fee_rate

                s_usd = abs(ideal_px - ex_px) * q
                c_usd = calculate_commission(ex_px * q, fee_r)
                gross = (ideal_px - tr.ideal_entry) * q if is_long else (tr.ideal_entry - ideal_px) * q
                exec_pnl = (ex_px - tr.entry_price) * q if is_long else (tr.entry_price - ex_px) * q

                tr.ideal_gross_pnl += gross
                tr.slip_usd += s_usd
                tr.comm_usd += c_usd
                tr.rem_qty = max(0.0, tr.rem_qty - q)

                realized_eq += exec_pnl - c_usd
                total_comm += c_usd
                total_slip += s_usd

            sl_hit = (b_low <= tr.current_sl) if is_long else (b_high >= tr.current_sl)
            if sl_hit:
                sl_px = min(b_open, tr.current_sl) if is_long else max(b_open, tr.current_sl)
                _close_leg(tr.rem_qty, sl_px, is_limit=False)
                net_pnl = tr.ideal_gross_pnl - tr.slip_usd - tr.comm_usd
                r_m = net_pnl / tr.planned_risk_usd if tr.planned_risk_usd > 0 else 0.0
                reason = "BREAKEVEN_STOP" if tr.tp1_hit else "STOP_LOSS"
                closed_results.append((tr.asset, tr.direction.value, net_pnl, r_m, reason))
                del open_trades[asset_name]
                continue

            tp1_now = False
            if not tr.tp1_hit and ((b_high >= tr.tp1) if is_long else (b_low <= tr.tp1)):
                _close_leg(tr.initial_qty * paper_cfg.tp1_close_ratio, tr.tp1, is_limit=True)
                tr.tp1_hit = True
                tp1_now = True

            if tr.tp1_hit and (not tr.tp2_hit) and tr.rem_qty > 1e-12 and ((b_high >= tr.tp2) if is_long else (b_low <= tr.tp2)):
                _close_leg(tr.initial_qty * paper_cfg.tp2_close_ratio, tr.tp2, is_limit=True)
                tr.tp2_hit = True

            if tr.tp2_hit and tr.rem_qty > 1e-12 and ((b_high >= tr.tp3) if is_long else (b_low <= tr.tp3)):
                _close_leg(tr.rem_qty, tr.tp3, is_limit=True)

            if tp1_now and paper_cfg.move_sl_to_breakeven_after_tp1 and tr.rem_qty > 1e-12:
                tr.current_sl = tr.entry_price

            if tr.rem_qty <= 1e-12:
                net_pnl = tr.ideal_gross_pnl - tr.slip_usd - tr.comm_usd
                r_m = net_pnl / tr.planned_risk_usd if tr.planned_risk_usd > 0 else 0.0
                closed_results.append((tr.asset, tr.direction.value, net_pnl, r_m, "TP3_FULL"))
                del open_trades[asset_name]
                continue

            if tr.bars_held >= scalp_cfg.max_holding_bars_15m:
                _close_leg(tr.rem_qty, b_close, is_limit=False)
                net_pnl = tr.ideal_gross_pnl - tr.slip_usd - tr.comm_usd
                r_m = net_pnl / tr.planned_risk_usd if tr.planned_risk_usd > 0 else 0.0
                closed_results.append((tr.asset, tr.direction.value, net_pnl, r_m, "TIME_EXIT_6H"))
                del open_trades[asset_name]

        if realized_eq > peak_eq:
            peak_eq = realized_eq
        dd_usd = peak_eq - realized_eq
        dd_pct = (dd_usd / peak_eq * 100.0) if peak_eq > 0 else 0.0
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct
            max_dd_usd = dd_usd

        for asset_name in frames_15m:
            sig = signals_by_asset_bar.get((asset_name, bar_ms))
            if sig is not None:
                pending_signals[asset_name] = sig

    total_trades = len(closed_results)
    wins = [x for x in closed_results if x[2] > 1e-9]
    losses = [x for x in closed_results if x[2] < -1e-9]
    net_total = realized_eq - init_eq
    ret_pct = (net_total / init_eq) * 100.0 if init_eq > 0 else 0.0
    win_rate = (len(wins) / total_trades * 100.0) if total_trades > 0 else 0.0
    gross_w = sum(x[2] for x in wins)
    gross_l = abs(sum(x[2] for x in losses))
    pf = (gross_w / gross_l) if gross_l > 0 else (math.inf if gross_w > 0 else 0.0)
    avg_r = (sum(x[3] for x in closed_results) / total_trades) if total_trades > 0 else 0.0

    print("\n====================================================================")
    print("BEYİN #2: SCALP / TEPKİ BACKTEST RAPORU (ETH & BRENT)")
    print("====================================================================")
    print(f"Başlangıç -> Bitiş   : ${init_eq:.2f} -> ${realized_eq:.2f} (Net Getiri: %{ret_pct:+.2f})")
    print(f"Sinyal Hunisi        : Üretilen={generated_count} | Risk Onaylı={approved_count} | Risk Ret={rejected_count}")
    print(f"Toplam Scalp İşlem   : {total_trades} (Kazanan: {len(wins)}, Kaybeden: {len(losses)})")
    print(f"Win Rate             : %{win_rate:.2f}")
    print(f"Profit Factor        : {pf:.2f} | Ort. Beklenti: {avg_r:+.3f}R")
    print(f"Max Drawdown         : %{max_dd_pct:.2f} (${max_dd_usd:.2f})")
    print(f"Toplam Maliyet       : Komisyon=-${total_comm:.2f} | Slippage=-${total_slip:.2f}")
    print("--------------------------------------------------------------------")
    print("--- Varlık Bazlı Scalp Kırılımı ---")
    for asset_name in sorted(frames_15m.keys()):
        a_tr = [x for x in closed_results if x[0] == asset_name]
        a_w = [x for x in a_tr if x[2] > 1e-9]
        a_net = sum(x[2] for x in a_tr)
        a_wr = (len(a_w) / len(a_tr) * 100.0) if a_tr else 0.0
        a_r = (sum(x[3] for x in a_tr) / len(a_tr)) if a_tr else 0.0
        print(f"  {asset_name:<16} | İşlem: {len(a_tr):<3} | WinRate: %{a_wr:5.1f} | Net PnL: ${a_net:+8.2f} | Ort R: {a_r:+.2f}R")
    print("====================================================================\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())