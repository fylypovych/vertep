"""Approved #506 and acquired private memory travel together without a duplicate store."""
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from core.module import character_engine_memory as policy, gateway
from modules.character_engine.memory import Scope
from modules.character_engine.unified_memory import MemoryUnavailable, UnifiedMemory

pytest_plugins = ("tests.module_postgres",)
ROOT = Path(__file__).resolve().parents[1]


def test_broker_cannot_retarget_scope_or_modify_canon():
    scope = "f" * 64
    with pytest.raises(ValueError):
        policy.body_with_scope({"operation": "remember", "conversation": scope, "text": "canary",
                                "memory_id": scope, "occurred_at": 1, "layer": "canon"}, "brand", "hero")
    with pytest.raises(ValueError):
        policy.body_with_scope({"operation": "read", "conversation": scope, "query": "q",
                                "brand": "other"}, "brand", "hero")
    with pytest.raises(ValueError):
        policy.body_with_scope({"operation": "publish", "conversation": scope}, "brand", "hero")


def _reflect_update(date):
    return {"text": "/reflect", "message_id": 3, "date": date,
            "chat": {"type": "private", "id": 101}, "from": {"is_bot": False, "id": 101}}


def test_reflection_requires_a_live_exact_private_command():
    date = int(time.time())
    event = _reflect_update(date)
    request = {"operation": "reflect", "conversation": "a" * 64, "through": date}
    body = policy.body_with_scope(request, "brand", "hero")
    for extra in ({"days": 90}, {"query": "canary"}, {"through": True}):
        with pytest.raises(ValueError):
            policy.body_with_scope({**request, **extra}, "brand", "hero")
    for change in ({"text": "/reflect anything"}, {"text": " /reflect"}, {"text": "/characters"},
                   {"chat": {"type": "group", "id": 101}}, {"from": {"id": 102, "is_bot": False}},
                   {"date": None}, {"date": date + 86400}):
        with policy.grant_for_update("engine-node", {**event, **change}) as grant:
            assert grant is None
    with policy.grant_for_update("engine-node", {**event, "text": "reflect"}) as read_grant:
        assert not policy.accept(read_grant, "engine-node", body)
    with policy.grant_for_update("engine-node", event) as grant:
        assert not policy.accept(grant, "other-node", body)
        assert not policy.accept(grant, "engine-node", {**body, "through": date - 1})
        assert policy.accept(grant, "engine-node", body)
        assert not policy.accept(grant, "engine-node", {**body, "conversation": "b" * 64})
        assert not policy.accept(grant, "engine-node", {**body, "character": "other"})
        assert not policy.accept(grant, "engine-node", {**body, "operation": "read", "query": "/reflect"})
    assert not policy.accept(grant, "engine-node", body)


def test_reflection_projection_rejects_canonical_evidence(monkeypatch):
    memory = UnifiedMemory(origin="http://127.0.0.1:1", module_token=b"fixture")
    scope = Scope("instance", "session", "peer", "hero")
    now = datetime.now(timezone.utc)
    sent = {"operation": "reflect", "through": int(now.timestamp())}
    item = {"id": "a" * 64, "kind": "acquired", "source": {"date": now.date().isoformat()}, "text": "One memory."}
    items = [item]

    def response(brand, character, actual_scope, data, grant):
        assert (brand, character, actual_scope, data, grant) == ("brand", "hero", scope, sent, "live")
        return {"items": items}

    monkeypatch.setattr(memory, "_invoke", response)
    def reflect():
        return memory.reflection_dataset("brand", "hero", scope, through=sent["through"], now=now, grant="live")
    dataset = reflect()
    assert len(dataset.records) == 1
    assert dataset.read_text(dataset.records[0]).endswith(item["text"])
    items[0] = {**item, "kind": "canon", "source": {"title": "book", "page": 1, "version": 1}}
    with pytest.raises(MemoryUnavailable):
        reflect()


@pytest.mark.skipif(os.getenv("VERTEP_CE5_DISPATCH_POSTGRES") != "1",
                    reason="opt in to disposable PostgreSQL memory bridge")
def test_real_506_two_sources_one_context_isolation_and_revocation(module_postgres, monkeypatch, tmp_path):
    import psycopg
    monkeypatch.setenv("VERTEP_CORE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("VERTEP_MODULE_TOKEN", "fixture-characters-token")
    monkeypatch.setenv("CHARACTERS_ROOT", str(tmp_path))
    from modules.characters import characters_logic, characters_module, conversation_memory

    def connection():
        return psycopg.connect(module_postgres)
    def query(sql, params=()):
        with connection() as conn:
            return conn.execute(sql, params).fetchall()
    monkeypatch.setattr(characters_logic, "query", query)
    monkeypatch.setattr(characters_module, "TOKEN", "fixture-characters-token")
    with connection() as conn:
        for path in sorted((ROOT / "modules/characters/migrations").glob("m00[1-4]*.sql")):
            conn.execute(path.read_text())
        conn.execute("""INSERT INTO characters(id,name,owner_brand_id,active) VALUES
            ('hero','Hero','brand',true),('other','Other','different',true)""")
        conn.execute("""INSERT INTO character_timelines(timeline_id,character_id,name,created_by)
            VALUES ('main','hero','main','fixture')""")
        conn.execute("""INSERT INTO character_knowledge_sources(source_id,character_id,title,source_type,rights_status,sha256,created_by,file_path,version)
            VALUES ('book','hero','Book title','text','owned',repeat('0',64),'fixture','/private/never-return',2)""")
        conn.execute("""INSERT INTO character_knowledge_items
            (item_id,character_id,source_id,page_number,layer,truth_status,title,content,status,created_by,epistemic_state)
            VALUES ('book-item','hero','book',17,'canon','fictional_canon','tea','Tea should be black.', 'approved','fixture','knows')""")
    app = FastAPI()
    app.include_router(gateway.router)
    perms = [policy.PERMISSION]
    caller = SimpleNamespace(module_id="character_engine", node_id="engine-node", manifest=SimpleNamespace(
        permissions=perms.copy(), requires=[{"type": "api", "name": policy.SERVICE}]))
    registry = SimpleNamespace(placement=SimpleNamespace(approvals={"character_engine": perms}))
    monkeypatch.setattr(gateway, "_registry", lambda: registry)
    monkeypatch.setattr(gateway, "_caller_module", lambda req, reg: caller)
    monkeypatch.setattr(gateway, "issue_token", lambda *_: "fixture-characters-token")
    with ThreadingHTTPServer(("127.0.0.1", 0), characters_module.Handler) as downstream, TestClient(app) as client:
        downstream_url = f"http://127.0.0.1:{downstream.server_port}"
        thread = Thread(target=downstream.serve_forever)
        thread.start()
        try:
            target = SimpleNamespace(module_id="characters", node_id="fixture", endpoint=downstream_url,
                                     manifest=SimpleNamespace(provides=[{"type": "api", "name": policy.SERVICE, "version": "1.0"}]))
            monkeypatch.setattr(gateway, "_ready_instance", lambda *_: target)
            root = "/api/modules/self/character-engine/characters"
            route = root + "/brand/hero/memory"
            first, second = "a" * 64, "b" * 64
            ref = policy._hash("character-text:101:1")
            date = int(time.time())
            sample = {"operation": "remember", "conversation": first, "memory_id": ref,
                      "text": "In this dialogue, tea means green tea.", "occurred_at": date}
            write_update = {"text": "/remember "+sample["text"], "message_id": 1,
                            "chat": {"id": 101}, "date": date}
            read_update = {"text": "tea", "message_id": 2, "chat": {"id": 101}}
            # Possession of a Characters or Engine token alone cannot forge the conversation request.
            assert httpx.post(downstream_url + conversation_memory.PATH, json=sample,
                              headers={"x-vertep-module-token": "fixture-characters-token"}).status_code == 403
            assert client.post(route, json=sample).status_code == 403
            with policy.grant_for_update("engine-node", write_update) as grant:
                headers = {policy.GRANT_HEADER: grant}
                assert client.post(route, json=sample, headers=headers).json() == {"stored": True}
                assert client.post(route, json=sample, headers=headers).json() == {"stored": True}
                assert client.post(route, json={**sample, "text": "replace this"}, headers=headers).status_code == 403
                assert client.post(route, json={**sample, "layer": "canon"}, headers=headers).status_code == 422
            request = {"operation": "read", "conversation": first, "query": "tea", "provenance": True}
            with policy.grant_for_update("engine-node", read_update) as grant:
                headers = {policy.GRANT_HEADER: grant}
                result = client.post(route, json=request, headers=headers)
                assert result.headers["cache-control"] == "private, no-store"
                assert {item["kind"] for item in result.json()["items"]} == {"canon", "acquired"}
                sources = {item["kind"]: item["source"] for item in result.json()["items"]}
                assert sources["canon"] == {"title": "Book title", "page": 17, "version": 2}
                assert len(sources["acquired"]["date"]) == 10
                assert "/private/never-return" not in result.text
                assert all("source" not in item for item in client.post(
                    route, json={k: v for k, v in request.items() if k != "provenance"},
                    headers=headers).json()["items"])
                assert client.post(route, json={**request, "conversation": second}, headers=headers).status_code == 403
                assert client.post(route, json={**request, "query": "other"}, headers=headers).status_code == 403
            assert client.post(route, json=request, headers=headers).status_code == 403  # closed grant
            with policy.grant_for_update("engine-node", {**read_update, "chat": {"id": 202}}) as grant:
                headers = {policy.GRANT_HEADER: grant}
                other_dialogue = client.post(route, json={**request, "conversation": second}, headers=headers).json()["items"]
                assert {item["kind"] for item in other_dialogue} == {"canon"}
            with policy.grant_for_update("engine-node", read_update) as grant:
                headers = {policy.GRANT_HEADER: grant}
                assert client.post(root + "/different/hero/memory", json=request, headers=headers).status_code == 403
            client_adapter = UnifiedMemory(origin="http://127.0.0.1:1", module_token=b"fixture")
            monkeypatch.setattr(client_adapter, "_invoke", lambda brand, char, scope, data, grant: result.json())
            ds = client_adapter.dataset("brand", "hero", Scope("instance", "session", "peer", "hero"), "tea",
                                        now=datetime.now(timezone.utc))
            assert any("Канон: Book title, стор. 17, версія 2" in ds.read_text(item) for item in ds.records)
            assert any("Набуте в цьому діалозі:" in ds.read_text(item) for item in ds.records)

            with connection() as conn:
                assert conn.execute("SELECT COUNT(*) FROM character_conversation_memory").fetchone()[0] == 1
                conn.execute("UPDATE character_knowledge_sources SET rights_status='revoked' WHERE source_id='book'")
                for scope_id, item_id, message, stamp in [
                    (first, "c" * 64, "Too old.", date - 7 * 86400 - 1),
                    (first, "d" * 64, "Window boundary.", date - 7 * 86400),
                    (first, "e" * 64, "Too new.", date + 1),
                    (second, "f" * 64, "Other dialogue.", date),
                ]:
                    conn.execute("""INSERT INTO character_conversation_memory
                        (character_id,owner_brand_id,conversation_digest,item_id,body,occurred_at)
                        VALUES ('hero','brand',%s,%s,%s,to_timestamp(%s))""",
                        (scope_id, item_id, message, stamp))
            reflection = {"operation": "reflect", "conversation": first, "through": date}
            with policy.grant_for_update("engine-node", _reflect_update(date)) as grant:
                headers = {policy.GRANT_HEADER: grant}
                projection = client.post(route, json=reflection, headers=headers)
                assert projection.status_code == 200 and projection.headers["cache-control"] == "private, no-store"
                assert [item["id"] for item in projection.json()["items"]] == [ref, "d" * 64]
                assert {item["kind"] for item in projection.json()["items"]} == {"acquired"}
                assert client.post(route, json={**reflection, "conversation": second}, headers=headers).status_code == 403
                with connection() as conn:
                    conn.execute("UPDATE character_conversation_memory SET revoked_at=NOW() WHERE item_id=%s", ("d" * 64,))
                projected = client.post(route, json=reflection, headers=headers).json()["items"]
                assert [item["id"] for item in projected] == [ref]
            with policy.grant_for_update("engine-node", read_update) as grant:
                headers = {policy.GRANT_HEADER: grant}
                items = client.post(route, json=request, headers=headers).json()["items"]
                assert {item["kind"] for item in items} == {"acquired"}
                with connection() as conn:
                    conn.execute("UPDATE character_conversation_memory SET revoked_at=NOW()")
                assert client.post(route, json=request, headers=headers).json() == {"items": []}
                perms.clear()
                assert client.post(route, json=request, headers=headers).status_code == 403
        finally:
            downstream.shutdown()
            thread.join()
