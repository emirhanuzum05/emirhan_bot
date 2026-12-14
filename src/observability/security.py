from __future__ import annotations

import hmac
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

CommandKind = Literal["READ_ONLY", "MUTATING", "UNKNOWN"]

READ_ONLY_COMMANDS = frozenset(
    {
        "/start",
        "/help",
        "/yardim",
        "/durum",
        "/status",
        "/tara",
        "/scan",
        "/pozisyonlar",
        "/positions",
        "/rapor",
        "/report",
        "/sinyaller",
        "/signals",
        "/takvim",
        "/news",
        "/nabiz",
        "/pulse",
        "/golge",
        "/shadow",
    }
)

MUTATING_COMMANDS = frozenset(
    {
        "/kill",
        "/resume",
        "/reset",
        "/pause",
        "/enable",
        "/disable",
    }
)


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    command: str
    kind: CommandKind
    reason: str


class TelegramAccessGuard:
    """Telegram chat_id beyaz listesi (fail-closed) ve mutasyon komut koruması."""

    def __init__(
        self,
        allowed_chat_ids: str | list[str] | tuple[str, ...] | None,
        mutation_cooldown_seconds: int = 10,
    ) -> None:
        if allowed_chat_ids is None:
            parsed: list[str] = []
        elif isinstance(allowed_chat_ids, str):
            parsed = [c.strip() for c in allowed_chat_ids.split(",") if c.strip()]
        else:
            parsed = [str(c).strip() for c in allowed_chat_ids if str(c).strip()]

        self._allowed: tuple[str, ...] = tuple(dict.fromkeys(parsed))
        self._mutation_cooldown = timedelta(seconds=max(0, mutation_cooldown_seconds))
        self._last_mutation_at: dict[str, datetime] = {}
        self.unauthorized_attempts: int = 0
        self.audit_log: list[dict[str, str]] = []

    @staticmethod
    def parse_command(raw_text: str) -> str:
        tokens = (raw_text or "").strip().split()
        if not tokens:
            return ""
        return tokens[0].lower().split("@")[0]

    @staticmethod
    def classify_command(cmd: str) -> CommandKind:
        if cmd in READ_ONLY_COMMANDS:
            return "READ_ONLY"
        if cmd in MUTATING_COMMANDS:
            return "MUTATING"
        return "UNKNOWN"

    def is_authorized(self, chat_id: str | int | None) -> bool:
        if not self._allowed or chat_id is None:
            return False
        candidate = str(chat_id).strip()
        if not candidate:
            return False
        return any(hmac.compare_digest(candidate, allowed_id) for allowed_id in self._allowed)

    def authorize_command(
        self,
        chat_id: str | int | None,
        raw_text: str,
        now_utc: datetime | None = None,
    ) -> AccessDecision:
        now = now_utc or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        cmd = self.parse_command(raw_text)
        kind = self.classify_command(cmd)

        if not self.is_authorized(chat_id):
            self.unauthorized_attempts += 1
            self.audit_log.append(
                {
                    "ts_utc": now.isoformat(),
                    "chat_id": str(chat_id),
                    "command": cmd,
                    "result": "DENIED_UNAUTHORIZED",
                }
            )
            return AccessDecision(
                allowed=False,
                command=cmd,
                kind=kind,
                reason="Yetkisiz chat_id reddedildi (fail-closed).",
            )

        if kind == "MUTATING":
            last_ts = self._last_mutation_at.get(cmd)
            if last_ts is not None and (now - last_ts) < self._mutation_cooldown:
                return AccessDecision(
                    allowed=False,
                    command=cmd,
                    kind=kind,
                    reason="Mutasyon komutu soğuma süresinde (çift tetikleme engellendi).",
                )
            self._last_mutation_at[cmd] = now
            self.audit_log.append(
                {
                    "ts_utc": now.isoformat(),
                    "chat_id": str(chat_id),
                    "command": cmd,
                    "result": "ALLOWED_MUTATING",
                }
            )

        return AccessDecision(allowed=True, command=cmd, kind=kind, reason="OK")
