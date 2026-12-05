# """Yüksek etkili makroekonomik takvim (FOMC, CPI, NFP, EIA_CRUDE, OPEC) sağlayıcısı.

# Kaynak mimarisi:
# 1. Otomatik EIA Takvimi (Sıfır dış bağımlılık): ABD Enerji Bilgi İdaresi (EIA)
#    haftalık ham petrol stok verisi her Çarşamba 10:30 New York yerel saatinde
#    (America/New_York -> yaz/kış saati otomatik UTC'ye çevrilir) açıklanır.
# 2. Ücretsiz Haftalık Takvim Beslemesi (FairEconomy JSON): USD merkezli FOMC, CPI,
#    NFP ve OPEC olaylarını çeker; başarısız olursa sessizce yedek katmana geçer.
# 3. Yerel Manuel Takvim (data/macro_events.json): Kullanıcının özel tarihleri
#    (ör. OPEC toplantısı, özel merkez bankası konuşması) ekleyebileceği JSON dosyası.

# Üretilen tüm olaylar Faz 5 RiskManager'ın doğrudan kabul ettiği ScheduledMacroEvent
# formatındadır.
# """

# from __future__ import annotations

# import json
# from datetime import datetime, time, timedelta, timezone
# from pathlib import Path
# from typing import Any
# from zoneinfo import ZoneInfo

# import requests
# from loguru import logger

# from src.core.time_utils import ensure_utc, utc_now
# from src.risk.models import ScheduledMacroEvent

# FAIRECONOMY_WEEKLY_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"


# def _classify_macro_event_type(title: str, country: str) -> str | None:
#     """Takvim başlığından botun tanıdığı standart olay kodunu çıkarır."""
#     low = title.lower()
#     ctry = country.upper()

#     if "opec" in low:
#         return "OPEC"
#     if "crude oil inventories" in low or "eia" in low:
#         return "EIA_CRUDE"
#     if ctry == "USD":
#         if "fomc" in low or "federal funds rate" in low or "fed chair" in low:
#             return "FOMC"
#         if "cpi" in low or "consumer price index" in low:
#             return "CPI"
#         if "non-farm" in low or "nonfarm" in low or "payroll" in low:
#             return "NFP"
#     return None


# def generate_weekly_eia_events(
#     ref_utc: datetime,
#     weeks_ahead: int = 2,
# ) -> list[ScheduledMacroEvent]:
#     """Her Çarşamba 10:30 America/New_York saatindeki EIA petrol stok verisi olaylarını üretir."""
#     current_utc = ensure_utc(ref_utc)
#     ny_tz = ZoneInfo("America/New_York")
#     ny_now = current_utc.astimezone(ny_tz)

#     # Bu haftanın Çarşambasını bul (weekday: 0=Pzt .. 2=Çar)
#     days_to_wed = 2 - ny_now.weekday()
#     base_wed_date = ny_now.date() + timedelta(days=days_to_wed)

#     events: list[ScheduledMacroEvent] = []
#     for w in range(-1, weeks_ahead + 1):
#         target_date = base_wed_date + timedelta(weeks=w)
#         ny_event_dt = datetime.combine(target_date, time(10, 30), tzinfo=ny_tz)
#         utc_event_dt = ny_event_dt.astimezone(timezone.utc)
#         events.append(
#             ScheduledMacroEvent(
#                 event_type="EIA_CRUDE",
#                 title="EIA Haftalık Ham Petrol Stokları (Otomatik Takvim)",
#                 event_time_utc=utc_event_dt,
#                 impact="HIGH",
#                 affected_assets=("BRENT",),
#             )
#         )
#     return events


# def load_manual_macro_events(json_path: Path | str) -> list[ScheduledMacroEvent]:
#     """Yerel JSON dosyasından özel makro etkinlikleri okur (dosya yoksa boş liste döner)."""
#     path = Path(json_path)
#     if not path.exists():
#         return []

#     try:
#         raw_list = json.loads(path.read_text(encoding="utf-8"))
#     except (OSError, ValueError) as exc:
#         logger.warning("Manuel makro takvim dosyası okunamadı ({}): {}", path, exc)
#         return []

#     if not isinstance(raw_list, list):
#         return []

#     events: list[ScheduledMacroEvent] = []
#     for item in raw_list:
#         if not isinstance(item, dict):
#             continue
#         try:
#             dt = datetime.fromisoformat(str(item["event_time_utc"]))
#             if dt.tzinfo is None:
#                 dt = dt.replace(tzinfo=timezone.utc)
#             else:
#                 dt = dt.astimezone(timezone.utc)
#             affected = tuple(str(a).upper() for a in item.get("affected_assets", []))
#             events.append(
#                 ScheduledMacroEvent(
#                     event_type=str(item["event_type"]).upper(),
#                     title=str(item.get("title", item["event_type"])),
#                     event_time_utc=dt,
#                     impact=str(item.get("impact", "HIGH")).upper(),  # type: ignore[arg-type]
#                     affected_assets=affected,
#                 )
#             )
#         except (KeyError, ValueError) as exc:
#             logger.warning("Geçersiz manuel etkinlik kaydı atlandı: {}", exc)

#     return events


# class EconomicCalendarProvider:
#     """Otomatik EIA, ücretsiz haftalık besleme ve manuel takvimi birleştiren sağlayıcı."""

#     def __init__(
#         self,
#         enable_auto_eia: bool = True,
#         enable_public_feed: bool = True,
#         manual_events_path: Path | str = Path("data/macro_events.json"),
#         timeout_seconds: float = 10.0,
#         session: requests.Session | None = None,
#     ) -> None:
#         self.enable_auto_eia = enable_auto_eia
#         self.enable_public_feed = enable_public_feed
#         self.manual_events_path = Path(manual_events_path)
#         self.timeout_seconds = timeout_seconds
#         self._session = session or requests.Session()

#     def _fetch_public_weekly_feed(self) -> list[ScheduledMacroEvent]:
#         """FairEconomy ücretsiz haftalık JSON beslemesinden yüksek etkili olayları çeker."""
#         if not self.enable_public_feed:
#             return []

#         try:
#             resp = self._session.get(
#                 FAIRECONOMY_WEEKLY_URL,
#                 headers={"User-Agent": "QuantSignalBot/1.0"},
#                 timeout=self.timeout_seconds,
#             )
#             if resp.status_code != 200:
#                 logger.warning(
#                     "Ücretsiz takvim beslemesi HTTP {} döndü (yedek kaynaklar aktif).",
#                     resp.status_code,
#                 )
#                 return []
#             payload: Any = resp.json()
#         except (requests.RequestException, ValueError) as exc:
#             logger.warning("Ücretsiz takvim beslemesine erişilemedi: {}", exc)
#             return []

#         if not isinstance(payload, list):
#             return []

#         events: list[ScheduledMacroEvent] = []
#         for item in payload:
#             if not isinstance(item, dict):
#                 continue
#             impact_raw = str(item.get("impact", "")).upper()
#             if impact_raw != "HIGH":
#                 continue

#             title = str(item.get("title", "")).strip()
#             country = str(item.get("country", "")).strip()
#             ev_type = _classify_macro_event_type(title, country)
#             if ev_type is None:
#                 continue

#             date_str = str(item.get("date", "")).strip()
#             if not date_str:
#                 continue

#             try:
#                 dt = datetime.fromisoformat(date_str)
#                 if dt.tzinfo is None:
#                     dt = dt.replace(tzinfo=timezone.utc)
#                 else:
#                     dt = dt.astimezone(timezone.utc)
#             except ValueError:
#                 continue

#             events.append(
#                 ScheduledMacroEvent(
#                     event_type=ev_type,
#                     title=title,
#                     event_time_utc=dt,
#                     impact="HIGH",
#                 )
#             )

#         return events

#     def get_upcoming_and_recent_events(
#         self,
#         now_utc: datetime | None = None,
#         window_hours_before: int = 24,
#         window_hours_after: int = 72,
#     ) -> list[ScheduledMacroEvent]:
#         """Belirtilen zaman penceresindeki tüm tekilleştirilmiş HIGH etkili olayları döndürür."""
#         ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
#         min_dt = ref_utc - timedelta(hours=window_hours_before)
#         max_dt = ref_utc + timedelta(hours=window_hours_after)

#         raw_events: list[ScheduledMacroEvent] = []
#         if self.enable_auto_eia:
#             raw_events.extend(generate_weekly_eia_events(ref_utc, weeks_ahead=2))
#         raw_events.extend(self._fetch_public_weekly_feed())
#         raw_events.extend(load_manual_macro_events(self.manual_events_path))

#         # Aynı olay türü + yakın saat (15 dk içinde) tekrarlarını tekilleştir
#         filtered: list[ScheduledMacroEvent] = []
#         seen_keys: set[tuple[str, int]] = set()

#         for ev in sorted(raw_events, key=lambda e: e.event_time_utc):
#             ev_dt = ensure_utc(ev.event_time_utc)
#             if not (min_dt <= ev_dt <= max_dt):
#                 continue
#             bucket_15m = int(ev_dt.timestamp()) // 900
#             dedup_key = (ev.event_type.upper(), bucket_15m)
#             if dedup_key in seen_keys:
#                 continue
#             seen_keys.add(dedup_key)
#             filtered.append(ev)

#         return filtered














"""Yüksek etkili makroekonomik takvim (FOMC, CPI, NFP, EIA_CRUDE, OPEC) sağlayıcısı.

Kaynak mimarisi:
1. Otomatik EIA Takvimi (Sıfır dış bağımlılık): ABD Enerji Bilgi İdaresi (EIA)
   haftalık ham petrol stok verisi her Çarşamba 10:30 New York yerel saatinde
   (America/New_York -> yaz/kış saati otomatik UTC'ye çevrilir) açıklanır.
2. Ücretsiz Haftalık Takvim Beslemesi (FairEconomy JSON + Yerel Önbellek):
   Rate-limit (HTTP 429) yememek için çekilen haftalık besleme yerel JSON
   dosyasında önbelleğe alınır.
3. Yerel Manuel Takvim (data/macro_events.json): Özel tarihlerin eklendiği dosya.
"""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests
from loguru import logger

from src.core.time_utils import ensure_utc, ms_to_utc, utc_now, utc_to_ms
from src.risk.models import ScheduledMacroEvent

FAIRECONOMY_WEEKLY_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"


def _classify_macro_event_type(title: str, country: str) -> str | None:
    """Takvim başlığından botun tanıdığı standart olay kodunu çıkarır."""
    low = title.lower()
    ctry = country.upper()

    if "opec" in low:
        return "OPEC"
    if "crude oil inventories" in low or "eia" in low:
        return "EIA_CRUDE"
    if ctry == "USD":
        if "fomc" in low or "federal funds rate" in low or "fed chair" in low:
            return "FOMC"
        if "cpi" in low or "consumer price index" in low:
            return "CPI"
        if "non-farm" in low or "nonfarm" in low or "payroll" in low:
            return "NFP"
    return None


def generate_weekly_eia_events(
    ref_utc: datetime,
    weeks_ahead: int = 2,
) -> list[ScheduledMacroEvent]:
    """Her Çarşamba 10:30 America/New_York saatindeki EIA petrol stok verisi olaylarını üretir."""
    current_utc = ensure_utc(ref_utc)
    ny_tz = ZoneInfo("America/New_York")
    ny_now = current_utc.astimezone(ny_tz)

    days_to_wed = 2 - ny_now.weekday()
    base_wed_date = ny_now.date() + timedelta(days=days_to_wed)

    events: list[ScheduledMacroEvent] = []
    for w in range(-1, weeks_ahead + 1):
        target_date = base_wed_date + timedelta(weeks=w)
        ny_event_dt = datetime.combine(target_date, time(10, 30), tzinfo=ny_tz)
        utc_event_dt = ny_event_dt.astimezone(timezone.utc)
        events.append(
            ScheduledMacroEvent(
                event_type="EIA_CRUDE",
                title="EIA Haftalık Ham Petrol Stokları (Otomatik Takvim)",
                event_time_utc=utc_event_dt,
                impact="HIGH",
                affected_assets=("BRENT",),
            )
        )
    return events


def load_manual_macro_events(json_path: Path | str) -> list[ScheduledMacroEvent]:
    """Yerel JSON dosyasından özel makro etkinlikleri okur (dosya yoksa boş liste döner)."""
    path = Path(json_path)
    if not path.exists():
        return []

    try:
        raw_list = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Manuel makro takvim dosyası okunamadı ({}): {}", path, exc)
        return []

    if not isinstance(raw_list, list):
        return []

    events: list[ScheduledMacroEvent] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        try:
            dt = datetime.fromisoformat(str(item["event_time_utc"]))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            else:
                dt = dt.astimezone(timezone.utc)
            affected = tuple(str(a).upper() for a in item.get("affected_assets", []))
            events.append(
                ScheduledMacroEvent(
                    event_type=str(item["event_type"]).upper(),
                    title=str(item.get("title", item["event_type"])),
                    event_time_utc=dt,
                    impact=str(item.get("impact", "HIGH")).upper(),  # type: ignore[arg-type]
                    affected_assets=affected,
                )
            )
        except (KeyError, ValueError) as exc:
            logger.warning("Geçersiz manuel etkinlik kaydı atlandı: {}", exc)

    return events


class EconomicCalendarProvider:
    """Otomatik EIA, önbellekli ücretsiz haftalık besleme ve manuel takvimi birleştirir."""

    def __init__(
        self,
        enable_auto_eia: bool = True,
        enable_public_feed: bool = True,
        manual_events_path: Path | str = Path("data/macro_events.json"),
        timeout_seconds: float = 10.0,
        session: requests.Session | None = None,
        cache_path: Path | str | None = None,
        cache_ttl_minutes: int = 60,
    ) -> None:
        self.enable_auto_eia = enable_auto_eia
        self.enable_public_feed = enable_public_feed
        self.manual_events_path = Path(manual_events_path)
        self.timeout_seconds = timeout_seconds
        self._session = session or requests.Session()
        self.cache_path = Path(cache_path) if cache_path is not None else None
        self.cache_ttl_minutes = max(1, int(cache_ttl_minutes))

    def _read_feed_cache(
        self,
        ref_utc: datetime,
        max_age_minutes: int,
    ) -> list[ScheduledMacroEvent] | None:
        if self.cache_path is None or not self.cache_path.exists():
            return None
        try:
            blob = json.loads(self.cache_path.read_text(encoding="utf-8"))
            fetched_ms = int(blob["fetched_at_ms"])
            age_min = (utc_to_ms(ref_utc) - fetched_ms) / 60_000.0
            if age_min > max_age_minutes:
                return None
            events: list[ScheduledMacroEvent] = []
            for item in blob.get("events", []):
                events.append(
                    ScheduledMacroEvent(
                        event_type=str(item["event_type"]),
                        title=str(item["title"]),
                        event_time_utc=ms_to_utc(int(item["event_time_ms"])),
                        impact="HIGH",
                    )
                )
            return events
        except (OSError, KeyError, ValueError, TypeError):
            return None

    def _write_feed_cache(
        self,
        ref_utc: datetime,
        events: list[ScheduledMacroEvent],
    ) -> None:
        if self.cache_path is None:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "fetched_at_ms": utc_to_ms(ref_utc),
                "events": [
                    {
                        "event_type": ev.event_type,
                        "title": ev.title,
                        "event_time_ms": utc_to_ms(ev.event_time_utc),
                    }
                    for ev in events
                ],
            }
            self.cache_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.debug("Takvim önbelleği yazılamadı: {}", exc)

    def _fetch_public_weekly_feed(self, ref_utc: datetime) -> list[ScheduledMacroEvent]:
        """FairEconomy ücretsiz haftalık JSON beslemesinden yüksek etkili olayları çeker."""
        if not self.enable_public_feed:
            return []

        cached = self._read_feed_cache(ref_utc, max_age_minutes=self.cache_ttl_minutes)
        if cached is not None:
            return cached

        try:
            resp = self._session.get(
                FAIRECONOMY_WEEKLY_URL,
                headers={"User-Agent": "QuantSignalBot/1.0"},
                timeout=self.timeout_seconds,
            )
            if resp.status_code != 200:
                logger.warning(
                    "Ücretsiz takvim beslemesi HTTP {} döndü (önbellek/yedek kaynaklar aktif).",
                    resp.status_code,
                )
                stale_cached = self._read_feed_cache(ref_utc, max_age_minutes=24 * 60)
                return stale_cached if stale_cached is not None else []
            payload: Any = resp.json()
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Ücretsiz takvim beslemesine erişilemedi: {}", exc)
            stale_cached = self._read_feed_cache(ref_utc, max_age_minutes=24 * 60)
            return stale_cached if stale_cached is not None else []

        if not isinstance(payload, list):
            return []

        events: list[ScheduledMacroEvent] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            impact_raw = str(item.get("impact", "")).upper()
            if impact_raw != "HIGH":
                continue

            title = str(item.get("title", "")).strip()
            country = str(item.get("country", "")).strip()
            ev_type = _classify_macro_event_type(title, country)
            if ev_type is None:
                continue

            date_str = str(item.get("date", "")).strip()
            if not date_str:
                continue

            try:
                dt = datetime.fromisoformat(date_str)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                else:
                    dt = dt.astimezone(timezone.utc)
            except ValueError:
                continue

            events.append(
                ScheduledMacroEvent(
                    event_type=ev_type,
                    title=title,
                    event_time_utc=dt,
                    impact="HIGH",
                )
            )

        self._write_feed_cache(ref_utc, events)
        return events

    def get_upcoming_and_recent_events(
        self,
        now_utc: datetime | None = None,
        window_hours_before: int = 24,
        window_hours_after: int = 72,
    ) -> list[ScheduledMacroEvent]:
        """Belirtilen zaman penceresindeki tüm tekilleştirilmiş HIGH etkili olayları döndürür."""
        ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
        min_dt = ref_utc - timedelta(hours=window_hours_before)
        max_dt = ref_utc + timedelta(hours=window_hours_after)

        raw_events: list[ScheduledMacroEvent] = []
        if self.enable_auto_eia:
            raw_events.extend(generate_weekly_eia_events(ref_utc, weeks_ahead=2))
        raw_events.extend(self._fetch_public_weekly_feed(ref_utc))
        raw_events.extend(load_manual_macro_events(self.manual_events_path))

        filtered: list[ScheduledMacroEvent] = []
        seen_keys: set[tuple[str, int]] = set()

        for ev in sorted(raw_events, key=lambda e: e.event_time_utc):
            ev_dt = ensure_utc(ev.event_time_utc)
            if not (min_dt <= ev_dt <= max_dt):
                continue
            bucket_15m = int(ev_dt.timestamp()) // 900
            dedup_key = (ev.event_type.upper(), bucket_15m)
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            filtered.append(ev)

        return filtered