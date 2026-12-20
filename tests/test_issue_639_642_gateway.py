"""CE1 actual CORE HTTP Gateway, Character Engine process handler and PostgreSQL."""
import base64
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest
import uvicorn

from core import security
from core.app import app
from core.module import gateway
from modules.character_engine import api_v1, module_app
from modules.character_engine.package import load_character_package
from tests.test_issue_639_ce1_api import OWNER, database, sample  # shared disposable schema

pytest_plugins = ("tests.module_postgres",)
CE = "/api/modules/character_engine/v1"


@pytest.fixture
def live_gateway(database, monkeypatch, tmp_path):
    from core.first_run import config_root

    accounts = {
        "alice": {"role": "moderator", "brands": ["brand"]},
        "bob": {"role": "moderator", "brands": ["other"]},
        "charlie": {"role": "moderator", "brands": ["brand"]},
    }
    users = config_root() / "users.json"
    previous_users = users.read_bytes()
    users.write_text(json.dumps(accounts))
    monkeypatch.setenv("VERTEP_MODULE_AUDIT_FILE", str(tmp_path / "module-audit.jsonl"))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    records = {"character": "brand", "another": "other", "empty": "brand"}
    targets = {}

    class Registry:
        def instances(self):
            return list(targets.values())

        def ready_instances(self, name):
            return [targets[name]] if name in targets else []

    monkeypatch.setattr(gateway, "_modules_or_none", Registry)
    core_socket = socket.socket()
    core_socket.bind(("127.0.0.1", 0))
    core_base = f"http://127.0.0.1:{core_socket.getsockname()[1]}"
    engine_token = gateway.issue_token("character_engine", "test-node").encode()
    character_token = gateway.issue_token("characters", "test-node")
    engine = module_app.Server(("127.0.0.1", 0), token=engine_token, ui=b"test", runtime=module_app.Runtime(
        connect=database, api_core=core_base, api_token=engine_token,
    ))

    class Characters(BaseHTTPRequestHandler):
        def do_GET(self):
            char = urlsplit(self.path).path.removeprefix("/characters/")
            permitted = self.headers.get("x-vertep-module-token") == character_token and char in records
            self.send_response(200 if permitted else 404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"id": char, "owner_brand_id": records[char],
                                         "system_prompt": "private-fixture"} if permitted else {}).encode())

    characters = ThreadingHTTPServer(("127.0.0.1", 0), Characters)
    for service, name, routes in ((engine, "character_engine", api_v1.ROUTES),
                                  (characters, "characters", ["/characters/{id}"])):
        targets[name] = SimpleNamespace(
            module_id=name, node_id="test-node", state="READY",
            endpoint=f"http://127.0.0.1:{service.server_port}",
            manifest=SimpleNamespace(api={"namespace": name, "version": "1.0", "routes": routes}, requires=[]),
        )
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="error"))
    threads = [threading.Thread(target=service.serve_forever, daemon=True) for service in (engine, characters)]
    threads.append(threading.Thread(target=server.run, kwargs={"sockets": [core_socket]}, daemon=True))
    for thread in threads:
        thread.start()
    try:
        until = time.monotonic() + 10
        while not server.started and time.monotonic() < until:
            time.sleep(.02)
        assert server.started
        with httpx.Client(base_url=core_base, timeout=15, trust_env=False) as client:
            def call(method, route, *, actor="alice", body=None, key="test-key"):
                role = "admin" if actor == "admin" else accounts[actor]["role"]
                session = security._session_token(actor, role)
                return client.request(method, CE + route, json=body,
                                      headers={"Cookie": f"vertep_session={session}; vertep_csrf=test-csrf",
                                               "x-csrf-token": "test-csrf", "Idempotency-Key": key})
            yield call, records
    finally:
        server.should_exit = True
        engine.shutdown()
        characters.shutdown()
        for thread in threads:
            thread.join(timeout=10)
        engine.server_close()
        characters.server_close()
        core_socket.close()
        users.write_bytes(previous_users)


def test_639_create_ownership_and_disabled_operations(live_gateway):
    call, records = live_gateway
    data = {"character_id": "empty", "timeline_id": "main"}
    assert call("POST", "/instances", actor="bob", body=data).status_code == 403
    created = call("POST", "/instances", body=data)
    assert created.status_code == 201, created.text
    ident = created.json()["id"]
    assert created.json()["owner_brand_id"] == "brand"
    assert call("POST", "/instances", body=data).json() == created.json()
    assert call("POST", "/instances", actor="admin",
                body={"character_id": "another", "timeline_id": "main"}).status_code == 201
    for actor in ("alice", "admin"):
        for method, suffix in (("GET", "conversations/synthetic/messages"), ("GET", "memories"),
                               ("POST", "aging"), ("POST", "approvals/synthetic"), ("DELETE", "")):
            route = f"/instances/{ident}" + (f"/{suffix}" if suffix else "")
            assert call(method, route, actor=actor).status_code == 403
    assert call("POST", f"/instances/{ident}/export", actor="charlie", body={}).status_code == 404
    records["empty"] = "other"
    assert call("POST", f"/instances/{ident}/export", body={}).status_code == 403


@pytest.mark.parametrize("actor,character,brand", [("alice", "character", "brand"), ("admin", "another", "other")])
def test_642_gateway_import_and_public_round_trip(live_gateway, actor, character, brand):
    from dataclasses import replace
    call, _ = live_gateway
    original = sample(replace(OWNER, character_id=character, brand_id=brand))
    data = {"character_id": character, "timeline_id": "timeline", "package": base64.b64encode(original).decode()}
    preview = call("POST", "/instances", actor=actor, body={**data, "dry_run": True}, key="preview")
    assert preview.status_code == 200 and preview.json()["applied"] is False
    if actor == "alice":
        assert call("POST", "/instances", actor="bob", body=data).status_code == 403
        broken = call("POST", "/instances", actor=actor, body={**data, "package": "AAAAAAAA"}, key="bad")
        assert broken.status_code == 422
    imported = call("POST", "/instances", actor=actor, body=data)
    assert imported.status_code == 201, imported.text
    ident = imported.json()["id"]
    path = f"/instances/{ident}/export"
    result = call("POST", path, actor=actor, body={"include_private": False}, key="export")
    assert result.status_code == 200 and result.headers["cache-control"] == "private, no-store"
    archived = load_character_package(result.content)
    assert archived.documents["identity.json"]["owner_brand_id"] == brand
    assert archived.memory == ()
    for denied in {"alice", "admin"}:
        assert call("POST", path, actor=denied, body={"include_private": True}).status_code == 403
    if actor == "alice":
        assert call("POST", path, actor="admin", body={}).content == result.content or (
            load_character_package(call("POST", path, actor="admin", body={}).content) == archived)
        assert call("POST", path, actor="bob", body={}).status_code == 404
    valid_again = call("POST", "/instances", actor=actor, key="round-trip", body={
        **data, "package": base64.b64encode(result.content).decode(), "dry_run": True,
    })
    assert valid_again.status_code == 200 and valid_again.json()["conflict"] is True
