"""UTC odaklı zaman yardımcıları ve kapanmış mum (candle) kontrolleri.

Temel kural:
- Botun tüm iç hesaplamaları UTC zaman diliminde yapılır.
- Türkiye saati (Europe/Istanbul, UTC+3) yalnızca kullanıcıya gösterimde kullanılır.
- Zaman dilimi bilgisi olmayan (naive) datetime nesneleri hata fırlatır;
  böylece Windows yerel saati ile UTC karışıklığı önlenir.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Desteklenen mum zaman dilimleri ve saniye karşılıkları
TIMEFRAME_TO_SECONDS: dict[str, int] = {
    "15m": 15 * 60,
    "1h": 60 * 60,
    "4h": 4 * 60 * 60,
    "1d": 24 * 60 * 60,
}


def utc_now() -> datetime:
    """Şu anki zamanı timezone bilgili (aware) UTC datetime olarak döndürür."""
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime) -> datetime:
    """Verilen datetime nesnesini UTC'ye çevirir; zaman dilimsiz (naive) ise hata verir.

    Args:
        dt: Zaman dilimi bilgisi içeren datetime nesnesi.

    Returns:
        UTC zaman dilimine dönüştürülmüş datetime nesnesi.

    Raises:
        ValueError: dt nesnesinde tzinfo bilgisi eksikse.
    """
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(
            "Zaman dilimi olmayan (naive) datetime kabul edilmez. "
            "Lütfen timezone.utc ile oluşturun."
        )
    return dt.astimezone(timezone.utc)


def ms_to_utc(timestamp_ms: int) -> datetime:
    """Borsa API'lerinden gelen milisaniye zaman damgasını UTC datetime'a çevirir."""
    return datetime.fromtimestamp(timestamp_ms / 1000.0, tz=timezone.utc)


def utc_to_ms(dt: datetime) -> int:
    """UTC datetime nesnesini tam sayı milisaniye zaman damgasına çevirir."""
    utc_dt = ensure_utc(dt)
    return int(utc_dt.timestamp() * 1000)


def format_for_display(dt: datetime, tz_name: str = "Europe/Istanbul") -> str:
    """UTC zamanı yalnızca ekranda/Telegram'da göstermek için hedef saat dilimine çevirir.

    Args:
        dt: Zaman dilimi bilgili datetime nesnesi.
        tz_name: IANA zaman dilimi adı (varsayılan: Europe/Istanbul).

    Returns:
        Örnek: '2026-12-01 15:00:00 +03' formatında metin.
    """
    utc_dt = ensure_utc(dt)
    try:
        target_tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(
            f"Geçersiz veya sistemde bulunmayan zaman dilimi: {tz_name}"
        ) from exc

    local_dt = utc_dt.astimezone(target_tz)
    return local_dt.strftime("%Y-%m-%d %H:%M:%S %Z")


def get_timeframe_seconds(timeframe: str) -> int:
    """Zaman dilimi metninin (ör. '15m', '4h') saniye karşılığını döndürür."""
    if timeframe not in TIMEFRAME_TO_SECONDS:
        valid = ", ".join(TIMEFRAME_TO_SECONDS.keys())
        raise ValueError(
            f"Desteklenmeyen zaman dilimi: '{timeframe}'. Desteklenenler: {valid}"
        )
    return TIMEFRAME_TO_SECONDS[timeframe]


def get_last_closed_candle_open(
    timeframe: str,
    now_utc: datetime | None = None,
    buffer_seconds: int = 0,
) -> datetime:
    """Kesin olarak kapanmış SON mumun açılış zamanını (UTC) hesaplar.

    Look-ahead bias önlemi: Henüz kapanmamış aktif mumu asla döndürmez.
    buffer_seconds parametresi, mum kapandıktan hemen sonra borsa verisinin
    oturması için güvenlik tamponu bırakır.

    Args:
        timeframe: Mum periyodu ('15m', '1h', '4h', '1d').
        now_utc: Test veya geçmiş analiz için referans UTC zaman (boşsa şu an).
        buffer_seconds: Kapanış sonrası beklenecek güvenlik saniyesi.

    Returns:
        Son kapanmış mumun UTC açılış zamanı.
    """
    if buffer_seconds < 0:
        raise ValueError("buffer_seconds negatif olamaz.")

    interval = get_timeframe_seconds(timeframe)
    current_utc = utc_now() if now_utc is None else ensure_utc(now_utc)

    # Kapanış tamponu düşülerek güvenli referans anı bulunur
    effective_utc = current_utc - timedelta(seconds=buffer_seconds)
    effective_ts = math.floor(effective_utc.timestamp())

    # Şu an açık olan mumun başlangıcı ve bir önceki (kapanmış) mumun başlangıcı
    current_open_ts = (effective_ts // interval) * interval
    last_closed_open_ts = current_open_ts - interval

    return datetime.fromtimestamp(last_closed_open_ts, tz=timezone.utc)


def is_candle_closed(
    candle_open_utc: datetime,
    timeframe: str,
    now_utc: datetime | None = None,
    buffer_seconds: int = 0,
) -> bool:
    """Açılış zamanı verilen mumun (tampon süresi dahil) kapanıp kapanmadığını kontrol eder."""
    if buffer_seconds < 0:
        raise ValueError("buffer_seconds negatif olamaz.")

    interval = get_timeframe_seconds(timeframe)
    open_dt = ensure_utc(candle_open_utc)
    current_utc = utc_now() if now_utc is None else ensure_utc(now_utc)

    candle_close_dt = open_dt + timedelta(seconds=interval)
    effective_now = current_utc - timedelta(seconds=buffer_seconds)

    return effective_now >= candle_close_dt