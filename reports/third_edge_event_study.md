# P2 ? ???nc? Strateji Event Study (`funding_oi_crowding_4h_v1` ? SHADOW)
- **Tarih (UTC):** 2026-12-14 18:39:26 UTC
- **Mod?l & Config:** `src/strategy/funding_oi_crowding_4h.py` | `config/strategy.yaml -> funding_oi_crowding_4h` (`enabled=False`, `mode=SHADOW`, `risk_r=0.35R`, `max_hold=24 x 4h`)
- **Canl? DataHub Smoke Kontrol?:** `{'BTCUSDT': 'NONE', 'ETHUSDT': 'NONE', 'SOLUSDT': 'NONE'}`
- **Kronolojik B?l?nme:** IS (`2025-10-30 -> 2026-09-16`) | **4 G?n Embargo** | **Kilitli %20 Holdout OOS** (`2026-09-20 -> 2026-12-06`)

## 1. Tarihsel Funding & Open Interest Veri Do?rulama (Uydurma Veri YOK)
| Sembol | 4h OHLCV Bar | Funding Kay?t | Funding Kapsam (G?n) | OI (1h) Kay?t | OI Kapsam (G?n) |
|---|---:|---:|---:|---:|---:|
| `BTCUSDT` | 2,450 | 1,140 | **379** | 524 | **21** |
| `ETHUSDT` | 2,452 | 1,140 | **379** | 524 | **21** |
| `SOLUSDT` | 2,445 | 1,136 | **378** | 524 | **21** |

> **ADALETL? VER? ?ERH?:** `derivatives_metrics` tablosunda yaln?zca **21 g?nl?k** ger?ek OI ge?mi?i mevcuttur (`2026-11-10 -> 2026-12-02`). Kural gere?i tam hipotez (`funding_oi_crowding_4h_v1`) backtest edilmi?/onaylanm?? olarak raporlanamaz; do?rudan **`INCONCLUSIVE`** i?aretlenmi?tir. Canl? SHADOW modda en az 90?120 g?n ger?ek OI verisi biriktikten sonra yeniden de?erlendirilecektir.

## 2. Event Study Sonu?lar? (Tam Hipotez vs 12.5 Ayl?k Funding-Only Te?his Alt-Hipotezi)
| Deney | Ham Sinyal | ??lem (Eff.N) | Net Getiri | Daily Sharpe | MaxDD % | PF | WR % | Avg R | %95 Boot Sharpe CI | DSR | Karar |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---|
| `P2_FULL_FUNDING_OI_4H` *(ger?ek 21g OI)* | 5 | 5 (3) | +1.38% | 1.10 | -0.38% | 4.85 | 80.0% | +0.788R | [-0.41, +1.89] | 0.81 | **INCONCLUSIVE** |
| `P2_DIAG_FUNDING_ONLY_4H` *(12.5 ay, OI hari?)* | 136 | 118 (82) | -2.85% | -0.63 | -5.22% | 0.86 | 45.8% | -0.068R | [-2.41, +1.08] | 0.12 | **NO-GO** |

## 3. Te?his Alt-Hipotezi (`P2_DIAG_FUNDING_ONLY_4H`) IS vs Kilitli OOS & Maliyet Stresi
| Dilim / Stres | ??lem (Eff.N) | Net Getiri | Avg R | PF | WR % | Daily Sharpe | MaxDD % |
|---|---:|---:|---:|---:|---:|---:|---:|
| IS (%80, 1.0x) | 78 (56) | -5.36% | -0.197R | 0.68 | 46.2% | -1.08 | -6.51% |
| Kilitli OOS (%20, 1.0x) | 38 (25) | -1.16% | -0.086R | 0.83 | 44.7% | -1.08 | -2.81% |
| Kilitli OOS (%20, 1.5x) | 38 (25) | -1.34% | -0.100R | 0.80 | 44.7% | -1.25 | -2.91% |
| Kilitli OOS (%20, 2.0x) | 38 (25) | -1.53% | -0.114R | 0.78 | 44.7% | -1.41 | -3.01% |

- **Alt-Hipotez Karar Gerek?esi:** OOS net beklenti (-0.086R) veya 1.5x stresi pozitif degil.
- **Tam Hipotez (`funding_oi_crowding_4h_v1`) Durumu:** **INCONCLUSIVE** ? yaln?zca SHADOW modda veri biriktirme a?amas?ndad?r; canl? paper sermayeye ba?lanmam??t?r.
