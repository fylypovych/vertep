"""Approved, fixed CORE broker from Character Engine to the #506 memory owner."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass
from secrets import token_urlsafe
from threading import RLock

import httpx
from fastapi import HTTPException, Response

PERMISSION = "character_engine.memory.unified"
SERVICE = "characters_conversation_memory"
_NO_STORE = {"Cache-Control": "private, no-store"}
_LIMIT = 16 * 1024
_IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_DOMAIN = b"vertep-characters-conversation-memory-v1\x00"
_INTERNAL = "/_internal/character-conversation-memory"


GRANT_HEADER = "x-vertep-engine-memory-grant"
_lock = RLock()
_grants = {}


@dataclass
class _Grant:
    node: str
    operation: str
    request_hash: str
    deadline: float
    memory_id: str | None = None
    occurred_at: int | None = None
    scope: tuple[str, str, str] | None = None


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@contextmanager
def grant_for_update(node: str, message: dict):
    """Short-lived grant minted only inside authenticated dedicated polling."""
    text = message.get("text")
    key = None
    if type(text) is str and text.strip() and len(text.encode("utf-8")) <= 4096:
        command, _, value = text.partition(" ")
        op, query, item, date = "read", text, None, None
        if command == "/remember" and value.strip():
            op, query, date = "remember", value.strip(), message.get("date")
            item = _hash(f"character-text:{message['chat']['id']}:{message['message_id']}")
            if type(date) is not int:
                op = None
        elif text == "/reflect":
            chat, sender = message.get("chat"), message.get("from")
            date = message.get("date")
            if (type(chat) is dict and chat.get("type") == "private"
                    and type(chat.get("id")) is int and 1 <= chat["id"] < 2**53
                    and type(sender) is dict and sender.get("is_bot") is False
                    and type(sender.get("id")) is int and sender["id"] == chat["id"]
                    and type(message.get("message_id")) is int and 1 <= message["message_id"] < 2**53
                    and _telegram_time(date)):
                op, query = "reflect", "/reflect"
            else:
                op = None
        elif text.lstrip().startswith("/"):
            op = None
        if op:
            with _lock:
                now = time.monotonic()
                for expired in [identifier for identifier, grant in _grants.items() if grant.deadline <= now]:
                    del _grants[expired]
                if len(_grants) < 32:
                    key = token_urlsafe(24)
                    _grants[key] = _Grant(node, op, _hash(query), now + 105, item, date)
    try:
        yield key
    finally:
        if key is not None:
            with _lock:
                _grants.pop(key, None)


def accept(grant: str | None, node: str, body: dict) -> bool:
    scope = body["brand"], body["character"], body["conversation"]
    op = body["operation"]
    with _lock:
        item = _grants.get(grant)
        if item is None or item.deadline <= time.monotonic() or item.node != node or item.operation != op:
            return False
        if op == "remember" and (item.memory_id != body["memory_id"] or item.occurred_at != body["occurred_at"]):
            return False
        if op == "reflect":
            if item.occurred_at != body["through"]:
                return False
        elif _hash(body["text" if op == "remember" else "query"]) != item.request_hash:
            return False
        if item.scope is None:
            item.scope = scope
        return item.scope == scope


def approved(registry, caller):
    return (caller is not None and caller.module_id == "character_engine"
            and PERMISSION in caller.manifest.permissions
            and PERMISSION in registry.placement.approvals.get("character_engine", ())
            and any(row["type"] == "api" and row["name"] == SERVICE for row in caller.manifest.requires))


def _text(value):
    return (type(value) is str and bool(value.strip()) and "\0" not in value
            and len(value.encode("utf-8")) <= 4096)


def _telegram_time(value):
    return type(value) is int and 1 <= value <= int(time.time()) + 15


def body_with_scope(body, brand, character):
    if (type(body) is not dict or not _IDENT.fullmatch(brand) or not _IDENT.fullmatch(character)
            or type(body.get("conversation")) is not str or not _DIGEST.fullmatch(body["conversation"])):
        raise ValueError("invalid scope")
    fields = {"operation", "conversation"}
    op = body.get("operation")
    if op == "read":
        if (set(body) not in (fields | {"query"}, fields | {"query", "provenance"})
                or not _text(body["query"]) or ("provenance" in body and body["provenance"] is not True)):
            raise ValueError("invalid query")
    elif op == "remember":
        if (set(body) != fields | {"memory_id", "text", "occurred_at"} or not _text(body["text"])
                or type(body["memory_id"]) is not str or not _DIGEST.fullmatch(body["memory_id"])
                or not _telegram_time(body["occurred_at"])):
            raise ValueError("invalid source")
    elif op == "reflect":
        if set(body) != fields | {"through"} or not _telegram_time(body["through"]):
            raise ValueError("invalid evidence window")
    else:
        raise ValueError("invalid operation")
    return {**body, "brand": brand, "character": character}


async def memory_request(registry, caller, request, brand, character):
    from .gateway import _ready_instance, issue_token
    if not approved(registry, caller) or request.query_params:
        raise HTTPException(403, "Private memory unavailable", headers=_NO_STORE)
    target = _ready_instance(registry, "characters")
    if (target is None or not target.endpoint
            or not any(row["type"] == "api" and row["name"] == SERVICE and row["version"] == "1.0"
                       for row in target.manifest.provides)):
        raise HTTPException(503, "Private memory unavailable", headers=_NO_STORE)
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > _LIMIT:
            raise HTTPException(413, "Private memory input too large", headers=_NO_STORE)
        raw.extend(chunk)
    try:
        body = body_with_scope(json.loads(raw), brand, character)
        data = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
    except (ValueError, RecursionError):
        raise HTTPException(422, "Invalid private memory input", headers=_NO_STORE) from None
    grants = request.headers.getlist(GRANT_HEADER)
    if len(grants) != 1 or not accept(grants[0], caller.node_id, body):
        raise HTTPException(403, "Private memory unavailable", headers=_NO_STORE)
    token = issue_token(target.module_id, target.node_id)
    stamp = str(int(time.time()))
    mac = hmac.new(token.encode(), _DOMAIN + stamp.encode() + b"\x00" + data, hashlib.sha256).hexdigest()
    try:
        async with httpx.AsyncClient(timeout=8, trust_env=False, follow_redirects=False) as client:
            async with client.stream("POST", target.endpoint.rstrip("/") + _INTERNAL, content=data,
                                     headers={"x-vertep-module-token": token,
                                              "x-vertep-engine-memory-signature": f"{stamp}:{mac}",
                                              "content-type": "application/json"}) as upstream:
                if upstream.status_code != 200:
                    status = upstream.status_code if upstream.status_code in {403, 404, 409, 422} else 503
                    raise HTTPException(status, "Private memory unavailable", headers=_NO_STORE)
                result = bytearray()
                async for part in upstream.aiter_bytes(chunk_size=4096):
                    if len(result) + len(part) > 48 * 1024:
                        raise ValueError("response too large")
                    result.extend(part)
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, "Private memory unavailable", headers=_NO_STORE) from None
    return Response(bytes(result), media_type="application/json", headers=_NO_STORE)
