"""Private, authorized conversation boundaries for a downstream #525 consumer.

No route or Telegram authentication is provided by this module. The service
must construct VerifiedInterlocutor from its current server-verified identity
and grants, never deserialize it from request JSON. Read/write calls require
that object and recheck its exact character/context grant on each call.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from threading import RLock
from typing import Protocol

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}")
MAX_PAGE_SIZE = 50
MAX_HISTORY_ROWS = 256
MAX_SESSIONS = 128
_MAX_MESSAGE_BYTES = 4096


class SessionError(ValueError):
    """Invalid history request or an operation outside the verified grant."""


def _identifier(value: object) -> str:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise SessionError("invalid session identifier")
    return value


@dataclass(frozen=True, slots=True)
class VerifiedInterlocutor:
    """Trusted server-side authorization input, not a credential by itself."""

    brand_id: str
    interlocutor_id: str
    grants: frozenset[tuple[str, str]]

    def __post_init__(self):
        _identifier(self.brand_id)
        _identifier(self.interlocutor_id)
        if type(self.grants) is not frozenset or len(self.grants) > 128:
            raise SessionError("invalid session grants")
        for grant in self.grants:
            if type(grant) is not tuple or len(grant) != 2:
                raise SessionError("invalid session grant")
            _identifier(grant[0])
            _identifier(grant[1])

    def session_id(self, character_id: str, context_id: str) -> str:
        pair = (_identifier(character_id), _identifier(context_id))
        if pair not in self.grants:
            raise SessionError("session not authorized")
        scope = json.dumps(["character-engine-session/v1", self.brand_id, pair[0],
                            self.interlocutor_id, pair[1]], separators=(",", ":"))
        return hashlib.sha256(scope.encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    sequence: int
    speaker: str
    text: str


@dataclass(frozen=True, slots=True)
class HistoryPage:
    entries: tuple[HistoryEntry, ...]
    next_after: int | None


class SessionHistory(Protocol):
    """A trusted scoped storage port; implementations keep writes atomic."""

    def history(self, principal: VerifiedInterlocutor, character_id: str, context_id: str,
                *, after: int = 0, limit: int = 20) -> HistoryPage: ...

    def append_interlocutor(self, principal: VerifiedInterlocutor, character_id: str,
                            context_id: str, *, delivery_id: str, text: str) -> HistoryEntry: ...

    def append_committed_reply(self, principal: VerifiedInterlocutor, character_id: str,
                               context_id: str, *, operation_id: str, text: str) -> HistoryEntry: ...


@dataclass(slots=True)
class _History:
    rows: list[HistoryEntry] = field(default_factory=list)
    receipts: dict[tuple[str, str], HistoryEntry] = field(default_factory=dict)


def _scope(principal, character_id, context_id):
    if type(principal) is not VerifiedInterlocutor:
        raise SessionError("verified interlocutor required")
    return principal.session_id(character_id, context_id)


def _message(text):
    if type(text) is not str or not text.strip() or "\0" in text:
        raise SessionError("invalid history message")
    try:
        valid = len(text.encode("utf-8")) <= _MAX_MESSAGE_BYTES
    except UnicodeEncodeError as error:
        raise SessionError("invalid history message") from error
    if not valid:
        raise SessionError("history message too long")
    return text


class MemorySessionHistory:
    """Bounded reference implementation for synthetic tests only.

    It does not survive restart. Capacity is fail-closed, rather than evicting
    receipts and silently making delivery IDs writable again. Do not mount
    append_committed_reply as a consumer endpoint; call it only after the
    trusted runtime commits and verifies the returned operation.
    """

    def __init__(self):
        self._sessions: dict[str, _History] = {}
        self._lock = RLock()

    def history(self, principal: VerifiedInterlocutor, character_id: str, context_id: str,
                *, after: int = 0, limit: int = 20) -> HistoryPage:
        key = _scope(principal, character_id, context_id)
        if (type(after) is not int or not 0 <= after <= MAX_HISTORY_ROWS
                or type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE):
            raise SessionError("invalid history page")
        with self._lock:
            history = self._sessions.get(key)
            if history is None:
                return HistoryPage((), None)
            rows = tuple(history.rows[after:after + limit])
            return HistoryPage(rows, after + len(rows) if len(history.rows) > after + limit else None)

    def append_interlocutor(self, principal: VerifiedInterlocutor, character_id: str,
                            context_id: str, *, delivery_id: str, text: str) -> HistoryEntry:
        return self._append(principal, character_id, context_id, "interlocutor", delivery_id, text)

    def append_committed_reply(self, principal: VerifiedInterlocutor, character_id: str,
                               context_id: str, *, operation_id: str, text: str) -> HistoryEntry:
        return self._append(principal, character_id, context_id, "character", operation_id, text)

    def _append(self, principal, character_id, context_id, speaker, message_id, text):
        key = _scope(principal, character_id, context_id)
        receipt_key = (speaker, _identifier(message_id))
        text = _message(text)
        with self._lock:
            history = self._sessions.get(key)
            if history is None:
                if len(self._sessions) >= MAX_SESSIONS:
                    raise SessionError("history session capacity reached")
                history = self._sessions[key] = _History()
            previous = history.receipts.get(receipt_key)
            if previous is not None:
                if previous.text != text:
                    raise SessionError("history delivery conflicts with an existing receipt")
                return previous
            if len(history.rows) >= MAX_HISTORY_ROWS:
                raise SessionError("history capacity reached")
            entry = HistoryEntry(len(history.rows) + 1, speaker, text)
            history.rows.append(entry)
            history.receipts[receipt_key] = entry
            return entry
