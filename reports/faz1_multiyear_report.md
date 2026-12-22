# FAZ 1.3-1.5 DONDURULMUS COK YILLI KANIT RAPORU (2020-01-03 -> 2026-12-06)
git_sha=edf270b7191a-dirty | strat:d64b7e9c7bd3483b|set:bcb0a696c6a86204|ast:9f37fee9f9c01a8c | sure=259.4s

## 1. MALIYET STRESI (DONDURULMUS UNI_P2 | 2020-2026)
Maliyet  | Islem |   WR % |   Ort R |    PF |  Getiri % | Sharpe |  MaxDD % | t-stat
--------------------------------------------------------------------------------------
1.0x     |   704 |  45.0% | +0.086R |  1.13 |   +72.22% |   0.67 |   20.56% |  +1.67
1.5x     |   704 |  45.0% | +0.068R |  1.10 |   +52.80% |   0.54 |   26.04% |  +1.32
2.0x     |   704 |  44.7% | +0.050R |  1.07 |   +35.57% |   0.40 |   31.95% |  +0.97

## 2. ISTATISTIKSEL GUVENILIRLIK (1.0x & 1.5x)
  Blok Bootstrap %95 CI (Ort R, 1.0x): [-0.0133R, +0.1870R] | t-stat=+1.67
  Blok Bootstrap %95 CI (Ort R, 1.5x): [-0.0315R, +0.1694R] | t-stat=+1.32
  Durust-N DSR (1.0x gunluk getiri)  : N=65 -> 0.2662 | N=135 -> 0.1867
  Aylik Kar Konsantrasyonu (Top 2 Ay): [('2026-11', 174.36913882790213), ('2021-08', 140.69100769038195)] -> Toplam Pay: 43.6% (Toplam Net: +722.17 USD)

## 3. TAKVIM YILI KIRILIMI (1.0x)
Yil    | Islem |   WR % |   Ort R |    PF |    Yil % |  MaxDD % |   Net USD
--------------------------------------------------------------------------
  2020 |    53 |  60.4% | +0.557R |  2.30 |  +34.32% |   -4.20% |   +322.79
  2021 |   111 |  45.0% | +0.154R |  1.26 |  +15.75% |  -10.41% |   +231.98
  2022 |   120 |  42.5% | -0.001R |  1.02 |   +1.39% |  -13.90% |    +21.56
  2023 |   126 |  43.7% | -0.011R |  0.94 |   -3.91% |  -14.07% |    -61.70
  2024 |    94 |  38.3% | -0.108R |  0.82 |  -10.06% |  -15.08% |   -152.43
  2025 |   117 |  39.3% | +0.029R |  1.06 |   +3.86% |   -9.81% |    +52.57
  2026 |    83 |  56.6% | +0.269R |  1.58 |  +21.73% |   -6.54% |   +307.40

## 4. YON (LONG/SHORT) & MAKRO REJIM (BTC 1d EMA200) KIRILIMI (1.0x)
Dilim              | Islem |   WR % |   Ort R |    PF |   Net USD
----------------------------------------------------------------
LONG               |   348 |  44.0% | +0.089R |  1.12 |   +341.47
SHORT              |   356 |  46.1% | +0.084R |  1.14 |   +380.70
BULL_MACRO (>EMA)  |   459 |  44.2% | +0.077R |  1.11 |   +392.13
BEAR_MACRO (<=EMA) |   245 |  46.5% | +0.104R |  1.18 |   +330.04

## 5. STRATEJI & SEMBOL AYRISTIRMASI (TESHIS | 1.0x)
Alt-Motor                  | Islem |   WR % |   Ort R |    PF |  Getiri % |  MaxDD %
----------------------------------------------------------------------------------
ONLY_SWING (ETH+SOL)       |   469 |  41.4% | +0.169R |  1.23 |  +107.98% |   19.41%
ONLY_SWING_ETH             |   250 |  40.8% | +0.131R |  1.17 |   +34.80% |   20.63%
ONLY_SWING_SOL             |   274 |  40.9% | +0.158R |  1.23 |   +48.99% |   17.80%
ONLY_MR_C1 (BTC+ETH+SOL)   |   279 |  52.7% | +0.026R |  1.05 |    +4.61% |   15.28%
ONLY_MR_BTC                |    77 |  59.7% | +0.150R |  1.37 |    +8.83% |    5.75%
ONLY_MR_ETH                |   104 |  51.9% | +0.026R |  1.05 |    +1.74% |    7.45%
ONLY_MR_SOL                |   109 |  47.7% | -0.081R |  0.84 |    -6.69% |   11.70%

## 6. ON-KAYITLI GECIS KRITERLERI (FAZ 1.5)
  [PASS] a) Toplam islem >= 300                           | Olculen: 704
  [FAIL] b) 1.5x maliyette AvgR>=+0.10R ve PF>=1.20       | Olculen: AvgR=+0.068R, PF=1.10
  [FAIL] c) Blok bootstrap %95 CI alt sinir (Ort R) > 0   | Olculen: CI_lo=-0.0133R
  [FAIL] d) En iyi 2 ayin payi <= %40                     | Olculen: 43.6%
  [PASS] e) LONG ve SHORT her birinde AvgR >= 0           | Olculen: LONG=+0.089R, SHORT=+0.084R
  [FAIL] f) Pozitif yil >= %60 ve yillik MaxDD >= -%15    | Olculen: PozYil=5/7 (71.4%), EnKotuDD=-15.08%

GENEL FAZ 1 KARARI: FAIL
