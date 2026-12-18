# Quant Audit Baseline ? Adli Denetim Raporu (12 Soru)
- **Tarih (UTC):** 2026-12-14 18:05:36 UTC
- **Durum:** S?f?r ?retim kodu de?i?ikli?i, do?rudan repo ve `data/market_data.db` kan?tl? denetim.
- **G?venlik Teyidi:** `settings.yaml -> safety.require_stop_loss = True`, canl? emir g?nderen kod yok (`dry_run` / paper korunuyor).

## 12 Adli Sorunun Sat?r Numaral? Cevaplar?

| # | Denetim Sorusu | Durum | Kod Kan?t? & Bulgu |
|---|---|---|---|
| 1 | Mum kapanmadan sinyal ?retilme ihtimali var m?? | **G?VENL?** | `src/backtest/engine.py:L1924-1943` sinyali 15m `t` kapan???nda ?retir, y?r?tmeyi ADIM A'da (`L1615-1724`) `t+1` bar?na erteler. `DataHub.get_closed` yaln?zca `close_time_ms <= as_of_ms` d?nd?r?r. |
| 2 | MTF hizalamas?nda gelecek 1h/4h/1d mumu kullan?l?yor mu? | **G?VENL?** | `src/backtest/engine.py:L1927-1929` `get_latest_closed_row_pos(cache.close_1d/4h/1h, entry_close_ms)` kullan?r (`src\strategy\mtf.py:L24`). |
| 3 | Funding ve OI timestamp semanti?i & veri derinli?i g?venilir mi? | **KISM? / OI YETERS?Z** | `data/market_data.db`: `funding_rates` **12.5 ay** (1,140 kay?t/sembol, `2025-11-17 -> 2026-12-02`); `derivatives_metrics` (OI) **yaln?zca 22 g?n** (524 kay?t/sembol, `2026-11-10 -> 2026-12-02`). Hizalama kodu: `src\strategy\signal_engine.py:L768` (`backward_asof_detected=False`). OI tabanl? backtest **INCONCLUSIVE** say?lmak zorundad?r. |
| 4 | Maker emirler ger?ekten pasif dolum olarak m? modelleniyor? | **BULGU (2 KR?T?K)** | **(a)** `src/backtest/engine.py:L1679, L1691` ve `src/execution/paper_broker.py:L650, L652` limit dolumu i?in `b_low <= lim_px` / `b_high >= lim_px` (yaln?zca **dokunma**) kural?n? kesin dolum kabul ediyor; trade-through korumas? yok. **(b)** `scripts/run_backtest.py:L134-137`, `settings.yaml`'daki `entry_order_type: 'limit'` ayar?n? okumay?p `BacktestConfig` varsay?lan? olan `market` ile ko?uyor (`engine.py:L1079`). |
| 5 | Komisyon her fill i?in do?ru uygulan?yor mu? | **G?VENL?** | `src/backtest/engine.py:L1343, L1354` ve `src/execution/paper_broker.py:L791, L802` her dolumda `exec_exit * qty * fee_rate` kesiyor. |
| 6 | Stop market ??k??lar? taker maliyeti i?eriyor mu? | **G?VENL?** | `src/backtest/engine.py:L1774-1779` SL ??k???nda `is_limit_order=False` g?nderir ? `L1334-1340` `apply_slippage` + `taker_fee_rate` uygular. Ayn? mumda SL, TP'den ?nce kontrol edilir (`L1762-1794`). |
| 7 | K?smi TP i?lemleri maliyet muhasebesinde ayr? ele al?n?yor mu? | **G?VENL?** | `engine.py:L1317-1360` ve `paper_broker.py:L767-808` her k?smi kapamada `qty` bazl? ayr? komisyon/slippage/a??rl?kl? ??k?? fiyat? tutar. |
| 8 | A??k pozisyonlar?n unrealized PnL'i equity curve'e giriyor mu? | **KISM? BULGU** | `swing_v1` (`engine.py:L1896-1911`) her 15m barda mark-to-market `realized + unrealized` yazar (**G?VENL?**). Ancak `scripts/backtest_mean_rev_4h_equity.py` sadece i?lem kapan???nda equity g?ncelliyor; P1'de g?nl?k mark-to-market equity zorunlu olacak. |
| 9 | OOS ayr?m? kronolojik mi? | **G?VENL? (EKS?K)** | `src/backtest/walk_forward.py:L474-485` kronolojik kayan 2 IS + 1 OOS blok kullan?r; fakat kilitli son %20 holdout katman? yoktur. |
| 10 | E?itim ve test s?n?r?nda pozisyon ta??ma s?z?nt?s? engelleniyor mu? | **BULGU (KR?T?K)** | `src/backtest/walk_forward.py:L476-477`: `is_end_idx` hemen arkas?ndan `oos_start_idx` gelir (**Purge = 0 bar, Embargo = 0 g?n**). |
| 11 | PortfolioCoordinator ayarlar? YAML ?zerinden y?kleniyor mu? | **BULGU (KR?T?K)** | HAYIR. `src/execution/runner.py:L858` `PortfolioCoordinator()` parametresiz ba?lat?l?yor. `settings.yaml` (`max_open_positions=3`, `max_same_direction_correlated=1`) yerine sessizce default (`4` ve `2`) uygulan?yor. |
| 12 | A24 ?zerinde DataFrame ve cache kullan?m? RAM s?n?r?n? a??yor mu? | **?ZLEME GEREKL?** | 5 sembol ? 4 TF tam tarih?e (`221,234` bar) tek ba??na `tracemalloc` 23.5 MB (peak 34.4 MB). `runner.py` `load_ohlcv` limit kullan?m?: `False`. P1/A24 a?amas?nda pencere s?n?rl? sorgu + ger?ek Process RSS profillemesi yap?lacak. |

## Benchmark Yeniden Do?rulama ?zeti
- **`swing_v1` (`run_backtest.py` ? Market mod):** `$1,000 -> $1,016.89` (`+%1.69`, 117 i?lem, WR `%44.44`, PF `1.02`, MaxDD `-%12.89`, Komisyon `-$75.98`, Slippage `-$42.92`, BTC `-$35.18`, BRENT `-$29.16`). **Not:** Canl? `settings.yaml` ayar? `limit` iken backtest `market` ko?mu?tur.
- **`mean_rev_4h_v1` (`crypto_v1` ? 4h RANGING):** `$1,000 -> $1,138.03` (`+%13.80`, 213 i?lem, WR `%54.5`, PF `1.20`, `+17.98R`, MaxDD `-%7.35`, BTC `+$27.18`, ETH `+$44.44`, SOL `+$66.40`).
