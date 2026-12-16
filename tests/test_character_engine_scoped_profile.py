"""Defensive checks of the explicitly approved Character Engine profile grant."""
from email.message import Message
from types import SimpleNamespace
import asyncio
import json

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import core.security as security
from core.module import character_engine_access as access, gateway
from modules.character_engine import module_app


def _request(path, *, state=None, headers=None, method="GET"):
    return Request({"type": "http", "method": method, "path": path, "headers": [
        (key.lower().encode(), value.encode()) for key, value in (headers or {}).items()],
        "query_string": b"", "state": state or {}, "scheme": "http", "server": ("synthetic", 80)})


@pytest.fixture
def services(monkeypatch):
    acct = {"role": "moderator", "brands": ["studio"]}
    versions = {"person": 2}
    revoked = set()
    monkeypatch.setattr(gateway, "_token_key", lambda: b"synthetic-only-testing-key")
    monkeypatch.setattr(gateway, "audit", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(security, "_account_record", lambda user: (acct, "users") if user == "person" and acct else None)
    monkeypatch.setattr(security, "_account_role", lambda user, role: role)
    monkeypatch.setattr(security, "user_brands", lambda user, role: None if role == "admin" else set(acct.get("brands", ())))
    monkeypatch.setattr(security, "_user_session_version", lambda u: versions[u])
    monkeypatch.setattr(security, "_valid_session", lambda token: ("person", "moderator") if token == "session-fixture" else None)
    monkeypatch.setattr(security, "_revoked_sessions", lambda: revoked)
    target = SimpleNamespace(module_id=access.MODULE, node_id="worker-a", state="READY",
                             endpoint="http://test-engine", manifest=SimpleNamespace(
        permissions=[access.PERMISSION], api={"namespace": access.MODULE, "version": "1.0",
            "routes": ["/characters/{brand_id}/{character_id}/profile"]}))
    registry = SimpleNamespace(placement=SimpleNamespace(approvals={access.MODULE: [access.PERMISSION]}),
                               instances=lambda: [target])
    monkeypatch.setattr(gateway, "_registry", lambda: registry)
    monkeypatch.setattr(gateway, "_ready_instance", lambda _registry, name, node=None: target
                        if name == access.MODULE and node == target.node_id else None)
    return SimpleNamespace(acct=acct, versions=versions, revoked=revoked, target=target, registry=registry)


def _grant(**change):
    return access.issue(**{"user": "person", "role": "moderator", "brand": "studio",
                           "character": "named-char", "node": "worker-a", **change})


def test_valid_profile_grant_does_not_follow_account_or_brand_changes(services):
    original = _grant(now=100)
    args = {"brand": "studio", "character": "named-char", "node": "worker-a"}
    assert access.verify(original, now=101, **args) == "person"
    for replacements in ({"brand": "other"}, {"character": "other"}, {"node": "worker-b"}, {"now": 120}):
        with pytest.raises(PermissionError):
            access.verify(original, **{**args, "now": 101, **replacements})
    services.acct["brands"] = ["other"]
    with pytest.raises(PermissionError):
        access.verify(original, now=101, **args)


def test_user_and_single_session_revocation_invalidate_grants(services):
    import hashlib
    args = {"brand": "studio", "character": "named-char", "node": "worker-a"}
    with_session = _grant(session="session-fixture", now=100)
    assert access.verify(with_session, now=101, **args) == "person"
    services.revoked.add(hashlib.sha256(b"session-fixture").hexdigest())
    with pytest.raises(PermissionError):
        access.verify(with_session, now=101, **args)
    basic = _grant(now=100)
    services.versions["person"] += 1
    with pytest.raises(PermissionError):
        access.verify(basic, now=101, **args)


def test_module_profile_route_returns_only_owned_identity(services, monkeypatch):
    upstream = {"id": "named-char", "owner_brand_id": "studio", "name": "Synthetic",
                "active": True, "enabled": True, "system_prompt": "not forwarded", "references": ["not forwarded"]}
    calls = []

    def fake_call(module, method, route, **kwargs):
        calls.append((module, method, route, kwargs))
        return 200, upstream

    monkeypatch.setattr(gateway, "call_module", fake_call)
    headers = {"x-vertep-module-token": gateway.issue_token(access.MODULE, "worker-a"), access.HEADER: _grant()}
    path = "/api/modules/self/character-engine/characters/studio/named-char/profile"
    response = gateway.character_engine_profile_read("studio", "named-char", _request(path, headers=headers))
    assert json.loads(response.body) == {"id": "named-char", "brand_id": "studio", "name": "Synthetic",
                                        "active": True, "enabled": True}
    assert response.headers["cache-control"] == "private, no-store"
    assert calls == [("characters", "GET", "/characters/named-char", {
        "params": {"brand_id": "studio"}, "extra_headers": {
            "x-vertep-caller": "user", "x-vertep-user": "person",
            "x-vertep-role": "moderator", "x-vertep-brands": "studio"}})]
    upstream["owner_brand_id"] = "elsewhere"
    with pytest.raises(HTTPException) as absent:
        gateway.character_engine_profile_read("studio", "named-char", _request(path, headers=headers))
    assert absent.value.status_code == 404
    services.registry.placement.approvals[access.MODULE] = []
    with pytest.raises(HTTPException) as unapproved:
        gateway.character_engine_profile_read("studio", "named-char", _request(path, headers=headers))
    assert unapproved.value.status_code == 403
    assert len(calls) == 2


def test_only_authenticated_browser_path_receives_an_internal_grant(services, monkeypatch):
    seen = []

    class Target:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def request(self, method, endpoint, **kwargs):
            headers = kwargs["headers"]
            seen.append(kwargs)
            assert method == "GET" and endpoint.endswith("/characters/studio/named-char/profile")
            assert access.verify(headers[access.HEADER], brand="studio", character="named-char", node="worker-a") == "person"
            return SimpleNamespace(content=b'{"id":"named-char"}', status_code=200, headers={})

    monkeypatch.setattr(gateway.httpx, "AsyncClient", Target)
    path = "characters/studio/named-char/profile"
    state = {"vertep_identity": ("person", "moderator"), "vertep_brands": {"studio"}}
    r = asyncio.run(gateway._handle_module_api(access.MODULE, 1, path, _request("/api/modules/" + path, state=state)))
    assert r.status_code == 200 and access.HEADER not in r.headers and seen[0]["content"] is None
    with pytest.raises(HTTPException) as denied:
        asyncio.run(gateway._handle_module_api(access.MODULE, 1, path, _request("/api/modules/" + path, state=state, method="POST")))
    assert denied.value.status_code == 403 and len(seen) == 1


def test_module_handler_calls_only_profile_adapter_given_a_grant():
    headers = Message()
    for name, value in (("x-vertep-module-token", "synthetic-token"), ("x-vertep-user", "operator"),
                        ("x-vertep-role", "moderator"), (access.HEADER, "synthetic-grant")):
        headers[name] = value
    calls = []

    def profile(**kwargs):
        calls.append(kwargs)
        return {"id": "named-char"}

    runtime = module_app.Runtime(connect=lambda: pytest.fail("profile read uses no Engine database"),
                                characters=SimpleNamespace(read_profile=profile))
    kwargs = {"token": b"synthetic-token", "ui": b"", "runtime": runtime}
    assert module_app.dispatch("GET", "/characters/studio/named-char/profile", headers, **kwargs)[0] == 200
    assert calls == [{"character_id": "named-char", "brand_id": "studio", "grant": "synthetic-grant"}]
    del headers[access.HEADER]
    assert module_app.dispatch("GET", "/characters/studio/named-char/profile", headers, **kwargs)[0] == 403
    assert len(calls) == 1


def test_real_loopback_gateway_engine_and_characters_exchange(services, monkeypatch):
    """No production dependencies: real HTTP plus a synthetic account/catalog."""
    import os
    import socket
    import threading
    import time
    from contextlib import ExitStack
    from http.server import ThreadingHTTPServer
    import httpx
    import uvicorn
    from fastapi import FastAPI
    from modules.character_engine.characters_gateway import CharactersGateway

    if os.getenv("VERTEP_CE4_LOOPBACK_TESTS") != "1":
        pytest.skip("explicitly enable loopback module acceptance")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    app = FastAPI()
    app.include_router(gateway.router)

    @app.middleware("http")
    async def fixed_synthetic_user(request, call_next):
        if request.headers.get("x-vertep-module-token") is None:
            request.state.vertep_identity = ("person", "moderator")
            request.state.vertep_brands = {"studio"}
        return await call_next(request)

    actor_calls = []

    class Catalog:
        def get_character(self, char_id, brand_id):
            actor_calls.append((char_id, brand_id))
            owner = "elsewhere" if char_id == "shared-char" else brand_id
            return {"id": char_id, "owner_brand_id": owner, "name": "Synthetic",
                    "active": True, "enabled": True, "system_prompt": "private-fixture"}

    with ExitStack() as stack:
        core_socket = stack.enter_context(socket.socket())
        core_socket.bind(("127.0.0.1", 0))
        core_url = f"http://127.0.0.1:{core_socket.getsockname()[1]}"
        engine_token = gateway.issue_token(access.MODULE, "worker-a").encode()
        engine = stack.enter_context(module_app.Server(("127.0.0.1", 0), token=engine_token, ui=b"",
            runtime=module_app.Runtime(connect=lambda: pytest.fail("profile read uses no Engine database"),
                                       characters=CharactersGateway(core_url=core_url, token=engine_token))))
        character_token = gateway.issue_token("characters", "worker-a")
        monkeypatch.setenv("VERTEP_CORE_URL", core_url)
        monkeypatch.setenv("VERTEP_MODULE_TOKEN", character_token)
        from modules.characters import characters_module
        monkeypatch.setattr(characters_module, "TOKEN", character_token)
        monkeypatch.setattr(characters_module, "CharactersModule", Catalog)
        chars = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), characters_module.Handler))
        services.target.endpoint = f"http://127.0.0.1:{engine.server_port}"
        registry = services.registry
        upstream = SimpleNamespace(module_id="characters", node_id="worker-a",
                                   endpoint=f"http://127.0.0.1:{chars.server_port}",
                                   manifest=SimpleNamespace(api={"routes": ["/characters/{character}"]}))
        monkeypatch.setattr(gateway, "_modules_or_none", lambda: registry)
        monkeypatch.setattr(gateway, "_ready_instance", lambda _registry, name, node=None: {
            "characters": upstream, access.MODULE: services.target if node == "worker-a" else None,
        }.get(name))
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning"))
        for service in (engine, chars):
            thread = threading.Thread(target=service.serve_forever, daemon=True)
            thread.start()
            stack.callback(thread.join, 5)
            stack.callback(service.shutdown)
        thread = threading.Thread(target=lambda: server.run(sockets=[core_socket]), daemon=True)
        thread.start()
        stack.callback(thread.join, 5)
        stack.callback(setattr, server, "should_exit", True)
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started

        with httpx.Client(base_url=core_url, trust_env=False, timeout=5) as client:
            base = "/api/modules/character_engine/v1/characters/"
            own = client.get(base + "studio/named-char/profile")
            assert own.status_code == 200 and own.headers["cache-control"] == "private, no-store"
            assert own.json() == {"id": "named-char", "brand_id": "studio", "name": "Synthetic",
                                  "active": True, "enabled": True}
            assert access.HEADER not in own.headers
            assert client.get(base + "other/named-char/profile").status_code == 403
            assert client.get(base + "studio/shared-char/profile").status_code != 200
            assert actor_calls == [("named-char", "studio"), ("shared-char", "studio")]
