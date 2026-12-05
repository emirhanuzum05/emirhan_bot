# """Gerçekçi işlem maliyetleri modülü: komisyon, slippage ve 8 saatlik UTC funding.

# Muhasebe kuralı:
# - Slippage doğrudan gerçekleşen giriş/çıkış fiyatına yansıtılır; ayrıca raporlama
#   için dolar bazında takip edilir (bakiye üzerinden çift kesinti yapılmaz).
# - Funding maliyeti: pozitif değer yatırımcının ÖDEDİĞİ maliyeti, negatif değer
#   yatırımcının ALDIĞI fonlama getirisini ifade eder.
# """

# from __future__ import annotations

# from dataclasses import dataclass

# from src.strategy.models import SignalDirection

# EIGHT_HOURS_MS = 8 * 60 * 60 * 1000


# @dataclass(frozen=True)
# class CostModelConfig:
#     """Binance USD-M Futures muhafazakâr maliyet parametreleri."""

#     # Piyasa emri (giriş, stop-loss, süre sonu çıkış) komisyonu (%0.05)
#     taker_fee_rate: float = 0.0005
#     # Limit emir (TP1, TP2, TP3) komisyonu (%0.02)
#     maker_fee_rate: float = 0.0002
#     # Piyasa emirleri için baz puan cinsinden fiyat kayması (3 bps = %0.03)
#     slippage_bps: float = 3.0
#     # TP emirlerinin limit (maker, 0 slippage) olarak dolduğu varsayımı
#     use_maker_for_tp: bool = True
#     # Tarihsel funding kaydı yoksa kullanılacak muhafazakâr 8 saatlik varsayılan oranlar
#     default_crypto_funding_8h: float = 0.0001
#     default_commodity_funding_8h: float = 0.00005


# def apply_slippage(
#     price: float,
#     direction: SignalDirection,
#     is_entry: bool,
#     slippage_bps: float,
# ) -> float:
#     """Piyasa emri kaymasını (slippage) her zaman yatırımcı aleyhine uygular.

#     - LONG giriş (alış)  -> fiyat yukarı kayar
#     - LONG çıkış (satış) -> fiyat aşağı kayar
#     - SHORT giriş (satış)-> fiyat aşağı kayar
#     - SHORT çıkış (alış) -> fiyat yukarı kayar
#     """
#     if price <= 0.0:
#         raise ValueError("Fiyat pozitif olmalıdır.")
#     if slippage_bps <= 0.0:
#         return float(price)

#     slip_factor = slippage_bps / 10_000.0
#     is_buying = (direction == SignalDirection.LONG and is_entry) or (
#         direction == SignalDirection.SHORT and not is_entry
#     )
#     if is_buying:
#         return float(price * (1.0 + slip_factor))
#     return float(price * (1.0 - slip_factor))


# def calculate_commission(notional_usd: float, fee_rate: float) -> float:
#     """İşlem hacmi (notional) üzerinden komisyon tutarını ($) hesaplar."""
#     if notional_usd <= 0.0 or fee_rate <= 0.0:
#         return 0.0
#     return float(notional_usd * fee_rate)


# def calculate_funding_cost(
#     notional_usd: float,
#     direction: SignalDirection,
#     funding_rate: float,
# ) -> float:
#     """Tek bir 8 saatlik funding uzlaşmasının net maliyetini ($) hesaplar.

#     Pozitif sonuç = yatırımcı öder (bakiyeden düşer).
#     Negatif sonuç = yatırımcı tahsil eder (bakiyeye eklenir).
#     """
#     if notional_usd <= 0.0 or funding_rate == 0.0:
#         return 0.0
#     if direction == SignalDirection.LONG:
#         return float(notional_usd * funding_rate)
#     if direction == SignalDirection.SHORT:
#         return float(-notional_usd * funding_rate)
#     return 0.0


# def funding_timestamps_crossed(prev_open_ms: int, curr_open_ms: int) -> list[int]:
#     """(prev_open_ms, curr_open_ms] aralığında geçilen UTC 00:00 / 08:00 / 16:00 anlarını bulur."""
#     if curr_open_ms <= prev_open_ms:
#         return []

#     first_boundary = ((prev_open_ms // EIGHT_HOURS_MS) + 1) * EIGHT_HOURS_MS
#     crossed: list[int] = []
#     ts = first_boundary
#     while ts <= curr_open_ms:
#         crossed.append(ts)
#         ts += EIGHT_HOURS_MS
#     return crossed









"""Gerçekçi işlem maliyetleri modülü: komisyon, slippage ve 8 saatlik UTC funding.

Muhasebe kuralı:
- Slippage doğrudan gerçekleşen giriş/çıkış fiyatına yansıtılır; ayrıca raporlama
  için dolar bazında takip edilir (bakiye üzerinden çift kesinti yapılmaz).
- Funding maliyeti: pozitif değer yatırımcının ÖDEDİĞİ maliyeti, negatif değer
  yatırımcının ALDIĞI fonlama getirisini ifade eder.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.strategy.models import SignalDirection

EIGHT_HOURS_MS = 8 * 60 * 60 * 1000


@dataclass(frozen=True)
class CostModelConfig:
    """Binance USD-M Futures muhafazakâr maliyet parametreleri."""

    # Piyasa emri (giriş, stop-loss, süre sonu çıkış) komisyonu (%0.05)
    taker_fee_rate: float = 0.0005
    # Limit emir (Maker giriş ve TP1, TP2, TP3) komisyonu (%0.02)
    maker_fee_rate: float = 0.0002
    # Piyasa emirleri için baz puan cinsinden fiyat kayması (3 bps = %0.03)
    slippage_bps: float = 3.0
    # TP emirlerinin limit (maker, 0 slippage) olarak dolduğu varsayımı
    use_maker_for_tp: bool = True
    # Tarihsel funding kaydı yoksa kullanılacak yedek 8 saatlik oranlar
    # Emtialarda yapay SHORT avantajı / LONG dezavantajı yaratmamak için nötr 0.0 tutulur.
    default_crypto_funding_8h: float = 0.0001
    default_commodity_funding_8h: float = 0.0


def apply_slippage(
    price: float,
    direction: SignalDirection,
    is_entry: bool,
    slippage_bps: float,
) -> float:
    """Piyasa emri kaymasını (slippage) her zaman yatırımcı aleyhine uygular."""
    if price <= 0.0:
        raise ValueError("Fiyat pozitif olmalıdır.")
    if slippage_bps <= 0.0:
        return float(price)

    slip_factor = slippage_bps / 10_000.0
    is_buying = (direction == SignalDirection.LONG and is_entry) or (
        direction == SignalDirection.SHORT and not is_entry
    )
    if is_buying:
        return float(price * (1.0 + slip_factor))
    return float(price * (1.0 - slip_factor))


def calculate_commission(notional_usd: float, fee_rate: float) -> float:
    """İşlem hacmi (notional) üzerinden komisyon tutarını ($) hesaplar."""
    if notional_usd <= 0.0 or fee_rate <= 0.0:
        return 0.0
    return float(notional_usd * fee_rate)


def calculate_funding_cost(
    notional_usd: float,
    direction: SignalDirection,
    funding_rate: float,
) -> float:
    """Tek bir 8 saatlik funding uzlaşmasının net maliyetini ($) hesaplar."""
    if notional_usd <= 0.0 or funding_rate == 0.0:
        return 0.0
    if direction == SignalDirection.LONG:
        return float(notional_usd * funding_rate)
    if direction == SignalDirection.SHORT:
        return float(-notional_usd * funding_rate)
    return 0.0


def funding_timestamps_crossed(prev_open_ms: int, curr_open_ms: int) -> list[int]:
    """(prev_open_ms, curr_open_ms] aralığında geçilen UTC 00:00 / 08:00 / 16:00 anlarını bulur."""
    if curr_open_ms <= prev_open_ms:
        return []

    first_boundary = ((prev_open_ms // EIGHT_HOURS_MS) + 1) * EIGHT_HOURS_MS
    crossed: list[int] = []
    ts = first_boundary
    while ts <= curr_open_ms:
        crossed.append(ts)
        ts += EIGHT_HOURS_MS
    return crossed