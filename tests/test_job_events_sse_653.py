"""Issue #653 B: auth and incremental delivery on the legacy SSE route.

Drive the ASGI request directly: unlike an ordinary GET, an SSE response never
finishes until the browser disconnects or its credentials become invalid.
"""
import asyncio
import base64
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from core import security
from core.api import events
from core.api.auth import AdminAuthMiddleware
from core.pipeline import JobStore


def _basic(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


async def _stream(app, *, token=None, authorization=None, frames=1, on_frame=None, **extra_headers):
    """Read complete data/keepalive frames and disconnect after the requested count."""
    headers = {"host": "localhost", **extra_headers}
    if token:
        headers["cookie"] = f"vertep_session={token}"
    if authorization:
        headers["authorization"] = authorization
    request = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/events",
        "raw_path": b"/api/events",
        "query_string": b"",
        "headers": [(key.encode(), value.encode()) for key, value in headers.items()],
        "client": ("127.0.0.1", 1234),
        "server": ("localhost", 80),
        "root_path": "",
    }
    stop = asyncio.Event()
    first = True
    messages = []
    response = {}
    chunks = []

    async def receive():
        nonlocal first
        if first:
            first = False
            return {"type": "http.request", "body": b"", "more_body": False}
        await stop.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            response.update(message)
        elif message["type"] == "http.response.body" and message.get("body"):
            if response["status"] != 200:
                return
            chunks.append(message["body"].decode())
            if on_frame is not None:
                on_frame(len(chunks))
            if len(chunks) >= frames:
                stop.set()

    await asyncio.wait_for(app(request, receive, send), timeout=5)
    for chunk in chunks:
        assert chunk.endswith("\n\n")
        if chunk.startswith("data: "):
            messages.append(json.loads(chunk[6:]))
        else:
            assert chunk == ": keepalive\n\n"
            messages.append([])
    return response["status"], dict(response["headers"]), messages


def _read(app, **kwargs):
    return asyncio.run(_stream(app, **kwargs))


@pytest.fixture
def sse(monkeypatch, tmp_path):
    store = JobStore(str(tmp_path / "jobs"))
    monkeypatch.setattr(events, "store", store)
    monkeypatch.setattr(events, "_POLL_SECONDS", 0.01)
    monkeypatch.setenv("SESSION_SECRET", "synthetic-sse-653-secret")
    monkeypatch.setenv("ADMIN_USER", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "synthetic-password")
    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setenv("CONFIG_ROOT", str(config))
    (config / "installation.json").write_text(json.dumps({"completed_at": "2024-01-01T00:00:00Z"}))
    users = {
        "alice": {"role": "moderator", "brands": ["brand-a"],
                  "password_hash": security._hash_secret("alice-password", iterations=2)},
        "bob": {"role": "moderator", "brands": ["brand-b"]},
        "no-brands": {"role": "moderator", "brands": []},
        "other-admin": {"role": "admin"},
    }

    def write_users():
        (config / "users.json").write_text(json.dumps(users), encoding="utf-8")

    write_users()
    monkeypatch.delenv("USERS_JSON", raising=False)
    app = FastAPI()
    app.include_router(events.router)
    app.add_middleware(AdminAuthMiddleware)
    a = store.create("Brand A", "hero", 1, brand_id="brand-a")
    b = store.create("Brand B", "hero", 1, brand_id="brand-b")
    b.character_owner_brand = "brand-a"  # character ownership does not grant job visibility
    store.event(a, "A marker first")
    store.event(a, "A marker second")
    store.event(b, "B marker first")
    return SimpleNamespace(app=app, store=store, users=users, write_users=write_users, a=a, b=b)


def _events(rows, job):
    return [row["event"] for row in rows if row["job_id"] == job.job_id]


def _marker_events(rows, job):
    return [line for line in _events(rows, job) if "marker" in line]


def test_requires_authentication_and_middleware_identity(sse):
    status, _, _ = _read(sse.app, **{"x-vertep-role": "admin", "x-vertep-brands": "*"})
    assert status == 401
    bare_app = FastAPI()
    bare_app.include_router(events.router)
    status, _, _ = _read(bare_app, authorization=_basic("admin", "synthetic-password"))
    assert status == 401


@pytest.mark.parametrize(("user", "role", "expected"), [
    ("alice", "moderator", {"a"}),
    ("bob", "moderator", {"b"}),
    ("no-brands", "moderator", set()),
    ("admin", "admin", {"a", "b"}),
])
def test_authenticated_brand_scope_and_batch_order(sse, user, role, expected):
    token = security._session_token(user, role)
    status, headers, messages = _read(sse.app, token=token,
                                      **{"x-vertep-role": "admin", "x-vertep-brands": "*"})
    assert status == 200 and headers[b"cache-control"] == b"no-store"
    rows = messages[0]
    assert {row["job_id"] for row in rows} == {getattr(sse, key).job_id for key in expected}
    for key in expected:
        job = getattr(sse, key)
        assert _events(rows, job) == job.events


def test_incremental_poll_and_reconnect_replay(sse):
    token = security._session_token("alice", "moderator")
    first = list(sse.a.events)

    def advance(frame):
        if frame == 1:
            sse.store.event(sse.a, "A marker third")
            sse.store.event(sse.a, "A marker fourth")
            sse.store.event(sse.b, "B marker second")

    status, _, messages = _read(sse.app, token=token, frames=3, on_frame=advance)
    assert status == 200
    assert _events(messages[0], sse.a) == first
    assert _events(messages[1], sse.a) == sse.a.events[len(first):]
    assert all(not _events(rows, sse.b) for rows in messages)
    assert messages[2] == []
    # The unversioned route replays the authorised history after reconnect;
    # it has never defined a durable cursor and must not silently skip events.
    status, _, replay = _read(sse.app, token=token, **{"last-event-id": "100"})
    assert status == 200 and _events(replay[0], sse.a) == sse.a.events
    assert not _events(replay[0], sse.b)
    original_rows = messages[0] + messages[1]
    assert [row["seq"] for row in replay[0]] == list(range(1, len(sse.a.events) + 1))
    assert [row["event_id"] for row in replay[0]] == [row["event_id"] for row in original_rows]


def test_current_brand_grants_follow_midstream_changes(sse):
    token = security._session_token("alice", "moderator")

    def change_grants(frame):
        if frame == 1:
            sse.users["alice"]["brands"] = ["brand-b"]
            sse.write_users()
            sse.store.event(sse.a, "A marker no access")
            sse.store.event(sse.b, "B marker new access")
        elif frame == 2:
            sse.users["alice"]["brands"] = []
            sse.write_users()
        elif frame == 3:
            sse.users["alice"]["brands"] = ["brand-a"]
            sse.write_users()

    status, _, messages = _read(sse.app, token=token, frames=4, on_frame=change_grants)
    assert status == 200
    assert _marker_events(messages[0], sse.a) == sse.a.events[1:3]
    assert not _events(messages[0], sse.b)
    assert _events(messages[1], sse.b) == sse.b.events
    assert not _events(messages[1], sse.a)
    assert messages[2] == []
    assert _events(messages[3], sse.a) == sse.a.events
    assert not _events(messages[3], sse.b)


@pytest.mark.parametrize("kind", ["logout", "all-sessions", "expiry", "role-change", "deleted-admin"])
def test_cookie_stream_ends_when_identity_is_no_longer_valid(sse, monkeypatch, kind):
    user, role = ("other-admin", "admin") if kind == "deleted-admin" else ("alice", "moderator")
    token = security._session_token(user, role)

    def invalidate(frame):
        assert frame == 1
        if kind == "logout":
            security.revoke_session(token)
        elif kind == "all-sessions":
            security.revoke_user_sessions(user)
        elif kind == "expiry":
            expiry = int(token.split(":", 1)[0])
            monkeypatch.setattr(security, "time", SimpleNamespace(time=lambda: expiry + 1))
        elif kind == "role-change":
            sse.users[user]["role"] = "admin"
            sse.write_users()
        elif kind == "deleted-admin":
            del sse.users[user]
            sse.write_users()
        sse.store.event(sse.a, "must not arrive")

    status, _, messages = _read(sse.app, token=token, frames=2, on_frame=invalidate)
    assert status == 200 and len(messages) == 1


def test_basic_auth_supported_and_password_change_ends_stream(sse):
    def change_password(frame):
        assert frame == 1
        sse.users["alice"]["password_hash"] = security._hash_secret("new-password", iterations=2)
        sse.write_users()
        sse.store.event(sse.a, "must not arrive")

    status, _, messages = _read(sse.app, authorization=_basic("alice", "alice-password"),
                               frames=2, on_frame=change_password)
    assert status == 200 and len(messages) == 1
    assert _events(messages[0], sse.a) == sse.a.events[:-1]
    assert not _events(messages[0], sse.b)


def test_deleted_jobs_and_added_jobs_are_snapshotted_without_stale_access(sse):
    token = security._session_token("alice", "moderator")
    added = []

    def advance(frame):
        if frame == 1:
            sse.store.delete(sse.a.job_id)
            added.append(sse.store.create("new visible job", "hero", 1, brand_id="brand-a"))
            sse.store.event(added[0], "new visible event")

    status, _, messages = _read(sse.app, token=token, frames=2, on_frame=advance)
    assert status == 200
    assert _events(messages[1], added[0]) == added[0].events
    assert not _events(messages[1], sse.a)


def test_reconnect_after_reloading_persisted_history(sse, monkeypatch):
    token = security._session_token("alice", "moderator")
    _, _, initial = _read(sse.app, token=token)
    sse.store.event(sse.a, "A marker while disconnected")
    restarted = JobStore(str(sse.store.root))
    monkeypatch.setattr(events, "store", restarted)
    status, _, replay = _read(sse.app, token=token)
    assert status == 200 and _events(replay[0], sse.a) == sse.a.events
    assert replay[0][:-1] == initial[0]
    assert not _events(replay[0], sse.b)


def test_pinned_cookie_does_not_fall_back_to_valid_basic_after_logout(sse):
    token = security._session_token("alice", "moderator")

    def logout(frame):
        assert frame == 1
        security.revoke_session(token)
        sse.store.event(sse.a, "must not arrive")

    status, _, messages = _read(sse.app, token=token,
                               authorization=_basic("alice", "alice-password"),
                               frames=2, on_frame=logout)
    assert status == 200 and len(messages) == 1
