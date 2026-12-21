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
from modules.character_engine import api_store, api_v1, module_app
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
        for suffix in ("conversations/synthetic/messages", "memories"):
            assert call("GET", f"/instances/{ident}/{suffix}", actor=actor).status_code == 403
    route = f"/instances/{ident}/approvals/synthetic"
    assert call("POST", route, actor="alice").status_code == 403
    assert call("POST", route, actor="admin").status_code == 404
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


def test_639_aging_through_gateway_uses_instance_owner(live_gateway, database):
    from modules.character_engine.modes import EngineMode

    call, records = live_gateway
    data = {"character_id": "character", "timeline_id": "main"}
    created = call("POST", "/instances", body=data)
    assert created.status_code == 201, created.text
    ident = created.json()["id"]
    route = f"/instances/{ident}/aging"
    config = {"enabled": True, "rate": "1.25", "revision": 0}
    assert call("POST", route, actor="bob", body=config).status_code == 404
    assert call("POST", route, actor="alice", body=config).status_code == 409  # simple mode
    modes = EngineMode(database)
    modes.set("advanced", expected_epoch=modes.current().epoch)
    # A same-brand moderator may manage an instance owned by another user.
    applied = call("POST", route, actor="charlie", body=config)
    assert applied.status_code == 200, applied.text
    assert applied.json()["status"] == "completed"
    assert call("POST", route, actor="charlie", body=config).json() == applied.json()
    assert call("POST", route, actor="charlie", body={**config, "rate": 2}).status_code == 409
    assert call("POST", route, actor="admin", body=config).status_code == 409  # stale revision
    off = call("POST", route, actor="admin",
               body={"enabled": False, "revision": applied.json()["result"]["revision"]})
    assert off.status_code == 200, off.text
    with api_store.Store(database)._tx() as cur:
        cur.execute("""SELECT s.principal_id, sim.checkpoint::text FROM ce5_snapshot s
            JOIN ce5_simulation sim USING (brand_id,character_id,scope_digest)""")
        (owner, checkpoint), = cur.fetchall()
        assert owner == "alice"
        assert json.loads(checkpoint)["aging_enabled"] is False
        assert json.loads(checkpoint)["aging_rate"] == "1.25"
    records["character"] = "other"
    assert call("POST", route, actor="admin", body=config).status_code == 403


def test_639_delete_through_gateway_requires_admin_and_confirmation(live_gateway, database):
    from modules.character_engine.modes import EngineMode

    call, records = live_gateway
    data = {"character_id": "character", "timeline_id": "main"}
    created = call("POST", "/instances", body=data)
    assert created.status_code == 201, created.text
    ident = created.json()["id"]
    keep = call("POST", "/instances", body={**data, "timeline_id": "keep"}, key="keep").json()["id"]
    route = f"/instances/{ident}"
    confirmed = {"confirm_instance_id": ident}
    for actor in ("alice", "bob"):
        assert call("DELETE", route, actor=actor, body=confirmed).status_code == 403
    assert call("DELETE", route, actor="admin", body={}).status_code == 422
    modes = EngineMode(database)
    modes.set("advanced", expected_epoch=modes.current().epoch)
    for target in (ident, keep):
        assert call("POST", f"/instances/{target}/aging",
                    body={"enabled": True, "revision": 0}).status_code == 200
    with api_store.Store(database)._tx() as cur:
        cur.execute("""INSERT INTO ce5_memory(brand_id,character_id,scope_digest,memory_id,occurred_at,metadata,body)
            SELECT brand_id,character_id,scope_digest,'synthetic',clock_timestamp(),
                   '{"provenance":[{}]}'::jsonb,'fictional' FROM ce5_snapshot""")
    removed = call("DELETE", route, actor="admin", body=confirmed, key="remove")
    assert removed.status_code == 200 and removed.json() == {"id": ident, "deleted": True}, removed.text
    assert call("DELETE", route, actor="admin", body=confirmed, key="remove").json() == removed.json()
    assert call("DELETE", route, actor="admin", body=confirmed, key="new-remove").status_code == 404
    assert call("POST", route + "/export", actor="admin", body={}).status_code == 404
    assert records["character"] == "brand"
    with api_store.Store(database)._tx() as cur:
        for table in ("ce1_instance", "ce1_simulator_operation", "ce5_snapshot"):
            cur.execute(f"SELECT instance_id FROM {table}")
            assert list(map(tuple, cur.fetchall())) == [(keep,)]
        cur.execute("SELECT COUNT(*) FROM ce5_memory")
        assert tuple(cur.fetchone()) == (1,)
    assert call("POST", "/instances", body=data, key="recreate").status_code == 201
    assert call("DELETE", route, actor="admin", body=confirmed, key="remove").json() == removed.json()
    assert call("POST", route + "/export", actor="admin", body={}).status_code == 409



def test_639_protected_profile_proposal_and_approval_through_gateway(live_gateway, database):
    from dataclasses import replace
    from modules.character_engine.modes import EngineMode

    call, records = live_gateway
    raw = sample()
    result = call("POST", "/instances", body={
        "character_id": "character", "timeline_id": "timeline", "package": base64.b64encode(raw).decode()})
    assert result.status_code == 201, result.text
    ident = result.json()["id"]
    root = f"/instances/{ident}"
    proposal_route = root + "/approvals"
    proposal = {"trait": "trust", "changes": {"min": "10.0000", "protected": True}}
    assert call("POST", proposal_route, body=proposal).status_code == 403
    assert call("GET", proposal_route).status_code == 403
    assert call("POST", proposal_route, actor="admin", key="wrong",
                body={"trait": "trust", "changes": {"value": "20.0000"}}).status_code == 422
    modes = EngineMode(database)
    modes.set("advanced", expected_epoch=modes.current().epoch)
    assert call("POST", root + "/aging", body={"enabled": True, "revision": 0}).status_code == 200
    pending = call("POST", proposal_route, actor="admin", body=proposal, key="stage")
    assert pending.status_code == 201, pending.text
    approval = pending.json()
    assert approval["status"] == "pending"
    assert call("POST", proposal_route, actor="admin", body=proposal, key="stage").json() == approval
    store = api_store.Store(database)

    def saved_trait():
        with store._tx() as cur:
            cur.execute("SELECT package FROM ce1_instance WHERE instance_id=%s", (ident,))
            return load_character_package(bytes(cur.fetchone()[0])).documents["personality.json"]["traits"]["trust"]

    assert saved_trait()["protected"] is False
    stale = call("POST", proposal_route, actor="admin", key="stale-stage",
                 body={"trait": "trust", "changes": {"protected": True, "min": "5.0000"}})
    assert stale.status_code == 201
    route = f"{proposal_route}/{approval['approval_id']}"
    assert call("POST", route, actor="alice", body={}).status_code == 403
    assert call("POST", route, actor="admin", body=proposal).status_code == 422
    changed = call("POST", route, actor="admin", body={}, key="approve")
    assert changed.status_code == 200 and changed.json()["status"] == "approved", changed.text
    assert call("POST", route, actor="admin", body={}, key="approve").json() == changed.json()
    assert call("POST", route, actor="admin", body={}, key="second").status_code == 409
    stale_route = f"{proposal_route}/{stale.json()['approval_id']}"
    assert call("POST", stale_route, actor="admin", body={}, key="stale-approve").status_code == 409
    record = saved_trait()
    assert record["protected"] is True and record["min"] == "10.0000" and record["value"] is None
    with store._tx() as cur:
        cur.execute("SELECT state::text FROM ce5_snapshot")
        runtime = json.loads(cur.fetchone()[0])["traits"]["trust"]
        assert runtime["protected"] is True and runtime["min"] == "10.0000"

    scope = replace(OWNER, instance_id=ident)
    next_revision = changed.json()["revision"]
    next_change = {"trait": "trust", "changes": {"max": "90.0000"}}
    with pytest.raises(api_v1.APIError) as denied:
        store.stage_engine_profile_change(scope, next_change, base_revision=next_revision, source_id="runtime-1")
    assert denied.value.status == 403
    scope = replace(scope, operations=frozenset({"propose_protected_from_engine"}))
    status, engine = store.stage_engine_profile_change(scope, next_change, base_revision=next_revision,
                                                        source_id="runtime-1")
    assert status == 201 and engine["status"] == "pending"
    assert store.stage_engine_profile_change(scope, next_change, base_revision=next_revision,
                                             source_id="runtime-1") == (201, engine)
    review = call("GET", proposal_route, actor="admin").json()["items"]
    assert review == [{"approval_id": engine["approval_id"], **next_change,
                       "revision": next_revision, "expires_at": engine["expires_at"]}]
    target = f"{proposal_route}/{engine['approval_id']}"
    records["character"] = "other"
    assert call("POST", target, actor="admin", body={}, key="owner-changed").status_code == 403
    records["character"] = "brand"
    assert call("POST", target, actor="admin", body={}, key="engine-approval").status_code == 200
    assert call("GET", proposal_route, actor="admin").json() == {"items": []}
    expired = call("POST", proposal_route, actor="admin", body={
        "trait": "trust", "changes": {"max": "95.0000"}}, key="expiry").json()["approval_id"]
    with store._tx() as cur:
        cur.execute("""UPDATE ce1_protected_approval SET expires_at=clock_timestamp()-interval '1 minute'
            WHERE approval_id=%s::uuid""", (expired,))
    assert call("POST", proposal_route + "/" + expired, actor="admin", body={}).status_code == 409
    assert saved_trait()["max"] == "90.0000"
