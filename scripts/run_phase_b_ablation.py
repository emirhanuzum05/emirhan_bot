"""Faz B Kontrollü Ablasyon (Hipotez Yarışı) Betiği.

Aynı 1 yıllık veri setinde her yapısal hipotezi izole ve birleşik olarak
H0 (LIMIT Baseline) ile karşılaştırır. Kanıt olmadan üretim konfigürasyonu değiştirilmez.

Çalıştırma:
    python -m scripts.run_phase_b_ablation --equity 1000
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import replace
from pathlib import Path

from loguru import logger

from src.backtest.costs import CostModelConfig
from src.backtest.engine import BacktestConfig, BacktestEngine
from src.backtest.validation import (
    compute_buy_and_hold_benchmark,
    compute_extended_metrics,
    run_chronological_tvt_split,
    run_cost_and_slippage_stress_test,
    run_monte_carlo_simulation,
)
from src.core.config import StrategyConfig, load_config
from src.core.exceptions import ConfigError
from src.core.logger import setup_logger
from src.data.storage import MarketDataStorage
from src.strategy.signal_engine import prepare_timeframe_frame

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _with_ema200(cfg: StrategyConfig, mode: str) -> StrategyConfig:
    return cfg.model_copy(
        update={
            "thresholds": cfg.thresholds.model_copy(
                update={"macro_ema200_filter": mode}
            )
        }
    )


def _fmt(val: float, spec: str = ".2f") -> str:
    return "INF" if math.isinf(val) else format(val, spec)


def main() -> int:
    parser = argparse.ArgumentParser(description="Faz B Kontrollü Ablasyon Deney Laboratuvarı")
    parser.add_argument("--equity", type=float, default=1000.0, help="Başlangıç sermayesi (USD)")
    parser.add_argument(
        "--skip-stress",
        action="store_true",
        help="Sadece 8 deneylik ablasyon tablosunu ve TVT'yi çalıştır (stres testini atla, ~3.5 dk kazan)",
    )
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
        log_level="WARNING",
        log_dir=PROJECT_ROOT / config.settings.app.log_dir,
        secrets=config.get_secret_values(),
    )

    db_path = PROJECT_ROOT / config.settings.app.data_dir / "market_data.db"
    storage = MarketDataStorage(db_path=db_path)

    print("5 varlık verisi ve indikatör boru hattı yükleniyor...")
    all_frames = {}
    all_profiles = {}
    all_funding = {}

    for asset_name, profile in config.assets.assets.items():
        symbol = profile.symbol.upper()
        funding_df = storage.load_funding_rates(symbol)
        deriv_df = (
            storage.load_derivatives_metrics(symbol, period="1h")
            if profile.uses_derivatives_data
            else None
        )
        frames = {}
        missing = False
        for tf in ("1d", "4h", "1h", "15m"):
            raw = storage.load_ohlcv(symbol, tf)
            if raw.empty:
                missing = True
                break
            frames[tf] = prepare_timeframe_frame(
                ohlcv_df=raw,
                strategy_cfg=config.strategy,
                funding_df=funding_df if (tf == "1h" and profile.uses_derivatives_data) else None,
                derivatives_df=deriv_df if tf == "1h" else None,
                include_derivatives=(tf == "1h" and profile.uses_derivatives_data),
            )
        if not missing:
            all_frames[asset_name] = frames
            all_profiles[asset_name] = profile
            if funding_df is not None and not funding_df.empty:
                all_funding[asset_name] = funding_df

    bms = compute_buy_and_hold_benchmark(all_frames, all_profiles)
    print("\n--- 5 VARLIK VERİTABANI KAPSAMI ---")
    for b in bms:
        print(
            f"  {b.asset:<6} ({b.symbol:<8}) | {b.start_utc.strftime('%Y-%m-%d')}->{b.end_utc.strftime('%Y-%m-%d')} "
            f"({b.bars_15m} bar) | B&H: %{b.buy_hold_return_pct:+6.1f} (DD:%{b.buy_hold_max_dd_pct:4.1f})"
        )

    core_assets = [a for a in ("BTC", "ETH", "GOLD") if a in all_frames]
    five_assets = [a for a in ("BTC", "ETH", "SOL", "GOLD", "BRENT") if a in all_frames]

    lv = config.strategy.levels
    base_bt = BacktestConfig(
        initial_equity_usd=args.equity,
        entry_order_type="limit",
        limit_expiry_bars_15m=lv.limit_expiry_bars_15m,
        move_sl_to_tp1_after_tp2=True,
        costs=CostModelConfig(slippage_bps=3.0),
    )

    experiments = [
        ("H0: LIMIT Baseline (3V)", core_assets, config.strategy, base_bt),
        ("H1a: +4h EMA200 Kalkanı (3V)", core_assets, _with_ema200(config.strategy, "4h"), base_bt),
        ("H1b: +1d EMA200 Kalkanı (3V)", core_assets, _with_ema200(config.strategy, "1d"), base_bt),
        (
            "H2: +Koşullu TimeExit+BE (3V)",
            core_assets,
            config.strategy,
            replace(base_bt, time_exit_only_before_tp1=True, breakeven_fee_buffer_pct=0.10),
        ),
        (
            "H3: H1a(4h)+H2 (3V)",
            core_assets,
            _with_ema200(config.strategy, "4h"),
            replace(base_bt, time_exit_only_before_tp1=True, breakeven_fee_buffer_pct=0.10),
        ),
        (
            "H4: H1b(1d)+H2 (3V)",
            core_assets,
            _with_ema200(config.strategy, "1d"),
            replace(base_bt, time_exit_only_before_tp1=True, breakeven_fee_buffer_pct=0.10),
        ),
        (
            "H5: H3+ATR Trail 2.5x (3V)",
            core_assets,
            _with_ema200(config.strategy, "4h"),
            replace(
                base_bt,
                tp1_close_ratio=0.50,
                tp2_close_ratio=0.25,
                tp3_close_ratio=0.25,
                time_exit_only_before_tp1=True,
                breakeven_fee_buffer_pct=0.10,
                trailing_atr_mult_after_tp1=2.5,
            ),
        ),
        (
            "H6: H3 ile 5 VARLIK (5V)",
            five_assets,
            _with_ema200(config.strategy, "4h"),
            replace(base_bt, time_exit_only_before_tp1=True, breakeven_fee_buffer_pct=0.10),
        ),
    ]

    print("\n========================================================================================================================")
    print("FAZ B KONTROLLÜ ABLASYON KARŞILAŞTIRMA TABLOSU (1 YILLIK VERİ | LIMIT MAKER | $1000 BAŞLANGIÇ)")
    print("========================================================================================================================")
    header = (
        f"{'Deney':<30} | {'N':>3} | {'WR%':>5} | {'PF':>5} | {'RF':>5} | {'Shrp':>5} | "
        f"{'Net($)':>8} | {'DD%':>5} | {'C/G%':>5} | {'LONG($)':>8} | {'SHORT($)':>8} | {'MC>0%':>5}"
    )
    print(header)
    print("-" * len(header))

    best_3v = None
    best_3v_score = -1e9
    h6_metrics = None

    for name, asset_list, st_cfg, bt_cfg in experiments:
        f_sub = {a: all_frames[a] for a in asset_list}
        p_sub = {a: all_profiles[a] for a in asset_list}
        fn_sub = {a: all_funding[a] for a in asset_list if a in all_funding}

        eng = BacktestEngine(
            strategy_cfg=st_cfg,
            risk_cfg=config.settings.risk,
            safety_cfg=config.settings.safety,
            backtest_cfg=bt_cfg,
        )
        res = eng.run(assets_frames=f_sub, asset_profiles=p_sub, funding_by_asset=fn_sub)
        m = compute_extended_metrics(res)
        mc = run_monte_carlo_simulation(res.trades, initial_equity_usd=args.equity, n_simulations=1000, seed=42)

        l_net = m.by_direction["LONG"].net_pnl_usd if "LONG" in m.by_direction else 0.0
        s_net = m.by_direction["SHORT"].net_pnl_usd if "SHORT" in m.by_direction else 0.0
        cg_str = f"{m.cost_to_gross_pct:5.1f}" if m.cost_to_gross_pct is not None else "  N/A"

        print(
            f"{name:<30} | {m.total_trades:>3} | {m.win_rate_pct:>5.1f} | {_fmt(m.profit_factor):>5} | "
            f"{_fmt(m.recovery_factor):>5} | {m.sharpe_ratio:>5.2f} | {m.net_profit_usd:>+8.2f} | "
            f"{m.max_drawdown_pct:>5.1f} | {cg_str} | {l_net:>+8.2f} | {s_net:>+8.2f} | {mc.prob_profitable_pct:>5.1f}",
            flush=True,
        )

        if asset_list == core_assets and m.total_trades >= 40:
            # Sadece kâr değil: PF + RF + Sharpe dengeli seçim (raporlama amaçlı)
            rank_val = (m.profit_factor if not math.isinf(m.profit_factor) else 5.0) + m.recovery_factor + m.sharpe_ratio
            if rank_val > best_3v_score:
                best_3v_score = rank_val
                best_3v = (name, asset_list, st_cfg, bt_cfg, m, mc)

        if name.startswith("H6:"):
            h6_metrics = m

    if h6_metrics is not None:
        print("\n--- H6 (5 VARLIK) VARLIK BAZLI KARNE ---")
        for a_key, g in h6_metrics.by_asset.items():
            print(
                f"  {a_key:<6} | İşlem: {g.trades:<3} | WR: %{g.win_rate_pct:5.1f} | PF: {_fmt(g.profit_factor):<5} | "
                f"Brüt: ${g.gross_pnl_usd:+7.2f} | Fee+Slip: -${g.total_fees_usd + g.total_slippage_usd:6.2f} | "
                f"Net: ${g.net_pnl_usd:+7.2f} | Ort: {g.expectancy_r:+.2f}R"
            )

    if best_3v is not None:
        b_name, b_assets, b_st, b_bt, _, _ = best_3v
        f_sub = {a: all_frames[a] for a in b_assets}
        p_sub = {a: all_profiles[a] for a in b_assets}
        fn_sub = {a: all_funding[a] for a in b_assets if a in all_funding}

        print(f"\n--- EN İYİ 3V ADAYI ({b_name}) KRONOLOJİK TVT + STRES TESTİ ---")
        tvt = run_chronological_tvt_split(
            f_sub, p_sub, b_st, config.settings.risk, config.settings.safety, b_bt, fn_sub
        )
        for seg in tvt:
            sm = seg.metrics
            print(
                f"  {seg.name:<22} ({seg.start_utc.strftime('%y-%m-%d')}..{seg.end_utc.strftime('%y-%m-%d')}) | "
                f"N={sm.total_trades:<3} | WR=%{sm.win_rate_pct:4.1f} | PF={_fmt(sm.profit_factor):<4} | "
                f"Net=${sm.net_profit_usd:+7.2f} | DD=%{sm.max_drawdown_pct:4.1f} | RF={_fmt(sm.recovery_factor)}"
            )
        if not args.skip_stress:
            stress = run_cost_and_slippage_stress_test(
                f_sub, p_sub, b_st, config.settings.risk, config.settings.safety, b_bt, fn_sub
            )
            for sc in stress:
                sm = sc.metrics
                print(
                    f"  {sc.name:<36} | N={sm.total_trades:<3} | PF={_fmt(sm.profit_factor):<4} | "
                    f"Net=${sm.net_profit_usd:+7.2f} | DD=%{sm.max_drawdown_pct:4.1f} | RF={_fmt(sm.recovery_factor)}",
                    flush=True,
                )

    print("========================================================================================================================\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())