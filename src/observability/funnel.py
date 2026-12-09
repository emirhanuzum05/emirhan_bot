from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from src.data.session_calendar import SessionAssessment
from src.observability.fingerprint import RunFingerprint
from src.observability.schemas import (
    DecisionAction,
    DecisionJournalEntry,
    Direction,
    GateEvent,
    NearMissRecord,
    RegimeLabel,
    RegimeSnapshot,
)
from src.observability.store import ObservabilityStore
from src.strategy.models import SignalDirection, TradeSignal

ORDERED_GATES = (
    "session_open",
    "external_veto",
    "warmup_valid",
    "volatility_shock",
    "regime_1h_trend",
    "regime_4h_trend",
    "mtf_alignment",
    "score_threshold",
    "actionable",
)


@dataclass(frozen=True)
class CycleObservation:
    gates: list[GateEvent]
    near_miss: NearMissRecord | None
    regime: RegimeSnapshot
    decision: DecisionJournalEntry


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _map_regime_label(raw_regime: Any) -> RegimeLabel:
    txt = str(raw_regime or "UNKNOWN").upper().strip()
    mapping: dict[str, RegimeLabel] = {
        "TREND_UP": "TRENDING_UP",
        "TRENDING_UP": "TRENDING_UP",
        "TREND_DOWN": "TRENDING_DOWN",
        "TRENDING_DOWN": "TRENDING_DOWN",
        "RANGING": "RANGING",
        "HIGH_VOLATILITY": "HIGH_VOL_SHOCK",
        "HIGH_VOL_SHOCK": "HIGH_VOL_SHOCK",
    }
    return mapping.get(txt, "UNKNOWN")


def _infer_candidate_direction(
    sig: TradeSignal,
    row_1h: pd.Series,
    row_15m: pd.Series,
) -> Direction | None:
    if sig.direction == SignalDirection.LONG:
        return "LONG"
    if sig.direction == SignalDirection.SHORT:
        return "SHORT"

    mtf = sig.mtf_alignment
    for attr in ("allowed_direction", "macro_direction", "direction"):
        val = getattr(mtf, attr, None)
        if val == SignalDirection.LONG or str(val).upper().endswith("LONG"):
            return "LONG"
        if val == SignalDirection.SHORT or str(val).upper().endswith("SHORT"):
            return "SHORT"

    ema20 = _safe_float(row_1h.get("ema_20"))
    ema50 = _safe_float(row_1h.get("ema_50"))
    if ema20 is not None and ema50 is not None and ema20 != ema50:
        return "LONG" if ema20 > ema50 else "SHORT"

    c15 = _safe_float(row_15m.get("close"))
    e15 = _safe_float(row_15m.get("ema_50"))
    if c15 is not None and e15 is not None and c15 != e15:
        return "LONG" if c15 > e15 else "SHORT"
    return None


def _candle_dt_utc(sig: TradeSignal, row_15m: pd.Series) -> datetime:
    if sig.candle_time_utc is not None:
        dt = sig.candle_time_utc
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    open_ms = int(row_15m["open_time_ms"])
    return datetime.fromtimestamp(open_ms / 1000.0, tz=timezone.utc)


def _match_veto(vetoes: list[str], keywords: tuple[str, ...]) -> str:
    for v in vetoes:
        low = v.lower()
        if any(k in low for k in keywords):
            return v
    return ""


def extract_cycle_observation(
    *,
    sig: TradeSignal,
    row_15m: pd.Series,
    row_1h: pd.Series,
    row_4h: pd.Series | None = None,
    session_assessment: SessionAssessment | None = None,
    external_veto_reasons: list[str] | None = None,
    min_score_threshold: float = 70.0,
    strategy_id: str = "swing_v1",
    timeframe: str = "15m",
    fingerprint: RunFingerprint | None = None,
    prev_regime_label: RegimeLabel = "UNKNOWN",
    prev_bars_in_regime: int = 0,
    near_miss_min_score: float = 0.45,
) -> CycleObservation:
    """SignalEngine çıktısından sıfır yan etkiyle kapı hunisi, near-miss, rejim ve karar günlüğü çıkarır."""
    fp = fingerprint or RunFingerprint(git_sha="unknown", config_hash="unknown")
    candle_ts = _candle_dt_utc(sig, row_15m)
    vetoes = list(sig.veto_reasons or [])
    ext_vetoes = list(external_veto_reasons or [])

    mtf = sig.mtf_alignment
    reg_1h_raw = getattr(mtf, "setup_1h_regime", row_1h.get("regime", "UNKNOWN"))
    reg_15m_raw = getattr(mtf, "entry_15m_regime", row_15m.get("regime", "UNKNOWN"))
    reg_4h_raw = getattr(mtf, "macro_4h_regime", row_4h.get("regime", "UNKNOWN") if row_4h is not None else "UNKNOWN")
    regime_label = _map_regime_label(reg_1h_raw)

    session_ok = True
    session_reason = ""
    if session_assessment is not None and not session_assessment.allow_new_entries:
        session_ok = False
        session_reason = session_assessment.reason
    else:
        wknd_veto = _match_veto(vetoes, ("hafta sonu", "spot piyasa kapalı"))
        if wknd_veto:
            session_ok = False
            session_reason = wknd_veto

    ext_ok = len(ext_vetoes) == 0
    ext_reason = ext_vetoes[0] if ext_vetoes else ""

    warmup_veto = _match_veto(vetoes, ("ısınma", "yetersiz geçmiş"))
    warmup_ok = warmup_veto == ""

    vol_veto = _match_veto(vetoes, ("volatilite şoku", "high_volatility"))
    vol_ok = vol_veto == "" and str(reg_1h_raw) != "HIGH_VOLATILITY" and str(reg_15m_raw) != "HIGH_VOLATILITY"

    reg1h_veto = _match_veto(vetoes, ("1h kurulum rejimi", "yatay piyasada giriş"))
    reg1h_ok = reg1h_veto == "" and str(reg_1h_raw) in ("TREND_UP", "TREND_DOWN")

    reg4h_veto = _match_veto(vetoes, ("4h makro", "4h trend"))
    reg4h_ok = reg4h_veto == ""

    mtf_veto = _match_veto(vetoes, ("mtf", "üst zaman dilimi", "uyum", "yön belirsiz", "ters işlem"))
    mtf_ok = mtf_veto == "" and (sig.is_actionable or not _match_veto(vetoes, ("yön", "hizalan")))

    score_val = float(sig.score or 0.0)
    score_ok = sig.is_actionable or (score_val >= min_score_threshold and not _match_veto(vetoes, ("skor", "eşik")))

    actionable_ok = bool(sig.is_actionable) and session_ok

    gate_specs: list[tuple[str, bool, float | None, float | None, str]] = [
        ("session_open", session_ok, None, None, session_reason),
        ("external_veto", ext_ok, float(len(ext_vetoes)), 0.0, ext_reason),
        ("warmup_valid", warmup_ok, None, None, warmup_veto),
        ("volatility_shock", vol_ok, _safe_float(row_15m.get("atr")), None, vol_veto),
        ("regime_1h_trend", reg1h_ok, _safe_float(row_1h.get("adx")), None, reg1h_veto),
        ("regime_4h_trend", reg4h_ok, _safe_float(row_4h.get("adx")) if row_4h is not None else None, None, reg4h_veto),
        ("mtf_alignment", mtf_ok, None, None, mtf_veto),
        ("score_threshold", score_ok, round(score_val, 4), float(min_score_threshold), _match_veto(vetoes, ("skor", "eşik"))),
        ("actionable", actionable_ok, round(score_val, 4), float(min_score_threshold), vetoes[0] if vetoes else ""),
    ]

    gates: list[GateEvent] = []
    first_blocking_gate: str | None = None
    passed_before_block = 0

    for g_name, g_pass, metric_v, thresh_v, reason_txt in gate_specs:
        effective_pass = g_pass if first_blocking_gate is None else False
        if effective_pass:
            passed_before_block += 1
        elif first_blocking_gate is None:
            first_blocking_gate = g_name

        gates.append(
            GateEvent(
                candle_ts_utc=candle_ts,
                symbol=sig.symbol,
                timeframe=timeframe,
                strategy_id=strategy_id,
                gate_name=g_name,
                passed=effective_pass,
                metric_value=metric_v,
                threshold_value=thresh_v,
                reason=(reason_txt or "")[:256],
                git_sha=fp.git_sha,
                config_hash=fp.config_hash,
            )
        )

    near_miss: NearMissRecord | None = None
    close_px = _safe_float(row_15m.get("close"))
    atr_val = _safe_float(row_15m.get("atr"))
    if not actionable_ok and first_blocking_gate is not None and close_px and close_px > 0 and atr_val and atr_val > 0:
        cand_dir = _infer_candidate_direction(sig, row_1h, row_15m)
        if cand_dir is not None:
            total_gates = len(gate_specs)
            gate_ratio = passed_before_block / float(total_gates)
            score_ratio = min(1.0, max(0.0, score_val / max(1.0, min_score_threshold)))
            nm_score = round(min(0.99, 0.70 * gate_ratio + 0.30 * score_ratio), 4)
            if nm_score >= near_miss_min_score:
                near_miss = NearMissRecord(
                    candle_ts_utc=candle_ts,
                    symbol=sig.symbol,
                    timeframe=timeframe,
                    strategy_id=strategy_id,
                    direction=cand_dir,
                    passed_gates=passed_before_block,
                    total_gates=total_gates,
                    near_miss_score=nm_score,
                    blocking_gate=first_blocking_gate,
                    close_price=close_px,
                    atr=atr_val,
                    details={
                        "score": round(score_val, 2),
                        "threshold": min_score_threshold,
                        "regime_1h": str(reg_1h_raw),
                        "regime_15m": str(reg_15m_raw),
                        "veto": vetoes[0] if vetoes else session_reason,
                    },
                    git_sha=fp.git_sha,
                    config_hash=fp.config_hash,
                )

    bars_in_regime = (prev_bars_in_regime + 1) if regime_label == prev_regime_label else 1
    htf_slope: float | None = None
    if row_4h is not None:
        e20_4h = _safe_float(row_4h.get("ema_20"))
        e50_4h = _safe_float(row_4h.get("ema_50"))
        if e20_4h is not None and e50_4h is not None and e50_4h > 0:
            htf_slope = round((e20_4h - e50_4h) / e50_4h, 6)

    regime_snap = RegimeSnapshot(
        candle_ts_utc=candle_ts,
        symbol=sig.symbol,
        timeframe=timeframe,
        regime_label=regime_label,
        prev_regime_label=prev_regime_label,
        bars_in_regime=bars_in_regime,
        adx_or_er=_safe_float(row_1h.get("adx")),
        vol_pct=None,
        bb_width_pct=None,
        htf_slope=htf_slope,
        raw_metrics={
            "regime_1h": str(reg_1h_raw),
            "regime_4h": str(reg_4h_raw),
            "regime_15m": str(reg_15m_raw),
            "atr_15m": atr_val,
        },
    )

    action: DecisionAction
    if not session_ok:
        action = "BLOCKED_SESSION"
    elif actionable_ok:
        action = "OPEN_LONG" if sig.direction == SignalDirection.LONG else "OPEN_SHORT"
    elif first_blocking_gate in ("volatility_shock", "regime_1h_trend", "regime_4h_trend"):
        action = "BLOCKED_REGIME"
    else:
        action = "NO_TRADE"

    decision = DecisionJournalEntry(
        candle_ts_utc=candle_ts,
        symbol=sig.symbol,
        timeframe=timeframe,
        strategy_id=strategy_id,
        action=action,
        intent_size_r=1.0 if actionable_ok else 0.0,
        fill_price=_safe_float(sig.entry_price) if actionable_ok else None,
        regime_label=regime_label,
        reason=(session_reason or (vetoes[0] if vetoes else f"score={score_val:.2f}"))[:512],
        git_sha=fp.git_sha,
        config_hash=fp.config_hash,
        payload={
            "asset": sig.asset,
            "score": round(score_val, 3),
            "blocking_gate": first_blocking_gate,
            "passed_gates": passed_before_block,
            "total_gates": len(gate_specs),
        },
    )

    return CycleObservation(gates=gates, near_miss=near_miss, regime=regime_snap, decision=decision)


def record_cycle_observation(store: ObservabilityStore, obs: CycleObservation) -> dict[str, int]:
    """Tek bir varlık/mum gözlemini tek SQLite transaction (flash-dostu) ile kaydeder."""
    with store.batch():
        g_cnt = store.record_gates(obs.gates)
        nm_cnt = store.record_near_miss(obs.near_miss) if obs.near_miss is not None else 0
        reg_cnt = store.record_regime(obs.regime)
        dec_cnt = store.record_decision(obs.decision)
    return {"gates": g_cnt, "near_miss": nm_cnt, "regime": reg_cnt, "decision": dec_cnt}
