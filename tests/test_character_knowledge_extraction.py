"""Character knowledge file -> Worker knowledge_extract -> Characters ingest (#506 K2)."""
import base64
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from datetime import datetime, timezone

from core import knowledge_dispatch, runtime as core_runtime
from core.app import app
from core.api import character_knowledge_upload as upload, tasks as tasks_api
from core.module.knowledge_extraction import ingest, parse_result
from core.state import store, task_queue
from worker.role_executor import execute_knowledge_extract

TEXT = base64.b64encode("Персик має аромат. Самогон з персиків смачний.".encode()).decode()
BODY = {"title": "Ролик", "filename": "a.txt", "source_type": "text", "data_base64": TEXT,
        "rights_status": "owned"}
EXTRACTION = {"chunks": [{"content": "x"}], "page_count": 1}


class FakeQueue:
    def __init__(self, error=None):
        self.calls, self.error = [], error

    def __call__(self, meta, **params):
        if self.error:
            raise self.error
        self.calls.append((meta, params))
        return "task"


def _app(monkeypatch, *, brands, rights="owned", lane=None):
    app = FastAPI()

    @app.middleware("http")
    async def identity(request, call_next):
        request.state.vertep_identity = ("u", "admin" if brands is None else "moderator")
        request.state.vertep_brands = brands
        return await call_next(request)

    app.include_router(upload.router)
    app.dependency_overrides.update({d.dependency: (lambda: None) for r in upload.router.routes for d in r.dependencies})
    sent = []

    def call(request, method, route, **kwargs):
        sent.append((method, route, kwargs))
        return {"source_id": "src-1", "rights_status": rights}

    monkeypatch.setattr(upload, "_call", call)
    fake = lane or FakeQueue()
    monkeypatch.setattr(knowledge_dispatch, "enqueue", fake)
    return TestClient(app), sent, SimpleNamespace(knowledge_extraction=fake)


def test_verified_upload_registers_source_and_queues_extraction(monkeypatch):
    client, sent, fake = _app(monkeypatch, brands={"b1"})
    answer = client.post("/api/characters/c1/knowledge/upload?brand_id=b1", json=BODY)
    assert answer.status_code == 202
    assert answer.json() == {"source": {"source_id": "src-1", "rights_status": "owned"}, "extraction": "queued"}
    method, route, kwargs = sent[0]
    assert (method, route, kwargs["params"]) == ("POST", "/characters/c1/knowledge/sources", {"brand_id": "b1"})
    assert kwargs["json_body"]["origin"] == "a.txt" and kwargs["json_body"]["rights_status"] == "owned"
    assert fake.knowledge_extraction.calls == [
        ({"character_id": "c1", "brand_id": "b1", "source_id": "src-1"},
         {"data_base64": TEXT, "source_type": "text"})]


def test_unverified_rights_register_but_never_dispatch(monkeypatch):
    client, sent, fake = _app(monkeypatch, brands=None, rights="unverified")
    answer = client.post("/api/characters/c1/knowledge/upload?brand_id=b1", json={**BODY, "rights_status": "unverified"})
    assert answer.status_code == 202 and answer.json()["extraction"] == "skipped_unverified_rights"
    assert sent and fake.knowledge_extraction.calls == []


def test_module_rights_win_over_request(monkeypatch):
    # An idempotent re-upload keeps the stored (unverified) rights even if the request claims "owned".
    client, _, fake = _app(monkeypatch, brands=None, rights="unverified")
    assert client.post("/api/characters/c1/knowledge/upload?brand_id=b1", json=BODY).json()["extraction"] \
        == "skipped_unverified_rights"
    assert fake.knowledge_extraction.calls == []


def test_moderator_of_another_brand_is_refused_before_any_call(monkeypatch):
    client, sent, _ = _app(monkeypatch, brands={"other"})
    assert client.post("/api/characters/c1/knowledge/upload?brand_id=b1", json=BODY).status_code == 403
    assert sent == []


@pytest.mark.parametrize("patch", [
    {"source_type": "exe"}, {"rights_status": "maybe"}, {"title": ""}, {"data_base64": "not base64!!"},
    {"data_base64": base64.b64encode(b"x" * (upload.MAX_UPLOAD_BYTES + 1)).decode()}])
def test_invalid_upload_is_rejected_without_calls(monkeypatch, patch):
    client, sent, _ = _app(monkeypatch, brands=None)
    assert client.post("/api/characters/c1/knowledge/upload?brand_id=b1", json={**BODY, **patch}).status_code in {413, 422}
    assert sent == []


def test_oversized_upload_is_reported_as_too_large(monkeypatch):
    client, sent, _ = _app(monkeypatch, brands=None)
    data = base64.b64encode(b"x" * (upload.MAX_UPLOAD_BYTES + 5 * 1024 * 1024)).decode()
    assert client.post("/api/characters/c1/knowledge/upload?brand_id=b1", json={**BODY, "data_base64": data}).status_code == 413
    assert sent == []


def test_canon_upload_marks_the_source(monkeypatch):
    client, sent, _ = _app(monkeypatch, brands=None)
    for canon in (True, False):
        client.post("/api/characters/c1/knowledge/upload?brand_id=b1", json={**BODY, "canon": canon})
    assert sent[0][2]["json_body"]["metadata"] == {"canon": True}
    assert "metadata" not in sent[1][2]["json_body"]


def test_busy_or_missing_worker_keeps_source_and_reports_not_queued(monkeypatch):
    client, sent, _ = _app(monkeypatch, brands=None, lane=FakeQueue(knowledge_dispatch.ExtractionNotQueued("No worker")))
    answer = client.post("/api/characters/c1/knowledge/upload?brand_id=b1", json=BODY)
    assert answer.status_code == 202 and answer.json()["extraction"] == "not_queued" and sent


def test_moderator_may_post_upload_only(monkeypatch):
    from core.api.auth import _moderator_may_change
    request = lambda path, method="POST": SimpleNamespace(url=SimpleNamespace(path=path), method=method)
    assert _moderator_may_change(request("/api/characters/c1/knowledge/upload"), {"b1"})
    assert not _moderator_may_change(request("/api/characters/c1/knowledge/sources"), {"b1"})


# -- static task queue: enqueue -> claim -> Worker -> result -> ingest ----------------------

META = {"character_id": "c1", "brand_id": "b1", "source_id": "src-1"}


@pytest.fixture
def stand(monkeypatch):
    monkeypatch.setattr(tasks_api, "_valid_worker_request", lambda *_: True)
    monkeypatch.setattr("core.system_state.dispatch_allowed", lambda: True)
    monkeypatch.setattr(tasks_api, "dispatch_allowed", lambda: True)
    saved = dict(store.workers)
    store.workers.clear()
    from core.version import WORKER_API, application_version
    from tests.media_harness import worker_probe
    store.workers["n1"] = {"node_name": "n1", "status": "READY", "capabilities": ["text_generation"],
                           "allowed_capabilities": ["text_generation"], "worker_api": WORKER_API,
                           "version": application_version(), "self_test": worker_probe({"text"}),
                           "last_seen": datetime.now(timezone.utc).isoformat(), "vram_mb": 0}
    monkeypatch.setattr(store, "save_worker", lambda *_: None)
    for task in [*task_queue.ready_tasks(), *task_queue.inflight_tasks()]:
        task_queue.discard(task["task_id"])
    yield TestClient(app)
    store.workers.clear()
    store.workers.update(saved)
    for task in [*task_queue.ready_tasks(), *task_queue.inflight_tasks()]:
        task_queue.discard(task["task_id"])


def _artifact(body):
    return [{"filename": "knowledge_extract.json", "kind": "knowledge_extract",
             "data_base64": base64.b64encode(json.dumps(body).encode()).decode()}]


def _claim(client, node="n1"):
    return client.post("/api/tasks/claim", json={"node_name": node, "gpu_name": "", "vram_mb": 0,
                                                  "capabilities": ["text_generation"]}).json()["task"]


def test_queued_task_is_claimed_by_text_worker_and_really_extracted(stand):
    knowledge_dispatch.enqueue(META, data_base64=TEXT, source_type="text")
    task = _claim(stand)
    assert task["task"] == "knowledge_extract" and task["data_base64"] == TEXT and task["source_id"] == "src-1"
    assert store.workers["n1"]["current_task"] == task["task_id"] and _claim(stand) is None
    assert stand.post("/api/tasks/renew", json={"node_name": "n1", "task_id": task["task_id"]}).json() == {"renewed": True}
    extraction = parse_result(execute_knowledge_extract(task))
    assert extraction["chunks"] and "Персик" in extraction["chunks"][0]["content"]


def test_enqueue_is_refused_without_text_worker_or_when_busy(stand):
    store.workers["n1"]["capabilities"] = ["image_generation"]
    with pytest.raises(knowledge_dispatch.ExtractionNotQueued, match="Text Worker"):
        knowledge_dispatch.enqueue(META, data_base64=TEXT, source_type="text")
    store.workers["n1"]["capabilities"] = ["text_generation"]
    for _ in range(knowledge_dispatch.MAX_ACTIVE):
        knowledge_dispatch.enqueue(META, data_base64=TEXT, source_type="text")
    with pytest.raises(knowledge_dispatch.ExtractionNotQueued, match="busy"):
        knowledge_dispatch.enqueue(META, data_base64=TEXT, source_type="text")


def test_result_ingests_with_publish_items_and_frees_worker(stand, monkeypatch):
    calls = []
    monkeypatch.setattr("core.module.gateway.call_module", lambda *a, **k: calls.append((a, k)) or (200, {}))
    monkeypatch.setattr(tasks_api.threading, "Thread", lambda target, args, daemon: SimpleNamespace(start=lambda: target(*args)))
    knowledge_dispatch.enqueue(META, data_base64=TEXT, source_type="text")
    task = _claim(stand)
    message = {"job_id": knowledge_dispatch.JOB_ID, "node_name": "n1", "task_id": task["task_id"], "success": True,
               "artifacts": _artifact(EXTRACTION)}
    assert stand.post("/api/tasks/result", json=message).json() == {"accepted": True}
    assert store.workers["n1"]["current_task"] is None
    (args, kwargs), = calls
    assert args[:3] == ("characters", "POST", "/characters/c1/knowledge/sources/src-1/chunks")
    assert kwargs["params"] == {"brand_id": "b1"} and kwargs["json_body"] == {**EXTRACTION, "publish_items": True}
    assert stand.post("/api/tasks/result", json=message).status_code == 409  # replay is stale


def test_result_from_another_node_or_failure_never_ingests(stand, monkeypatch, caplog):
    monkeypatch.setattr("core.module.gateway.call_module", lambda *a, **k: pytest.fail("must not ingest"))
    knowledge_dispatch.enqueue(META, data_base64=TEXT, source_type="text")
    task = _claim(stand)
    base = {"job_id": knowledge_dispatch.JOB_ID, "task_id": task["task_id"], "success": True, "artifacts": _artifact(EXTRACTION)}
    assert stand.post("/api/tasks/result", json={**base, "node_name": "n2"}).status_code == 409
    assert stand.post("/api/tasks/result", json={**base, "node_name": "n1", "success": False, "error": "boom"}).json() \
        == {"accepted": True}
    assert "src-1" in caplog.text and store.workers["n1"]["current_task"] is None


def test_expired_lease_warns_and_frees_worker(stand, caplog):
    knowledge_dispatch.enqueue(META, data_base64=TEXT, source_type="text")
    task = _claim(stand)
    knowledge_dispatch.expired(task)
    assert "src-1" in caplog.text and store.workers["n1"]["current_task"] is None
    assert task_queue.find(task["task_id"]) is None


def test_runtime_watchdog_routes_expired_knowledge_task(monkeypatch):
    seen = []
    monkeypatch.setattr(knowledge_dispatch, "expired", seen.append)
    monkeypatch.setattr(task_queue, "requeue_expired", lambda: [{"task_id": "t", "kind": "knowledge_extract"}])
    core_runtime._process_expired_leases()
    assert seen == [{"task_id": "t", "kind": "knowledge_extract"}]


@pytest.mark.parametrize("answer", ["down", None, (500, {})])
def test_ingest_failures_are_logged_not_raised(monkeypatch, caplog, answer):
    import httpx

    def call(*a, **k):
        if answer == "down":
            raise httpx.ConnectError("down")
        return answer
    monkeypatch.setattr("core.module.gateway.call_module", call)
    assert ingest(META, EXTRACTION) is False and "src-1" in caplog.text


def test_parse_result_rejects_malformed():
    assert parse_result(None) is None and parse_result([{"kind": "text"}]) is None
    assert parse_result([{"kind": "knowledge_extract", "data_base64": "@@"}]) is None
    assert parse_result(_artifact({"no": "chunks"})) is None
