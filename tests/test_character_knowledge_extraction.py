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
    {"data_base64": base64.b64encode(b"x" * (upload.max_knowledge_bytes() + 1)).decode()}])
def test_invalid_upload_is_rejected_without_calls(monkeypatch, patch):
    client, sent, _ = _app(monkeypatch, brands=None)
    assert client.post("/api/characters/c1/knowledge/upload?brand_id=b1", json={**BODY, **patch}).status_code in {413, 422}
    assert sent == []


def test_oversized_upload_is_reported_as_too_large(monkeypatch):
    client, sent, _ = _app(monkeypatch, brands=None)
    data = base64.b64encode(b"x" * (upload.max_knowledge_bytes() + 5 * 1024 * 1024)).decode()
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


def test_enqueue_is_refused_only_when_the_queue_is_full(stand):
    for _ in range(knowledge_dispatch.MAX_ACTIVE):
        knowledge_dispatch.enqueue(META, data_base64=TEXT, source_type="text")
    with pytest.raises(knowledge_dispatch.ExtractionNotQueued, match="full"):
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


# -- PDF: upload -> Worker download -> Markdown source, the PDF is removed -------------------

@pytest.fixture
def pdf_stand(stand, monkeypatch, tmp_path):
    from core import pdf_knowledge, shared_storage
    monkeypatch.setattr(shared_storage, "SHARE_ROOT", tmp_path)
    monkeypatch.setattr(pdf_knowledge, "_finished", {})
    monkeypatch.setattr(tasks_api.threading, "Thread",
                        lambda target, args, daemon: SimpleNamespace(start=lambda: target(*args)))
    api = FastAPI()

    @api.middleware("http")
    async def identity(request, call_next):
        request.state.vertep_identity, request.state.vertep_brands = ("olena", "moderator"), {"b1", "b2"}
        return await call_next(request)

    api.include_router(upload.router)
    api.dependency_overrides.update({d.dependency: (lambda: None) for r in upload.router.routes for d in r.dependencies})
    monkeypatch.setattr(upload, "_call", lambda *a, **k: {"id": "c1", "owner_brand_id": "b1"})
    return SimpleNamespace(user=TestClient(api), worker=stand,
                           files=lambda: sorted(p.name for p in tmp_path.rglob("*") if p.is_file()))


def _send_pdf(s, brand="b1", data=b"%PDF-1.4 book", **fields):
    return s.user.post(f"/api/characters/c1/knowledge/upload-pdf?brand_id={brand}",
                       data={"title": "Книга", "rights_status": "owned", **fields},
                       files={"file": ("book.pdf", data, "application/pdf")})


def _conversions(s):
    return s.user.get("/api/characters/c1/knowledge/conversions?brand_id=b1").json()


def _result(s, task, artifacts, success=True):
    return s.worker.post("/api/tasks/result", json={"job_id": knowledge_dispatch.JOB_ID, "node_name": "n1", "success": success,
                                                    "task_id": task["task_id"], "artifacts": artifacts})


PDF_EXTRACTION = {"source_sha256": "of-the-pdf", "page_count": 2, "markdown": "## Сторінка 1\n\nтекст",
                  "chunks": [{"content": "текст", "page_number": 1}]}


def test_pdf_becomes_markdown_source_and_is_removed(pdf_stand, monkeypatch):
    import hashlib
    calls = []
    monkeypatch.setattr("core.module.gateway.call_module", lambda *a, **k: calls.append((a, k)) or (
        200, {"source_id": "src-9", "rights_status": "owned"}))
    assert _send_pdf(pdf_stand, canon="true").status_code == 202
    assert len(pdf_stand.files()) == 1 and _conversions(pdf_stand)[0]["status"] == "queued"
    task = _claim(pdf_stand.worker)
    assert _conversions(pdf_stand)[0]["status"] == "processing"
    assert "data_base64" not in task
    url, node = f"/api/tasks/{task['task_id']}/inputs/", {"x-vertep-node": "n1"}
    assert pdf_stand.worker.get(url + task["pdf"]["name"], headers=node).content == b"%PDF-1.4 book"
    assert pdf_stand.worker.get(url + "knowledge-" + "0" * 32 + ".pdf", headers=node).status_code == 403
    assert pdf_stand.worker.get(url + task["pdf"]["name"], headers={"x-vertep-node": "n2"}).status_code == 409
    assert _result(pdf_stand, task, _artifact(PDF_EXTRACTION)).json() == {"accepted": True}
    source, chunks = calls
    markdown = base64.b64decode(source[1]["json_body"]["data_base64"])
    assert markdown.decode() == "# Книга\n\n## Сторінка 1\n\nтекст"
    assert source[1]["json_body"]["source_type"] == "markdown" and source[1]["json_body"]["metadata"] == {"canon": True}
    assert source[1]["extra_headers"] == {"x-vertep-user": "olena"}
    assert chunks[0][2] == "/characters/c1/knowledge/sources/src-9/chunks"
    # Characters accepts fragments only for the file it stores: the Markdown, not the PDF.
    assert chunks[1]["json_body"]["source_sha256"] == hashlib.sha256(markdown).hexdigest()
    assert "markdown" not in chunks[1]["json_body"] and chunks[1]["json_body"]["publish_items"] is True
    assert pdf_stand.files() == [] and _conversions(pdf_stand) == []


@pytest.mark.parametrize("extraction, answer, reason", [
    (None, 200, "UNREADABLE"), ({**PDF_EXTRACTION, "chunks": []}, 200, "NO_TEXT"), (PDF_EXTRACTION, 500, "NOT_SAVED")])
def test_failed_pdf_is_explained_and_not_left_behind(pdf_stand, monkeypatch, extraction, answer, reason):
    from core import pdf_knowledge
    monkeypatch.setattr("core.module.gateway.call_module", lambda *a, **k: (answer, {"source_id": "s", "rights_status": "owned"}))
    _send_pdf(pdf_stand)
    task = _claim(pdf_stand.worker)
    _result(pdf_stand, task, _artifact(extraction) if extraction else [], success=extraction is not None)
    (shown,) = _conversions(pdf_stand)
    assert shown["status"] == "failed" and shown["error"] == getattr(pdf_knowledge, reason)
    assert pdf_stand.files() == []
    _send_pdf(pdf_stand)  # a new attempt replaces the old failure
    assert [c["status"] for c in _conversions(pdf_stand)] == ["queued"]


def test_unverified_pdf_is_saved_in_quarantine_without_fragments(pdf_stand, monkeypatch):
    calls = []
    monkeypatch.setattr("core.module.gateway.call_module", lambda *a, **k: calls.append(a) or (
        200, {"source_id": "s", "rights_status": "unverified"}))
    _send_pdf(pdf_stand, rights_status="unverified")
    _result(pdf_stand, _claim(pdf_stand.worker), _artifact(PDF_EXTRACTION))
    assert len(calls) == 1 and pdf_stand.files() == [] and _conversions(pdf_stand) == []


def test_expired_pdf_is_reported_and_removed(pdf_stand):
    _send_pdf(pdf_stand)
    knowledge_dispatch.expired(_claim(pdf_stand.worker))
    assert _conversions(pdf_stand)[0]["status"] == "failed" and pdf_stand.files() == []


def test_books_wait_for_the_busy_worker_and_survive_a_core_restart(pdf_stand, monkeypatch):
    import os
    from core import pdf_knowledge
    monkeypatch.setattr("core.module.gateway.call_module", lambda *a, **k: (200, {"source_id": "s", "rights_status": "unverified"}))
    assert _send_pdf(pdf_stand, title="Перша").status_code == 202
    first = _claim(pdf_stand.worker)
    monkeypatch.setattr("core.system_state.dispatch_allowed", lambda: False)  # maintenance: the book still waits
    assert _send_pdf(pdf_stand, title="Друга").status_code == 202
    assert [(c["title"], c["status"]) for c in _conversions(pdf_stand)] == [("Перша", "processing"), ("Друга", "queued")]
    assert _claim(pdf_stand.worker) is None  # one book at a time

    monkeypatch.setattr(tasks_api.threading, "Thread", tasks_api.threading.Timer.__base__)  # the real one
    with TestClient(app):  # CORE starts again and drops the tasks of deleted Jobs
        pass
    assert len(knowledge_dispatch.pdf_tasks()) == 2
    for name in pdf_stand.files():
        os.utime(pdf_knowledge.shared_storage.SHARE_ROOT / "tmp_work" / "tmp" / name, (0, 0))
    pdf_knowledge._drop_abandoned()
    assert len(pdf_stand.files()) == 2  # a long wait does not make a book abandoned
    _result(pdf_stand, first, _artifact(PDF_EXTRACTION))
    store.workers["n1"].update(status="READY", last_seen=datetime.now(timezone.utc).isoformat())
    assert _claim(pdf_stand.worker)["pdf"]["title"] == "Друга"


def test_refused_pdf_leaves_no_file(pdf_stand, monkeypatch):
    assert _send_pdf(pdf_stand, brand="b2").status_code == 403  # the character belongs to b1
    assert _send_pdf(pdf_stand, brand="b3").status_code == 403
    assert _send_pdf(pdf_stand, data=b"not a pdf").status_code == 422
    monkeypatch.setattr(upload, "max_file_bytes", lambda: 8)
    assert _send_pdf(pdf_stand).status_code == 413
    monkeypatch.setattr(upload, "max_file_bytes", lambda: 1000)
    monkeypatch.setattr(knowledge_dispatch, "MAX_PDF", 0)
    assert _send_pdf(pdf_stand).status_code == 409
    assert pdf_stand.files() == [] and knowledge_dispatch.pdf_tasks() == []


def test_long_page_without_blank_lines_is_split_into_fragments():
    from worker.knowledge_extractor import chunk_pages
    chunks = chunk_pages([{"page_number": 7, "text": "\n".join(["слово " * 12] * 40)}])
    assert len(chunks) > 3 and max(len(c["content"]) for c in chunks) <= 900
    assert {c["page_number"] for c in chunks} == {7}


def test_one_huge_word_is_split_quickly():
    import time
    from worker.knowledge_extractor import chunk_pages
    started = time.monotonic()
    chunks = chunk_pages([{"page_number": 1, "text": "x" * (8 << 20)}])
    assert max(len(c["content"]) for c in chunks) <= 900 and len(chunks) > 10_000
    assert time.monotonic() - started < 30


def test_pdftotext_pages_errors_and_bounds(monkeypatch, tmp_path):
    """A stand-in pdftotext under the real prlimit: the kernel stops a PDF that unpacks endlessly."""
    from worker import knowledge_extractor as ke
    tool = tmp_path / "pdftotext"
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")

    def extract(script):
        tool.write_text("#!/bin/sh\nfor out; do :; done\n" + script, encoding="utf-8")
        tool.chmod(0o755)
        return ke.extract_pdf_file(tmp_path / "x.pdf", sha256="s")

    result = extract("printf 'Перша\\f\\fТретя\\f' > \"$out\"")
    assert result["page_count"] == 3 and [c["page_number"] for c in result["chunks"]] == [1, 3]
    assert "## Сторінка 2\n\n*(на сторінці немає тексту)*" in result["markdown"]
    with pytest.raises(ValueError, match="password"):
        extract("echo 'Incorrect password' >&2; exit 1")
    monkeypatch.setattr(ke, "MAX_PDF_TEXT_BYTES", 64 * 1024)
    with pytest.raises(ValueError, match="size limit"):
        extract("exec cat /dev/zero > \"$out\"")
    with pytest.raises(ValueError, match="size limit"):  # 30 KB that normalize into 330 KB
        extract("i=0; while [ $i -lt 10000 ]; do printf '\ufdfa'; i=$((i+1)); done > \"$out\"; printf '\\f' >> \"$out\"")
    monkeypatch.setattr(ke, "MAX_PDF_PAGES", 2)
    with pytest.raises(ValueError, match="too many pages"):
        extract("printf '\\f\\f\\f' > \"$out\"")


def test_worker_downloads_the_book_and_verifies_it(monkeypatch, tmp_path):
    import hashlib
    from functools import partial
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from worker import knowledge_extractor, role_executor
    name = "knowledge-" + "a" * 32 + ".pdf"
    book = tmp_path / "api/tasks/t1/inputs" / name
    book.parent.mkdir(parents=True)
    book.write_bytes(b"%PDF-" + b"x" * 3_000_000)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(tmp_path)))
    Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(role_executor, "_core_base_url", lambda: f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(role_executor, "_worker_auth_headers", lambda node: {})
    monkeypatch.setattr(knowledge_extractor, "pdf_text_pages",
                        lambda path: [{"page_number": 1, "text": f"{path.stat().st_size} байтів"}])
    task = {"task_id": "t1", "language": "uk", "pdf": {"name": name, "sha256": hashlib.sha256(book.read_bytes()).hexdigest()}}
    try:
        extraction = parse_result(execute_knowledge_extract(task))
        assert "3000005 байтів" in extraction["markdown"] and extraction["chunks"]
        task["pdf"]["sha256"] = "0" * 64
        with pytest.raises(RuntimeError, match="digest"):
            execute_knowledge_extract(task)
    finally:
        server.shutdown()
