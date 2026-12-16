"""One-way, request-bound permission for Character Engine's profile read."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time

import httpx
from fastapi import HTTPException

MODULE = "character_engine"
PERMISSION = "character_engine.characters.read"
HEADER = "x-vertep-character-read-grant"
ID = r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}"
PROFILE_ROUTE = re.compile(rf"/characters/({ID})/({ID})/profile")
GRANT_SECONDS = 20
_CONTEXT = b"character-engine-profile-read-v1\0"
_NO_STORE = {"Cache-Control": "private, no-store"}


def approved(registry, instance) -> bool:
    return (instance is not None and instance.module_id == MODULE
            and PERMISSION in instance.manifest.permissions
            and PERMISSION in registry.placement.approvals.get(MODULE, []))


def _role_for(user: str, brand: str) -> str:
    """Resolve the current server-side account, not the role asserted by a module."""
    from core.security import _account_record, _account_role, _normalize_role, user_brands
    record = _account_record(user)
    if record is None:
        if not os.getenv("ADMIN_PASSWORD") or os.getenv("ADMIN_USER", "admin") != user:
            raise PermissionError("account unavailable")
        role = "admin"
    else:
        stored = _normalize_role(record[0].get("role"))
        if stored is None:
            raise PermissionError("account unavailable")
        role = _account_role(user, stored)
    if role not in {"admin", "moderator"}:
        raise PermissionError("account unavailable")
    brands = user_brands(user, role)
    if brands is not None and brand not in brands:
        raise PermissionError("brand unavailable")
    return role


def _bytes(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def issue(*, user: str, role: str, brand: str, character: str, node: str, session: str = "", now=None) -> str:
    from core.security import _user_session_version, _valid_session
    from .gateway import _token_key
    if (type(user) is not str or not 1 <= len(user) <= 128 or not user.isprintable()
            or not re.fullmatch(ID, brand) or not re.fullmatch(ID, character)
            or _role_for(user, brand) != role):
        raise PermissionError("account changed")
    session_digest = (hashlib.sha256(session.encode()).hexdigest()
                      if session and _valid_session(session) == (user, role) else None)
    payload = _bytes({"s": session_digest, "u": user, "r": role, "b": brand, "c": character, "node": node,
                      "v": _user_session_version(user),
                      "exp": int(time.time() if now is None else now) + GRANT_SECONDS})
    signature = hmac.new(_token_key(), _CONTEXT + payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(signature + payload).decode("ascii")


def verify(value: str, *, brand: str, character: str, node: str, now=None) -> str:
    from core.security import _revoked_sessions, _user_session_version
    from .gateway import _token_key
    if not value or len(value) > 2048:
        raise PermissionError("grant unavailable")
    try:
        combined = base64.b64decode(value.encode("ascii"), altchars=b"-_", validate=True)
        signature, payload = combined[:32], combined[32:]
        expected = hmac.new(_token_key(), _CONTEXT + payload, hashlib.sha256).digest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError("invalid signature")
        data = json.loads(payload)
        if set(data) != {"s", "u", "r", "b", "c", "node", "v", "exp"}:
            raise ValueError("invalid grant")
        current = time.time() if now is None else now
        if not (current < data["exp"] <= current + GRANT_SECONDS):
            raise ValueError("expired grant")
        if (data["b"], data["c"], data["node"]) != (brand, character, node):
            raise ValueError("foreign grant")
        if data["s"] is not None and data["s"] in _revoked_sessions():
            raise ValueError("revoked session")
        user = data["u"]
        if data["v"] != _user_session_version(user) or data["r"] != _role_for(user, brand):
            raise ValueError("account changed")
        return user
    except (ValueError, TypeError, UnicodeError) as error:
        raise PermissionError("grant unavailable") from error


def profile(*, user: str, brand: str, character: str) -> dict:
    """Keep the upstream request fixed, and disclose only owned profile identity."""
    from .gateway import call_module
    try:
        result = call_module("characters", "GET", f"/characters/{character}",
                             params={"brand_id": brand},
                             extra_headers={"x-vertep-caller": "user", "x-vertep-user": user,
                                            "x-vertep-role": "moderator", "x-vertep-brands": brand})
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, "Character profile unavailable", headers=_NO_STORE) from None
    if result is None or result[0] >= 500:
        raise HTTPException(503, "Character profile unavailable", headers=_NO_STORE)
    status, data = result
    if (status != 200 or type(data) is not dict or data.get("id") != character
            or data.get("owner_brand_id") != brand):
        raise HTTPException(404, "Character profile unavailable", headers=_NO_STORE)
    name = data.get("name")
    if type(name) is not str or not 1 <= len(name) <= 256 or not name.isprintable():
        raise HTTPException(503, "Character profile unavailable", headers=_NO_STORE)
    return {"id": character, "brand_id": brand, "name": name,
            "active": data.get("active") is True, "enabled": data.get("enabled") is True}
