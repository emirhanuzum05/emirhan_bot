# """Telegram Bot API istemcisi (token maskeleme, 429 retry ve HTML fallback korumalı).

# Güvenlik kuralı:
# Telegram Bot API URL yapısı 'https://api.telegram.org/bot<TOKEN>/method' şeklindedir.
# requests kütüphanesi bir ağ hatası fırlattığında hata mesajının içine tam URL'yi yazar.
# Bu sınıf yakalanan TÜM hata mesajlarından bot token'ını siler; token asla loglara düşmez.
# """

# from __future__ import annotations

# import time
# from dataclasses import dataclass
# from typing import Any

# import requests
# from loguru import logger

# from src.core.exceptions import BotBaseError

# TELEGRAM_API_ROOT = "https://api.telegram.org"
# MAX_TELEGRAM_TEXT_LEN = 3950


# class TelegramError(BotBaseError):
#     """Telegram Bot API iletişim veya yetkilendirme hatası."""


# @dataclass(frozen=True)
# class TelegramIncomingMessage:
#     """Telegram getUpdates üzerinden gelen sadeleştirilmiş metin mesajı."""

#     update_id: int
#     chat_id: str
#     sender_username: str
#     text: str


# class TelegramClient:
#     """Telegram Bot API ile güvenli haberleşen senkron HTTP istemcisi."""

#     def __init__(
#         self,
#         bot_token: str | None,
#         default_chat_id: str | None = None,
#         timeout_seconds: float = 15.0,
#         max_retries: int = 2,
#         session: requests.Session | None = None,
#     ) -> None:
#         self.bot_token = bot_token.strip() if bot_token else ""
#         self.default_chat_id = str(default_chat_id).strip() if default_chat_id else ""
#         self.timeout_seconds = timeout_seconds
#         self.max_retries = max_retries
#         self._session = session or requests.Session()

#     @property
#     def is_configured(self) -> bool:
#         """Bot token ve varsayılan chat_id tanımlıysa True döner."""
#         return bool(self.bot_token and self.default_chat_id)

#     def _sanitize(self, text: str) -> str:
#         """Hata mesajları içindeki bot token'ını kesin olarak maskeler."""
#         if self.bot_token and self.bot_token in text:
#             return text.replace(self.bot_token, "***MASKED_TOKEN***")
#         return text

#     def _endpoint(self, method: str) -> str:
#         if not self.bot_token:
#             raise TelegramError("TELEGRAM_BOT_TOKEN tanımlı değil.")
#         return f"{TELEGRAM_API_ROOT}/bot{self.bot_token}/{method}"

#     def _post_json(
#         self,
#         method: str,
#         payload: dict[str, Any],
#         timeout: float | None = None,
#     ) -> dict[str, Any]:
#         """Telegram API'ye retry ve rate-limit (429) destekli POST isteği atar."""
#         url = self._endpoint(method)
#         req_timeout = self.timeout_seconds if timeout is None else timeout

#         for attempt in range(self.max_retries + 1):
#             try:
#                 resp = self._session.post(url, json=payload, timeout=req_timeout)
#             except requests.RequestException as exc:
#                 safe_msg = self._sanitize(str(exc))
#                 if attempt < self.max_retries:
#                     time.sleep(1.5 * (attempt + 1))
#                     continue
#                 raise TelegramError(f"Telegram ağ hatası ({method}): {safe_msg}") from None

#             if resp.status_code == 429:
#                 retry_after = 3.0
#                 try:
#                     body = resp.json()
#                     retry_after = float(
#                         body.get("parameters", {}).get("retry_after", retry_after)
#                     )
#                 except ValueError:
#                     pass
#                 if attempt < self.max_retries:
#                     logger.warning("Telegram 429 rate-limit; {} sn bekleniyor...", retry_after)
#                     time.sleep(min(retry_after, 15.0))
#                     continue
#                 raise TelegramError("Telegram API rate-limit (429) aşıldı.")

#             try:
#                 data = resp.json()
#             except ValueError:
#                 raise TelegramError(
#                     f"Telegram geçersiz JSON yanıtı (HTTP {resp.status_code})."
#                 ) from None

#             if resp.status_code == 200 and data.get("ok") is True:
#                 return data

#             desc = self._sanitize(str(data.get("description", f"HTTP {resp.status_code}")))
#             raise TelegramError(f"Telegram API hatası ({method}): {desc}")

#         raise TelegramError(f"Telegram isteği tamamlanamadı ({method}).")

#     def get_me(self) -> dict[str, Any]:
#         """Bot kimliğini ve token geçerliliğini doğrular."""
#         data = self._post_json("getMe", {})
#         result = data.get("result", {})
#         return result if isinstance(result, dict) else {}

#     def send_message(
#         self,
#         text: str,
#         chat_id: str | None = None,
#         parse_mode: str | None = "HTML",
#         disable_web_page_preview: bool = True,
#     ) -> int | None:
#         """Belirtilen sohbete mesaj gönderir ve Telegram message_id değerini döndürür."""
#         target_chat = str(chat_id or self.default_chat_id).strip()
#         if not target_chat:
#             raise TelegramError("TELEGRAM_CHAT_ID tanımlı değil.")

#         safe_text = text[:MAX_TELEGRAM_TEXT_LEN]
#         payload: dict[str, Any] = {
#             "chat_id": target_chat,
#             "text": safe_text,
#             "disable_web_page_preview": disable_web_page_preview,
#         }
#         if parse_mode:
#             payload["parse_mode"] = parse_mode

#         try:
#             data = self._post_json("sendMessage", payload)
#         except TelegramError as exc:
#             # HTML ayrıştırma hatası olursa düz metin olarak tekrar dene ki sinyal kaybolmasın
#             if parse_mode == "HTML" and "parse entities" in str(exc).lower():
#                 logger.warning("Telegram HTML ayrıştırma hatası; düz metin ile tekrar gönderiliyor.")
#                 payload.pop("parse_mode", None)
#                 data = self._post_json("sendMessage", payload)
#             else:
#                 raise

#         result = data.get("result", {})
#         if isinstance(result, dict) and "message_id" in result:
#             return int(result["message_id"])
#         return None

#     def get_updates(
#         self,
#         offset: int | None = None,
#         timeout_seconds: int = 10,
#     ) -> list[TelegramIncomingMessage]:
#         """Bot'a gelen yeni metin mesajlarını çeker."""
#         payload: dict[str, Any] = {
#             "timeout": max(0, int(timeout_seconds)),
#             "allowed_updates": ["message"],
#         }
#         if offset is not None:
#             payload["offset"] = int(offset)

#         data = self._post_json(
#             "getUpdates",
#             payload,
#             timeout=float(timeout_seconds) + 5.0,
#         )
#         raw_updates = data.get("result", [])
#         if not isinstance(raw_updates, list):
#             return []

#         messages: list[TelegramIncomingMessage] = []
#         for upd in raw_updates:
#             if not isinstance(upd, dict) or "update_id" not in upd:
#                 continue
#             msg = upd.get("message")
#             if not isinstance(msg, dict):
#                 continue
#             text = msg.get("text")
#             chat = msg.get("chat", {})
#             if not isinstance(text, str) or not isinstance(chat, dict) or "id" not in chat:
#                 continue

#             sender = msg.get("from", {})
#             username = (
#                 str(sender.get("username", ""))
#                 if isinstance(sender, dict)
#                 else ""
#             )
#             messages.append(
#                 TelegramIncomingMessage(
#                     update_id=int(upd["update_id"]),
#                     chat_id=str(chat["id"]).strip(),
#                     sender_username=username,
#                     text=text.strip(),
#                 )
#             )

#         return messages


























"""Telegram Bot API istemcisi (token maskeleme, 429 retry ve HTML fallback korumalı).

Güvenlik kuralı:
Telegram Bot API URL yapısı 'https://api.telegram.org/bot<TOKEN>/method' şeklindedir.
requests kütüphanesi bir ağ hatası fırlattığında hata mesajının içine tam URL'yi yazar.
Bu sınıf yakalanan TÜM hata mesajlarından bot token'ını siler; token asla loglara düşmez.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import requests
from loguru import logger

TELEGRAM_API_ROOT = "https://api.telegram.org"
MAX_TELEGRAM_TEXT_LEN = 3950


class TelegramError(Exception):
    """Telegram Bot API iletişim veya yetkilendirme hatası."""


@dataclass(frozen=True)
class TelegramIncomingMessage:
    """Telegram getUpdates üzerinden gelen sadeleştirilmiş metin mesajı."""

    update_id: int
    chat_id: str
    sender_username: str
    text: str


class TelegramClient:
    """Telegram Bot API ile güvenli haberleşen senkron HTTP istemcisi."""

    def __init__(
        self,
        bot_token: str | None,
        default_chat_id: str | None = None,
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        session: requests.Session | None = None,
    ) -> None:
        self.bot_token = bot_token.strip() if bot_token else ""
        self.default_chat_id = str(default_chat_id).strip() if default_chat_id else ""
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self._session = session or requests.Session()

    @property
    def is_configured(self) -> bool:
        """Bot token ve varsayılan chat_id tanımlıysa True döner."""
        return bool(self.bot_token and self.default_chat_id)

    def _sanitize(self, text: str) -> str:
        """Hata mesajları içindeki bot token'ını kesin olarak maskeler."""
        if self.bot_token and self.bot_token in text:
            return text.replace(self.bot_token, "***MASKED_TOKEN***")
        return text

    def _endpoint(self, method: str) -> str:
        if not self.bot_token:
            raise TelegramError("TELEGRAM_BOT_TOKEN tanımlı değil.")
        return f"{TELEGRAM_API_ROOT}/bot{self.bot_token}/{method}"

    def _post_json(
        self,
        method: str,
        payload: dict[str, Any],
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Telegram API'ye retry ve rate-limit (429) destekli POST isteği atar."""
        url = self._endpoint(method)
        req_timeout = self.timeout_seconds if timeout is None else timeout

        for attempt in range(self.max_retries + 1):
            try:
                resp = self._session.post(url, json=payload, timeout=req_timeout)
            except requests.RequestException as exc:
                safe_msg = self._sanitize(str(exc))
                if attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise TelegramError(f"Telegram ağ hatası ({method}): {safe_msg}") from None

            if resp.status_code == 429:
                retry_after = 3.0
                try:
                    body = resp.json()
                    retry_after = float(
                        body.get("parameters", {}).get("retry_after", retry_after)
                    )
                except ValueError:
                    pass
                if attempt < self.max_retries:
                    logger.warning("Telegram 429 rate-limit; {} sn bekleniyor...", retry_after)
                    time.sleep(min(retry_after, 15.0))
                    continue
                raise TelegramError("Telegram API rate-limit (429) aşıldı.")

            try:
                data = resp.json()
            except ValueError:
                raise TelegramError(
                    f"Telegram geçersiz JSON yanıtı (HTTP {resp.status_code})."
                ) from None

            if resp.status_code == 200 and data.get("ok") is True:
                return data

            desc = self._sanitize(str(data.get("description", f"HTTP {resp.status_code}")))
            raise TelegramError(f"Telegram API hatası ({method}): {desc}")

        raise TelegramError(f"Telegram isteği tamamlanamadı ({method}).")

    def get_me(self) -> dict[str, Any]:
        """Bot kimliğini ve token geçerliliğini doğrular."""
        data = self._post_json("getMe", {})
        result = data.get("result", {})
        return result if isinstance(result, dict) else {}

    def send_message(
        self,
        text: str,
        chat_id: str | None = None,
        parse_mode: str | None = "HTML",
        disable_web_page_preview: bool = True,
    ) -> int | None:
        """Belirtilen sohbete mesaj gönderir ve Telegram message_id değerini döndürür."""
        target_chat = str(chat_id or self.default_chat_id).strip()
        if not target_chat:
            raise TelegramError("TELEGRAM_CHAT_ID tanımlı değil.")

        safe_text = text[:MAX_TELEGRAM_TEXT_LEN]
        payload: dict[str, Any] = {
            "chat_id": target_chat,
            "text": safe_text,
            "disable_web_page_preview": disable_web_page_preview,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode

        try:
            data = self._post_json("sendMessage", payload)
        except TelegramError as exc:
            if parse_mode == "HTML" and "parse entities" in str(exc).lower():
                logger.warning("Telegram HTML ayrıştırma hatası; düz metin ile tekrar gönderiliyor.")
                payload.pop("parse_mode", None)
                data = self._post_json("sendMessage", payload)
            else:
                raise

        result = data.get("result", {})
        if isinstance(result, dict) and "message_id" in result:
            return int(result["message_id"])
        return None

    def get_updates(
        self,
        offset: int | None = None,
        timeout_seconds: int = 10,
    ) -> list[TelegramIncomingMessage]:
        """Bot'a gelen yeni metin mesajlarını çeker."""
        payload: dict[str, Any] = {
            "timeout": max(0, int(timeout_seconds)),
            "allowed_updates": ["message"],
        }
        if offset is not None:
            payload["offset"] = int(offset)

        data = self._post_json(
            "getUpdates",
            payload,
            timeout=float(timeout_seconds) + 5.0,
        )
        raw_updates = data.get("result", [])
        if not isinstance(raw_updates, list):
            return []

        messages: list[TelegramIncomingMessage] = []
        for upd in raw_updates:
            if not isinstance(upd, dict) or "update_id" not in upd:
                continue
            msg = upd.get("message")
            if not isinstance(msg, dict):
                continue
            text = msg.get("text")
            chat = msg.get("chat", {})
            if not isinstance(text, str) or not isinstance(chat, dict) or "id" not in chat:
                continue

            sender = msg.get("from", {})
            username = (
                str(sender.get("username", ""))
                if isinstance(sender, dict)
                else ""
            )
            messages.append(
                TelegramIncomingMessage(
                    update_id=int(upd["update_id"]),
                    chat_id=str(chat["id"]).strip(),
                    sender_username=username,
                    text=text.strip(),
                )
            )

        return messages