# Ad?m 4/4 ? Yeni Ba??ms?z 3. Kenar (Edge #3) Turnuvas? & ?oklu-Strateji Birle?ik Portf?y Raporu
- **Tarih (UTC):** 2026-12-16 21:37:37 UTC
- **Veri & B?l?nme:** 12.5 ay ger?ek OHLCV + 8h Funding | IS (`2025-11-14 -> 2026-09-19`) | **4 G?n Embargo** | **Kilitli %20 OOS** (`2026-09-23 -> 2026-12-06`)
- **D?r?st Maliyet Kural?:** T?m Edge #3 breakout/momentum/spread adaylar? pasif limit de?il, **`t+1` a??l?? Taker (%0.05 + 3 bps slippage)** + ger?ek 8h funding ile test edilmi?tir.

## 1. Edge #3 Turnuvas? ? Tam D?nem & Kilitli OOS (1.0x / 1.5x / 2.0x)
| Aday | Tam ??lem (Eff.N) | Tam Getiri | Daily Sharpe | MaxDD % | PF | OOS ??lem (Eff.N) | OOS 1.0x | OOS 2.0x | IS WF 3-Pencere Avg R | %95 Boot CI | DSR | Karar |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---:|---|
| `E3_A_SQUEEZE_DONCHIAN_4H` | 132 (87) | +28.57% | 1.07 | -21.23% | 1.46 | 18 (13) | +9.69% (+0.72R) | +8.94% (+0.67R) | `-1.56R, -0.23R, +1.35R` | [-2.05, +2.84] | 0.61 | **NO-GO** |
| `E3_B_TSMOM_CARRY_4H` | 131 (97) | +11.64% | 0.75 | -10.78% | 1.25 | 27 (18) | +8.88% (+0.44R) | +7.98% (+0.40R) | `-1.22R, +0.36R, -1.03R` | [-1.40, +2.32] | 0.47 | **NO-GO** |
| `E3_C_XSEC_PAIR_4H` | 25 (25) | -3.35% | -1.54 | -4.44% | 0.37 | 3 (3) | -0.59% (-0.26R) | -0.73% (-0.32R) | `-0.62R, +0.08R, +0.01R` | [-3.56, +0.19] | 0.01 | **INCONCLUSIVE** |

## 2. Stratejiler Aras? G?nl?k Getiri Korelasyon Matrisi (Ger?ek ?e?itlendirme Kan?t?)
| Strateji | `SWING_ETH_SOL` | `MR_BASE` | `MR_EXP_C1` | `E3_A_SQUEEZE_DONCHIAN_4H` |
|---|---:|---:|---:|---:|
| `SWING_ETH_SOL` | 1.000 | -0.222 | -0.076 | 0.240 |
| `MR_BASE` | -0.222 | 1.000 | 0.408 | -0.404 |
| `MR_EXP_C1` | -0.076 | 0.408 | 1.000 | -0.224 |
| `E3_A_SQUEEZE_DONCHIAN_4H` | 0.240 | -0.404 | -0.224 | 1.000 |

## 3. Birle?ik ?oklu-Strateji Portf?y Performans? (Tek Motor vs ?oklu Motor)
| Portf?y | A??klama | Tam Getiri (1.0x) | Tam Getiri (2.0x) | Daily Sharpe | Sortino | Calmar | MaxDD % | OOS Getiri (1.0x) | OOS Getiri (2.0x) | %95 Boot Sharpe CI | DSR |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|
| `SINGLE_SWING_ETH_SOL` | Tek Motor: Swing (ETH+SOL) | **+19.16%** | +15.68% | **1.52** | 1.09 | 2.53 | -7.12% | +7.96% | +6.84% | [-0.43, +3.11] | 0.62 |
| `SINGLE_MR_BASE` | Tek Motor: Mean-Rev 4h Baseline | **+15.63%** | +11.33% | **1.21** | 0.94 | 1.65 | -8.87% | +12.70% | +11.97% | [-0.68, +2.98] | 0.48 |
| `SINGLE_MR_EXP_C1` | Tek Motor: Mean-Rev EXP-C1 (Funding) | **+9.99%** | +9.22% | **1.84** | 0.84 | 5.49 | -1.71% | +4.32% | +4.08% | [-0.10, +3.78] | 0.73 |
| `PORT_2E_SWING_MR_BASE` | 2 Motor (Paralel 1+1): Swing + Mean-Rev Base | **+38.20%** | +29.19% | **2.18** | 1.99 | 4.10 | -8.71% | +21.75% | +19.70% | [+0.47, +4.02] | 0.83 |
| `PORT_2E_SWING_MR_C1` | 2 Motor (Paralel 1+1): Swing + Mean-Rev EXP-C1 | **+31.11%** | +26.40% | **2.19** | 1.75 | 6.07 | -4.80% | +12.64% | +11.21% | [+0.39, +3.76] | 0.86 |
| `PORT_3E_ALL_ORTHOGONAL` | 3 Motor (Paralel): Swing + Mean-Rev Base + E3_A_SQUEEZE_DONCHIAN_4H | **+78.64%** | +55.95% | **2.17** | 4.08 | 3.63 | -20.09% | +33.40% | +30.27% | [-0.30, +3.81] | 0.88 |
