"""Faz B2 Laboratuvarı:
1) 3x3 Parametre Duyarlılık Haritası (1d EMA 100/150/200 x min_score 60/65/70)
2) Kontrollü Ablasyon (scoring.py pullback/türev kalibrasyonu + GOLD maliyet kalkanı)
3) En iyi B2 adayının kronolojik Train / Validation / Test doğrulaması

Çok çekirdekli paralel yürütme (ProcessPoolExecutor) ile çalışır ve her sonuç bittikçe
ekrana anlık yazar. Üretim config dosyalarını DEĞİŞTİRMEZ.

Çalıştırma:
    python -m scripts.run_phase_b2_lab --equity 1000 --workers 4
"""

from __future__ import annotations

import argparse
import math
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.backtest.costs import CostModelConfig
from src.backtest.engine import BacktestConfig, BacktestEngine
from src.backtest.validation import (
    compute_extended_metrics,
    run_chronological_tvt_split,
    run_monte_carlo_simulation,
)
from src.core.config import (
    AssetProfile,
    RiskSettings,
    SafetySettings,
    StrategyConfig,
    load_config,
)
from src.core.exceptions import ConfigError
from src.core.logger import setup_logger
from src.data.storage import MarketDataStorage
from src.strategy.signal_engine import prepare_timeframe_frame

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# İşçi süreç (worker) başına tek sefer yüklenen salt-okunur bağlam
_W_FRAMES: dict[str, dict[str, Any]] = {}
_W_PROFILES: dict[str, AssetProfile] = {}
_W_FUNDING: dict[str, Any] = {}
_W_BASE_STRATEGY: StrategyConfig | None = None
_W_RISK: RiskSettings | None = None
_W_SAFETY: SafetySettings | None = None


def _init_worker(
    frames: dict[str, dict[str, Any]],
    profiles: dict[str, AssetProfile],
    funding: dict[str, Any],
    base_strategy: StrategyConfig,
    risk_cfg: RiskSettings,
    safety_cfg: SafetySettings,
) -> None:
    global _W_FRAMES, _W_PROFILES, _W_FUNDING, _W_BASE_STRATEGY, _W_RISK, _W_SAFETY
    _W_FRAMES = frames
    _W_PROFILES = profiles
    _W_FUNDING = funding
    _W_BASE_STRATEGY = base_strategy
    _W_RISK = risk_cfg
    _W_SAFETY = safety_cfg


@dataclass(frozen=True)
class B2JobSpec:
    job_id: str
    group: str  # "grid" | "ablation"
    label: str
    ema_period: int
    min_score: float
    scoring_mode: str
    gold_min_stop_pct: float | None
    gold_sl_atr_mult: float | None
    equity_usd: float


def _build_job_configs(
    base_strategy: StrategyConfig,
    base_profiles: dict[str, AssetProfile],
    spec: B2JobSpec,
) -> tuple[StrategyConfig, dict[str, AssetProfile], BacktestConfig]:
    strong_score = max(base_strategy.thresholds.strong_signal_score, spec.min_score)
    st_cfg = base_strategy.model_copy(
        update={
            "thresholds": base_strategy.thresholds.model_copy(
                update={
                    "macro_ema200_filter": "1d",
                    "macro_ema_period": spec.ema_period,
                    "min_signal_score": spec.min_score,
                    "strong_signal_score": strong_score,
                    "scoring_mode": spec.scoring_mode,
                }
            )
        }
    )

    profiles = dict(base_profiles)
    if "GOLD" in profiles and (
        spec.gold_min_stop_pct is not None or spec.gold_sl_atr_mult is not None
    ):
        g_upd: dict[str, Any] = {}
        if spec.gold_min_stop_pct is not None:
            g_upd["min_stop_pct_override"] = spec.gold_min_stop_pct
        if spec.gold_sl_atr_mult is not None:
            g_upd["sl_atr_mult_override"] = spec.gold_sl_atr_mult
        profiles["GOLD"] = profiles["GOLD"].model_copy(update=g_upd)

    lv = st_cfg.levels
    bt_cfg = BacktestConfig(
        initial_equity_usd=spec.equity_usd,
        entry_order_type="limit",
        limit_expiry_bars_15m=lv.limit_expiry_bars_15m,
        move_sl_to_tp1_after_tp2=lv.move_sl_to_tp1_after_tp2,
        costs=CostModelConfig(slippage_bps=3.0),
    )
    return st_cfg, profiles, bt_cfg


def _run_job_worker(spec: B2JobSpec) -> dict[str, Any]:
    assert _W_BASE_STRATEGY is not None and _W_RISK is not None and _W_SAFETY is not None
    t0 = time.perf_counter()

    st_cfg, profiles, bt_cfg = _build_job_configs(_W_BASE_STRATEGY, _W_PROFILES, spec)
    engine = BacktestEngine(
        strategy_cfg=st_cfg,
        risk_cfg=_W_RISK,
        safety_cfg=_W_SAFETY,
        backtest_cfg=bt_cfg,
    )
    res = engine.run(
        assets_frames=_W_FRAMES,
        asset_profiles=profiles,
        funding_by_asset=_W_FUNDING,
    )
    m = compute_extended_metrics(res)
    mc = run_monte_carlo_simulation(
        res.trades, initial_equity_usd=spec.equity_usd, n_simulations=1000, seed=42
    )

    gold_g = m.by_asset.get("GOLD")
    gold_net = gold_g.net_pnl_usd if gold_g else 0.0
    gold_cost = (gold_g.total_fees_usd + gold_g.total_slippage_usd) if gold_g else 0.0
    gold_cg = (
        (gold_cost / gold_g.gross_pnl_usd * 100.0)
        if (gold_g and gold_g.gross_pnl_usd > 1e-9)
        else None
    )

    return {
        "spec": spec,
        "elapsed_s": time.perf_counter() - t0,
        "trades": m.total_trades,
        "wr": m.win_rate_pct,
        "pf": m.profit_factor,
        "rf": m.recovery_factor,
        "sharpe": m.sharpe_ratio,
        "net": m.net_profit_usd,
        "dd": m.max_drawdown_pct,
        "cg": m.cost_to_gross_pct,
        "long_net": m.by_direction["LONG"].net_pnl_usd if "LONG" in m.by_direction else 0.0,
        "short_net": m.by_direction["SHORT"].net_pnl_usd if "SHORT" in m.by_direction else 0.0,
        "mc_prob": mc.prob_profitable_pct,
        "mc_dd20": mc.prob_dd_over_20_pct,
        "gold_net": gold_net,
        "gold_cost": gold_cost,
        "gold_cg": gold_cg,
        "by_asset": {
            k: (v.trades, v.win_rate_pct, v.profit_factor, v.net_pnl_usd, v.expectancy_r)
            for k, v in m.by_asset.items()
        },
    }


def _fmt(val: float, fmt_spec: str = ".2f") -> str:
    return "INF" if math.isinf(val) else format(val, fmt_spec)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Faz B2 Duyarlılık Haritası ve Kalibrasyon Ablasyon Laboratuvarı"
    )
    parser.add_argument("--equity", type=float, default=1000.0, help="Başlangıç sermayesi (USD)")
    parser.add_argument(
        "--workers",
        type=int,
        default=min(4, max(1, os.cpu_count() or 2)),
        help="Paralel CPU işçi sayısı (varsayılan: 4)",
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

    # EMA 100, 150, 200 sütunlarının tamamını tek seferde ön-hesapla
    preload_strategy = config.strategy.model_copy(
        update={
            "indicators": config.strategy.indicators.model_copy(
                update={"ema_periods": [20, 50, 100, 150, 200]}
            )
        }
    )

    print("5 varlık verisi (EMA 20/50/100/150/200 dahil) tek seferde hazırlanıyor...", flush=True)
    t_load = time.perf_counter()
    all_frames: dict[str, dict[str, Any]] = {}
    all_profiles: dict[str, AssetProfile] = {}
    all_funding: dict[str, Any] = {}

    for asset_name, profile in config.assets.assets.items():
        if not profile.enabled:
            continue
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
                strategy_cfg=preload_strategy,
                funding_df=funding_df if (tf == "1h" and profile.uses_derivatives_data) else None,
                derivatives_df=deriv_df if tf == "1h" else None,
                include_derivatives=(tf == "1h" and profile.uses_derivatives_data),
            )
        if not missing:
            all_frames[asset_name] = frames
            all_profiles[asset_name] = profile
            if funding_df is not None and not funding_df.empty:
                all_funding[asset_name] = funding_df

    print(
        f"Veri hazırlığı tamamlandı ({len(all_frames)} varlık, {time.perf_counter() - t_load:.1f} sn). "
        f"{args.workers} paralel işçi ile 13 deney başlatılıyor...",
        flush=True,
    )

    jobs: list[B2JobSpec] = []
    # Bölüm 1: 3x3 Parametre Duyarlılık Haritası (EMA 100/150/200 x min_score 60/65/70)
    for ema_p in (100, 150, 200):
        for ms in (60.0, 65.0, 70.0):
            tag = " [H1b REF]" if (ema_p == 200 and ms == 70.0) else ""
            jobs.append(
                B2JobSpec(
                    job_id=f"G_{ema_p}_{int(ms)}",
                    group="grid",
                    label=f"EMA{ema_p} | min={int(ms)}{tag}",
                    ema_period=ema_p,
                    min_score=ms,
                    scoring_mode="classic",
                    gold_min_stop_pct=None,
                    gold_sl_atr_mult=None,
                    equity_usd=args.equity,
                )
            )

    # Bölüm 2: Faz B2 Yapısal Ablasyonları (H1b referansına karşı izole ve birleşik)
    jobs.extend(
        [
            B2JobSpec(
                job_id="B2a_70",
                group="ablation",
                label="B2a: Scoring Calibrated (min=70)",
                ema_period=200,
                min_score=70.0,
                scoring_mode="pullback_calibrated",
                gold_min_stop_pct=None,
                gold_sl_atr_mult=None,
                equity_usd=args.equity,
            ),
            B2JobSpec(
                job_id="B2a_65",
                group="ablation",
                label="B2a-65: Scoring Calibrated (min=65)",
                ema_period=200,
                min_score=65.0,
                scoring_mode="pullback_calibrated",
                gold_min_stop_pct=None,
                gold_sl_atr_mult=None,
                equity_usd=args.equity,
            ),
            B2JobSpec(
                job_id="B2b_GOLD",
                group="ablation",
                label="B2b: GOLD Kalkanı (1.20% / 2.1x)",
                ema_period=200,
                min_score=70.0,
                scoring_mode="classic",
                gold_min_stop_pct=1.20,
                gold_sl_atr_mult=2.10,
                equity_usd=args.equity,
            ),
            B2JobSpec(
                job_id="B2c_COMBO",
                group="ablation",
                label="B2c: Calibrated(65) + GOLD Kalkanı",
                ema_period=200,
                min_score=65.0,
                scoring_mode="pullback_calibrated",
                gold_min_stop_pct=1.20,
                gold_sl_atr_mult=2.10,
                equity_usd=args.equity,
            ),
        ]
    )

    results_by_id: dict[str, dict[str, Any]] = {}
    t_start = time.perf_counter()

    if args.workers <= 1:
        _init_worker(
            all_frames, all_profiles, all_funding, preload_strategy, config.settings.risk, config.settings.safety
        )
        for idx, spec in enumerate(jobs, 1):
            r = _run_job_worker(spec)
            results_by_id[spec.job_id] = r
            print(
                f"  [{idx:02d}/{len(jobs)}] {spec.label:<38} | N={r['trades']:>3} | PF={_fmt(r['pf']):>4} | "
                f"Net=${r['net']:+7.2f} | RF={_fmt(r['rf']):>4} ({r['elapsed_s']:.0f}s)",
                flush=True,
            )
    else:
        with ProcessPoolExecutor(
            max_workers=args.workers,
            initializer=_init_worker,
            initargs=(
                all_frames,
                all_profiles,
                all_funding,
                preload_strategy,
                config.settings.risk,
                config.settings.safety,
            ),
        ) as pool:
            fut_map = {pool.submit(_run_job_worker, spec): spec for spec in jobs}
            done_cnt = 0
            for fut in as_completed(fut_map):
                done_cnt += 1
                r = fut.result()
                spec = r["spec"]
                results_by_id[spec.job_id] = r
                print(
                    f"  [{done_cnt:02d}/{len(jobs)}] {spec.label:<38} | N={r['trades']:>3} | PF={_fmt(r['pf']):>4} | "
                    f"Net=${r['net']:+7.2f} | RF={_fmt(r['rf']):>4} ({r['elapsed_s']:.0f}s)",
                    flush=True,
                )

    print(f"\nTüm 13 deney tamamlandı (Toplam süre: {(time.perf_counter() - t_start)/60.0:.1f} dk).\n", flush=True)

    # --- RAPOR BÖLÜM 1: 3x3 DUYARLILIK HARİTASI ---
    print("========================================================================================================================")
    print("BÖLÜM 1: PARAMETRE DUYARLILIK HARİTASI (5 VARLIK | LIMIT | 1d EMA 100/150/200 x min_score 60/65/70)")
    print("========================================================================================================================")
    hdr = (
        f"{'Konfigürasyon':<28} | {'N':>3} | {'WR%':>5} | {'PF':>5} | {'RF':>5} | {'Shrp':>5} | "
        f"{'Net($)':>8} | {'DD%':>5} | {'C/G%':>5} | {'LONG($)':>8} | {'SHORT($)':>8} | {'MC>0%':>5}"
    )
    print(hdr)
    print("-" * len(hdr))

    grid_records = [results_by_id[j.job_id] for j in jobs if j.group == "grid"]
    profitable_cells = 0
    strong_cells = 0
    for r in grid_records:
        if r["net"] > 0.0:
            profitable_cells += 1
        if r["pf"] >= 1.20 and r["rf"] >= 1.0:
            strong_cells += 1
        cg_txt = f"{r['cg']:5.1f}" if r["cg"] is not None else "  N/A"
        print(
            f"{r['spec'].label:<28} | {r['trades']:>3} | {r['wr']:>5.1f} | {_fmt(r['pf']):>5} | "
            f"{_fmt(r['rf']):>5} | {r['sharpe']:>5.2f} | {r['net']:>+8.2f} | {r['dd']:>5.1f} | "
            f"{cg_txt} | {r['long_net']:>+8.2f} | {r['short_net']:>+8.2f} | {r['mc_prob']:>5.1f}"
        )

    print(
        f"\n  -> Plato Kararlılığı: {profitable_cells}/9 hücre net kârlı | "
        f"{strong_cells}/9 hücre (PF>=1.20 ve RF>=1.00) güçlü bölgede."
    )

    # --- RAPOR BÖLÜM 2: FAZ B2 ABLASYON ---
    print("\n========================================================================================================================")
    print("BÖLÜM 2: FAZ B2 ABLASYON (H1b REF vs. SCORING KALİBRASYONU + GOLD MALİYET KALKANI)")
    print("========================================================================================================================")
    hdr2 = (
        f"{'Deney':<36} | {'N':>3} | {'WR%':>5} | {'PF':>5} | {'RF':>5} | {'Shrp':>5} | "
        f"{'Net($)':>8} | {'DD%':>5} | {'C/G%':>5} | {'GOLD($)':>8} | {'G.C/G%':>6} | {'MC>0%':>5}"
    )
    print(hdr2)
    print("-" * len(hdr2))

    ablation_ids = ["G_200_70", "B2a_70", "B2a_65", "B2b_GOLD", "B2c_COMBO"]
    best_b2_rec = None
    best_b2_rank = -1e9

    for jid in ablation_ids:
        r = results_by_id[jid]
        cg_txt = f"{r['cg']:5.1f}" if r["cg"] is not None else "  N/A"
        gcg_txt = f"{r['gold_cg']:6.1f}" if r["gold_cg"] is not None else "   N/A"
        print(
            f"{r['spec'].label:<36} | {r['trades']:>3} | {r['wr']:>5.1f} | {_fmt(r['pf']):>5} | "
            f"{_fmt(r['rf']):>5} | {r['sharpe']:>5.2f} | {r['net']:>+8.2f} | {r['dd']:>5.1f} | "
            f"{cg_txt} | {r['gold_net']:>+8.2f} | {gcg_txt} | {r['mc_prob']:>5.1f}"
        )
        if jid != "G_200_70" and r["trades"] >= 70:
            rk = (r["pf"] if not math.isinf(r["pf"]) else 5.0) + r["rf"] + r["sharpe"]
            if rk > best_b2_rank:
                best_b2_rank = rk
                best_b2_rec = r

    # --- RAPOR BÖLÜM 3: EN İYİ B2 ADAYI İÇİN TVT & VARLIK KARNESİ ---
    if best_b2_rec is not None:
        b_spec: B2JobSpec = best_b2_rec["spec"]
        print(f"\n--- EN İYİ B2 ADAYI ({b_spec.label}) VARLIK BAZLI KARNE & KRONOLOJİK TVT ---")
        for a_key, (cnt, wr, pf, net, avg_r) in sorted(best_b2_rec["by_asset"].items()):
            print(
                f"  {a_key:<6} | İşlem: {cnt:<3} | WR: %{wr:5.1f} | PF: {_fmt(pf):<5} | Net: ${net:+7.2f} | Ort: {avg_r:+.2f}R"
            )
        st_cfg, profs, bt_cfg = _build_job_configs(preload_strategy, all_profiles, b_spec)
        tvt = run_chronological_tvt_split(
            all_frames, profs, st_cfg, config.settings.risk, config.settings.safety, bt_cfg, all_funding
        )
        for seg in tvt:
            sm = seg.metrics
            print(
                f"  {seg.name:<22} ({seg.start_utc.strftime('%y-%m-%d')}..{seg.end_utc.strftime('%y-%m-%d')}) | "
                f"N={sm.total_trades:<3} | WR=%{sm.win_rate_pct:4.1f} | PF={_fmt(sm.profit_factor):<4} | "
                f"Net=${sm.net_profit_usd:+7.2f} | DD=%{sm.max_drawdown_pct:4.1f} | RF={_fmt(sm.recovery_factor)}"
            )

    print("========================================================================================================================\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())