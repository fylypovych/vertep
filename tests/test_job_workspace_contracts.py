"""Contract tests for Vertep Web UI V2 job workspace (issue i.0.0.0.21).

Verifies the backend payloads used by the Angular job lifecycle UI:

- structured timeline / events store (no line parsing, no fabricated timestamps);
- server-side job filters & pagination (status, status_group, search, page/per_page);
- per-artifact integrity verification (a corrupt artifact does not mask others);
- job lifecycle action endpoints are wired and return sane statuses.
"""
import os

from fastapi.testclient import TestClient

from core.app import app


def _client():
    return TestClient(app, raise_server_exceptions=False)


# ── Structured timeline / events contract ────────────────────────

def test_job_has_structured_event_log_in_detail():
    client = _client()
    jid = client.post("/api/jobs", json={"topic": "Event log contract"}).json()["job_id"]
    job = client.get(f"/api/jobs/{jid}").json()
    assert isinstance(job.get("event_log"), list)
    assert len(job["event_log"]) >= 1
    first = job["event_log"][0]
    for key in ("timestamp", "type", "message"):
        assert key in first, f"Missing structured event field: {key}"
    assert isinstance(job["events"], list)  # legacy string list still present


def test_job_events_endpoint_returns_structured_records():
    client = _client()
    jid = client.post("/api/jobs", json={"topic": "Events endpoint contract"}).json()["job_id"]
    resp = client.get(f"/api/jobs/{jid}/events")
    assert resp.status_code == 200
    events = resp.json()
    assert isinstance(events, list)
    assert len(events) >= 1
    for event in events:
        # Explicitly forbid string-lines and fabricated timestamps: every record
        # must carry a real backend timestamp plus structured fields.
        assert isinstance(event, dict)
        assert "timestamp" in event and event["timestamp"]
        assert "message" in event
        assert "type" in event


def test_job_events_endpoint_records_status_action():
    client = _client()
    jid = client.post("/api/jobs", json={"topic": "Status event contract"}).json()["job_id"]
    client.post(f"/api/jobs/{jid}/cancel")
    events = client.get(f"/api/jobs/{jid}/events").json()
    status_events = [event for event in events if event.get("type") == "status"]
    assert status_events, "Expected at least one typed status event"
    assert any(event.get("state") == "CANCELLED" for event in status_events)


def test_job_events_endpoint_404_unknown_job():
    client = _client()
    resp = client.get("/api/jobs/doesnotexist-999/events")
    assert resp.status_code == 404


# ── Server-side job filters & pagination ─────────────────────────
def test_job_list_status_exact_filter():
    client = _client()
    jid = client.post("/api/jobs", json={"topic": "Status filter contract"}).json()["job_id"]
    # Verify the job is present in the unfiltered list.
    all_jobs = client.get("/api/jobs").json()
    assert any(job["job_id"] == jid for job in all_jobs)
    # The server-side status filter must return only jobs whose status matches.
    # We cannot assume our specific job keeps the same status across requests
    # because the LOCAL_WORKER_FALLBACK pipeline advances the status
    # synchronously between the detail GET and the list GET.
    for status_val in {job["status"] for job in all_jobs}:
        data = client.get("/api/jobs", params={"status": status_val}).json()
        assert isinstance(data, list)
        assert all(job["status"] == status_val for job in data)


def test_job_list_status_group_filter_consistent_with_all():
    client = _client()
    client.post("/api/jobs", json={"topic": "Group filter contract"}).json()["job_id"]
    all_jobs = client.get("/api/jobs").json()
    grouped = client.get("/api/jobs", params={"status_group": "queued"}).json()
    assert isinstance(all_jobs, list)
    assert isinstance(grouped, list)
    from core.api.jobs import STATUS_GROUPS
    all_ids = {job["job_id"] for job in all_jobs}
    grouped_ids = {job["job_id"] for job in grouped}
    assert grouped_ids <= all_ids  # grouped results are a subset
    # Exactly the jobs whose status belongs to the group, no more and no less.
    expected = {job["job_id"] for job in all_jobs if job["status"] in STATUS_GROUPS["queued"]}
    assert grouped_ids == expected and expected
    finished = client.get("/api/jobs", params={"status_group": "completed"}).json()
    assert not grouped_ids & {job["job_id"] for job in finished}


def test_job_list_paused_and_cancelled_dashboard_groups():
    client = _client()
    paused = client.post("/api/jobs", json={"topic": "Paused dashboard group"}).json()["job_id"]
    cancelled = client.post("/api/jobs", json={"topic": "Cancelled dashboard group"}).json()["job_id"]
    assert client.post(f"/api/jobs/{paused}/pause").status_code == 200
    assert client.post(f"/api/jobs/{cancelled}/cancel").status_code == 200
    for group, status, expected, other in (
        ("paused", "PAUSED", paused, cancelled), ("cancelled", "CANCELLED", cancelled, paused),
    ):
        response = client.get("/api/jobs", params={"status_group": group, "page": 1})
        assert response.status_code == 200
        items = response.json()["items"]
        ids = {job["job_id"] for job in items}
        assert expected in ids and other not in ids
        assert all(job["status"] == status for job in items)


def test_stopping_a_job_while_its_script_is_being_prepared_is_final(monkeypatch):
    """The background dispatch used to put a just paused or cancelled Job back into the queue."""
    from core import pipeline
    from core.models import JobStatus
    from core.state import store, task_queue

    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    for status in (JobStatus.PAUSED, JobStatus.CANCELLED):
        job = store.create("Stopped early", "did_samogon", 5)

        def stopped_meanwhile(current, status=status):
            store.update(current, status, "OPERATOR")
            return "", None

        monkeypatch.setattr(pipeline, "_load_character_prompt", stopped_meanwhile)
        pipeline.generate_script(store, job)
        assert job.status == status and job.script_task_id is None
        assert not [task for task in task_queue.ready_tasks() if task["job_id"] == job.job_id]


def test_regenerating_a_script_queues_one_task(monkeypatch):
    from core.api import jobs
    from core.models import JobStatus
    from core.state import store, task_queue

    class Immediate:
        def submit(self, function, *args):
            function(*args)

    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setattr(jobs, "executor", Immediate())
    job = store.create("Regenerated once", "did_samogon", 5)
    store.update(job, JobStatus.SCRIPT_REVISION_REQUESTED, "REVISION")
    response = _client().post(f"/api/jobs/{job.job_id}/script/regenerate", json={"revision": "more", "actor": "test"})
    assert response.status_code == 200, response.text
    queued = [task["task_id"] for task in task_queue.ready_tasks() if task["job_id"] == job.job_id]
    assert queued == [job.script_task_id]


def test_a_telegram_script_revision_reaches_the_worker_task(monkeypatch):
    from core.models import JobStatus
    from core.state import store, task_queue
    from core.telegram.job_callbacks import _regenerate_script_and_notify

    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    job = store.create("Revised in Telegram", "did_samogon", 5)
    store.update(job, JobStatus.SCRIPT_REVISION_REQUESTED, "REVISION")
    _regenerate_script_and_notify(job.job_id, "1", "більше гумору")
    [task] = [task for task in task_queue.ready_tasks() if task["job_id"] == job.job_id]
    assert task["revision"] == job.revision == "більше гумору"


def test_job_list_search_filter():
    client = _client()
    jid = client.post("/api/jobs", json={"topic": "SearchableContract Topic"}).json()["job_id"]
    data = client.get("/api/jobs", params={"search": "searchablecontract"}).json()
    assert isinstance(data, list)
    assert any(job["job_id"] == jid for job in data)


def test_job_list_pagination_envelope():
    client = _client()
    for i in range(3):
        client.post("/api/jobs", json={"topic": f"Pagination contract {i}"})
    resp = client.get("/api/jobs", params={"page": 1, "per_page": 2})
    assert resp.status_code == 200
    data = resp.json()
    for key in ("items", "total", "page", "per_page", "pages", "has_more"):
        assert key in data, f"Missing pagination envelope field: {key}"
    assert data["page"] == 1
    assert len(data["items"]) <= 2
    assert data["total"] >= 3
    page2 = client.get("/api/jobs", params={"page": 2, "per_page": 2}).json()
    assert page2["page"] == 2
    assert page2["has_more"] is False


# ── Artifact integrity does not mask others ──────────────────────

def test_artifact_integrity_does_not_mask_others():
    from pathlib import Path

    from core.state import store as app_store
    client = _client()
    jid = client.post("/api/jobs", json={"topic": "Integrity contract"}).json()["job_id"]
    good = client.put(f"/api/jobs/{jid}/uploads/references/good.png",
                      content=b"\x89PNG\r\n\x1a\n\nvalid payload").json()
    bad = client.put(f"/api/jobs/{jid}/uploads/references/bad.png",
                     content=b"\x89PNG\r\n\x1a\n\ninitial payload").json()
    # Corrupt only the second artifact on disk, using the store's actual root so
    # the tamper targets the exact file the server verifies.
    bad_path = (app_store.root / jid / bad["path"]).resolve()
    bad_path.write_bytes(b"\x89PNG\r\n\x1a\n\ntampered content")
    resp = client.post(f"/api/jobs/{jid}/artifacts/verify")
    assert resp.status_code == 200
    data = resp.json()
    results = {item["artifact_id"]: item for item in data["results"]}
    # A corrupt artifact must NOT mask a healthy one.
    assert results[good["artifact_id"]]["valid"] is True
    assert results[bad["artifact_id"]]["valid"] is False
    assert data["valid"] is False


# ── Job lifecycle action endpoints are wired ─────────────────────

def test_job_lifecycle_action_routes_exist():
    """Route contract only: every action route answers 200/400/409, never a dropped route.
    The behaviour of each action is covered by its own tests."""
    client = _client()
    jid = client.post("/api/jobs", json={"topic": "Action contract"}).json()["job_id"]
    for action in ("pause", "resume", "retry", "regenerate", "cancel", "approve"):
        resp = client.post(f"/api/jobs/{jid}/{action}")
        assert resp.status_code in (200, 400, 409), f"{action} -> {resp.status_code}"
    assert client.post("/api/jobs/doesnotexist-999/cancel").status_code == 404
