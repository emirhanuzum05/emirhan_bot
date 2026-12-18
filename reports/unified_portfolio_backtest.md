# Ad?m 5 ? Tek C?zdanl? Birle?ik Event-Driven Portf?y Backtesti (`Swing ETH+SOL` + `Mean-Rev 4h`)
- **Tarih (UTC):** 2026-12-18 21:01:13 UTC
- **Ortak 15m Zaman ?izelgesi:** `2025-11-30 -> 2026-12-06` (35,524 adet 15m bar)
- **Kronolojik B?l?nme:** IS (`2025-11-30 -> 2026-09-22`) | **4 G?n Purge+Embargo (`384 x 15m`)** | **Kilitli %20 Holdout OOS** (`2026-09-26 -> 2026-12-06`)
- **Tek Kasa & Coordinator 2.0:** Ba?lang?? `$1,000`, `swing_v1 = 1.0R`, `mean_rev_4h_v1 = 0.75R`, g?nl?k cache'li 60g korelasyon, bekleyen emir heat rezervasyonu, ters y?n ?ak??ma engeli, `1 bps` trade-through pasif limit, SL ?ncelikli Taker + 8h ger?ek funding.

## 1. Tam D?nem Performans (Tek `$1,000` Kasa | 1.0x Base Maliyet)
| Senaryo | ??lem (Eff.N) | Net Getiri | Biti? ($) | Daily Sharpe | Sortino | Calmar | MaxDD % | PF | WR % | Avg R | %95 Boot Sharpe CI | DSR |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|
| `UNI_S1_SWING_ONLY` | 51 (36) | **+20.99%** | $1,209.88 | **1.65** | 1.12 | 2.56 | -8.05% | 1.75 | 52.9% | +0.386R | [-0.32, +3.17] | 0.62 |
| `UNI_S2_MR_BASE_ONLY` | 204 (114) | **+10.19%** | $1,101.92 | **0.87** | 0.69 | 1.08 | -9.30% | 1.15 | 53.9% | +0.068R | [-1.14, +3.02] | 0.31 |
| `UNI_S3_MR_C1_ONLY` | 42 (33) | **+9.99%** | $1,099.92 | **1.95** | 0.94 | 4.09 | -2.40% | 1.87 | 66.7% | +0.307R | [-0.13, +3.82] | 0.73 |
| `UNI_P1_SWING_MR_BASE_2R` | 238 (130) | **+24.20%** | $1,242.01 | **1.57** | 1.47 | 1.96 | -12.13% | 1.26 | 53.4% | +0.106R | [-0.23, +3.53] | 0.58 |
| `UNI_P1_BRAKE6_SWING_MR_BASE_2R` | 243 (132) | **+21.11%** | $1,211.08 | **1.63** | 1.58 | 2.17 | -9.55% | 1.30 | 54.3% | +0.128R | [-0.22, +3.55] | 0.61 |
| `UNI_P2_SWING_MR_C1_2R` | 86 (63) | **+24.11%** | $1,241.14 | **1.87** | 1.50 | 3.62 | -6.54% | 1.61 | 57.0% | +0.285R | [-0.19, +3.48] | 0.71 |
| `UNI_P2_BRAKE6_SWING_MR_C1_2R` | 94 (65) | **+18.11%** | $1,181.12 | **1.51** | 1.23 | 2.17 | -8.22% | 1.47 | 56.4% | +0.286R | [-0.66, +3.09] | 0.56 |

## 2. Kronolojik IS (%80) vs Kilitli OOS (%20, 4 G?n Embargo) & 1.0x / 1.5x / 2.0x Stres
| Senaryo | IS Getiri (Avg R) | OOS ??lem (Eff.N) | OOS 1.0x | OOS 1.5x | OOS 2.0x | OOS Sharpe | OOS MaxDD % | IS WF 3-Pencere | Karar |
|---|---|---:|---:|---:|---:|---:|---:|---|---|
| `UNI_S1_SWING_ONLY` | +10.28% (+0.30R) | 16 (12) | +8.40% | +7.93% | +7.46% | 2.82 | -3.63% | `-0.19R, +0.03R, +0.61R` | **INCONCLUSIVE** |
| `UNI_S2_MR_BASE_ONLY` | -2.24% (-0.01R) | 41 (20) | +12.71% | +12.35% | +12.00% | 5.82 | -4.22% | `+0.04R, -0.12R, +0.03R` | **INCONCLUSIVE** |
| `UNI_S3_MR_C1_ONLY` | +5.43% (+0.26R) | 14 (11) | +4.32% | +4.20% | +4.08% | 3.54 | -1.70% | `+0.40R, -0.02R, +0.09R` | **INCONCLUSIVE** |
| `UNI_P1_SWING_MR_BASE_2R` | +0.73% (+0.01R) | 50 (25) | +22.73% | +22.04% | +21.35% | 6.87 | -2.29% | `+0.05R, -0.16R, +0.02R` | **INCONCLUSIVE** |
| `UNI_P1_BRAKE6_SWING_MR_BASE_2R` | +2.91% (+0.04R) | 50 (25) | +22.73% | +22.04% | +21.35% | 6.87 | -2.29% | `+0.05R, -0.11R, +0.02R` | **INCONCLUSIVE** |
| `UNI_P2_SWING_MR_C1_2R` | +10.31% (+0.20R) | 27 (19) | +10.61% | +10.02% | +9.43% | 3.33 | -3.66% | `+0.22R, +0.02R, -0.01R` | **INCONCLUSIVE** |
| `UNI_P2_BRAKE6_SWING_MR_C1_2R` | +8.58% (+0.18R) | 27 (19) | +10.61% | +10.02% | +9.43% | 3.33 | -3.66% | `+0.22R, +0.02R, -0.01R` | **INCONCLUSIVE** |

## 3. Tek C?zdan ??inde Strateji Katk?s? ve Ger?ek Coordinator Veto D?k?m? (Tam D?nem)
| Senaryo | `swing_v1` Katk?s? (??lem / Net $ / Avg R) | `mean_rev_4h_v1` Katk?s? (??lem / Net $ / Avg R) | Coordinator Veto Say?lar? |
|---|---|---|---|
| `UNI_S1_SWING_ONLY` | 51 / $+209.88 / +0.386R | 0 / $+0.00 / +0.000R | `CORRELATED_GROUP_HEAT_CAP:218, MAX_PER_ASSET:143` |
| `UNI_S2_MR_BASE_ONLY` | 0 / $+0.00 / +0.000R | 204 / $+101.92 / +0.068R | `CORRELATED_GROUP_HEAT_CAP:88, CRYPTO_CORRELATION_CAP:88, MAX_PER_ASSET:45, OPPOSITE_DIRECTION_CONFLICT:6, PORTFOLIO_HEAT_CAP:105, STRATEGY_BUDGET_R:105` |
| `UNI_S3_MR_C1_ONLY` | 0 / $+0.00 / +0.000R | 42 / $+99.92 / +0.307R | `CORRELATED_GROUP_HEAT_CAP:3, CRYPTO_CORRELATION_CAP:3, PORTFOLIO_HEAT_CAP:3, STRATEGY_BUDGET_R:3` |
| `UNI_P1_SWING_MR_BASE_2R` | 39 / $+164.53 / +0.385R | 199 / $+77.48 / +0.052R | `CORRELATED_GROUP_HEAT_CAP:275, CRYPTO_CORRELATION_CAP:80, MAX_PER_ASSET:216, OPPOSITE_DIRECTION_CONFLICT:63, PORTFOLIO_HEAT_CAP:203, STRATEGY_BUDGET_R:94` |
| `UNI_P1_BRAKE6_SWING_MR_BASE_2R` | 41 / $+181.33 / +0.437R | 202 / $+29.75 / +0.066R | `CORRELATED_GROUP_HEAT_CAP:155, CRYPTO_CORRELATION_CAP:102, MAX_OPEN_POSITIONS:4, MAX_PER_ASSET:227, OPPOSITE_DIRECTION_CONFLICT:68, PORTFOLIO_HEAT_CAP:97, STRATEGY_BUDGET_R:31` |
| `UNI_P2_SWING_MR_C1_2R` | 48 / $+168.49 / +0.325R | 38 / $+72.65 / +0.235R | `CORRELATED_GROUP_HEAT_CAP:212, CRYPTO_CORRELATION_CAP:2, MAX_PER_ASSET:153, OPPOSITE_DIRECTION_CONFLICT:19, PORTFOLIO_HEAT_CAP:13, STRATEGY_BUDGET_R:2` |
| `UNI_P2_BRAKE6_SWING_MR_C1_2R` | 55 / $+120.82 / +0.308R | 39 / $+60.30 / +0.254R | `CORRELATED_GROUP_HEAT_CAP:147, CRYPTO_CORRELATION_CAP:58, MAX_PER_ASSET:180, OPPOSITE_DIRECTION_CONFLICT:19, PORTFOLIO_HEAT_CAP:21, STRATEGY_BUDGET_R:10` |
