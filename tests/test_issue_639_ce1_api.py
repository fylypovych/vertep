"""CE1 module API: live HTTP handler with disposable PostgreSQL; no remote grants."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
import base64
import json

import pytest

from modules.character_engine import api_v1, api_store, module_app
from modules.character_engine.package import (
    CHARACTER_PACKAGE_DOCUMENTS, CharacterPackage, export_character_package, load_character_package,
)

pytest_plugins = ("tests.module_postgres",)
ROOT = Path(__file__).resolve().parents[1]
TOKEN = b"synthetic-module-token-for-tests"
ACTIONS = frozenset(a for methods in api_v1._ROUTE_SPECS.values() for a in methods.values())
OWNER = api_v1.Grant("alice", "brand", "character", "timeline", "instance", ACTIONS, True)


def sample(grant=OWNER):
    documents = {key: {} for key in CHARACTER_PACKAGE_DOCUMENTS}
    documents["identity.json"] = {
        "character_id": grant.character_id, "owner_brand_id": grant.brand_id, "timeline_id": grant.timeline_id,
    }
    documents["personality.json"] = {"traits": {"trust": {"value": None, "min": "0.0000", "max": "100.0000",
                                                        "stability": "50.0000", "protected": False}}}
    manifest = {"schema_version": "character-package/1", "package_id": "test-pack", "version": "1",
                "provenance": {"source": "synthetic"}, "required_features": []}
    return export_character_package(CharacterPackage(manifest, documents,
        ({"id": "test-memory", "detail": None, "visibility": "personal"},)), include_private=True)


@pytest.fixture
def database(module_postgres):
    import pg8000.dbapi
    import psycopg
    from urllib.parse import urlsplit
    address = urlsplit(module_postgres)
    with psycopg.connect(module_postgres) as conn:
        conn.execute("CREATE SCHEMA mod_character_engine")
        conn.execute("SET LOCAL search_path TO mod_character_engine, pg_catalog")
        for path in sorted((ROOT / "modules/character_engine/migrations").glob("m*.sql")):
            conn.execute(path.read_text())
        conn.commit()

    def connect():
        cn = pg8000.dbapi.connect(user=address.username, password=address.password, host=address.hostname,
                                  port=address.port, database=address.path[1:])
        c = cn.cursor()
        c.execute("SET search_path TO mod_character_engine, pg_catalog")
        c.close()
        cn.commit()
        return cn
    return connect


@pytest.fixture
def http(database):
    def resolver(actor, action, _):
        return {"alice": OWNER, "bob": replace(OWNER, actor_id="bob"),
                "other": replace(OWNER, actor_id="other", brand_id="another")}.get(actor)

    runtime = module_app.Runtime(connect=database, api_resolver=resolver)
    with module_app.Server(("127.0.0.1", 0), token=TOKEN, ui=b"test", runtime=runtime) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            yield lambda *a, **kw: request(server.server_port, *a, **kw)
        finally:
            server.shutdown()
            worker.join()


def request(port, method, path, *, data=None, actor="alice", brand="brand", key=None, revision=None, token=TOKEN):
    c = HTTPConnection("127.0.0.1", port, timeout=8)
    headers = {"x-vertep-module-token": token.decode(), "x-vertep-user": actor, "x-vertep-role": "moderator",
               "x-vertep-brands": brand}
    if key is not None:
        headers["idempotency-key"] = key
    if revision is not None:
        headers["if-match"] = revision
    if data is not None:
        headers["content-type"] = "application/json"
    try:
        c.request(method, path, body=None if data is None else json.dumps(data).encode(), headers=headers)
        reply = c.getresponse()
        raw = reply.read()
        return reply.status, json.loads(raw) if reply.getheader("content-type").startswith("application/json") else raw
    finally:
        c.close()


def create(http, *, raw=None, **data):
    return http("POST", "/instances", key="create", data={
        "character_id": "character", "timeline_id": "timeline", **data,
        **({"package": base64.b64encode(raw).decode()} if raw is not None else {}),
    })


def test_fail_closed_without_operation_specific_grant():
    scope = module_app.Runtime(connect=lambda: pytest.fail("database must not be accessed"))
    with module_app.Server(("127.0.0.1", 0), token=TOKEN, ui=b"test", runtime=scope) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            st, body = request(server.server_port, "GET", "/instances/instance/memories")
            assert st == 403
            assert body["error"]["code"] == "operation_grant_unavailable"
            assert request(server.server_port, "GET", "/instances", token=b"another")[0] == 401
            assert request(server.server_port, "GET", "/instances/instance/unlisted")[0] == 404
        finally:
            server.shutdown()
            worker.join()


def test_package_roundtrip_revision_and_concurrent_idempotency(http):
    original = sample()
    assert create(http, raw=original, dry_run=True)[1] == {"valid": True, "conflict": False, "applied": False}
    assert http("GET", "/instances/instance")[0] == 404
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = list(pool.map(lambda _: create(http, raw=original), range(2)))
    assert a == b and a[0] == 201
    assert http("GET", "/instances/instance", actor="bob")[0] == 404
    assert http("GET", "/instances/instance", actor="other")[0] == 403
    assert http("POST", "/instances/instance/initialize", key="initialize")[0] == 202
    status, state = http("GET", "/instances/instance/state")
    assert status == 200 and state["state"]["traits"]["trust"]["value"] is None
    status, exported = http("POST", "/instances/instance/export", key="export", data={"include_private": True})
    assert status == 200 and load_character_package(exported) == load_character_package(original)
    status, public = http("POST", "/instances/instance/export", key="export-public", data={})
    assert status == 200 and load_character_package(public).memory == ()
    assert http("PATCH", "/instances/instance/profile", key="patch", revision='"0"', data={"appearance": {}})[0] == 412
    assert http("PATCH", "/instances/instance/profile", key="patch", revision='"1"', data={"appearance": {}})[0] == 200
    assert http("PATCH", "/instances/instance/profile", key="patch", revision='"1"',
                data={"appearance": {"changed": True}})[0] == 409
    assert http("PATCH", "/instances/instance/profile", key="bad", revision='"2"', data={"personality": {}})[0] == 422
    status, scope = http("POST", "/instances/instance/conversations", key="conversation",
                         data={"channel_context": "session-a"})
    assert status == 201
    assert http("GET", f"/instances/instance/conversations/{scope['id']}/messages") == (200, {"items": [], "next_cursor": None})
    assert http("GET", f"/instances/instance/conversations/{scope['id']}/messages", actor="bob")[0] == 404
    assert http("POST", "/instances/instance/reflect", key="pending")[0] == 503


def test_bad_import_never_persists_partial_package(http):
    assert create(http, raw=b"not a zip")[0] == 422
    other = replace(OWNER, character_id="other-character")
    assert create(http, raw=sample(other))[0] == 403
    assert http("GET", "/instances/instance")[0] == 404
    assert create(http, raw=sample())[0] == 201

def test_simulation_queue_runs_once_and_cancel_stays_cancelled(http, database):
    from modules.character_engine.modes import EngineMode
    modes = EngineMode(database)
    modes.set("advanced", expected_epoch=modes.current().epoch)
    assert create(http, raw=sample())[0] == 201
    assert http("POST", "/instances/instance/initialize", key="init")[0] == 202
    status, op = http("POST", "/instances/instance/aging", key="age",
                      data={"enabled": True, "rate": "1.25", "revision": 0})
    assert status == 202 and op["status"] == "pending"
    uri = "/operations/" + op["operation_id"]
    assert http("GET", uri) == (200, op)
    assert http("GET", uri, actor="bob")[0] == 404
    store = api_store.Store(database)
    with pytest.raises(api_v1.APIError) as e:
        store.run_simulation(OWNER, op["operation_id"])
    assert e.value.status == 403
    executor = replace(OWNER, operations=OWNER.operations | {"run_simulation"})
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = list(pool.map(lambda _: store.run_simulation(executor, op["operation_id"]), range(2)))
    assert a == b and a["status"] == "completed" and a["result"]["revision"] == 1
    assert http("POST", "/instances/instance/aging", key="age",
                data={"revision": 0, "rate": "1.25", "enabled": True}) == (202, op)
    _, op = http("POST", "/instances/instance/advance", key="later", data={"revision": 1})
    assert http("POST", "/operations/" + op["operation_id"] + "/cancel", key="cancel")[1]["status"] == "cancelled"
    assert store.run_simulation(executor, op["operation_id"])["status"] == "cancelled"
