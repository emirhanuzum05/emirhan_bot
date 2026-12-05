"""Sinyal motoru veri modelleri (LONG / SHORT / NO_TRADE, skor dökümü, MTF uyumu).

Her sinyal kaydı açıklanabilir ve denetlenebilir olmalıdır:
- Hangi indikatörler puan verdi / kırdı?
- Zaman dilimleri (1d, 4h, 1h, 15m) ne durumdaydı?
- Giriş bölgesi, Stop-Loss, TP1/TP2/TP3 ve geçersizlik koşulu nedir?
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Literal


class SignalDirection(str, Enum):
    """Sinyal motorunun üretebileceği 3 geçerli karar durumu."""

    LONG = "LONG"
    SHORT = "SHORT"
    NO_TRADE = "NO_TRADE"


@dataclass(frozen=True)
class CategoryScore:
    """Tek bir skor kategorisinin (trend, momentum vb.) 0-100 puanı ve gerekçeleri."""

    name: str
    score: float
    weight: float
    reasons: list[str] = field(default_factory=list)

    @property
    def weighted_contribution(self) -> float:
        """Bu kategorinin toplam skora ağırlıklı katkısı."""
        return self.score * self.weight


@dataclass(frozen=True)
class MTFAlignment:
    """Çoklu zaman dilimi (1d, 4h, 1h, 15m) yön ve rejim hizalama özeti."""

    macro_1d_bias: int  # +1 yükseliş, -1 düşüş, 0 nötr/yatay
    macro_4h_bias: int
    setup_1h_bias: int
    entry_15m_bias: int
    macro_1d_regime: str
    macro_4h_regime: str
    setup_1h_regime: str
    entry_15m_regime: str
    allowed_direction: SignalDirection
    alignment_level: Literal["FULL_ALIGN", "PARTIAL_ALIGN", "CONFLICT", "NEUTRAL"]
    summary: str


@dataclass(frozen=True)
class TradeSignal:
    """Sinyal motorunun ürettiği tam ve açıklanabilir karar nesnesi.

    Not: position_size ve kesin risk bazlı recommended_leverage değerleri Faz 5
    Risk Yöneticisi tarafından hesap bakiyesi ve likidasyon kontrolüyle kesinleştirilir.
    Faz 4 aşamasında varlık profilinin üst kaldıraç sınırı bilgi amaçlı paylaşılır.
    """

    asset: str
    symbol: str
    asset_class: Literal["crypto", "commodity"]
    direction: SignalDirection
    score: float
    confidence_label: Literal["STRONG", "MODERATE", "NONE"]
    mtf_alignment: MTFAlignment
    category_scores: dict[str, CategoryScore]

    # Fiyat seviyeleri (NO_TRADE durumunda None olur)
    entry_price: float | None
    entry_zone_low: float | None
    entry_zone_high: float | None
    stop_loss: float | None
    tp1: float | None
    tp2: float | None
    tp3: float | None
    stop_distance_pct: float | None
    rr_tp1: float | None
    rr_tp2: float | None
    rr_tp3: float | None

    # Risk ön bilgileri (Faz 5 Risk Yöneticisi tarafından kesinleştirilir)
    risk_per_trade_pct: float
    max_leverage_cap: int
    recommended_leverage: int | None = None
    position_size: float | None = None

    # Açıklanabilirlik ve zaman damgaları (tümü UTC)
    reasons: list[str] = field(default_factory=list)
    veto_reasons: list[str] = field(default_factory=list)
    invalidation_condition: str = ""
    candle_time_utc: datetime | None = None
    generated_at_utc: datetime | None = None
    valid_until_utc: datetime | None = None

    @property
    def is_actionable(self) -> bool:
        """LONG veya SHORT aksiyon sinyali ise True, NO_TRADE ise False."""
        return self.direction in (SignalDirection.LONG, SignalDirection.SHORT)