from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Literal

SessionProfile = Literal["CRYPTO_24_7", "CME_METALS", "ICE_BRENT"]
SessionState = Literal[
    "OPEN",
    "CLOSED_WEEKEND",
    "CLOSED_MAINTENANCE",
    "OPEN_POST_WEEKEND_GUARD",
]
FreshnessState = Literal["FRESH", "MARKET_CLOSED_EXPECTED", "STALE_DATA_ALERT"]


@dataclass(frozen=True)
class SessionAssessment:
    symbol: str
    profile: SessionProfile
    evaluated_at_utc: datetime
    session_state: SessionState
    freshness: FreshnessState
    age_minutes: float
    should_alert_stale: bool
    allow_new_entries: bool
    rollover_caution: bool
    weekend_gap_detected: bool
    gap_pct: float | None
    gap_atr_mult: float | None
    reason: str


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def resolve_session_profile(symbol: str, asset_class: str = "crypto") -> SessionProfile:
    sym = symbol.upper().strip()
    if any(k in sym for k in ("XAU", "GOLD", "XAG", "SILVER")):
        return "CME_METALS"
    if any(k in sym for k in ("BZ", "BRENT", "WTI", "OIL")):
        return "ICE_BRENT"
    if asset_class.lower().strip() == "commodity":
        return "CME_METALS"
    return "CRYPTO_24_7"


def _last_n_business_days(year: int, month: int, n: int = 2) -> set[date]:
    _, last_day = calendar.monthrange(year, month)
    bdays: list[date] = []
    for d in range(last_day, 0, -1):
        dt = date(year, month, d)
        if dt.weekday() < 5:  # Pazartesi=0 .. Cuma=4
            bdays.append(dt)
            if len(bdays) == n:
                break
    return set(bdays)


def is_brent_rollover_window(dt_utc: datetime, last_business_days: int = 2) -> bool:
    """ICE Brent vadeli sözleşmesi her ayın son iş günü vade sonuna girer; son 2 iş günü baz/rollover dikkat penceresidir."""
    dt = _ensure_utc(dt_utc)
    return dt.date() in _last_n_business_days(dt.year, dt.month, n=last_business_days)


def get_session_state(profile: SessionProfile, dt_utc: datetime) -> SessionState:
    dt = _ensure_utc(dt_utc)
    if profile == "CRYPTO_24_7":
        return "OPEN"

    wd = dt.weekday()  # Pzt=0, Sal=1, Çar=2, Per=3, Cum=4, Cmt=5, Paz=6
    hour = dt.hour

    if profile == "CME_METALS":
        # Cuma 21:00 UTC kapanış -> Pazar 22:00 UTC açılış (DST geçişleri için +60 dk açılış koruması)
        if (wd == 4 and hour >= 21) or wd == 5 or (wd == 6 and hour < 22):
            return "CLOSED_WEEKEND"
        if wd == 6 and hour == 22:
            return "OPEN_POST_WEEKEND_GUARD"
        # Günlük CME bakım arası: Pzt-Per 21:00-22:00 UTC
        if wd in (0, 1, 2, 3) and hour == 21:
            return "CLOSED_MAINTENANCE"
        return "OPEN"

    # ICE_BRENT: Cuma 21:00 UTC kapanış -> Pazar 23:00 UTC açılış
    if (wd == 4 and hour >= 21) or wd == 5 or (wd == 6 and hour < 23):
        return "CLOSED_WEEKEND"
    if wd == 6 and hour == 23:
        return "OPEN_POST_WEEKEND_GUARD"
    # Günlük ICE bakım arası: Pzt-Per 22:00-23:00 UTC
    if wd in (0, 1, 2, 3) and hour == 22:
        return "CLOSED_MAINTENANCE"
    return "OPEN"


def evaluate_session_and_freshness(
    *,
    symbol: str,
    now_utc: datetime,
    last_closed_candle_end_utc: datetime,
    asset_class: str = "crypto",
    timeframe_minutes: int = 15,
    stale_multiplier: float = 2.5,
    prev_close: float | None = None,
    curr_open: float | None = None,
    atr: float | None = None,
    gap_pct_threshold: float = 1.0,
    gap_atr_threshold: float = 2.0,
) -> SessionAssessment:
    """Piyasa kapalı ile veri bayat durumunu ayırır; hafta sonu açılış/gap ve BRENT rollover koruması üretir."""
    now = _ensure_utc(now_utc)
    last_end = _ensure_utc(last_closed_candle_end_utc)
    profile = resolve_session_profile(symbol, asset_class=asset_class)
    session_state = get_session_state(profile, now)

    age_minutes = max(0.0, (now - last_end).total_seconds() / 60.0)
    max_fresh_age = float(timeframe_minutes) * float(stale_multiplier)

    rollover_caution = profile == "ICE_BRENT" and is_brent_rollover_window(now)

    gap_pct: float | None = None
    gap_atr_mult: float | None = None
    weekend_gap_detected = False
    if prev_close is not None and curr_open is not None and prev_close > 0:
        abs_gap = abs(curr_open - prev_close)
        gap_pct = round((abs_gap / prev_close) * 100.0, 4)
        if atr is not None and atr > 0:
            gap_atr_mult = round(abs_gap / atr, 4)
        weekend_gap_detected = (gap_pct >= gap_pct_threshold) or (
            gap_atr_mult is not None and gap_atr_mult >= gap_atr_threshold
        )

    if session_state in ("CLOSED_WEEKEND", "CLOSED_MAINTENANCE"):
        return SessionAssessment(
            symbol=symbol,
            profile=profile,
            evaluated_at_utc=now,
            session_state=session_state,
            freshness="MARKET_CLOSED_EXPECTED",
            age_minutes=round(age_minutes, 2),
            should_alert_stale=False,
            allow_new_entries=False,
            rollover_caution=rollover_caution,
            weekend_gap_detected=weekend_gap_detected,
            gap_pct=gap_pct,
            gap_atr_mult=gap_atr_mult,
            reason=f"{profile} geleneksel seansı kapalı ({session_state}); yeni giriş engellendi, bayat alarm bastırıldı.",
        )

    if age_minutes > max_fresh_age:
        return SessionAssessment(
            symbol=symbol,
            profile=profile,
            evaluated_at_utc=now,
            session_state=session_state,
            freshness="STALE_DATA_ALERT",
            age_minutes=round(age_minutes, 2),
            should_alert_stale=True,
            allow_new_entries=False,
            rollover_caution=rollover_caution,
            weekend_gap_detected=weekend_gap_detected,
            gap_pct=gap_pct,
            gap_atr_mult=gap_atr_mult,
            reason=f"Seans açıkken veri bayat: son kapanmış mum {age_minutes:.1f} dk önce (eşik: {max_fresh_age:.1f} dk).",
        )

    if session_state == "OPEN_POST_WEEKEND_GUARD":
        return SessionAssessment(
            symbol=symbol,
            profile=profile,
            evaluated_at_utc=now,
            session_state=session_state,
            freshness="FRESH",
            age_minutes=round(age_minutes, 2),
            should_alert_stale=False,
            allow_new_entries=False,
            rollover_caution=rollover_caution,
            weekend_gap_detected=weekend_gap_detected,
            gap_pct=gap_pct,
            gap_atr_mult=gap_atr_mult,
            reason=f"{profile} hafta sonu açılış koruma penceresi (ilk 60 dk); spread/gap riski nedeniyle yeni giriş kapalı.",
        )

    if weekend_gap_detected:
        return SessionAssessment(
            symbol=symbol,
            profile=profile,
            evaluated_at_utc=now,
            session_state=session_state,
            freshness="FRESH",
            age_minutes=round(age_minutes, 2),
            should_alert_stale=False,
            allow_new_entries=False,
            rollover_caution=rollover_caution,
            weekend_gap_detected=True,
            gap_pct=gap_pct,
            gap_atr_mult=gap_atr_mult,
            reason=f"Açılış/seans gap tespit edildi (gap={gap_pct}%, atr_mult={gap_atr_mult}); yeni giriş durduruldu.",
        )

    note = "BRENT rollover dikkat penceresi aktif." if rollover_caution else "Seans açık ve veri taze."
    return SessionAssessment(
        symbol=symbol,
        profile=profile,
        evaluated_at_utc=now,
        session_state=session_state,
        freshness="FRESH",
        age_minutes=round(age_minutes, 2),
        should_alert_stale=False,
        allow_new_entries=True,
        rollover_caution=rollover_caution,
        weekend_gap_detected=False,
        gap_pct=gap_pct,
        gap_atr_mult=gap_atr_mult,
        reason=note,
    )