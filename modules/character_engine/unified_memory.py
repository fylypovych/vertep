"""No storage here: transient, conversation-bound projection from Characters #506."""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import re
import urllib.request
from urllib.parse import urlsplit

from .memory import Dataset, Memory, SourceRef

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_DIGEST = re.compile(r"[a-f0-9]{64}")


class MemoryUnavailable(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class UnifiedMemory:
    def __init__(self, *, origin: str, module_token: bytes):
        u = urlsplit(origin)
        if (u.scheme not in {"http", "https"} or not u.hostname or u.username is not None
                or u.password is not None or u.path not in {"", "/"} or u.query or u.fragment):
            raise ValueError("invalid configured CORE origin")
        self._origin = origin.rstrip("/")
        self._token = module_token.decode("ascii")
        self._client = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def _invoke(self, brand, character, scope, data, grant):
        if type(grant) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{32}", grant):
            raise MemoryUnavailable("no live conversation grant")
        if not _ID.fullmatch(brand) or not _ID.fullmatch(character):
            raise ValueError("invalid memory scope")
        namespace = json.dumps([brand, character, scope.instance_id, scope.timeline_id,
                                 scope.principal_id, scope.actor_id], separators=(",", ":")).encode()
        key = hashlib.sha256(b"vertep-private-conversation-v1\x00" + namespace).hexdigest()
        endpoint = f"/api/modules/self/character-engine/characters/{brand}/{character}/memory"
        payload = json.dumps({"conversation": key, **data}, ensure_ascii=False, separators=(",", ":")).encode()
        try:
            request = urllib.request.Request(self._origin + endpoint, method="POST", data=payload,
                                             headers={"x-vertep-module-token": self._token,
                                                      "content-type": "application/json",
                                                      "x-vertep-engine-memory-grant": grant})
            with self._client.open(request, timeout=8) as response:
                raw = response.read(49153)
            if len(raw) > 49152:
                raise ValueError("invalid response size")
            result = json.loads(raw)
            if type(result) is not dict:
                raise ValueError("invalid response")
            return result
        except (OSError, ValueError, RecursionError):
            raise MemoryUnavailable("unified character memory unavailable") from None

    def remember(self, brand, character, scope, ident, text, date, *, grant=None):
        result = self._invoke(brand, character, scope, {"operation": "remember", "memory_id": ident,
                                                        "text": text, "occurred_at": date}, grant)
        return result == {"stored": True}

    def dataset(self, brand, character, scope, query, *, now: datetime, grant=None):
        result = self._invoke(brand, character, scope, {"operation": "read", "query": query, "provenance": True}, grant)
        return self._dataset(scope, result, now)

    def reflection_dataset(self, brand, character, scope, *, through: int, now: datetime, grant=None):
        """Read a bounded #506 evidence snapshot for an explicit private turn."""
        result = self._invoke(brand, character, scope, {"operation": "reflect", "through": through}, grant)
        if set(result) != {"items"}:
            raise MemoryUnavailable("invalid reflection evidence result")
        return self._dataset(scope, result, now, acquired_only=True)

    @staticmethod
    def _dataset(scope, result, now, *, acquired_only=False):
        rows = result.get("items")
        if type(rows) is not list or len(rows) > (6 if acquired_only else 12):
            raise MemoryUnavailable("invalid unified memory result")
        records, text = [], {}
        kinds = ("acquired",) if acquired_only else ("canon", "acquired")
        for item in rows:
            if (type(item) is not dict or set(item) != {"id", "kind", "text", "source"}
                    or type(item["id"]) is not str or not _DIGEST.fullmatch(item["id"])
                    or item["id"] in text or item["kind"] not in kinds
                    or type(item["text"]) is not str or not 1 <= len(item["text"]) <= 900):
                raise MemoryUnavailable("invalid unified memory item")
            ident = item["id"]
            canonical = item["kind"] == "canon"
            src = item["source"]
            if canonical:
                if (type(src) is not dict or set(src) != {"title", "page", "version"}
                        or type(src["title"]) is not str or not 1 <= len(src["title"]) <= 160
                        or not src["title"].isprintable()
                        or type(src["version"]) is not int or not 1 <= src["version"] < 2**31
                        or (src["page"] is not None and
                            (type(src["page"]) is not int or not 1 <= src["page"] <= 100000))):
                    raise MemoryUnavailable("invalid canonical source")
                suffix = f", стор. {src['page']}" if src["page"] is not None else ""
                label = f"Канон: {src['title']}{suffix}, версія {src['version']}"
            else:
                if (type(src) is not dict or set(src) != {"date"} or type(src["date"]) is not str
                        or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", src["date"])):
                    raise MemoryUnavailable("invalid acquired source")
                try:
                    date.fromisoformat(src["date"])
                except ValueError:
                    raise MemoryUnavailable("invalid acquired source date") from None
                label = f"Набуте в цьому діалозі: {src['date']}"
            text[ident] = f"[{label}] {item['text']}"
            records.append(Memory(ident, scope, "semantic", "owner" if canonical else "interactive",
                                  (SourceRef(ident, "506"),), now, now,
                                  salience=70 if canonical else 60, protected=True))
        return Dataset(scope, tuple(records), lambda item: text[item.memory_id])
