# P1 ? Portfolio Coordinator 2.0 (YAML Uyumu, 60g Korelasyon & 2R Heat)
- **Tarih (UTC):** 2026-12-14 18:34:49 UTC
- **De?i?tirilen Dosyalar:** `src/strategy/base.py`, `src/risk/portfolio_coordinator.py`, `src/execution/runner.py:L858`

## 1. Konfig?rasyon Tutarl?l??? ??z?m? (YAML vs Eski Default)
| Parametre | Eski `CoordinatorConfig()` Default | `settings.yaml -> risk` | Yeni `from_risk_settings()` (Canl? Runner) |
|---|---:|---:|---:|
| `max_open_positions` | 4 | 3 | **3** |
| `max_same_direction_crypto` | 2 | 1 | **1** |
| `max_portfolio_heat_r` | 3.0R | *(yok -> ara?t?rma s?n?r?)* | **2.0R** |
| `daily_loss_limit_r` | -3.0R | `-3.0% / 1.0%` | **-3.0R** |
| `config_source` / `warnings` | `default` | ? | `settings.yaml:risk` / `0 uyar?` |

## 2. Ger?ek 60 G?nl?k (`360 x 4h`) Kripto Rolling Korelasyon Analizi
| ?ift | Min | Medyan | Ortalama | Maks | Son 60g Korelasyon | `>= 0.70` S?re Oran? |
|---|---:|---:|---:|---:|---:|---:|
| `BTCUSDT / ETHUSDT` | 0.826 | 0.892 | 0.884 | 0.923 | **0.879** | **100.0%** |
| `BTCUSDT / SOLUSDT` | 0.769 | 0.851 | 0.845 | 0.886 | **0.871** | **100.0%** |
| `ETHUSDT / SOLUSDT` | 0.746 | 0.867 | 0.858 | 0.906 | **0.900** | **100.0%** |

- **G?ncel Cache Matrisi (`RollingCorrelationTracker`, 24s TTL):** `{('BTCUSDT', 'BTCUSDT'): 1.0, ('BTCUSDT', 'ETHUSDT'): 0.8792, ('BTCUSDT', 'SOLUSDT'): 0.8709, ('ETHUSDT', 'BTCUSDT'): 0.8792, ('ETHUSDT', 'ETHUSDT'): 1.0, ('ETHUSDT', 'SOLUSDT'): 0.8998, ('SOLUSDT', 'BTCUSDT'): 0.8709, ('SOLUSDT', 'ETHUSDT'): 0.8998, ('SOLUSDT', 'SOLUSDT'): 1.0}`
- **Kan?t:** BTC, ETH ve SOL 60 g?nl?k 4h getirilerde zaman?n b?y?k ?o?unlu?unda `>= 0.70` korelasyona sahiptir; bu y?zden ayn? y?nde birden fazla kripto pozisyonu ba??ms?z sermaye f?rsat? de?ildir.

## 3. Portf?y Heat (2R vs 3R) ve Korelasyon S?n?r? (1 vs 2) Ger?ek Veri Etkisi (`mean_rev_4h_v1`)
| Profil | A??klama | Tam ??lem (Eff.N) | Tam Getiri | Tam Sharpe | Tam MaxDD % | Calmar | OOS ??lem | OOS Getiri | OOS MaxDD % |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `COORD_V1_HEAT3R_CORR2` | Eski Default (Heat=3.0R, MaxOpen=3, SameDirCrypto=2) | 204 (117) | +14.81% | 1.14 | -9.03% | 1.54 | 41 | +14.40% | -3.92% |
| `COORD_V2_HEAT2R_CORR2` | Arastirma Heat=2.0R (MaxOpen=3, SameDirCrypto=2) | 204 (117) | +14.81% | 1.14 | -9.03% | 1.54 | 41 | +14.40% | -3.92% |
| `COORD_V2_YAML_HEAT2R_CORR1` | YAML Uyumlu (Heat=2.0R, MaxOpen=3, SameDirCrypto=1) | 134 (111) | +0.38% | 0.08 | -7.61% | 0.05 | 27 | +3.83% | -3.18% |
