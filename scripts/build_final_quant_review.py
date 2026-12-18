from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path.cwd()
OUT_PATH = ROOT / "reports/final_quant_review.md"
EXP_LOG = ROOT / "data/experiment_log.jsonl"

DELIVERABLES = [
    "reports/quant_audit_baseline.md",
    "reports/cost_execution_audit.md",
    "reports/mean_rev_ablation.md",
    "reports/portfolio_coordinator_v2.md",
    "reports/third_edge_event_study.md",
    "reports/a24_resource_profile.md",
    "reports/swing_oos_validation.md",
    "reports/step4_edge3_and_portfolio.md",
    "reports/unified_portfolio_backtest.md",
    "data/experiment_log.jsonl",
    "reports/final_quant_review.md",
]


def _latest_phase_rows(phase: str) -> list[dict]:
    if not EXP_LOG.exists():
        return []
    by_id: dict[str, dict] = {}
    for line in EXP_LOG.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("phase") == phase:
            by_id[str(row.get("experiment_id"))] = row
    return list(by_id.values())


def main() -> None:
    uni_rows = _latest_phase_rows("STEP5_UNIFIED_PORTFOLIO")
    e3_rows = _latest_phase_rows("STEP4_EDGE3")
    sw_rows = _latest_phase_rows("STEP1_SWING_OOS")

    md = [
        "# Final Quant Review ? `emirhan_bot` Kapsaml? Revizyon & Tek C?zdan Portf?y Kararlar?",
        f"- **Tarih (UTC):** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        "- **G?venlik Teyidi:** `dry_run` / `SHADOW` / `KILL_SWITCH` ve `require_stop_loss: True` korundu; canl? emir g?nderen hi?bir kod eklenmedi.",
        "- **A24 Kaynak Profili (G?ncel):** 7,765 bar (pencere-s?n?rl?), **93.6 MB Process RSS** (`PASS <= 150 MB`), `1.3 MB` tracemalloc peak, `535.9 ms` CPU s?resi.\n",
        "## 1. Tek C?zdanl? Birle?ik Event-Driven Portf?y Sonu?lar? (Ad?m 5 ? En G?venilir Referans)",
        "| Senaryo | ??lem (Eff.N) | Tam Getiri | Daily Sharpe | MaxDD % | %95 Boot Alt S?n?r | DSR | OOS 1.0x | OOS 2.0x | Nihai Karar |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in uni_rows:
        md.append(
            f"| `{r['experiment_id']}` | {r['full_trades']} ({r['full_effective_n']}) | **{r['full_return_pct']:+.2f}%** | "
            f"**{r['full_daily_sharpe']:.2f}** | -{r['full_max_dd_pct']:.2f}% | {r['boot_ci95_low']:+.2f} | "
            f"{r['dsr_prob']:.2f} | {r['oos_return_pct_1x']:+.2f}% | {r['oos_return_pct_20x']:+.2f}% | **{r['verdict']}** |"
        )

    md.extend([
        "\n## 2. ?nceki Fazlar & Tekil Strateji Eleme ?zeti (P0, P1, P2, Ad?m 1 & Ad?m 4)",
        "| Faz | Deney / Strateji | Tam Getiri | OOS (1.0x -> 2.0x) | Daily Sharpe | Nihai Karar | Gerek?e |",
        "|---|---|---:|---|---:|---|---|",
        "| P0 | `swing_v1` Market (5 Varl?k) | +1.69% | 1.5x: -4.13% / 2.0x: -7.27% | 0.19 | **NO-GO** | Taker maliyeti br?t k?r? eritiyor. |",
    ])
    for r in sw_rows:
        if r["experiment_id"] in ("SWING_S2_PRUNED3_LIMIT_TT1", "SWING_S3_CRYPTO2_LIMIT_TT1"):
            md.append(
                f"| Ad?m 1 | `{r['experiment_id']}` | {r['full_return_pct']:+.2f}% | "
                f"{r['oos_return_pct_1x']:+.2f}% -> {r['oos_return_pct_20x']:+.2f}% | "
                f"{r['full_daily_sharpe']:.2f} | **{r['verdict']}** | Tekil `ETH+SOL` WF tutarl? (2/3); GOLD WF'yi bozdu. |"
            )

    md.extend([
        "| P1 | `MR_V0_BASE_REALISTIC` (`mean_rev_4h_v1` Base) | +15.63% | +12.70% -> +11.97% | 1.21 | **INCONCLUSIVE (SHADOW)** | G??l? OOS (+0.394R), tekil Bootstrap alt s?n?r? (-0.68) <= 0. |",
        "| P1 | `MR_V1_EXP_A_DYN_MEAN` | +12.65% | +9.03% -> +8.31% | 1.01 | **NO-GO** | Baseline'?n gerisinde. |",
        "| P1 | `MR_V2_EXP_B_PARTIAL_Z` | +14.40% | +9.85% -> +9.07% | 1.26 | **INCONCLUSIVE (SHADOW)** | MaxDD iyile?ti (-9.02% -> -7.37%), StrategyRegistry'de SHADOW aktif. |",
        "| P1 | `MR_V3_EXP_C1_FUNDING_ONLY` (90g %5/%95) | +9.99% | +4.32% -> +4.08% | 1.84 | **INCONCLUSIVE (SHADOW)** | En y?ksek tekil Sharpe (1.84) & Calmar (4.57), 3/3 WF; OOS Eff.N=11. |",
        "| P2 | `funding_oi_crowding_4h_v1` (21g OI) | +1.38% | 21g OI s?n?r? | 1.10 | **INCONCLUSIVE (SHADOW)** | OI ge?mi?i 21 g?n; 90-120 g?n veri birikince yeniden test edilecek. |",
    ])
    for r in e3_rows:
        md.append(
            f"| Ad?m 4 | `{r['experiment_id']}` | {r['full_return_pct']:+.2f}% | "
            f"{r['oos_return_pct_1x']:+.2f}% -> {r['oos_return_pct_20x']:+.2f}% | "
            f"{r['full_daily_sharpe']:.2f} | **{r['verdict']}** | {r.get('reason', '')} |"
        )

    md.extend([
        "\n## 3. Uygulanan ?retim & Mimari ?yile?tirmeler (Ad?m 1?5 Dahil)",
        "- **Ad?m 1:** `src/backtest/engine.py` opt-in trade-through limit + no-gap-taker; `quant_stats.py` `bar_hours`; Windows 64-bit RSS profil d?zeltmesi (`93.6 MB PASS`).",
        "- **Ad?m 2:** `src/strategy/mean_reversion_4h.py` + `runner.py` i?inde baseline korunarak `exp_c1_funding_shadow` ve `exp_b_partial_z_shadow` varyantlar? karde?-varyant izolasyonuyla `StrategyRegistry` + `ShadowLedger` hatt?na ba?land?.",
        "- **Ad?m 3:** `runner.py` canl? d?ng?s?ne 24s cache'li `RollingCorrelationTracker`, bekleyen limit emri (`pending_orders`) heat rezervasyonu, unrealized DD sigortas? ve `2.0R` toplam / `1.50R` korelasyon grubu heat s?n?r? ba?land?.",
        "- **Ad?m 4:** `config/strategy.yaml` + `runner.py` i?ine `swing_symbol_isolation` (`enabled: false`, `allowed_assets: [ETH, SOL]`) eklendi (BTC, mean-rev i?in a??k kal?r); 3 yeni Edge #3 aday? test edilip elendi; `SWING_ETH_SOL` ile `mean_rev_4h_v1` aras?nda `-0.222` negatif g?nl?k korelasyon kan?tland?.",
        "- **Ad?m 5:** Tek `$1,000` kasa ve tek `PortfolioCoordinator 2.0` alt?nda 15m birle?ik event-driven portf?y do?rulamas? (`reports/unified_portfolio_backtest.md`) tamamland?.\n",
        "## 4. Nihai Sonraki Ad?m",
        "1. Canl? ger?ek para kapal? (`DRY_RUN=true`) kalmaya devam eder.",
        "2. Tek c?zdanl? birle?ik portf?y (`Swing ETH+SOL` + `Mean-Rev 4h`) sonu?lar? `GO_CANDIDATE` ?retirse, sonraki geli?tirme turunda `mean_rev_4h_v1` i?in paper-broker y?r?tme entegrasyonu + `swing_symbol_isolation.enabled: true` paper denemesi ve canl? fill/adverse-selection telemetrisi kurulacakt?r.",
    ])

    OUT_PATH.write_text("\n".join(md) + "\n", encoding="utf-8", newline="\n")
    print(f"[OK] Guncel nihai rapor kaydedildi: {OUT_PATH}")
    print("\n=== TESLIMAT KONTROLU ===")
    for rel in DELIVERABLES:
        p = ROOT / rel
        status = f"OK ({p.stat().st_size:,} B)" if p.exists() else "EKSIK"
        print(f"  - {rel}: {status}")


if __name__ == "__main__":
    main()
