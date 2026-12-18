from __future__ import annotations

import os
import re
import sqlite3
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path.cwd()
REPORTS_DIR = ROOT / "reports"
REPORTS_DIR.mkdir(parents=True, exist_ok=True)
OUT_MD = REPORTS_DIR / "quant_audit_baseline.md"
DB_PATH = ROOT / "data/market_data.db"

TARGET_FILES = [
    "src/backtest/engine.py",
    "src/backtest/costs.py",
    "src/backtest/metrics.py",
    "src/backtest/validation.py",
    "src/backtest/walk_forward.py",
    "src/data/data_hub.py",
    "src/data/storage.py",
    "src/data/data_quality.py",
    "src/risk/portfolio_coordinator.py",
    "src/risk/position_sizing.py",
    "src/strategy/base.py",
    "src/strategy/mean_reversion_4h.py",
    "src/strategy/regime_hysteresis.py",
    "src/execution/paper_broker.py",
    "src/execution/runner.py",
    "config/assets.yaml",
    "config/settings.yaml",
    "config/strategy.yaml",
]


def _grep_lines(rel_path: str, pattern: str, max_hits: int = 12) -> list[str]:
    p = ROOT / rel_path
    if not p.exists():
        return [f"  [YOK] {rel_path}"]
    rx = re.compile(pattern, re.IGNORECASE)
    hits: list[str] = []
    for idx, line in enumerate(p.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if rx.search(s):
            hits.append(f"  L{idx}: {s[:140]}")
            if len(hits) >= max_hits:
                break
    return hits or ["  (eslesme yok)"]


def run_audit() -> None:
    out: list[str] = [
        "# Quant Audit Baseline (Adli Denetim Raporu - Ham Tarama)",
        f"- Tarih (UTC): {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        "- Kapsam: Sifir kod degisikligi, dogrudan repo + SQLite gercek veri denetimi.\n",
    ]

    # 1. Dosya envanteri
    out.append("## 1. Hedef Dosya Envanteri")
    for rel in TARGET_FILES:
        p = ROOT / rel
        if p.exists():
            n = len(p.read_text(encoding="utf-8-sig", errors="replace").splitlines())
            out.append(f"- [OK] `{rel}` ({n} satir)")
        else:
            out.append(f"- [YOK] `{rel}`")
    strat_files = sorted(p.name for p in (ROOT / "src/strategy").glob("*.py")) if (ROOT / "src/strategy").exists() else []
    out.append(f"- `src/strategy/*.py`: `{', '.join(strat_files)}`\n")

    # 2. SQLite tablo, OHLCV, Funding ve OI derinligi
    out.append("## 2. SQLite Veri Derinligi (OHLCV, Funding, OI)")
    if DB_PATH.exists():
        con = sqlite3.connect(str(DB_PATH))
        cur = con.cursor()
        tables = [r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        out.append(f"- Tablolar: `{', '.join(tables)}`")
        for tbl in tables:
            cols = [r[1] for r in cur.execute(f"PRAGMA table_info({tbl})").fetchall()]
            cnt = cur.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            out.append(f"- `{tbl}`: **{cnt:,} satir** | Kolonlar: `{', '.join(cols)}`")
            ts_col = next(
                (c for c in ("open_time_ms", "timestamp_ms", "funding_time_ms", "ts_ms", "time_ms") if c in cols),
                None,
            )
            if "symbol" in cols and ts_col and "timeframe" in cols:
                rows = cur.execute(
                    f"SELECT symbol, timeframe, COUNT(*), MIN({ts_col}), MAX({ts_col}) "
                    f"FROM {tbl} GROUP BY symbol, timeframe ORDER BY symbol, timeframe"
                ).fetchall()
                for sym, tf, c, mn, mx in rows:
                    if tf in ("15m", "1h", "4h", "1d"):
                        d1 = datetime.fromtimestamp(mn / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if mn else "-"
                        d2 = datetime.fromtimestamp(mx / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if mx else "-"
                        out.append(f"  - `{sym}` `{tf}`: {c:,} bar ({d1} -> {d2})")
            elif "symbol" in cols and ts_col:
                rows = cur.execute(
                    f"SELECT symbol, COUNT(*), MIN({ts_col}), MAX({ts_col}) "
                    f"FROM {tbl} GROUP BY symbol ORDER BY symbol"
                ).fetchall()
                for sym, c, mn, mx in rows:
                    d1 = datetime.fromtimestamp(mn / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if mn else "-"
                    d2 = datetime.fromtimestamp(mx / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if mx else "-"
                    out.append(f"  - `{sym}`: {c:,} kayit ({d1} -> {d2})")
        con.close()
    else:
        out.append("- [YOK] `data/market_data.db` bulunamadi.")

    # 3. YAML Config vs PortfolioCoordinator tutarliligi (Soru 11)
    out.append("\n## 3. Config (YAML) vs PortfolioCoordinator Tutarliligi (Soru 11)")
    for cfg_rel in ("config/settings.yaml", "config/assets.yaml", "config/strategy.yaml"):
        p = ROOT / cfg_rel
        if not p.exists():
            out.append(f"- [YOK] `{cfg_rel}`")
            continue
        raw = yaml.safe_load(p.read_text(encoding="utf-8-sig"))
        if cfg_rel.endswith("settings.yaml"):
            for sec in ("safety", "risk", "paper_trading", "backtest"):
                if sec in raw:
                    out.append(f"- `settings.yaml -> {sec}`: `{raw[sec]}`")
        elif cfg_rel.endswith("assets.yaml"):
            assets_map = raw.get("assets", raw)
            if isinstance(assets_map, dict):
                summary = {
                    k: {kk: v.get(kk) for kk in ("symbol", "enabled", "asset_class", "taker_fee", "maker_fee") if isinstance(v, dict) and kk in v}
                    for k, v in assets_map.items()
                }
                out.append(f"- `assets.yaml`: `{summary}`")
        else:
            top_keys = list(raw.keys()) if isinstance(raw, dict) else []
            out.append(f"- `strategy.yaml` ana bolumler: `{top_keys}`")

    from src.risk.portfolio_coordinator import CoordinatorConfig
    c_def = CoordinatorConfig()
    out.append(f"- `CoordinatorConfig() defaults`: `{c_def}`")
    out.append("- `runner.py` icinde `PortfolioCoordinator` baslatma satirlari:")
    out.extend(_grep_lines("src/execution/runner.py", r"PortfolioCoordinator|CoordinatorConfig", max_hits=6))

    # 4. 12 Adli Soru icin Kod Kanitlari (Satir Numarali)
    out.append("\n## 4. 12 Adli Soru Kod Kanitlari (Satir Numarali)")
    probes = [
        ("Q1-Q2: Kapanmis mum & MTF hizalama (engine.py)", "src/backtest/engine.py", r"close_time_ms|as_of|searchsorted|merge_asof|shift|iloc\[|1h|4h|1d"),
        ("Q4-Q7: Maliyet, Maker/Taker, Stop Market, Kismi TP (costs.py)", "src/backtest/costs.py", r"def |maker|taker|slippage|funding|fee|bps|stop"),
        ("Q4-Q7: Fill, Stop Market, Kismi TP (engine.py)", "src/backtest/engine.py", r"limit|maker|taker|slippage|commission|funding|partial|tp1|stop_loss"),
        ("Q4-Q7: PaperBroker Fill & Maliyet (paper_broker.py)", "src/execution/paper_broker.py", r"def |limit|maker|taker|slippage|fee|partial|tp1|stop"),
        ("Q8: Unrealized PnL & Equity Curve (metrics.py / engine.py)", "src/backtest/metrics.py", r"def |unrealized|equity|sharpe|sortino|drawdown|mark_to_market"),
        ("Q9-Q10: OOS, Walk-Forward, Purge/Embargo (walk_forward.py)", "src/backtest/walk_forward.py", r"def |split|fold|purge|embargo|open_pos|close|min_score|optim"),
        ("Q3: Funding & OI okuma/hizalama (data_hub.py & storage.py)", "src/data/storage.py", r"def .*funding|def .*oi|def .*open_interest|def .*deriv|timestamp"),
    ]
    for title, rel, pat in probes:
        out.append(f"\n### {title}")
        out.extend(_grep_lines(rel, pat, max_hits=14))

    # 5. A24 Bellek (RAM) Baseline Olcumu (Soru 12)
    out.append("\n## 5. Bellek (RAM) & Cache Baseline Olcumu (Soru 12)")
    try:
        import psutil
        rss_before = psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
    except Exception:
        rss_before = -1.0

    tracemalloc.start()
    from src.data.storage import MarketDataStorage
    st = MarketDataStorage(db_path=DB_PATH)
    loaded_rows = 0
    cache_check = {}
    for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XAUUSDT", "BZUSDT"):
        for tf in ("15m", "1h", "4h", "1d"):
            df = st.load_ohlcv(sym, tf)
            if df is not None and not df.empty:
                cache_check[(sym, tf)] = df
                loaded_rows += len(df)
    cur_mem, peak_mem = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    try:
        import psutil
        rss_after = psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
    except Exception:
        rss_after = -1.0

    out.append(f"- Tam tarihsel yukleme (5 sembol x 4 TF): **{loaded_rows:,} bar**")
    out.append(f"- `tracemalloc`: current={cur_mem/(1024*1024):.1f} MB | peak={peak_mem/(1024*1024):.1f} MB")
    if rss_before > 0:
        out.append(f"- Process RSS: oncesi={rss_before:.1f} MB -> sonrasi={rss_after:.1f} MB (artis=+{rss_after-rss_before:.1f} MB)")

    text = "\n".join(out) + "\n"
    OUT_MD.write_text(text, encoding="utf-8", newline="\n")
    print(text)
    print(f"[OK] Ham adli denetim raporu yazildi: {OUT_MD}")


if __name__ == "__main__":
    run_audit()
