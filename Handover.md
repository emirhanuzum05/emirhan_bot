# QuantSignalBot — Teknik Devir Teslim Dokümanı (Handover.md)

**Tarih:** 5 Aralık 2026  
**Proje Dizini:** `C:\Users\Emirhan\Desktop\emirhan_bot`  
**Çalışma Ortamı:** Windows PowerShell, Python 3.13.3 (`venv`), pytest 8.4.2, SQLite (`WAL` modu)  
**Test Durumu:** **`122 / 122` birim ve entegrasyon testi yeşil (`pytest`)**  
**Aktif Üretim Mimarisi:** **`B2b` (`H1b` + `GOLD` Maliyet Kalkanı `1.20% / 2.10x` | 5 Varlık | Pullback Limit Maker | `1d EMA200` | `TP2 → TP1` Kâr Kilidi)**

---

## Yeni Yapay Zekâ ve Cline İçin Çalışma Protokolü

Bu projede **Quantitative Researcher, Senior Algorithmic Trading Engineer, Systematic Trader ve Risk Manager** disipliniyle hareket et:

- **Kanıtsız Değişiklik Yasak:** Her fikir `hipotez → kod → ablasyon + Walk-Forward OOS + Monte Carlo + Maliyet/Slippage Stres Testi → kabul/ret` döngüsünden geçer. Kanıtlanmayan hiçbir parametre üretim `config/` dosyalarına yazılmaz.
- **Kabul Çıtası:** OOS `PF >= 1.25`, `1.5x Fee + 6 bps Slippage` stres testinde net pozitif, Monte Carlo `P(Net > 0) >= %85` ve `P(DD >= %20) < %5`.
- **Sıfır Manipülasyon:** Look-ahead bias, data leakage, same-candle execution hilesi, `short-only` hilesi ve overfitting kesinlikle yasaktır. Tüm iç zaman damgaları UTC milisaniyedir (`Europe/Istanbul` yalnızca gösterim).
- **14 Performans Metriği ile Değerlendir:** `Net Profit`, `Profit Factor`, `Sharpe`, `Sortino`, `Max Drawdown`, `Recovery Factor`, `Win Rate`, `Payoff`, `Expectancy (R)`, `Total Trades`, `Total Fees`, `Fee/Gross`, `Cost/Gross` oranları ile `LONG/SHORT` ve `Varlık` kırılımlarını birlikte incele.
- **Test ve Güvenlik Kilidi:** Mevcut `122` test asla silinmez veya gevşetilmez. Her yeni mekanizma kendi birim testiyle eklenir ve her adımda `pytest` koşulur. Çift `DRY_RUN` kilidine (`settings.yaml` + `.env`) ve `KILL_SWITCH` korumasına dokunulmaz.
- **Modüler Evrim İlkesi (Refactor Yasağı):** Mevcut çalışan `B2b` çekirdeği bozulmadan, yeni strateji ve güvenlik katmanları hafif ortak arayüzlerle üzerine inşa edilir. Sıfırdan klasör taşıması veya aşırı mühendislik (over-engineering) yasaktır.

---

## 1. Projenin Amacı ve Kilitli Üretim Mimarisi (`B2b`)

**Amaç:** Binance USD-M Futures üzerindeki 5 varlıkta (**`BTC`, `ETH`, `SOL`, `GOLD`, `BRENT`**) komisyon, slippage ve 8 saatlik UTC funding sonrası pozitif beklenti (`expectancy`) üreten, sermayeyi koruyan, 7/24 paper trading ve Telegram yönetimiyle çalışan, sürdürülebilir ve `live-ready` bir algoritmik trading platformu geliştirmek.

### Çekirdek Veri ve Karar Akışı

1. **Veri Katmanı (UTC Standartlı, Sıfır Look-Ahead):**
   - `1d`, `4h`, `1h` ve `15m` mumları yalnızca kesin kapanmış (`close_time_ms <= entry_close_time_ms`) barlar üzerinden hizalanır (`mtf.get_latest_closed_row_pos`).
   - `structure.py` pivot tespitinde sağ onay gecikmesi (`t = p + swing_right`) uygulanır; backtest ve canlı birebir aynı bilgiyi görür.

2. **Sinyal Motoru (`SignalEngine` — Kilitli `B2b` Kuralları):**
   - **Sert Kapılar:** Dış haber/Gemini vetosu → İndikatör ısınma kontrolü → Emtia hafta sonu kalkanı (`GOLD/BRENT` Cuma 20:00 – Pazar 22:00 UTC) → Yüksek volatilite şoku vetosu → `1h` ve `4h` trend rejimi zorunluluğu (`require_1h_trend_regime: true`, `require_4h_trend_regime: true`) → Tam 4 zaman dilimi uyumu (`require_full_alignment: true`, `allow_counter_trend: false`) → Tepeden/dipten kovalama engeli (`No-Chase`: `max_ema20_stretch_atr_1h: 1.25`, `LONG RSI <= 70`, `SHORT RSI >= 30`) → Simetrik Makro `1d EMA200` kalkanı (`macro_ema200_filter: "1d"`) → Aynı yön `60 dk` cooldown.
   - **Puanlama:** 5 kategorili ağırlıklı skor (`scoring_mode: "classic"`): `trend (0.30)`, `momentum (0.20)`, `structure (0.20)`, `volume_derivatives (0.15)`, `volatility (0.15)`. Eşik `70.0` (`BRENT 72.0`), güçlü eşik `80.0`.
   - **Seviye Geometrisi:** `1h ATR` + onaylı `15m swing` hibrit stop (`sl_atr_mult: 1.70`, `min_sl_atr_mult: 1.15`, `max_sl_atr_mult: 2.80`, `min_stop_pct: 0.75`; `BRENT`: `sl_atr_mult_override: 2.0`, `min_score_override: 72`; **`GOLD` (`B2b` kilitli):** `min_stop_pct_override: 1.20`, `sl_atr_mult_override: 2.10`), S/R kâr alanı kontrolü (`min_sr_clearance_rr: 0.85`).

3. **Yürütme ve Çıkış Mimarisi (Backtest ↔ Canlı `PaperBroker` Senkronize):**
   - **Giriş:** `entry_order_type: "limit"` (`0.35x 15m ATR` pullback kenarı, `4` bar / `60 dk` geçerli). Gerçek geri çekilmede Maker (`%0.02`, `0` slippage); boşluklu açılışta muhafazakâr Taker (`%0.05` + `3 bps` slippage). Dolum mumunda SL kontrol edilir, TP sayılmaz (`entered_via_limit`). Canlıda `paper_pending_limits` SQLite tablosunda restart'a dayanıklı saklanır.
   - **Çıkış ve Kâr Koruma:** Aynı mumda SL+TP çakışırsa daima SL kazanır. Kademeli Maker TP: `TP1 = 1.60R (%40 → BE)`, `TP2 = 2.60R (%30 → SL=TP1 PROFIT_LOCK_STOP)`, `TP3 = 3.80R (%30)`. Maksimum taşıma `192` bar (`48s` → `TIME_EXIT`).

4. **Risk Yönetimi ve Güvenlik (`RiskManager` — 12 Kapı):**
   - Çift kilitli `DRY_RUN` (`settings.yaml` + `.env`) + `data/KILL_SWITCH` + Telegram `/kill`.
   - İşlem başı `%1.0` risk, günlük maks `-%3.0` kayıp, maks `3` açık pozisyon, tek pozisyon maks `%33` izole teminat, `BTC/ETH/SOL` aynı yön korelasyon kilidi (`max_same_direction_correlated: 1`), min `1.5` R:R, likidasyon güvenliği (`2.0x` stop + `%2.0`), borsa `step_size / min_qty / min_notional`, `±30 dk` FOMC/CPI/NFP/EIA/OPEC haber kilidi.

### 5 Varlık Veritabanı Kapsamı (`data/market_data.db`)

| Varlık | Sembol | Sınıf | Max Kaldıraç | 15m Veri Aralığı (UTC) | 1Y Buy-and-Hold | Üretim Override |
| --- | --- | --- | :---: | --- | --- | --- |
| **BTC** | `BTCUSDT` | crypto | 5x | `2025-11-30 → 2026-12-03` | `%-42.6` (DD `%47.4`) | Varsayılan |
| **ETH** | `ETHUSDT` | crypto | 5x | `2025-11-30 → 2026-12-03` | `%-47.1` (DD `%56.7`) | Varsayılan |
| **SOL** | `SOLUSDT` | crypto | 3x | `2025-12-01 → 2026-12-03` | `%-47.0` (DD `%59.1`) | Varsayılan |
| **GOLD** | `XAUUSDT` | commodity | 5x | `2025-12-13 → 2026-12-03` | `%-12.6` (DD `%38.5`) | **`min_stop_pct: 1.20`, `sl_atr_mult: 2.10` (`B2b`)** |
| **BRENT** | `BZUSDT` | commodity | 3x | `2026-04-03 → 2026-12-03` | `%-14.9` (DD `%38.7`) | `min_score: 72`, `sl_atr_mult: 2.0` |

---

## 2. Klasör ve Dosya Yapısı (Özet)

```text
emirhan_bot/
├── config/
│   ├── settings.yaml             # App, DRY_RUN, risk, news, telegram, paper_trading, monitoring, safety
│   ├── assets.yaml               # 5 varlık profili (B2b GOLD 1.20% / 2.10x kilitli)
│   └── strategy.yaml             # classic skor, FULL_ALIGN, 4h/1h trend, 1d EMA200, No-Chase, Limit Maker, TP1/2/3
├── src/
│   ├── core/                     # config.py (Pydantic v2), exceptions.py, logger.py, time_utils.py
│   ├── data/                     # binance_client.py, quality.py, storage.py
│   ├── indicators/               # _math.py, pipeline.py, structure.py
│   ├── strategy/                 # models.py, mtf.py, regime.py, scoring.py, signal_engine.py, scalp_engine.py (pasif)
│   ├── risk/                     # manager.py, models.py, position_sizing.py, leverage.py, limits.py, correlation.py, news_lock.py
│   ├── backtest/                 # costs.py, engine.py, metrics.py, report.py, walk_forward.py, validation.py
│   ├── execution/                # store.py, paper_broker.py, runner.py, market_sync.py, binance_executor.py
│   ├── news/                     # cache.py, calendar.py, news_fetcher.py, sentiment_gemini.py, models.py
│   ├── monitoring/               # watchdog.py
│   └── telegram/                 # client.py, commands.py, formatter.py, store.py
├── scripts/
│   ├── fetch_historical_1y.py    # 1Y OHLCV + funding indirici
│   ├── run_backtest.py           # Standart backtest + WF + CSV/PNG
│   ├── run_validation_lab.py     # B&H + 14 metrik + TVT + WF + MC + 4 Stres (--asset-override destekli)
│   ├── run_phase_b_ablation.py   # Faz B ablasyon yarışçısı
│   └── run_phase_b2_lab.py       # 3x3 duyarlılık haritası + B2 ablasyonu
├── data/
│   ├── market_data.db            # 5 varlık 1Y OHLCV + funding SQLite
│   ├── paper_trading.db          # Canlı paper hesap, açık pozisyonlar, bekleyen limitler, kapalı işlemler
│   └── reports/                  # validation_fazB2_b2b_5assets.json ve diğer raporlar
└── tests/                        # 22 test dosyasında 122 yeşil birim/entegrasyon testi
```

---

## 3. Çözülen Hatalar, Doğrulanmış Performans Evrimi ve Reddedilenler

### A) Çözülen Kritik Hatalar
1. `walk_forward.py`: OOS `oos_cfg` klonlanırken düşen Limit Maker ve `TP2 → TP1` parametreleri `replace()` ile düzeltildi + regresyon testi eklendi.
2. `costs.py`: Emtialarda yapay SHORT avantajı üreten varsayılan funding `0.0` (nötr) yapıldı.
3. `fetch_historical_1y.py`: Funding `mark_price` `AttributeError` ve sonsuz döngü bug'ı giderildi.
4. `engine.py` / `paper_broker.py` / `store.py` / `runner.py`: Stop etiketleme hatası çözüldü; canlı `PaperBroker` + `Runner` tamamen Limit Maker + `PROFIT_LOCK_STOP` yapısına eşitlendi.
5. `scripts/run_validation_lab.py`: `config/assets.yaml` dosyasını kirletmeden geçici varlık profili denemesi yapan `--asset-override` eklendi (`test_parse_asset_overrides_updates_target_profiles_without_side_effects`).

### B) Doğrulanmış Performans Evrimi ($1.000 Başlangıç, 1 Yıl)

| Aşama / Konfigürasyon | Varlık | N | WR | PF | RF | Sharpe | Net Kâr | Max DD | Cost/Gross | WF OOS PF | MC `P(>0)` | Durum |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | --- |
| Faz A: Market Baz | 3V | 113 | `%41.6` | `0.97` | `-0.13` | `-0.10` | `-$22.64` | `%16.3` | `%119.9` | `1.01` | `%43.6` | Ret |
| Faz A: Limit Baz (`H0`) | 3V | 106 | `%40.6` | `1.14` | `0.58` | `0.66` | `+$94.18` | `%15.1` | `%48.9` | `1.27` | `%71.2` | Limit kanıtlandı |
| Faz B: `H1b` (`1d EMA200`) | 5V | 119 | `%43.7` | `1.28` | `1.58` | `1.22` | `+$212.59` | `%11.5` | `%32.0` | `1.28` | `%89.2` | Önceki kilit |
| **Faz B2: `B2b` (`H1b + GOLD 1.20%/2.10x`)** | **5V** | **110** | **`%45.5`** | **`1.36`** | **`1.75`** | **`1.42`** | **`+$238.36`** | **`%12.28`** | **`%25.2`** | **`1.39`** | **`%91.9`** | **ÜRETİMDE KİLİTLİ** |

- **Kilitli `B2b` Tam Kanıt Özeti (`data/reports/validation_fazB2_b2b_5assets.json`):**
  - **Referans:** `$1.000 → $1.238,36` (`+%23.84`), Sortino `2.73`, Payoff `1.63`, Expectancy `+$2.17 (+0.206R)`, Brüt `+$318.62`, Fee `-$58.76`, Slip `-$20.85`, Fund `-$0.66`, `Fee/Gross %18.4`, `Cost/Gross %25.2`.
  - **Yön:** `LONG` `25` işlem (`%48.0` WR, `PF 1.53`, `+$74.47`, `+0.28R`) | `SHORT` `85` işlem (`%44.7` WR, `PF 1.31`, `+$163.89`, `+0.19R`).
  - **Varlık Kırılımı:** `ETH +$146.63 (PF 2.88, N=18)`, `GOLD +$40.87 (PF 1.32, N=21)`, `BRENT +$31.23 (PF 1.23, N=22)`, `SOL +$28.33 (PF 1.19, N=25)`, **`BTC -$8.70 (PF 0.95, N=24)`**.
  - **Kronolojik TVT (3/3 Pozitif):** Train `+$36.73 (PF 1.15, DD %12.3)` | Val `+$47.80 (PF 1.23, DD %7.4)` | **Holdout/Test `+$149.80 (PF 1.76, DD %4.7, RF 3.06)`**.
  - **Walk-Forward 3 Katman OOS:** Katman 1 `PF 1.41 (+$67.19)` | Katman 2 `PF 0.99 (-$1.16)` | Katman 3 `PF 1.74 (+$124.95)` → **Birleşik OOS: `N=83`, `WR %44.6`, `PF 1.39`, `+0.220R`, `Net +$190.98`, `DD %10.91`**.
  - **Monte Carlo (1000):** `P(Net > 0) = %91.9`, `P(DD >= %20) = %0.1`, `P(DD >= %30) = %0.0`, Shuffle Medyan DD `%9.0` (`P95 %14.5`, `P99 %17.7`).
  - **Maliyet/Slippage Stres Testi:**
    - `1.0x Fee, 6 bps`: `+$215.55 (PF 1.32, DD %12.7)`
    - **`1.5x Fee, 6 bps` (Kabul eşiği): `+$185.32 (PF 1.27, DD %13.1)`**
    - **`2.0x Fee, 10 bps` (Ağır stres): `+$122.54 (PF 1.17, DD %14.1)`**

### C) Kanıtla / Mimari Disiplinle Reddedilenler (Bir Daha Önerme / Açma)
- `Market` giriş (`Cost/Gross %119.9`), `H1a` (`4h EMA200`), `H2` (TP1 sonrası 48s zaman çıkışını kaldırma + `%0.10` BE tamponu), `H5` (`2.5x 1h ATR` Trailing Stop), `B2a` (`scoring_mode: "pullback_calibrated"`), `Scalp / Mean Reversion` (`Brain #2`, `enabled: false`).
- **Aşırı Mühendislik ve Erken ML:** Mevcut çalışan `B2b` mimarisini bozup sıfırdan klasör refactor'ü yapmak, `Event Bus`, `MT5` adaptörü, `PostgreSQL`, `Parquet`, 110 işlemlik 1 yıllık veride `XGBoost / Random Forest / HMM` eğitmek ve küçük örneklemli canlı dinamik `EV` filtresi eklemek.

---

## 4. Güncel Yol Haritası (Adım 1 Tamamlandı → Sırada Adım 2)

> **Not — Kaliteli İşlem Sayısını Artırma Stratejisi:** Mevcut `B2b` Trend motoru yılda `110` işlem üretir. Filtreleri gevşeterek (`min_score` düşürme, No-Chase/EMA200 açma) işlem şişirmek **yasaktır**. İşlem frekansı yalnızca: (a) Adım 2'deki korelasyon slot optimizasyonu, (b) Adım 3'teki tamamlayıcı **Volatility Squeeze Breakout (Brain #3)** motoru ve (c) çekirdek oturduktan sonra yeni likit varlıkların OOS doğrulaması ile artırılır.

1. **Adım 2 (AKTİF SIRADAKİ) — `BTC` (`-$8.70`) Röntgeni, Korelasyon Slot Rekabeti ve İzole Türev Testi:**
   - `BTC` (`PF 0.95`, 24 işlem, brüt `+$12.09`, maliyet `-$20.64`) işlemlerinin stop yüzdesi, maliyet/brüt oranı, çıkış nedeni ve `LONG/SHORT` dağılımının tam röntgenini çıkar.
   - `BTC/ETH/SOL` aynı yön korelasyon kilidinde (`max=1`) hangi varlığın hangi sinyali blokladığını ölç. İki hipotezi bağımsız OOS + stres testinden geçir:
     1. **Arbitration (Önceliklendirme):** Aynı 15m barında birden fazla korele sinyal geldiğinde en yüksek skor / en temiz R:R'lı adaya öncelik verilmesi.
     2. **Bölünmüş Risk (`%0.5 + %0.5` ile `max=2`):** Toplam korele yön riskini `%1.0` sabit tutarak 2. korele fırsata kontrollü izin verilmesi (yalnızca OOS `PF`, `MaxDD` ve Monte Carlo iyileşirse kabul).
   - `scoring.py` `classic` moduna dokunmadan yalnızca 30 günlük `OI / L-S` türev veri kaymasının normalizasyonunu (backtest ↔ canlı eşitliği) tek değişkenli izole testle doğrula. *(Not: Tam `Brain #4 — Derivatives Engine` en az 6–12 ay veri biriktikten sonra değerlendirilir.)*

2. **Adım 3 — Faz E (Risk Kalkanı) & Faz D (`Brain #3: Volatility Squeeze Breakout` + Attribution):**
   - `RiskManager` içine **Drawdown Kalkanı** (ör. `%10` çekilmede işlem riskini yarıya indirme) ve strateji bazlı `signal.risk_per_trade_pct` desteğini ekleyip ablasyonla ölç.
   - Mevcut `SignalEngine`'i bozmadan hafif bir **`BaseStrategy` kontratı** ve **strateji bazlı performans karnesi (Attribution: Strategy Level vs. Portfolio Level)** ekle.
   - `regime.py`'deki hazır `is_squeeze` bayrağını kullanan tamamlayıcı **`breakout_engine.py` (Volatility Squeeze Breakout)** motorunu bağımsız WF OOS + Monte Carlo + stres testinden geçir; yalnızca portföy `Sharpe`, `Recovery Factor` ve net getiriyi gerçekten artırırsa ve işlem kalitesini bozmazsa entegre et.
   - Telegram `/durum` ve `/pozisyonlar` komutlarına `PaperTradingStore.get_pending_limits()` görünürlüğünü ekle.

3. **Adım 4 — Live-Ready Güvenlik Kalkanı, Gölge Parite ve Salt-Okunur Dashboard:**
   - **Karar Denetim İzi (`decision_log`):** SQLite'a yalnızca açılan işlemleri değil, reddedilen sinyalleri, rejim/skor özetini ve hangi risk/filtre kapısından döndüğünü kaydeden tablo ekle.
   - **7 Maddelik Fail-Closed Veri & Bağlantı Koruması:** Eksik/tekrarlı mum, OHLC tutarlılığı, zaman damgası hizalaması, gecikmiş veri (stale data), hatalı fiyat sıçraması, anormal spread reddi, benzersiz `client_order_id` ve restart sonrası broker/pozisyon uzlaştırmasını (reconciliation) sertleştir.
   - **Gölge Parite Testi (`tests/test_engine_paper_parity.py`):** Aynı deterministik 15m mum akışında `BacktestEngine` ↔ canlı `PaperBroker` birebir işlem, dolum tipi, çıkış etiketi ve PnL eşitliğini (mid-trade restart dahil) kalıcı test kilidine bağla.
   - **Salt-Okunur Streamlit Dashboard:** Tüm stratejiler ve güvenlik kalkanı kilitlendikten sonra SQLite'tan canlı pozisyonları, bekleyen limitleri, beyin bazlı performansı ve `decision_log` akışını okuyan hafif izleme paneli kur.

---

## Hızlı Başlangıç Komutları (PowerShell)

```powershell
& C:/Users/Emirhan/Desktop/emirhan_bot/venv/Scripts/Activate.ps1
.\venv\Scripts\python.exe -m pytest
.\venv\Scripts\python.exe -m scripts.run_validation_lab --equity 1000 --order-type limit --ema200 1d --all-assets --tag kontrol_b2b
```