"""Proje genelinde kullanılan özel hata (exception) sınıfları.

Özel hata sınıfları kullanmak, hangi katmanda (ayar, veri, risk vb.)
sorun çıktığını net biçimde yakalamayı ve yönetmeyi kolaylaştırır.
"""

from __future__ import annotations


class TradingBotError(Exception):
    """Bot içerisindeki tüm özel hataların temel sınıfı."""


class ConfigError(TradingBotError):
    """YAML veya .env ayarları eksik/hatalı olduğunda fırlatılır."""


class DataError(TradingBotError):
    """Borsa verisi çekilirken veya doğrulanırken sorun çıktığında fırlatılır."""


class RiskLimitError(TradingBotError):
    """Günlük kayıp, kaldıraç veya pozisyon limiti aşıldığında fırlatılır."""


class KillSwitchActiveError(TradingBotError):
    """Acil durdurma (kill switch) aktifken işlem denenirse fırlatılır."""