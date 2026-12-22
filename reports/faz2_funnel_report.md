# FAZ 2 ? FILTRE HUNISI, EPIZOD, VETO KARSI-OLGUSU & SAAT TESTI
git_sha=edf270b7191a-dirty | strat:d64b7e9c7bd3483b|set:bcb0a696c6a86204|ast:9f37fee9f9c01a8c

============================================================================
## SON 1 YIL (market_data.db) (2025-11-30 -> 2026-12-06 | 35524 x 15m bar | 52.7s)
============================================================================

### 2.1 SignalEngine Filtre Hunisi (ETH + SOL | Shadow Tek Engel)
Kapi                     |    Ulasan |    Elenen | Eleme % | Tek Engel
--------------------------------------------------------------------
01_external_veto         |     70932 |         0 |   0.00% |         0
02_warmup_nan            |     70932 |         0 |   0.00% |         0
03_commodity_weekend     |     70932 |         0 |   0.00% |         0
04_high_volatility       |     70932 |      5953 |   8.39% |       131
05a_1h_trend_regime      |     64979 |     30070 |  46.28% |       109
05b_4h_trend_regime      |     34909 |     15878 |  45.48% |       532
06a_mtf_direction        |     19031 |      8475 |  44.53% |      8475
06b_full_alignment       |     10556 |      5762 |  54.59% |       536
06c_no_chase             |      4794 |       404 |   8.43% |       146
06d_macro_ema200         |      4390 |       943 |  21.48% |       297
07_cooldown              |      3447 |       698 |  20.25% |       543
08_min_score             |      2749 |       113 |   4.11% |         6
10_sr_clearance          |      2636 |      2356 |  89.38% |      2356
Toplam Bar: 70932 | Tum Kapilari Gecen (Actionable): 280

### 2.2 Ham Sinyal -> Kurulum Epizodu (<=4h) -> Coordinator -> Dolum
  Swing (ETH+SOL)   | Ham:  280 -> Epizod:   99 -> Coordinator Onay:   59 -> Dolum:   48
  MR EXP-C1 (3 coin)| Ham:   68 -> Epizod:   48 -> Coordinator Onay:   40 -> Dolum:   38
  Coordinator Ham Vetolari: {'MAX_PER_ASSET': 153, 'CORRELATED_GROUP_HEAT_CAP': 212, 'OPPOSITE_DIRECTION_CONFLICT': 19, 'PORTFOLIO_HEAT_CAP': 13, 'CRYPTO_CORRELATION_CAP': 2, 'STRATEGY_BUDGET_R': 2}

### 2.3 Veto Karsi-Olgusu (Shadow, Portfoy Limiti Olmadan | 1.0x Maliyet)
Veto Grubu                 | Dolan |   WR % |    Ort R |  Toplam R
----------------------------------------------------------------
CORR_HEAT_OR_SLOT_CAP      |    18 |  44.4% |  +0.001R |    +0.02R
MAX_PER_ASSET              |    26 |  34.6% |  -0.161R |    -4.17R
LIMIT_UNFILLED_OR_OTHER    |     4 |  75.0% |  +0.353R |    +1.41R

### 2.4 Slot Dolulugu (Kripto Defteri)
  Slot Dolu (heat>=1.5R veya open>=3) Zaman Orani : %1.32
  Slot Doluyken Gelen Epizod                      : 1 / 147 (%0.7)
  Slot Bosken Gelen Epizod                        : 146 / 147 (%99.3)

### 2.5 Saat Dilimi Permutasyon Testi (10,000 Tekrar | 6 UTC Blogu)
  00:00-03:59 UTC | Islem:   5 | Ort R: +0.573R
  04:00-07:59 UTC | Islem:  18 | Ort R: +0.357R
  08:00-11:59 UTC | Islem:  12 | Ort R: +0.438R
  12:00-15:59 UTC | Islem:  17 | Ort R: +0.642R
  16:00-19:59 UTC | Islem:  13 | Ort R: +0.309R
  20:00-23:59 UTC | Islem:  21 | Ort R: -0.236R
  20:00-23:59 UTC Ham p-degeri                    : 0.0136
  20:00-23:59 UTC Bonferroni (x6) p-degeri        : 0.0816
  6 Dilim En Kotu Blok FWER p-degeri              : 0.3866

============================================================================
## 7 YIL COK YILLI (market_data_multiyear.db) (2020-01-03 -> 2026-12-06 | 242756 x 15m bar | 326.5s)
============================================================================

### 2.1 SignalEngine Filtre Hunisi (ETH + SOL | Shadow Tek Engel)
Kapi                     |    Ulasan |    Elenen | Eleme % | Tek Engel
--------------------------------------------------------------------
01_external_veto         |    460805 |         0 |   0.00% |         0
02_warmup_nan            |    460805 |         0 |   0.00% |         0
03_commodity_weekend     |    460805 |         0 |   0.00% |         0
04_high_volatility       |    460805 |     34983 |   7.59% |       595
05a_1h_trend_regime      |    425822 |    193310 |  45.40% |       980
05b_4h_trend_regime      |    232512 |    103219 |  44.39% |      2592
06a_mtf_direction        |    129293 |     57969 |  44.84% |     57969
06b_full_alignment       |     71324 |     39447 |  55.31% |      6243
06c_no_chase             |     31877 |      3876 |  12.16% |      1483
06d_macro_ema200         |     28001 |      5097 |  18.20% |      1642
07_cooldown              |     22904 |      6340 |  27.68% |      5411
08_min_score             |     16564 |       742 |   4.48% |        33
10_sr_clearance          |     15822 |     13252 |  83.76% |     13252
Toplam Bar: 460805 | Tum Kapilari Gecen (Actionable): 2570

### 2.2 Ham Sinyal -> Kurulum Epizodu (<=4h) -> Coordinator -> Dolum
  Swing (ETH+SOL)   | Ham: 2570 -> Epizod:  767 -> Coordinator Onay:  586 -> Dolum:  442
  MR EXP-C1 (3 coin)| Ham:  500 -> Epizod:  323 -> Coordinator Onay:  274 -> Dolum:  262
  Coordinator Ham Vetolari: {'MAX_PER_ASSET': 1726, 'CORRELATED_GROUP_HEAT_CAP': 1849, 'OPPOSITE_DIRECTION_CONFLICT': 152, 'STRATEGY_BUDGET_R': 132, 'PORTFOLIO_HEAT_CAP': 344, 'CRYPTO_CORRELATION_CAP': 20}

### 2.3 Veto Karsi-Olgusu (Shadow, Portfoy Limiti Olmadan | 1.0x Maliyet)
Veto Grubu                 | Dolan |   WR % |    Ort R |  Toplam R
----------------------------------------------------------------
CORR_HEAT_OR_SLOT_CAP      |    76 |  53.9% |  +0.428R |   +32.50R
MAX_PER_ASSET              |   221 |  36.7% |  -0.042R |    -9.37R
LIMIT_UNFILLED_OR_OTHER    |    16 |  50.0% |  -0.015R |    -0.25R

### 2.4 Slot Dolulugu (Kripto Defteri)
  Slot Dolu (heat>=1.5R veya open>=3) Zaman Orani : %3.03
  Slot Doluyken Gelen Epizod                      : 66 / 1090 (%6.1)
  Slot Bosken Gelen Epizod                        : 1024 / 1090 (%93.9)

### 2.5 Saat Dilimi Permutasyon Testi (10,000 Tekrar | 6 UTC Blogu)
  00:00-03:59 UTC | Islem: 130 | Ort R: -0.004R
  04:00-07:59 UTC | Islem: 118 | Ort R: +0.073R
  08:00-11:59 UTC | Islem:  94 | Ort R: +0.063R
  12:00-15:59 UTC | Islem: 116 | Ort R: +0.055R
  16:00-19:59 UTC | Islem: 112 | Ort R: +0.156R
  20:00-23:59 UTC | Islem: 134 | Ort R: +0.171R
  20:00-23:59 UTC Ham p-degeri                    : 0.7913
  20:00-23:59 UTC Bonferroni (x6) p-degeri        : 1.0000
  6 Dilim En Kotu Blok FWER p-degeri              : 0.8767
