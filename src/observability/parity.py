from __future__ import annotations

import gzip
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src.observability.fingerprint import compute_config_hash
from src.strategy.models import SignalDirection, TradeSignal
from src.strategy.mtf import get_latest_closed_row_pos
from src.strategy.signal_engine import SignalEngine, prepare_timeframe_frame

OHLCV_COLS = ["open_time_ms", "open", "high", "low", "close", "volume", "close_time_ms"]
FUNDING_COLS = ["funding_time_ms", "funding_rate", "mark_price"]
DERIV_COLS = [
    "timestamp_ms",
    "open_interest",
    "open_interest_value",
    "long_short_ratio",
    "long_account",
    "short_account",
]


@dataclass(frozen=True)
class CausalityReport:
    symbol: str
    timeframe: str
    checked_cuts: int
    leaking_columns: dict[str, str] = field(default_factory=dict)
    nan_issues: dict[str, int] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return not self.leaking_columns and not self.nan_issues


@dataclass(frozen=True)
class ParityMismatch:
    bar_index: int
    open_time_ms: int
    field: str
    backtest_val: Any
    live_val: Any


@dataclass(frozen=True)
class ParityReport:
    asset: str
    symbol: str
    bars_checked: int
    actionable_backtest: int
    actionable_live: int
    mismatches: list[ParityMismatch] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return len(self.mismatches) == 0


@dataclass(frozen=True)
class GoldenVerificationResult:
    passed: bool
    asset: str
    symbol: str
    candle_close_ms: int
    expected_direction: str
    actual_direction: str
    expected_score: float
    actual_score: float
    config_changed: bool
    diffs: list[str] = field(default_factory=list)


def _resolve_risk_cfg(config: Any) -> Any:
    if hasattr(config, "risk") and getattr(config, "risk") is not None:
        return getattr(config, "risk")
    if hasattr(config, "settings") and hasattr(config.settings, "risk"):
        return config.settings.risk
    raise AttributeError("AppConfig içinde risk konfigürasyonu bulunamadı.")


def _strategy_config_hash(config: Any) -> str:
    strat = config.strategy
    if hasattr(strat, "model_dump"):
        return compute_config_hash(strat.model_dump())
    return compute_config_hash(str(strat))


def _dir_str(d: Any) -> str:
    return d.value if hasattr(d, "value") else str(d)


def _hydrate_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    if "open_time" not in out.columns and "open_time_ms" in out.columns:
        out["open_time"] = pd.to_datetime(out["open_time_ms"], unit="ms", utc=True)
    if "close_time" not in out.columns and "close_time_ms" in out.columns:
        out["close_time"] = pd.to_datetime(out["close_time_ms"], unit="ms", utc=True)
    return out


def _hydrate_funding(df: pd.DataFrame | None) -> pd.DataFrame | None:
    if df is None or df.empty:
        return None
    out = df.copy()
    if "funding_time" not in out.columns and "funding_time_ms" in out.columns:
        out["funding_time"] = pd.to_datetime(out["funding_time_ms"], unit="ms", utc=True)
    return out


def _hydrate_deriv(df: pd.DataFrame | None) -> pd.DataFrame | None:
    if df is None or df.empty:
        return None
    out = df.copy()
    if "timestamp" not in out.columns and "timestamp_ms" in out.columns:
        out["timestamp"] = pd.to_datetime(out["timestamp_ms"], unit="ms", utc=True)
    return out


def _open_ro(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def load_raw_asset_data(
    db_path: str | Path,
    symbol: str,
    include_derivatives: bool = False,
) -> tuple[dict[str, pd.DataFrame], pd.DataFrame | None, pd.DataFrame | None]:
    """market_data.db içinden 1d/4h/1h/15m OHLCV ve opsiyonel türev verilerini salt-okunur çeker."""
    path = Path(db_path)
    con = _open_ro(path)
    try:
        frames: dict[str, pd.DataFrame] = {}
        for tf in ("1d", "4h", "1h", "15m"):
            df = pd.read_sql_query(
                """
                SELECT open_time_ms, open, high, low, close, volume, close_time_ms
                FROM ohlcv
                WHERE symbol = ? AND timeframe = ?
                ORDER BY open_time_ms ASC
                """,
                con,
                params=(symbol, tf),
            )
            frames[tf] = _hydrate_ohlcv(df)

        funding_df: pd.DataFrame | None = None
        deriv_df: pd.DataFrame | None = None
        if include_derivatives:
            f_df = pd.read_sql_query(
                """
                SELECT funding_time_ms, funding_rate, mark_price
                FROM funding_rates
                WHERE symbol = ?
                ORDER BY funding_time_ms ASC
                """,
                con,
                params=(symbol,),
            )
            d_df = pd.read_sql_query(
                """
                SELECT timestamp_ms, open_interest, open_interest_value,
                       long_short_ratio, long_account, short_account
                FROM derivatives_metrics
                WHERE symbol = ?
                ORDER BY timestamp_ms ASC
                """,
                con,
                params=(symbol,),
            )
            funding_df = _hydrate_funding(f_df)
            deriv_df = _hydrate_deriv(d_df)
    finally:
        con.close()

    return frames, funding_df, deriv_df


def _values_equal(a: Any, b: Any, rtol: float = 1e-5, atol: float = 1e-7) -> bool:
    a_na = pd.isna(a)
    b_na = pd.isna(b)
    if a_na and b_na:
        return True
    if a_na != b_na:
        return False
    if isinstance(a, (int, float, np.number)) and isinstance(b, (int, float, np.number)):
        return bool(np.isclose(float(a), float(b), rtol=rtol, atol=atol))
    return str(a) == str(b)


def check_indicator_causality(
    ohlcv_df: pd.DataFrame,
    strategy_cfg: Any,
    symbol: str = "UNKNOWN",
    timeframe: str = "15m",
    funding_df: pd.DataFrame | None = None,
    derivatives_df: pd.DataFrame | None = None,
    include_derivatives: bool = False,
    warmup: int = 210,
    future_pad: int = 30,
    n_cuts: int = 3,
    tail_limit: int = 800,
) -> CausalityReport:
    """Ön-ek değişmezliği testi: df[:cut] ile df[:cut+future_pad] arasında cut-1 satırı birebir aynı olmalı."""
    work = ohlcv_df.tail(tail_limit).reset_index(drop=True)
    if len(work) < warmup + future_pad + n_cuts + 2:
        return CausalityReport(
            symbol=symbol,
            timeframe=timeframe,
            checked_cuts=0,
            leaking_columns={},
            nan_issues={"insufficient_rows": len(work)},
        )

    cut_positions = np.linspace(
        warmup + 10,
        len(work) - future_pad - 1,
        num=n_cuts,
        dtype=int,
    )
    cut_positions = sorted(set(int(c) for c in cut_positions))

    full_feat = prepare_timeframe_frame(
        ohlcv_df=work,
        strategy_cfg=strategy_cfg,
        funding_df=funding_df,
        derivatives_df=derivatives_df,
        include_derivatives=include_derivatives,
    )

    leaking: dict[str, str] = {}
    for cut in cut_positions:
        sub_ohlcv = work.iloc[:cut].copy()
        cut_close_ms = int(sub_ohlcv.iloc[-1]["close_time_ms"])

        sub_fund = None
        if include_derivatives and funding_df is not None and not funding_df.empty:
            sf = funding_df[funding_df["funding_time_ms"] <= cut_close_ms]
            sub_fund = sf if not sf.empty else None

        sub_deriv = None
        if include_derivatives and derivatives_df is not None and not derivatives_df.empty:
            sd = derivatives_df[derivatives_df["timestamp_ms"] <= cut_close_ms]
            sub_deriv = sd if not sd.empty else None

        trunc_feat = prepare_timeframe_frame(
            ohlcv_df=sub_ohlcv,
            strategy_cfg=strategy_cfg,
            funding_df=sub_fund,
            derivatives_df=sub_deriv,
            include_derivatives=include_derivatives,
        )

        row_trunc = trunc_feat.iloc[cut - 1]
        row_full = full_feat.iloc[cut - 1]

        for col in trunc_feat.columns:
            if col not in full_feat.columns or col in leaking:
                continue
            v_trunc = row_trunc[col]
            v_full = row_full[col]
            if not _values_equal(v_trunc, v_full):
                leaking[col] = f"cut={cut - 1}: trunc={v_trunc!r} vs full={v_full!r}"

    nan_issues: dict[str, int] = {}
    post_warmup = full_feat.iloc[warmup:]
    for col in ("close", "ema_20", "ema_50", "regime"):
        if col in post_warmup.columns:
            n_nan = int(post_warmup[col].isna().sum())
            if n_nan > 0:
                nan_issues[col] = n_nan

    return CausalityReport(
        symbol=symbol,
        timeframe=timeframe,
        checked_cuts=len(cut_positions),
        leaking_columns=leaking,
        nan_issues=nan_issues,
    )


def _compare_signals(
    bar_idx: int,
    open_time_ms: int,
    bt_sig: TradeSignal,
    live_sig: TradeSignal,
    score_tol: float = 0.05,
    price_rtol: float = 1e-4,
) -> list[ParityMismatch]:
    diffs: list[ParityMismatch] = []
    bt_dir = _dir_str(bt_sig.direction)
    lv_dir = _dir_str(live_sig.direction)

    if bt_dir != lv_dir:
        diffs.append(ParityMismatch(bar_idx, open_time_ms, "direction", bt_dir, lv_dir))

    if abs(float(bt_sig.score) - float(live_sig.score)) > score_tol:
        diffs.append(
            ParityMismatch(
                bar_idx,
                open_time_ms,
                "score",
                round(float(bt_sig.score), 4),
                round(float(live_sig.score), 4),
            )
        )

    if bt_sig.is_actionable and live_sig.is_actionable:
        for attr in ("entry_price", "stop_loss", "tp1"):
            bv = getattr(bt_sig, attr)
            lv = getattr(live_sig, attr)
            if bv is None or lv is None or not np.isclose(float(bv), float(lv), rtol=price_rtol, atol=1e-8):
                diffs.append(ParityMismatch(bar_idx, open_time_ms, attr, bv, lv))

    if bt_sig.veto_reasons != live_sig.veto_reasons:
        diffs.append(
            ParityMismatch(bar_idx, open_time_ms, "veto_reasons", bt_sig.veto_reasons, live_sig.veto_reasons)
        )

    return diffs


def run_live_vs_backtest_parity(
    db_path: str | Path,
    config: Any,
    asset_name: str,
    n_bars: int = 48,
    live_window_15m: int = 800,
    live_window_htf: int = 500,
) -> ParityReport:
    """Son n_bars 15m mumu üzerinde Backtest yolu (scan_historical) ile Canlı yolunu (evaluate_snapshot) kıyaslar."""
    profile = config.assets.assets[asset_name]
    raw_frames, funding_df, deriv_df = load_raw_asset_data(
        db_path=db_path,
        symbol=profile.symbol,
        include_derivatives=bool(profile.uses_derivatives_data),
    )

    full_prepared: dict[str, pd.DataFrame] = {}
    for tf in ("1d", "4h", "1h", "15m"):
        full_prepared[tf] = prepare_timeframe_frame(
            ohlcv_df=raw_frames[tf],
            strategy_cfg=config.strategy,
            funding_df=funding_df if tf == "1h" else None,
            derivatives_df=deriv_df if tf == "1h" else None,
            include_derivatives=(tf == "1h" and bool(profile.uses_derivatives_data)),
        )

    total_15m = len(full_prepared["15m"])
    start_pos = max(210, total_15m - n_bars)
    engine = SignalEngine(strategy_cfg=config.strategy, risk_cfg=_resolve_risk_cfg(config))

    bt_signals = engine.scan_historical(
        asset=asset_name,
        profile=profile,
        frames=full_prepared,
        start_pos=start_pos,
        end_pos=total_15m,
    )

    mismatches: list[ParityMismatch] = []
    live_last_sig_time: dict[SignalDirection, datetime] = {}
    act_bt = 0
    act_live = 0

    for offset, bt_sig in enumerate(bt_signals):
        i = start_pos + offset
        entry_close_ms = int(raw_frames["15m"].iloc[i]["close_time_ms"])
        open_time_ms = int(raw_frames["15m"].iloc[i]["open_time_ms"])

        live_frames: dict[str, pd.DataFrame] = {}
        sub_15m = raw_frames["15m"].iloc[max(0, i + 1 - live_window_15m) : i + 1].copy()
        live_frames["15m"] = prepare_timeframe_frame(
            ohlcv_df=sub_15m,
            strategy_cfg=config.strategy,
            include_derivatives=False,
        )

        missing_htf = False
        for tf in ("1d", "4h", "1h"):
            df_raw = raw_frames[tf]
            closed_mask = df_raw["close_time_ms"] <= entry_close_ms
            sub_htf = df_raw.loc[closed_mask].tail(live_window_htf).copy()
            if sub_htf.empty:
                missing_htf = True
                break

            use_deriv = tf == "1h" and bool(profile.uses_derivatives_data)
            sub_f = (
                funding_df[funding_df["funding_time_ms"] <= entry_close_ms]
                if (use_deriv and funding_df is not None)
                else None
            )
            sub_d = (
                deriv_df[deriv_df["timestamp_ms"] <= entry_close_ms]
                if (use_deriv and deriv_df is not None)
                else None
            )
            live_frames[tf] = prepare_timeframe_frame(
                ohlcv_df=sub_htf,
                strategy_cfg=config.strategy,
                funding_df=sub_f if (sub_f is not None and not sub_f.empty) else None,
                derivatives_df=sub_d if (sub_d is not None and not sub_d.empty) else None,
                include_derivatives=use_deriv,
            )

        if missing_htf:
            mismatches.append(ParityMismatch(i, open_time_ms, "htf_missing", "present", "missing"))
            continue

        pos_1d = get_latest_closed_row_pos(live_frames["1d"]["close_time_ms"].to_numpy(dtype=np.int64), entry_close_ms)
        pos_4h = get_latest_closed_row_pos(live_frames["4h"]["close_time_ms"].to_numpy(dtype=np.int64), entry_close_ms)
        pos_1h = get_latest_closed_row_pos(live_frames["1h"]["close_time_ms"].to_numpy(dtype=np.int64), entry_close_ms)

        if pos_1d is None or pos_4h is None or pos_1h is None:
            mismatches.append(ParityMismatch(i, open_time_ms, "htf_pos", "valid", None))
            continue

        live_sig = engine.evaluate_snapshot(
            asset=asset_name,
            profile=profile,
            row_1d=live_frames["1d"].iloc[pos_1d],
            row_4h=live_frames["4h"].iloc[pos_4h],
            row_1h=live_frames["1h"].iloc[pos_1h],
            row_15m=live_frames["15m"].iloc[-1],
            prev_15m=live_frames["15m"].iloc[-2] if len(live_frames["15m"]) >= 2 else None,
            last_signal_time_by_dir=live_last_sig_time,
        )

        if bt_sig.is_actionable:
            act_bt += 1
        if live_sig.is_actionable:
            act_live += 1
            if live_sig.generated_at_utc is not None:
                live_last_sig_time[live_sig.direction] = live_sig.generated_at_utc

        mismatches.extend(_compare_signals(i, open_time_ms, bt_sig, live_sig))

    return ParityReport(
        asset=asset_name,
        symbol=profile.symbol,
        bars_checked=len(bt_signals),
        actionable_backtest=act_bt,
        actionable_live=act_live,
        mismatches=mismatches,
    )


def _df_to_compact(df: pd.DataFrame | None, cols: list[str]) -> list[list[Any]]:
    if df is None or df.empty:
        return []
    present = [c for c in cols if c in df.columns]
    return df[present].where(pd.notna(df[present]), None).values.tolist()


def freeze_golden_sample(
    db_path: str | Path,
    config: Any,
    output_path: str | Path = "tests/fixtures/golden_sample.json.gz",
    prefer_assets: tuple[str, ...] = ("BTC", "ETH", "SOL", "GOLD", "BRENT"),
    holdout_ratio: float = 0.20,
    window_bars: int = 320,
) -> dict[str, Any]:
    """IS (%80) diliminde gerçek bir aksiyon sinyali bulur ve kendi kendine yeten minimal pencereyi dondurur."""
    engine = SignalEngine(strategy_cfg=config.strategy, risk_cfg=_resolve_risk_cfg(config))

    for asset_name in prefer_assets:
        if asset_name not in config.assets.assets:
            continue
        profile = config.assets.assets[asset_name]
        if not profile.enabled:
            continue

        raw_frames, funding_df, deriv_df = load_raw_asset_data(
            db_path=db_path,
            symbol=profile.symbol,
            include_derivatives=bool(profile.uses_derivatives_data),
        )
        n_15m = len(raw_frames["15m"])
        is_end = int(n_15m * (1.0 - holdout_ratio))
        if is_end <= window_bars + 50:
            continue

        is_cut_ms = int(raw_frames["15m"].iloc[is_end - 1]["close_time_ms"])
        prep: dict[str, pd.DataFrame] = {}
        for tf in ("1d", "4h", "1h", "15m"):
            sub = raw_frames[tf][raw_frames[tf]["close_time_ms"] <= is_cut_ms].copy()
            use_d = tf == "1h" and bool(profile.uses_derivatives_data)
            sf = funding_df[funding_df["funding_time_ms"] <= is_cut_ms] if (use_d and funding_df is not None) else None
            sd = deriv_df[deriv_df["timestamp_ms"] <= is_cut_ms] if (use_d and deriv_df is not None) else None
            prep[tf] = prepare_timeframe_frame(
                ohlcv_df=sub,
                strategy_cfg=config.strategy,
                funding_df=sf if (sf is not None and not sf.empty) else None,
                derivatives_df=sd if (sd is not None and not sd.empty) else None,
                include_derivatives=use_d,
            )

        scan_start = max(window_bars, len(prep["15m"]) - 6000)
        signals = engine.scan_historical(asset=asset_name, profile=profile, frames=prep, start_pos=scan_start)

        for idx_rev in range(len(signals) - 1, -1, -1):
            sig = signals[idx_rev]
            if not sig.is_actionable:
                continue

            bar_pos = scan_start + idx_rev
            target_close_ms = int(prep["15m"].iloc[bar_pos]["close_time_ms"])

            sliced_raw: dict[str, pd.DataFrame] = {}
            for tf in ("15m", "1h", "4h", "1d"):
                sliced_raw[tf] = (
                    raw_frames[tf][raw_frames[tf]["close_time_ms"] <= target_close_ms]
                    .tail(window_bars)
                    .copy()
                )

            use_d = bool(profile.uses_derivatives_data)
            sf = (
                funding_df[funding_df["funding_time_ms"] <= target_close_ms].tail(window_bars).copy()
                if (use_d and funding_df is not None)
                else None
            )
            sd = (
                deriv_df[deriv_df["timestamp_ms"] <= target_close_ms].tail(window_bars).copy()
                if (use_d and deriv_df is not None)
                else None
            )

            test_prep: dict[str, pd.DataFrame] = {}
            for tf in ("1d", "4h", "1h", "15m"):
                test_prep[tf] = prepare_timeframe_frame(
                    ohlcv_df=sliced_raw[tf],
                    strategy_cfg=config.strategy,
                    funding_df=sf if (tf == "1h" and use_d) else None,
                    derivatives_df=sd if (tf == "1h" and use_d) else None,
                    include_derivatives=(tf == "1h" and use_d),
                )

            p1d = get_latest_closed_row_pos(test_prep["1d"]["close_time_ms"].to_numpy(dtype=np.int64), target_close_ms)
            p4h = get_latest_closed_row_pos(test_prep["4h"]["close_time_ms"].to_numpy(dtype=np.int64), target_close_ms)
            p1h = get_latest_closed_row_pos(test_prep["1h"]["close_time_ms"].to_numpy(dtype=np.int64), target_close_ms)
            if p1d is None or p4h is None or p1h is None:
                continue

            recheck = engine.evaluate_snapshot(
                asset=asset_name,
                profile=profile,
                row_1d=test_prep["1d"].iloc[p1d],
                row_4h=test_prep["4h"].iloc[p4h],
                row_1h=test_prep["1h"].iloc[p1h],
                row_15m=test_prep["15m"].iloc[-1],
                prev_15m=test_prep["15m"].iloc[-2],
            )
            if not recheck.is_actionable or _dir_str(recheck.direction) != _dir_str(sig.direction):
                continue

            payload = {
                "meta": {
                    "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
                    "asset": asset_name,
                    "symbol": profile.symbol,
                    "uses_derivatives_data": use_d,
                    "candle_open_ms": int(sliced_raw["15m"].iloc[-1]["open_time_ms"]),
                    "candle_close_ms": target_close_ms,
                    "strategy_config_hash": _strategy_config_hash(config),
                },
                "expected": {
                    "direction": _dir_str(recheck.direction),
                    "score": round(float(recheck.score), 6),
                    "entry_price": float(recheck.entry_price) if recheck.entry_price is not None else None,
                    "stop_loss": float(recheck.stop_loss) if recheck.stop_loss is not None else None,
                    "tp1": float(recheck.tp1) if recheck.tp1 is not None else None,
                },
                "frames": {tf: _df_to_compact(sliced_raw[tf], OHLCV_COLS) for tf in ("1d", "4h", "1h", "15m")},
                "funding": _df_to_compact(sf, FUNDING_COLS),
                "derivatives": _df_to_compact(sd, DERIV_COLS),
            }

            out = Path(output_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(out, "wt", encoding="utf-8") as gz:
                json.dump(payload, gz, separators=(",", ":"))
            return payload

    raise RuntimeError("IS diliminde altın örnek olarak dondurulabilecek aksiyon sinyali bulunamadı.")


def verify_golden_sample(
    fixture_path: str | Path,
    config: Any,
    score_tol: float = 0.05,
    price_rtol: float = 1e-4,
) -> GoldenVerificationResult:
    """Dondurulmuş altın örnek penceresini mevcut SignalEngine üzerinden geçirip regresyon denetler."""
    path = Path(fixture_path)
    with gzip.open(path, "rt", encoding="utf-8") as gz:
        payload = json.load(gz)

    meta = payload["meta"]
    expected = payload["expected"]
    asset_name = str(meta["asset"])
    profile = config.assets.assets[asset_name]
    use_d = bool(meta.get("uses_derivatives_data", False))

    sf = _hydrate_funding(pd.DataFrame(payload["funding"], columns=FUNDING_COLS)) if payload.get("funding") else None
    sd = _hydrate_deriv(pd.DataFrame(payload["derivatives"], columns=DERIV_COLS)) if payload.get("derivatives") else None

    prep: dict[str, pd.DataFrame] = {}
    for tf in ("1d", "4h", "1h", "15m"):
        raw = _hydrate_ohlcv(pd.DataFrame(payload["frames"][tf], columns=OHLCV_COLS))
        prep[tf] = prepare_timeframe_frame(
            ohlcv_df=raw,
            strategy_cfg=config.strategy,
            funding_df=sf if (tf == "1h" and use_d) else None,
            derivatives_df=sd if (tf == "1h" and use_d) else None,
            include_derivatives=(tf == "1h" and use_d),
        )

    target_close_ms = int(meta["candle_close_ms"])
    p1d = get_latest_closed_row_pos(prep["1d"]["close_time_ms"].to_numpy(dtype=np.int64), target_close_ms)
    p4h = get_latest_closed_row_pos(prep["4h"]["close_time_ms"].to_numpy(dtype=np.int64), target_close_ms)
    p1h = get_latest_closed_row_pos(prep["1h"]["close_time_ms"].to_numpy(dtype=np.int64), target_close_ms)

    cfg_changed = _strategy_config_hash(config) != meta.get("strategy_config_hash")
    if p1d is None or p4h is None or p1h is None:
        return GoldenVerificationResult(
            passed=False,
            asset=asset_name,
            symbol=str(meta["symbol"]),
            candle_close_ms=target_close_ms,
            expected_direction=str(expected["direction"]),
            actual_direction="NONE",
            expected_score=float(expected["score"]),
            actual_score=0.0,
            config_changed=cfg_changed,
            diffs=["Üst zaman dilimi kapanış hizası bulunamadı."],
        )

    engine = SignalEngine(strategy_cfg=config.strategy, risk_cfg=_resolve_risk_cfg(config))
    actual = engine.evaluate_snapshot(
        asset=asset_name,
        profile=profile,
        row_1d=prep["1d"].iloc[p1d],
        row_4h=prep["4h"].iloc[p4h],
        row_1h=prep["1h"].iloc[p1h],
        row_15m=prep["15m"].iloc[-1],
        prev_15m=prep["15m"].iloc[-2],
    )

    diffs: list[str] = []
    act_dir = _dir_str(actual.direction)
    exp_dir = str(expected["direction"])
    if not actual.is_actionable:
        diffs.append(f"Altin ornek artik aksiyon uretmiyor (veto={actual.veto_reasons})")
    if act_dir != exp_dir:
        diffs.append(f"direction: expected={exp_dir}, actual={act_dir}")
    if abs(float(actual.score) - float(expected["score"])) > score_tol:
        diffs.append(f"score: expected={expected['score']}, actual={actual.score:.4f}")

    for attr in ("entry_price", "stop_loss", "tp1"):
        ev = expected.get(attr)
        av = getattr(actual, attr)
        if ev is not None and (av is None or not np.isclose(float(av), float(ev), rtol=price_rtol, atol=1e-8)):
            diffs.append(f"{attr}: expected={ev}, actual={av}")

    return GoldenVerificationResult(
        passed=len(diffs) == 0,
        asset=asset_name,
        symbol=str(meta["symbol"]),
        candle_close_ms=target_close_ms,
        expected_direction=exp_dir,
        actual_direction=act_dir,
        expected_score=float(expected["score"]),
        actual_score=round(float(actual.score), 6),
        config_changed=cfg_changed,
        diffs=diffs,
    )