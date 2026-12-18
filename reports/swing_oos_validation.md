# Ad?m 1/4 ? `swing_v1` Kilitli %20 OOS Holdout, Bootstrap/DSR & Trade-Through Hassasiyet Raporu
- **Tarih (UTC):** 2026-12-15 12:11:22 UTC
- **Veri Aral???:** `2025-11-30 -> 2026-12-06` (35,524 adet 15m zaman ad?m?)
- **Kronolojik B?l?nme:** IS (`2025-11-30 -> 2026-09-22`) | **Purge + 4 G?n Embargo (`384 x 15m` bar)** | **Kilitli %20 Holdout OOS** (`2026-09-26 -> 2026-12-06`)
- **?oklu Deneme Say?s? (`N_trials` for DSR):** `4`

## 1. Tam D?nem Performans & ?statistiksel G?ven (G?nl?k Mark-to-Market)
| Senaryo | ??lem (Eff.N) | Fill % | Net Getiri | CAGR % | Daily Sharpe | Sortino | Calmar | MaxDD % | PF | WR % | Avg R | Ort. S?re (s) | %95 Boot Sharpe CI | DSR |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|
| `SWING_S0_ALL5_MARKET` | 117 (78) | 18.0% | +1.69% | +1.7% | 0.19 | 0.15 | 0.13 | -12.89% | 1.02 | 44.4% | +0.019R | 19.6 | [-1.97, +2.06] | 0.19 |
| `SWING_S1_ALL5_LIMIT_TT1` | 111 (73) | 17.1% | +22.50% | +22.1% | 1.35 | 1.13 | 1.80 | -12.31% | 1.33 | 45.0% | +0.195R | 17.7 | [-0.79, +3.12] | 0.63 |
| `SWING_S2_PRUNED3_LIMIT_TT1` | 73 (52) | 18.7% | +23.08% | +22.7% | 1.55 | 1.28 | 2.38 | -9.54% | 1.56 | 49.3% | +0.301R | 18.4 | [-0.56, +3.09] | 0.72 |
| `SWING_S3_CRYPTO2_LIMIT_TT1` | 52 (37) | 18.6% | +19.16% | +18.8% | 1.55 | 1.13 | 2.35 | -8.01% | 1.66 | 51.9% | +0.355R | 15.2 | [-0.46, +3.14] | 0.72 |

## 2. Kronolojik IS (%80) vs Kilitli Holdout OOS (%20, 4 G?n Embargolu) & Walk-Forward
| Senaryo | IS ??lem (Eff.N) | IS Getiri | IS Avg R | OOS ??lem (Eff.N) | OOS Getiri | OOS Avg R | OOS PF | OOS Sharpe | OOS MaxDD % | IS WF 3-Pencere Avg R | Karar |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| `SWING_S0_ALL5_MARKET` | 85 (56) | -1.34% | -0.007R | 30 (20) | +3.16% | +0.098R | 1.19 | 1.00 | -5.31% | `-0.05R, +0.04R, -0.05R` | **NO-GO** |
| `SWING_S1_ALL5_LIMIT_TT1` | 78 (49) | +11.46% | +0.151R | 30 (21) | +8.75% | +0.295R | 1.57 | 2.37 | -4.63% | `-0.32R, +0.25R, +0.11R` | **INCONCLUSIVE** |
| `SWING_S2_PRUNED3_LIMIT_TT1` | 48 (32) | +8.33% | +0.179R | 22 (17) | +12.52% | +0.559R | 2.29 | 3.22 | -4.25% | `-0.37R, +0.21R, -0.01R` | **NO-GO** |
| `SWING_S3_CRYPTO2_LIMIT_TT1` | 34 (23) | +10.26% | +0.301R | 16 (12) | +6.78% | +0.435R | 1.90 | 2.34 | -4.07% | `-0.19R, +0.03R, +0.61R` | **INCONCLUSIVE** |

## 3. Kilitli OOS Maliyet Stres Testi (1.0x / 1.5x / 2.0x)
| Senaryo | OOS 1.0x Getiri (Avg R) | OOS 1.5x Getiri (Avg R) | OOS 2.0x Getiri (Avg R) | Karar Gerek?esi |
|---|---|---|---|---|
| `SWING_S0_ALL5_MARKET` | +3.16% (+0.098R) | +0.55% (+0.048R) | -1.22% (-0.047R) | IS Walk-Forward tutarliligi yetersiz ([-0.055, 0.035, -0.047]). |
| `SWING_S1_ALL5_LIMIT_TT1` | +8.75% (+0.295R) | +7.85% (+0.261R) | +6.87% (+0.228R) | OOS pozitif ancak %95 Bootstrap Sharpe alt siniri (-0.79) <= 0. |
| `SWING_S2_PRUNED3_LIMIT_TT1` | +12.52% (+0.559R) | +11.81% (+0.529R) | +11.09% (+0.500R) | IS Walk-Forward tutarliligi yetersiz ([-0.367, 0.208, -0.009]). |
| `SWING_S3_CRYPTO2_LIMIT_TT1` | +6.78% (+0.435R) | +6.30% (+0.407R) | +5.84% (+0.378R) | OOS pozitif ancak %95 Bootstrap Sharpe alt siniri (-0.46) <= 0. |

## 4. Limit Dolum Ger?ek?ilik / Trade-Through Hassasiyet Testi (`ETH+SOL+GOLD`)
| Trade-Through ?art? | Tam ??lem | Fill % | Tam Getiri | Tam Sharpe | Tam MaxDD % | OOS ??lem | OOS Getiri (1.0x) | OOS Avg R |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **1.0 bps ge?i?** | 73 | 18.7% | +23.08% | 1.55 | -9.54% | 22 | +12.52% | +0.559R |
| **3.0 bps ge?i?** | 73 | 18.7% | +20.91% | 1.45 | -9.53% | 22 | +12.52% | +0.559R |
| **5.0 bps ge?i?** | 72 | 18.4% | +14.82% | 1.13 | -10.76% | 21 | +10.66% | +0.505R |
| **10.0 bps ge?i?** | 69 | 17.6% | +4.37% | 0.41 | -15.68% | 21 | +8.86% | +0.427R |
