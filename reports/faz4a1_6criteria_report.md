# FAZ 4A-1 (SWING ETH+SOL + MR BTC-ONLY) ? 6 KRITER TEYIT RAPORU (2020-01-03 -> 2026-12-06)
git_sha=edf270b7191a-dirty | strat:37a32f582b7289dc|set:bcb0a696c6a86204|ast:9f37fee9f9c01a8c | sure=191.5s

## 1. MALIYET STRESI
Maliyet  | Islem |   WR % |   Ort R |    PF |  Getiri % | Sharpe |  MaxDD % | t-stat
--------------------------------------------------------------------------------------
1.0x     |   545 |  43.7% | +0.157R |  1.23 |  +115.97% |   0.93 |   19.45% |  +2.44
1.5x     |   545 |  43.7% | +0.136R |  1.19 |   +92.71% |   0.80 |   22.76% |  +2.10
2.0x     |   545 |  43.5% | +0.114R |  1.15 |   +71.94% |   0.67 |   26.30% |  +1.76

  Bootstrap %95 CI (1.0x): [+0.0408R, +0.2869R] | (1.5x): [+0.0188R, +0.2655R]
  Durust-N DSR (1.0x)    : N=70 -> 0.5137 | N=140 -> 0.4126
  Top 2 Ay Payi          : [('2026-11', 221.0227396572571), ('2026-01', 147.40748202556784)] -> 31.8% (Toplam Net: +1159.73 USD)

## 2. TAKVIM YILI KIRILIMI (1.0x)
Yil    | Islem |   WR % |   Ort R |    PF |    Yil % |  MaxDD % |   Net USD
--------------------------------------------------------------------------
  2020 |    43 |  58.1% | +0.603R |  2.28 |  +30.48% |   -4.93% |   +284.92
  2021 |    90 |  45.6% | +0.232R |  1.38 |  +19.84% |   -9.00% |   +278.76
  2022 |    81 |  44.4% | +0.115R |  1.19 |   +8.64% |  -10.19% |   +135.09
  2023 |   103 |  39.8% | +0.025R |  1.01 |   +0.71% |  -11.04% |    +12.11
  2024 |    78 |  30.8% | -0.213R |  0.71 |  -14.96% |  -19.19% |   -255.93
  2025 |    91 |  41.8% | +0.232R |  1.34 |  +20.73% |   -8.39% |   +301.66
  2026 |    59 |  55.9% | +0.377R |  1.77 |  +22.95% |   -6.02% |   +403.13

## 3. YON & MAKRO REJIM (1.0x)
  LONG         | Islem: 302 | WR:  44.0% | Ort R: +0.191R | PF: 1.26 | Net: +725.42 USD
  SHORT        | Islem: 243 | WR:  43.2% | Ort R: +0.114R | PF: 1.19 | Net: +434.31 USD
  BULL_MACRO   | Islem: 370 | WR:  43.0% | Ort R: +0.157R | PF: 1.21 | Net: +713.36 USD
  BEAR_MACRO   | Islem: 175 | WR:  45.1% | Ort R: +0.157R | PF: 1.28 | Net: +446.37 USD

## 4. FAZ 1.5 GECIS KRITERLERI (4A-1)
  [PASS] a) Toplam islem >= 300                           | Olculen: 545
  [FAIL] b) 1.5x maliyette AvgR>=+0.10R ve PF>=1.20       | Olculen: AvgR=+0.136R, PF=1.19
  [PASS] c) Blok bootstrap %95 CI alt sinir (Ort R) > 0   | Olculen: CI_lo=+0.0408R
  [PASS] d) En iyi 2 ayin payi <= %40                     | Olculen: 31.8%
  [PASS] e) LONG ve SHORT her birinde AvgR >= 0           | Olculen: LONG=+0.191R, SHORT=+0.114R
  [FAIL] f) Pozitif yil >= %60 ve yillik MaxDD >= -%15    | Olculen: PozYil=6/7 (85.7%), EnKotuDD=-19.19%

GENEL 4A-1 KARARI: FAIL
