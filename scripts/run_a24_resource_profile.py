from __future__ import annotations

import ctypes
import gc
import os
import platform
import time
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path

from src.data.data_hub import DataHub
from src.data.storage import MarketDataStorage
from src.risk.portfolio_coordinator import RollingCorrelationTracker
from src.strategy.base import StrategyContext
from src.strategy.funding_oi_crowding_4h import FundingOICrowding4hStrategy, FundingOICrowdingConfig
from src.strategy.mean_reversion_4h import CryptoMeanReversion4hStrategy

ROOT = Path.cwd()
DB_PATH = ROOT / "data/market_data.db"
REPORT_PATH = ROOT / "reports/a24_resource_profile.md"

SYMBOLS = [
    ("BTC", "BTCUSDT", "crypto"),
    ("ETH", "ETHUSDT", "crypto"),
    ("SOL", "SOLUSDT", "crypto"),
    ("GOLD", "XAUUSDT", "commodity"),
    ("BRENT", "BZUSDT", "commodity"),
]
TF_WINDOW_MS = {
    "15m": 400 * 15 * 60 * 1000,
    "1h": 400 * 60 * 60 * 1000,
    "4h": 400 * 4 * 3600 * 1000,
    "1d": 400 * 24 * 3600 * 1000,
}


def get_process_rss_mb() -> float:
    """Harici paket gerektirmeden (Windows/Linux/Android Termux) gercek Process RSS (MB) dondurur."""
    # Linux / Android Termux (/proc/self/status)
    proc_status = Path("/proc/self/status")
    if proc_status.exists():
        for line in proc_status.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("VmRSS:"):
                kb = float(line.split()[1])
                return kb / 1024.0
    # Windows (psapi.GetProcessMemoryInfo)
    if os.name == "nt":
        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]
        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        k32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
        psapi.GetProcessMemoryInfo.restype = ctypes.c_bool
        handle = k32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
            return float(pmc.WorkingSetSize) / (1024.0 * 1024.0)
    return -1.0


def main() -> None:
    storage = MarketDataStorage(db_path=DB_PATH)
    gc.collect()
    rss_start = get_process_rss_mb()

    # Senaryo A: Eski Sinirsiz Tam Tarihce Yukleme (5 sembol x 4 TF)
    tracemalloc.start()
    t0 = time.perf_counter()
    unbounded_frames = {}
    unbounded_rows = 0
    for _a, sym, _cls in SYMBOLS:
        for tf in ("15m", "1h", "4h", "1d"):
            df = storage.load_ohlcv(sym, tf)
            unbounded_frames[(sym, tf)] = df
            unbounded_rows += len(df)
    unbounded_cpu_ms = (time.perf_counter() - t0) * 1000.0
    ub_cur, ub_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    rss_unbounded = get_process_rss_mb()
    unbounded_frames.clear()
    gc.collect()

    # Senaryo B: Yeni A24 Pencere-Sinirli 5 Sembollu Tam Dongu (DataHub 400 bar + 2 strateji + 60g korelasyon cache)
    tracemalloc.start()
    t1 = time.perf_counter()
    hub = DataHub(storage=storage, max_ohlcv_bars=400, max_funding_rows=400, max_deriv_rows=240)
    mr = CryptoMeanReversion4hStrategy()
    crowd = FundingOICrowding4hStrategy(FundingOICrowdingConfig.from_yaml("config/strategy.yaml"))
    corr_tracker = RollingCorrelationTracker(lookback_bars_4h=360)

    # SQLite tarih sinirli okuma simulasyonu + DataHub strateji dongusu
    latest_4h_ms = int(storage.load_ohlcv("BTCUSDT", "4h")["close_time_ms"].max())
    bounded_rows = 0
    closes_4h = {}
    for asset, sym, acls in SYMBOLS:
        for tf, win_ms in TF_WINDOW_MS.items():
            df_w = storage.load_ohlcv(sym, tf, start_time_ms=latest_4h_ms - win_ms)
            hub.put_ohlcv(sym, tf, df_w)
            bounded_rows += len(df_w)
            if tf == "4h" and acls == "crypto" and not df_w.empty:
                closes_4h[sym] = df_w.set_index("open_time_ms")["close"].astype(float)

        ctx = StrategyContext(asset, sym, acls, latest_4h_ms, datetime.now(timezone.utc), "RANGING")
        _ = mr.evaluate(hub, ctx)
        _ = crowd.evaluate(hub, ctx)

    _ = corr_tracker.get_matrix(closes_4h, as_of_ms=latest_4h_ms)
    bounded_cpu_ms = (time.perf_counter() - t1) * 1000.0
    b_cur, b_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    rss_bounded = get_process_rss_mb()
    hub_stats = hub.stats()
    hub.clear()
    gc.collect()
    rss_after_clear = get_process_rss_mb()

    rss_limit = 150.0
    status = "PASS (<= 150 MB)" if (0 < rss_bounded <= rss_limit) else "WARNING (> 150 MB ? INCELENMELI)"

    md = [
        "# B?l?m 10 ? Samsung Galaxy A24 (Android/Termux) Kaynak & Bellek Profili",
        f"- **Tarih (UTC):** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"- **?l??m Ortam?:** `{platform.system()} {platform.release()} | Python {platform.python_version()}` (Temsil? 5 semboll? i? y?k?: BTC, ETH, SOL, GOLD, BRENT ? 4 TF)",
        f"- **Hedef RAM B?t?esi:** `150.0 MB` Process RSS | **Durum:** **{status}**\n",
        "## 1. S?n?rs?z Tam Tarih?e vs A24 Pencere-S?n?rl? (400 Bar) Kar??la?t?rmas?",
        "| Profil | Y?klenen Bar | Process RSS (MB) | `tracemalloc` Mevcut (MB) | `tracemalloc` Peak (MB) | Tek D?ng? CPU S?resi (ms) |",
        "|---|---:|---:|---:|---:|---:|",
        f"| Ba?lang?? (Bo? Python + Import) | 0 | {rss_start:.1f} | 0.0 | 0.0 | ? |",
        f"| Eski S?n?rs?z Tam Tarih?e (5?4 TF) | {unbounded_rows:,} | {rss_unbounded:.1f} | {ub_cur/(1024*1024):.1f} | {ub_peak/(1024*1024):.1f} | {unbounded_cpu_ms:.1f} |",
        f"| **Yeni A24 Pencere-S?n?rl? (400 bar + 2 Strateji + 60g Korelasyon)** | **{bounded_rows:,}** | **{rss_bounded:.1f}** | **{b_cur/(1024*1024):.1f}** | **{b_peak/(1024*1024):.1f}** | **{bounded_cpu_ms:.1f}** |",
        f"| `hub.clear() + gc.collect()` Sonras? | 0 | {rss_after_clear:.1f} | ? | ? | ? |\n",
        "## 2. Uygulanan A24 Optimizasyon Kurallar?",
        "- **S?f?r `scipy` / `sklearn`:** T?m istatistikler (`norm_ppf`, `DSR`, block-bootstrap, 60g rolling korelasyon) saf `numpy`/`math` ile yaz?ld?.",
        "- **S?n?rl? `DataHub` ?nbelle?i (`src/data/data_hub.py`, `runner.py`):** Canl? d?ng?de `max_ohlcv_bars=400`, `max_funding_rows=400`, `max_deriv_rows=240` s?n?rlar? uygulan?r; her 15m tur sonunda `hub.clear()` ile bellek serbest b?rak?l?r.",
        "- **G?nl?k Korelasyon Cache (`RollingCorrelationTracker`):** 60g 4h korelasyon matrisi 24 saatte 1 kez hesaplan?r (15m d?ng?s?nde tekrar edilmez).",
        f"- **DataHub Cache ?statistikleri:** `hits={hub_stats.cache_hits}, misses={hub_stats.cache_misses}, cached_series={hub_stats.cached_series}`.",
        "- **Not:** Bu ?l??m geli?tirme makinesinde al?nm??t?r; Android Termux ?zerinde `python -m scripts.run_a24_resource_profile` ?al??t?r?larak cihaz-i?i RSS do?rudan do?rulanabilir.",
    ]

    text = "\n".join(md) + "\n"
    REPORT_PATH.write_text(text, encoding="utf-8", newline="\n")
    print(text)
    print(f"[OK] Rapor kaydedildi: {REPORT_PATH}")


if __name__ == "__main__":
    main()
