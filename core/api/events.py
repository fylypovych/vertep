from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import os
from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from core import security
from core.state import store

router = APIRouter()
_POLL_SECONDS = 2


Identity = tuple[str, str]
IdentityCheck = Callable[[], Identity | None]
# Track only events of jobs visible to this connection. The last event also
# lets a replaced/shortened Job history replay rather than silently skip rows.
Snapshot = tuple[str, int, str]


def _identity_check(request: Request, identity: Identity) -> IdentityCheck | None:
    """Pin the middleware-authenticated credential for subsequent stream polls.

    Cookie authentication takes precedence, just as in AdminAuthMiddleware.
    Never fall back to another credential if the pinned session is later
    revoked or expires. Basic-auth clients remain supported.
    """
    token = request.cookies.get("vertep_session", "")
    if token and security._valid_session(token) == identity:
        def cookie_identity() -> Identity | None:
            current = security._valid_session(token)
            if current is None:
                return None
            # A signed cookie does not by itself prove the account still
            # exists (e.g. a user store restored without that account).
            user, _ = current
            fallback_admin = (user == os.getenv("ADMIN_USER", "admin")
                              and bool(os.getenv("ADMIN_PASSWORD", "")))
            if security._account_record(user) is None and not fallback_admin:
                return None
            return current
        return cookie_identity

    try:
        scheme, encoded = request.headers.get("authorization", "").split(" ", 1)
        if scheme.lower() != "basic":
            return None
        user, supplied = base64.b64decode(encoded).decode().split(":", 1)
    except (ValueError, UnicodeError, binascii.Error):
        return None

    def basic_identity() -> Identity | None:
        role = security._authenticate_user(user, supplied)
        return (user, role) if role is not None else None
    return basic_identity


def _poll(identity: Identity, check: IdentityCheck, snapshots: dict[str, Snapshot]) -> list[dict] | None:
    # Authn and authz must be rechecked for long-lived connections: middleware's
    # request.state only describes the moment the connection was opened.
    if check() != identity:
        return None
    actor, role = identity
    brands = security.user_brands(actor, role)
    if brands is None and role != "admin":
        return None  # Fail closed if a non-admin's scope cannot be resolved.
    changes = []
    current: dict[str, Snapshot] = {}
    with store.lock:
        for job in store.jobs.values():
            if brands is not None and job.brand_id not in brands:
                continue
            count = len(job.events)
            previous = snapshots.get(job.job_id)
            start = 0
            if previous is not None:
                created_at, seen, last = previous
                if (created_at == job.created_at and seen <= count
                        and (seen == 0 or job.events[seen - 1] == last)):
                    start = seen
            for index in range(start, count):
                # Additive IDs allow consumers to deduplicate a complete
                # authorized replay across reconnects. A restored/replaced
                # event at the same ordinal gets a different fingerprint.
                event = job.events[index]
                fingerprint = hashlib.sha256(json.dumps(
                    [job.job_id, job.created_at, index + 1, event],
                    ensure_ascii=False).encode("utf-8")).hexdigest()
                changes.append({"job_id": job.job_id, "status": job.status.value,
                                "event": event, "seq": index + 1, "event_id": fingerprint})
            current[job.job_id] = (job.created_at, count, job.events[-1] if count else "")
    snapshots.clear()
    snapshots.update(current)
    return changes


@router.get("/api/events")
async def event_stream(request: Request):
    identity = getattr(request.state, "vertep_identity", None)
    if (not isinstance(identity, tuple) or len(identity) != 2 or not identity[0]
            or identity[1] not in security.SESSION_ROLES):
        raise HTTPException(401, "Authentication required")
    check = await run_in_threadpool(_identity_check, request, identity)
    if check is None or await run_in_threadpool(check) != identity:
        raise HTTPException(401, "Authentication required")

    async def generate():
        # Legacy SSE has no durable event id/cursor. Reconnecting replays
        # visible jobs from the start, preserving per-job order; no promise of
        # global ordering or exactly-once delivery across connections.
        snapshots: dict[str, Snapshot] = {}
        while True:
            changes = await run_in_threadpool(_poll, identity, check, snapshots)
            if changes is None:
                return  # Session revoked/expired or role changed.
            yield ("data: " + json.dumps(changes, ensure_ascii=False) + "\n\n") if changes else ": keepalive\n\n"
            await asyncio.sleep(_POLL_SECONDS)

    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
