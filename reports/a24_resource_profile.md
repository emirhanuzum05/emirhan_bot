# B?l?m 10 ? Samsung Galaxy A24 (Android/Termux) Kaynak & Bellek Profili
- **Tarih (UTC):** 2026-12-15 12:10:58 UTC
- **?l??m Ortam?:** `Windows 11 | Python 3.13.3` (Temsil? 5 semboll? i? y?k?: BTC, ETH, SOL, GOLD, BRENT ? 4 TF)
- **Hedef RAM B?t?esi:** `150.0 MB` Process RSS | **Durum:** **PASS (<= 150 MB)**

## 1. S?n?rs?z Tam Tarih?e vs A24 Pencere-S?n?rl? (400 Bar) Kar??la?t?rmas?
| Profil | Y?klenen Bar | Process RSS (MB) | `tracemalloc` Mevcut (MB) | `tracemalloc` Peak (MB) | Tek D?ng? CPU S?resi (ms) |
|---|---:|---:|---:|---:|---:|
| Ba?lang?? (Bo? Python + Import) | 0 | 82.2 | 0.0 | 0.0 | ? |
| Eski S?n?rs?z Tam Tarih?e (5?4 TF) | 221,234 | 109.1 | 13.9 | 24.8 | 3347.6 |
| **Yeni A24 Pencere-S?n?rl? (400 bar + 2 Strateji + 60g Korelasyon)** | **7,765** | **93.6** | **1.2** | **1.3** | **535.9** |
| `hub.clear() + gc.collect()` Sonras? | 0 | 93.6 | ? | ? | ? |

## 2. Uygulanan A24 Optimizasyon Kurallar?
- **S?f?r `scipy` / `sklearn`:** T?m istatistikler (`norm_ppf`, `DSR`, block-bootstrap, 60g rolling korelasyon) saf `numpy`/`math` ile yaz?ld?.
- **S?n?rl? `DataHub` ?nbelle?i (`src/data/data_hub.py`, `runner.py`):** Canl? d?ng?de `max_ohlcv_bars=400`, `max_funding_rows=400`, `max_deriv_rows=240` s?n?rlar? uygulan?r; her 15m tur sonunda `hub.clear()` ile bellek serbest b?rak?l?r.
- **G?nl?k Korelasyon Cache (`RollingCorrelationTracker`):** 60g 4h korelasyon matrisi 24 saatte 1 kez hesaplan?r (15m d?ng?s?nde tekrar edilmez).
- **DataHub Cache ?statistikleri:** `hits=6, misses=0, cached_series=20`.
- **Not:** Bu ?l??m geli?tirme makinesinde al?nm??t?r; Android Termux ?zerinde `python -m scripts.run_a24_resource_profile` ?al??t?r?larak cihaz-i?i RSS do?rudan do?rulanabilir.
