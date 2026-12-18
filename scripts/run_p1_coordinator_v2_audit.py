from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from scripts.run_p1_mean_rev_ablation import (
    CRYPTO_SYMBOLS,
    EMBARGO_BARS_4H,
    INITIAL_EQUITY,
    VariantSpec,
    _prepare_4h_frame,
    simulate_variant,
)
from src.core.config import load_config
from src.data.storage import MarketDataStorage
from src.risk.portfolio_coordinator import CoordinatorConfig, RollingCorrelationTracker

ROOT = Path.cwd()
DB_PATH = ROOT / "data/market_data.db"
REPORT_PATH = ROOT / "reports/portfolio_coordinator_v2.md"
EXP_LOG_PATH = ROOT / "data/experiment_log.jsonl"


def main() -> None:
    cfg = load_config(config_dir=ROOT / "config", env_file=None)
    storage = MarketDataStorage(db_path=DB_PATH)
    cc_yaml = CoordinatorConfig.from_risk_settings(cfg.settings.risk)
    cc_old = CoordinatorConfig()

    # 1. BTC/ETH/SOL gercek 60g (360 x 4h) rolling korelasyon analizi
    closes_4h: dict[str, pd.Series] = {}
    frames: dict[str, pd.DataFrame] = {}
    funding_lookup: dict[str, tuple[np.ndarray, np.ndarray]] = {}

    for _asset, sym in CRYPTO_SYMBOLS:
        raw = storage.load_ohlcv(sym, "4h").sort_values("open_time_ms").reset_index(drop=True)
        f_df = storage.load_funding_rates(sym)
        oi_df = storage.load_derivatives_metrics(sym, period="1h")
        closes_4h[sym] = raw.set_index("open_time_ms")["close"].astype(float)
        frames[sym] = _prepare_4h_frame(raw, f_df, oi_df)
        if f_df is not None and not f_df.empty:
            fs = f_df.sort_values("funding_time_ms")
            funding_lookup[sym] = (
                fs["funding_time_ms"].to_numpy(dtype=np.int64),
                fs["funding_rate"].to_numpy(dtype=float),
            )

    df_c = pd.DataFrame(closes_4h).dropna()
    log_rets = np.log(df_c / df_c.shift(1)).dropna()
    roll_window = 360  # 60 gun x 6 adet 4h mum

    pair_stats = []
    for a, b in (("BTCUSDT", "ETHUSDT"), ("BTCUSDT", "SOLUSDT"), ("ETHUSDT", "SOLUSDT")):
        rc = log_rets[a].rolling(roll_window).corr(log_rets[b]).dropna()
        pct_above_70 = float((rc >= 0.70).mean() * 100.0) if len(rc) else 0.0
        pair_stats.append((a, b, float(rc.min()), float(rc.median()), float(rc.mean()), float(rc.max()), float(rc.iloc[-1]), pct_above_70))

    tracker = RollingCorrelationTracker(lookback_bars_4h=360)
    latest_ts = int(df_c.index[-1])
    latest_mat = tracker.get_matrix({k: v for k, v in closes_4h.items()}, as_of_ms=latest_ts)

    # 2. Coordinator v1 (heat=3R, corr_cap=2) vs v2 (heat=2R, corr_cap=1) etkisi (Mean-Rev 4h uzerinde)
    import scripts.run_p1_mean_rev_ablation as mr_mod

    all_ts = sorted({int(x) for df in frames.values() for x in df["open_time_ms"].iloc[130:]})
    is_end_idx = int(len(all_ts) * 0.80) - 1
    oos_start_idx = min(len(all_ts) - 1, is_end_idx + EMBARGO_BARS_4H + 1)
    oos_start_ms, oos_end_ms = all_ts[oos_start_idx], all_ts[-1]
    base_spec = VariantSpec("MR_V0_BASE_REALISTIC", "Baseline 4h Mean-Rev", "fixed_2atr")

    # Monkeypatch CoordinatorConfig gecici olarak sadece bu deney icin
    orig_cc_cls = mr_mod.CoordinatorConfig
    profiles = [
        ("COORD_V1_HEAT3R_CORR2", "Eski Default (Heat=3.0R, MaxOpen=3, SameDirCrypto=2)", 3.0, 3, 2),
        ("COORD_V2_HEAT2R_CORR2", "Arastirma Heat=2.0R (MaxOpen=3, SameDirCrypto=2)", 2.0, 3, 2),
        ("COORD_V2_YAML_HEAT2R_CORR1", "YAML Uyumlu (Heat=2.0R, MaxOpen=3, SameDirCrypto=1)", 2.0, 3, 1),
    ]
    sim_rows = []
    log_entries = []
    try:
        for pid, pdesc, heat_r, max_open, corr_cap in profiles:
            def _factory(*_a, _h=heat_r, _mo=max_open, _cc=corr_cap, **_kw):
                return orig_cc_cls(
                    max_portfolio_heat_r=_h,
                    max_open_positions=_mo,
                    max_positions_per_asset=1,
                    max_same_direction_crypto=_cc,
                    default_strategy_budget_r=min(2.0, _h),
                )
            mr_mod.CoordinatorConfig = _factory  # type: ignore[assignment]
            rf = simulate_variant(frames, funding_lookup, base_spec, cost_mult=1.0, n_trials=3)
            ro = simulate_variant(frames, funding_lookup, base_spec, start_ts_ms=oos_start_ms, end_ts_ms=oos_end_ms, cost_mult=1.0, n_trials=3)
            sim_rows.append((pid, pdesc, rf, ro))
            log_entries.append(
                {
                    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                    "phase": "P1_COORDINATOR_V2",
                    "experiment_id": pid,
                    "description": pdesc,
                    "full_trades": rf["raw_trades"],
                    "full_effective_n": rf["effective_n"],
                    "full_return_pct": round(rf["total_return_pct"], 4),
                    "full_daily_sharpe": round(rf["daily_sharpe"], 4),
                    "full_max_dd_pct": round(rf["max_dd_pct"], 4),
                    "oos_trades": ro["raw_trades"],
                    "oos_return_pct": round(ro["total_return_pct"], 4),
                    "oos_max_dd_pct": round(ro["max_dd_pct"], 4),
                }
            )
    finally:
        mr_mod.CoordinatorConfig = orig_cc_cls

    md = [
        "# P1 ? Portfolio Coordinator 2.0 (YAML Uyumu, 60g Korelasyon & 2R Heat)",
        f"- **Tarih (UTC):** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        "- **De?i?tirilen Dosyalar:** `src/strategy/base.py`, `src/risk/portfolio_coordinator.py`, `src/execution/runner.py:L858`\n",
        "## 1. Konfig?rasyon Tutarl?l??? ??z?m? (YAML vs Eski Default)",
        "| Parametre | Eski `CoordinatorConfig()` Default | `settings.yaml -> risk` | Yeni `from_risk_settings()` (Canl? Runner) |",
        "|---|---:|---:|---:|",
        f"| `max_open_positions` | {cc_old.max_open_positions} | {cfg.settings.risk.max_open_positions} | **{cc_yaml.max_open_positions}** |",
        f"| `max_same_direction_crypto` | {cc_old.max_same_direction_crypto} | {cfg.settings.risk.max_same_direction_correlated} | **{cc_yaml.max_same_direction_crypto}** |",
        f"| `max_portfolio_heat_r` | {cc_old.max_portfolio_heat_r:.1f}R | *(yok -> ara?t?rma s?n?r?)* | **{cc_yaml.max_portfolio_heat_r:.1f}R** |",
        f"| `daily_loss_limit_r` | {cc_old.daily_loss_limit_r:.1f}R | `-{cfg.settings.risk.daily_max_loss_pct}% / {cfg.settings.risk.risk_per_trade_pct}%` | **{cc_yaml.daily_loss_limit_r:.1f}R** |",
        f"| `config_source` / `warnings` | `{cc_old.config_source}` | ? | `{cc_yaml.config_source}` / `{len(cc_yaml.config_warnings)} uyar?` |\n",
        "## 2. Ger?ek 60 G?nl?k (`360 x 4h`) Kripto Rolling Korelasyon Analizi",
        "| ?ift | Min | Medyan | Ortalama | Maks | Son 60g Korelasyon | `>= 0.70` S?re Oran? |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for a, b, mn, med, mu, mx, last_v, pct70 in pair_stats:
        md.append(f"| `{a} / {b}` | {mn:.3f} | {med:.3f} | {mu:.3f} | {mx:.3f} | **{last_v:.3f}** | **{pct70:.1f}%** |")

    md.append(f"\n- **G?ncel Cache Matrisi (`RollingCorrelationTracker`, 24s TTL):** `{latest_mat}`")
    md.append("- **Kan?t:** BTC, ETH ve SOL 60 g?nl?k 4h getirilerde zaman?n b?y?k ?o?unlu?unda `>= 0.70` korelasyona sahiptir; bu y?zden ayn? y?nde birden fazla kripto pozisyonu ba??ms?z sermaye f?rsat? de?ildir.\n")

    md.append("## 3. Portf?y Heat (2R vs 3R) ve Korelasyon S?n?r? (1 vs 2) Ger?ek Veri Etkisi (`mean_rev_4h_v1`)")
    md.append("| Profil | A??klama | Tam ??lem (Eff.N) | Tam Getiri | Tam Sharpe | Tam MaxDD % | Calmar | OOS ??lem | OOS Getiri | OOS MaxDD % |")
    md.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for pid, pdesc, rf, ro in sim_rows:
        md.append(
            f"| `{pid}` | {pdesc} | {rf['raw_trades']} ({rf['effective_n']}) | {rf['total_return_pct']:+.2f}% | "
            f"{rf['daily_sharpe']:.2f} | -{rf['max_dd_pct']:.2f}% | {rf['calmar']:.2f} | "
            f"{ro['raw_trades']} | {ro['total_return_pct']:+.2f}% | -{ro['max_dd_pct']:.2f}% |"
        )

    text = "\n".join(md) + "\n"
    REPORT_PATH.write_text(text, encoding="utf-8", newline="\n")
    with EXP_LOG_PATH.open("a", encoding="utf-8", newline="\n") as fh:
        for row in log_entries:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    print(text)
    print(f"[OK] Rapor kaydedildi: {REPORT_PATH}")
    print(f"[OK] {len(log_entries)} Coordinator v2 deneyi append-only eklendi: {EXP_LOG_PATH}")


if __name__ == "__main__":
    main()
