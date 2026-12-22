"""Faz 3.1: Objektif 2021-12 hacim siralamasiyla 8 dokunulmamis OOS coin secimi ve kesintiden devam eden veri indirme."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from src.data.storage import MarketDataStorage

ROOT = Path.cwd()
PREREG_PATH = ROOT / "reports/faz3_universe_prereg.json"
DST_DB = ROOT / "data/market_data_faz3_oos.db"
STATE_FILE = ROOT / "data/faz3_fetch_state.json"

BASE_URL = "https://fapi.binance.com"
EXCLUDED_SYMBOLS = {
    "BTCUSDT", "ETHUSDT", "SOLUSDT",  # Daha once gorulmus IS/VAL evreni
    "USDCUSDT", "BUSDUSDT", "TUSDUSDT", "USDPUSDT", "FDUSDUSDT", "DAIUSDT",
    "DEFIUSDT", "BTCDOMUSDT", "BLUEBIRDUSDT", "FOOTBALLUSDT",
}
ONBOARD_CUTOFF_MS = int(datetime(2021, 1, 1, 0, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
RANK_START_MS = int(datetime(2021, 12, 1, 0, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
RANK_END_MS = int(datetime(2022, 1, 1, 0, 0, 0, tzinfo=timezone.utc).timestamp() * 1000) - 1

FETCH_START_MS = int(datetime(2021, 6, 1, 0, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
FETCH_END_MS = int(datetime(2026, 12, 6, 23, 59, 59, tzinfo=timezone.utc).timestamp() * 1000)
TARGET_N = 8

TIMEFRAMES = ("1d", "4h", "1h", "15m")
TF_MS = {"1d": 86_400_000, "4h": 14_400_000, "1h": 3_600_000, "15m": 900_000}


def _get_json(path: str, params: dict[str, object] | None = None, max_retries: int = 6):
    qs = f"?{urllib.parse.urlencode(params)}" if params else ""
    url = f"{BASE_URL}{path}{qs}"
    for attempt in range(max_retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "QuantSignalBot-Faz3/1.0"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as he:
            wait = min(30.0, (2.0 ** attempt) + (5.0 if he.code in (418, 429) else 0.0))
            print(f"  [HTTP {he.code}] {wait:.1f}s bekleniyor...")
            time.sleep(wait)
        except Exception as ex:
            wait = min(20.0, 1.5 ** (attempt + 1))
            print(f"  [RETRY {attempt+1}/{max_retries}] {ex} -> {wait:.1f}s")
            time.sleep(wait)
    raise RuntimeError(f"Istek basarisiz: {url}")


def select_universe() -> dict:
    if PREREG_PATH.exists():
        data = json.loads(PREREG_PATH.read_text(encoding="utf-8"))
        print(f"[ON-KAYIT] Mevcut kilitli evren yuklendi: {data['selected_symbols']}")
        return data

    print("[3.1] Binance Futures exchangeInfo sorgulaniyor...", flush=True)
    info = _get_json("/fapi/v1/exchangeInfo")
    candidates = []
    for s in info.get("symbols", []):
        sym = str(s.get("symbol", "")).upper()
        if (
            s.get("contractType") == "PERPETUAL"
            and s.get("quoteAsset") == "USDT"
            and s.get("status") == "TRADING"
            and sym not in EXCLUDED_SYMBOLS
            and int(s.get("onboardDate", 9e18)) <= ONBOARD_CUTOFF_MS
        ):
            candidates.append((sym, int(s["onboardDate"])))

    print(f"[3.1] Kriteri saglayan aday sayisi (onboard <= 2021-01-01): {len(candidates)}. 2021-12 30g hacimleri cekiliyor...", flush=True)
    ranked = []
    for sym, onboard_ms in candidates:
        kl = _get_json(
            "/fapi/v1/klines",
            {"symbol": sym, "interval": "1d", "startTime": RANK_START_MS, "endTime": RANK_END_MS, "limit": 35},
        )
        if not kl or len(kl) < 28:
            continue
        qvol = sum(float(r[7]) for r in kl)
        ranked.append({
            "symbol": sym,
            "onboard_utc": datetime.fromtimestamp(onboard_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d"),
            "quote_vol_2021_12_usd": round(qvol, 2),
        })
        time.sleep(0.05)

    ranked.sort(key=lambda x: x["quote_vol_2021_12_usd"], reverse=True)
    selected = [x["symbol"] for x in ranked[:TARGET_N]]
    payload = {
        "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rule": "Binance USD-M PERPETUAL USDT, status=TRADING, onboardDate<=2021-01-01, BTC/ETH/SOL ve stable/endeks haric, 2021-12 30g quoteVolume top 8",
        "test_window_utc": "2022-01-01..2026-12-06",
        "warmup_start_utc": "2021-06-01",
        "selected_symbols": selected,
        "top_15_ranking": ranked[:15],
    }
    PREREG_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8", newline="\n")
    print(f"[OK] Evren kilitlendi -> {PREREG_PATH}")
    for i, item in enumerate(ranked[:12], 1):
        mark = "*" if i <= TARGET_N else " "
        print(f"  {mark} {i:2d}. {item['symbol']:10s} | onboard={item['onboard_utc']} | 2021-12 Vol=${item['quote_vol_2021_12_usd']/1e9:6.2f}B")
    return payload


def _load_state() -> dict[str, int]:
    return json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}


def _save_state(state: dict[str, int]) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


def fetch_klines(storage: MarketDataStorage, state: dict[str, int], sym: str, tf: str) -> None:
    key = f"kline:{sym}:{tf}"
    cur = int(state.get(key, FETCH_START_MS))
    if cur > FETCH_END_MS:
        print(f"  [ATLA] {sym} {tf} tamamlandi.")
        return
    step_ms = TF_MS[tf]
    buf, pages, saved = [], 0, 0
    while cur <= FETCH_END_MS:
        data = _get_json("/fapi/v1/klines", {"symbol": sym, "interval": tf, "startTime": cur, "endTime": FETCH_END_MS, "limit": 1500})
        if not data:
            state[key] = FETCH_END_MS + 1
            _save_state(state)
            break
        buf.extend(data)
        last_open = int(data[-1][0])
        cur = last_open + step_ms
        pages += 1
        if len(data) < 1500 or pages % 10 == 0:
            df = pd.DataFrame([{
                "open_time_ms": int(r[0]),
                "open_time": pd.to_datetime(int(r[0]), unit="ms", utc=True),
                "open": float(r[1]), "high": float(r[2]), "low": float(r[3]), "close": float(r[4]),
                "volume": float(r[5]), "close_time_ms": int(r[6]),
            } for r in buf])
            storage.upsert_ohlcv(sym, tf, df)
            saved += len(df)
            buf.clear()
            state[key] = cur if len(data) == 1500 else (FETCH_END_MS + 1)
            _save_state(state)
            if len(data) < 1500:
                break
        time.sleep(0.06)
    if buf:
        df = pd.DataFrame([{
            "open_time_ms": int(r[0]),
            "open_time": pd.to_datetime(int(r[0]), unit="ms", utc=True),
            "open": float(r[1]), "high": float(r[2]), "low": float(r[3]), "close": float(r[4]),
            "volume": float(r[5]), "close_time_ms": int(r[6]),
        } for r in buf])
        storage.upsert_ohlcv(sym, tf, df)
        saved += len(df)
        state[key] = FETCH_END_MS + 1
        _save_state(state)
    print(f"  [OK] {sym:10s} {tf:3s} -> +{saved} bar")


def fetch_funding(storage: MarketDataStorage, state: dict[str, int], sym: str) -> None:
    key = f"funding:{sym}"
    cur = int(state.get(key, FETCH_START_MS))
    if cur > FETCH_END_MS:
        print(f"  [ATLA] {sym} funding tamamlandi.")
        return
    saved = 0
    while cur <= FETCH_END_MS:
        data = _get_json("/fapi/v1/fundingRate", {"symbol": sym, "startTime": cur, "endTime": FETCH_END_MS, "limit": 1000})
        if not data:
            state[key] = FETCH_END_MS + 1
            _save_state(state)
            break
        df = pd.DataFrame([{
            "funding_time_ms": int(r["fundingTime"]),
            "funding_time": pd.to_datetime(int(r["fundingTime"]), unit="ms", utc=True),
            "funding_rate": float(r["fundingRate"]),
            "mark_price": float(r["markPrice"]) if r.get("markPrice") not in (None, "") else 0.0,
        } for r in data])
        storage.upsert_funding_rates(sym, df)
        saved += len(df)
        cur = int(data[-1]["fundingTime"]) + 1
        state[key] = cur if len(data) == 1000 else (FETCH_END_MS + 1)
        _save_state(state)
        if len(data) < 1000:
            break
        time.sleep(0.08)
    print(f"  [OK] {sym:10s} funding -> +{saved} kayit")


def main() -> None:
    prereg = select_universe()
    symbols = prereg["selected_symbols"]
    storage = MarketDataStorage(db_path=DST_DB)
    state = _load_state()

    for sym in symbols:
        print(f"\n=== {sym} INDIRILIYOR (2021-06-01 -> 2026-12-06) ===", flush=True)
        for tf in TIMEFRAMES:
            fetch_klines(storage, state, sym, tf)
        fetch_funding(storage, state, sym)

    print("\n=== FAZ 3.1 VERI KAPSAMI & BOSLUK OZETI ===")
    for sym in symbols:
        f_df = storage.load_funding_rates(sym)
        df15 = storage.load_ohlcv(sym, "15m").sort_values("open_time_ms")
        diffs = df15["open_time_ms"].diff().dropna()
        gaps15 = int((diffs > TF_MS["15m"] * 1.5).sum())
        d0 = pd.to_datetime(df15["open_time_ms"].min(), unit="ms", utc=True).strftime("%Y-%m-%d")
        d1 = pd.to_datetime(df15["open_time_ms"].max(), unit="ms", utc=True).strftime("%Y-%m-%d")
        print(f"  {sym:10s} | 15m={len(df15):6d} ({d0}->{d1}) | gaps15={gaps15} | funding={len(f_df)}")


if __name__ == "__main__":
    main()
