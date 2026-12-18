# P1 ? Mean-Reversion 4h Ablation & ?statistiksel Do?rulama (B?l?m 5 & 9)
- **Tarih (UTC):** 2026-12-14 18:30:17 UTC
- **Veri Aral???:** `2025-11-14 -> 2026-12-06` (2322 adet 4h zaman ad?m?)
- **Kronolojik B?l?nme:** IS (`2025-11-14 -> 2026-09-19`) | **Purge + 4 G?n Embargo (`24 x 4h` bar)** | **Kilitli %20 Holdout OOS** (`2026-09-23 -> 2026-12-06`)
- **OI Veri Derinli?i Denetimi:** `{'BTCUSDT': 21, 'ETHUSDT': 21, 'SOLUSDT': 21}` g?n. 90 g?nl?k da??l?m ve OOS testi i?in yetersiz oldu?undan `EXP-C (Funding + OI)` yapay veri ?retilmeden **`INCONCLUSIVE`** i?aretlenmi?tir.
- **?oklu Deneme Say?s? (`N_trials` for DSR):** `5`

## 1. Baseline Benchmark Yeniden Do?rulama (`mean_rev_4h_v1:crypto_v1`)
- **Orijinal Referans (6 bps flat):** `$1,000.00 -> $1,138.03` (`+13.80%`), **213 i?lem**, WR `54.5%`, Toplam Net R **`+17.98R`**, MaxDD `-7.35%` (?nceki `$1,138.03 / +13.80% / +17.98R` ile birebir do?ruland?).

## 2. Tam D?nem Kar??la?t?rmas? (Ger?ek?i Pasif Limit Fill + 8h Tarihsel Funding + G?nl?k Mark-to-Market)
| Varyant | ??lem (Eff.N) | Fill % | Net Getiri | CAGR % | Daily Sharpe | Sortino | Calmar | MaxDD % | PF | WR % | Avg R | Med R | Gross/Net bps | Ort. S?re (s) | %95 Boot Sharpe CI | DSR |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---:|
| `MR_V0_BASE_REALISTIC` | 207 (117) | 98.1% | +15.63% | +14.7% | 1.21 | 0.94 | 1.63 | -9.02% | 1.23 | 55.1% | +0.098R | +0.967R | +44.5 / +37.7 | 35.8 | [-0.68, +2.98] | 0.52 |
| `MR_V1_EXP_A_DYN_MEAN` | 207 (116) | 98.6% | +12.65% | +11.9% | 1.01 | 0.78 | 1.28 | -9.28% | 1.19 | 57.5% | +0.081R | +0.554R | +43.7 / +36.9 | 34.1 | [-0.82, +2.82] | 0.44 |
| `MR_V2_EXP_B_PARTIAL_Z` | 207 (116) | 98.6% | +14.40% | +13.5% | 1.26 | 0.93 | 1.84 | -7.37% | 1.25 | 58.9% | +0.090R | +0.497R | +47.2 / +39.7 | 34.1 | [-0.66, +3.06] | 0.54 |
| `MR_V3_EXP_C1_FUNDING_ONLY` | 42 (33) | 95.5% | +9.99% | +9.4% | 1.84 | 0.84 | 4.57 | -2.06% | 1.87 | 66.7% | +0.307R | +0.985R | +108.2 / +103.6 | 31.7 | [-0.10, +3.78] | 0.77 |
| `MR_V3_EXP_C_FUNDING_OI` | 2 (2) | 66.7% | +1.51% | +1.4% | 1.94 | 1.27 | 2.79 | -0.51% | 99.00 | 100.0% | +1.000R | +1.000R | +477.9 / +478.0 | 48.0 | [+0.00, +3.02] | 0.94 |

## 3. Kronolojik IS (%80) vs Kilitli Holdout OOS (%20, 4 G?n Embargolu) & Walk-Forward Tutarl?l???
| Varyant | IS ??lem (Eff.N) | IS Avg R | IS Sharpe | OOS ??lem (Eff.N) | OOS Getiri | OOS Avg R | OOS PF | OOS Sharpe | OOS MaxDD % | WF 3-Pencere Avg R | Karar |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| `MR_V0_BASE_REALISTIC` | 166 (97) | +0.028R | 0.34 | 41 (20) | +12.70% | +0.394R | 2.31 | 5.50 | -3.92% | `+0.03R, -0.06R, +0.09R` | **INCONCLUSIVE** |
| `MR_V1_EXP_A_DYN_MEAN` | 166 (96) | +0.033R | 0.41 | 41 (20) | +9.03% | +0.285R | 1.96 | 4.18 | -3.96% | `+0.07R, -0.15R, +0.09R` | **INCONCLUSIVE** |
| `MR_V2_EXP_B_PARTIAL_Z` | 166 (96) | +0.035R | 0.49 | 41 (20) | +9.85% | +0.309R | 2.22 | 4.96 | -3.31% | `+0.14R, -0.13R, +0.04R` | **INCONCLUSIVE** |
| `MR_V3_EXP_C1_FUNDING_ONLY` | 28 (22) | +0.293R | 1.58 | 14 (11) | +4.32% | +0.408R | 2.35 | 3.48 | -1.61% | `+0.27R, +0.12R, +0.21R` | **INCONCLUSIVE** |
| `MR_V3_EXP_C_FUNDING_OI` | 0 (0) | +0.000R | 0.00 | 2 (2) | +1.51% | +1.000R | 99.00 | 4.54 | -0.51% | `+0.00R, +0.00R, +0.00R` | **INCONCLUSIVE** |

## 4. Kilitli Holdout OOS Maliyet Stres Testi (1.0x / 1.5x / 2.0x) & Maliyet Oranlar?
| Varyant | 1.0x OOS Getiri (Avg R) | 1.5x OOS Getiri (Avg R) | 2.0x OOS Getiri (Avg R) | Tam D?nem Comm/Gross % | Tam D?nem Slip/Gross % | Tam D?nem Funding ($) | Karar Gerek?esi |
|---|---|---|---|---:|---:|---:|---|
| `MR_V0_BASE_REALISTIC` | +12.70% (+0.394R) | +12.33% (+0.383R) | +11.97% (+0.373R) | 16.0% | 4.2% | $-0.18 | OOS pozitif ancak %95 Bootstrap Sharpe alt siniri (-0.68) <= 0. |
| `MR_V1_EXP_A_DYN_MEAN` | +9.03% (+0.285R) | +8.67% (+0.274R) | +8.31% (+0.263R) | 18.9% | 4.9% | $+0.07 | OOS pozitif ancak %95 Bootstrap Sharpe alt siniri (-0.82) <= 0. |
| `MR_V2_EXP_B_PARTIAL_Z` | +9.85% (+0.309R) | +9.46% (+0.297R) | +9.07% (+0.286R) | 18.0% | 5.5% | $+0.55 | OOS pozitif ancak %95 Bootstrap Sharpe alt siniri (-0.66) <= 0. |
| `MR_V3_EXP_C1_FUNDING_ONLY` | +4.32% (+0.408R) | +4.20% (+0.397R) | +4.08% (+0.386R) | 5.7% | 1.2% | $+1.53 | Kilitli OOS orneklemi dusuk (raw=14, eff_N=11). |
| `MR_V3_EXP_C_FUNDING_OI` | +1.51% (+1.000R) | +1.50% (+0.995R) | +1.49% (+0.991R) | 0.9% | 0.0% | $+0.12 | Tarihsel OI verisi yalnizca 22 gun (yetersiz orneklem). |
