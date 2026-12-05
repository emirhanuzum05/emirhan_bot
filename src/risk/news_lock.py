"""Yüksek etkili makroekonomik olaylar (FOMC, CPI, NFP, EIA, OPEC) için işlem kilidi.

Bu modül Faz 7'de gelecek canlı ekonomik takvim çekicisiyle doğrudan uyumlu olacak
şekilde saf fonksiyon olarak tasarlanmıştır. Tüm zaman karşılaştırmaları UTC'dir.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from src.core.config import AssetProfile
from src.core.time_utils import ensure_utc
from src.risk.models import ScheduledMacroEvent


def check_news_lock(
    asset: str,
    profile: AssetProfile,
    now_utc: datetime,
    events: list[ScheduledMacroEvent] | None,
    minutes_before: int = 30,
    minutes_after: int = 30,
) -> tuple[bool, list[str]]:
    """Mevcut UTC zamanının ilgili varlık için haber kilidi penceresinde olup olmadığını kontrol eder.

    Args:
        asset: Varlık adı (ör. 'GOLD', 'BRENT', 'BTC').
        profile: Varlığın macro_sensitive_events listesini içeren profili.
        now_utc: Kontrol edilen UTC zamanı.
        events: Planlı makroekonomik olay listesi.
        minutes_before: Olaydan kaç dakika önce kilidin başlayacağı.
        minutes_after: Olaydan kaç dakika sonra kilidin kalkacağı.

    Returns:
        (is_clear, lock_reasons): Kilit yoksa (True, []), kilit varsa (False, [gerekçeler]).
    """
    if not events:
        return True, []

    current_utc = ensure_utc(now_utc)
    asset_upper = asset.upper()
    sensitive_types = {e.upper() for e in profile.macro_sensitive_events}
    before_delta = timedelta(minutes=max(0, minutes_before))
    after_delta = timedelta(minutes=max(0, minutes_after))

    reasons: list[str] = []

    for ev in events:
        if ev.impact != "HIGH":
            continue

        # Olayın bu varlığı etkileyip etkilemediğini kontrol et
        explicit_match = bool(ev.affected_assets) and (
            asset_upper in {a.upper() for a in ev.affected_assets}
        )
        type_match = ev.event_type.upper() in sensitive_types

        if not (explicit_match or type_match):
            continue

        event_dt = ensure_utc(ev.event_time_utc)
        lock_start = event_dt - before_delta
        lock_end = event_dt + after_delta

        if lock_start <= current_utc <= lock_end:
            delta_min = (event_dt - current_utc).total_seconds() / 60.0
            timing = (
                f"{abs(delta_min):.0f} dk sonra"
                if delta_min >= 0
                else f"{abs(delta_min):.0f} dk önce"
            )
            reasons.append(
                f"Haber kilidi aktif ({ev.event_type} - {ev.title}): "
                f"Olay zamanı {event_dt.strftime('%Y-%m-%d %H:%M UTC')} ({timing})."
            )

    return len(reasons) == 0, reasons