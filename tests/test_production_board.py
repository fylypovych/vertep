from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import RLock
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import security
from core.api import auth, jobs as jobs_api, production_board as board
from core.api.job_helpers import actions
from core.models import AttemptRecord, Job, JobEvent, JobStatus, SceneRecord, StageName, StageRecord, StageStatus


URL = "/api/production/task-board"


def job(name, topic, brand, status=JobStatus.NEW, task=None):
    return Job(job_id=name, topic=topic, character_id="character", priority=1, status=status,
               created_at="2026-01-01T10:00:00+00:00", brand_id=brand, active_task_id=task)


@pytest.fixture
def harness(monkeypatch):
    app = FastAPI()
    app.add_middleware(auth.AdminAuthMiddleware)
    app.include_router(board.router)
    app.include_router(jobs_api.router)
    monkeypatch.setattr(auth, "is_configured", lambda: True)
    monkeypatch.setattr(auth, "configured_user", lambda: ("owner", {}))
    monkeypatch.setattr(auth, "_authenticate_user", lambda name, password: (
        {"owner": "admin", "alice": "moderator", "bob": "moderator"}.get(name)
        if password == "fixture-only" else None))
    monkeypatch.setattr(security, "_load_all_users",
                        lambda: {"alice": {"brands": ["brand-a"]}, "bob": {"brands": ["brand-b"]}})
    monkeypatch.setattr(board, "registered_nodes", lambda: [])
    fake = SimpleNamespace(jobs={}, lock=RLock(), workers=[])
    fake.load_workers = lambda: fake.workers
    def event(value, message, *, type="info", state=None):
        value.event_log.append(JobEvent(message=message, type=type, state=state))
        return value

    def update(value, state, message):
        value.status = state
        return event(value, message, type="status", state=state.value)

    fake.event = event
    fake.update = update
    monkeypatch.setattr(board, "store", fake)
    monkeypatch.setattr(jobs_api, "store", fake)
    monkeypatch.setattr(actions, "store", fake)
    monkeypatch.setattr("core.state.store", fake)
    monkeypatch.setattr(jobs_api, "executor", SimpleNamespace(submit=lambda *_: None))
    return TestClient(app), fake


def read(client, user="owner", **params):
    return client.get(URL, auth=(user, "fixture-only"), params=params)


def lanes(response):
    return {row["id"]: row for row in response.json()["lanes"]}


def test_enum_maps_exactly_and_terminals_do_not_treat_ready_as_published():
    assert len(board.STATUS_LANE) == sum(map(len, board.LANE_STATES.values())) == 36
    assert set(board.STATUS_LANE) == {s.value for s in JobStatus}
    assert [len(row) for row in board.LANE_STATES.values()] == [9, 12, 9, 2, 4]
    for status in ("SCRIPT_APPROVED", "STORYBOARD_APPROVED", "VIDEO_APPROVED", "READY"):
        assert board.STATUS_LANE[status] == "active"
    assert board.STATUS_LANE["PAUSED"] == "planned"
    assert board.STATUS_LANE["STORYBOARD_REJECTED"] == "decision"
    assert board.STATUS_LANE["CANCELLED"] == "terminal"


def test_telegram_regenerate_leaves_decision_but_manual_revision_waits(harness, monkeypatch, tmp_path):
    from core.api.job_helpers import dispatch
    from core.pipeline import JobStore, request_script_revision
    from core.telegram import job_callbacks
    from unittest.mock import Mock

    client, _ = harness
    local_store = JobStore(str(tmp_path / "jobs"))
    monkeypatch.setattr(board, "store", local_store)
    monkeypatch.setattr(job_callbacks, "store", local_store)
    adapter = Mock()
    monkeypatch.setattr(job_callbacks, "TelegramAdapter", lambda: adapter)
    executor = Mock()
    monkeypatch.setattr(job_callbacks, "executor", executor)

    auto = job("A", "Перегенерувати", "brand-a", JobStatus.SCRIPT_PENDING_APPROVAL)
    auto.script_revision_pending = True
    auto.script_revision_chat_id = "42"
    manual = job("M", "Редагувати", "brand-a", JobStatus.SCRIPT_PENDING_APPROVAL)
    local_store.jobs.update({"A": auto, "M": manual})
    request_script_revision(local_store, manual, "зміни вступ")

    job_callbacks._handle_script_callback({"id": "test-regenerate"}, "42", "sc_regen", "A")

    executor.submit.assert_called_once_with(job_callbacks._prepare_and_dispatch, auto)
    assert auto.status == JobStatus.SCRIPT_QUEUED
    assert not auto.script_revision_pending and auto.script_revision_chat_id is None
    status_events = [(event.state, event.message) for event in auto.event_log if event.type == "status"]
    assert status_events == [("SCRIPT_QUEUED", "SCRIPT REGENERATING by telegram:42")]
    result = lanes(read(client, "alice"))
    assert [card["job_id"] for card in result["planned"]["cards"]] == ["A"]
    assert [card["job_id"] for card in result["decision"]["cards"]] == ["M"]

    generate = Mock(return_value=auto)
    monkeypatch.setattr("core.pipeline.generate_script", generate)
    monkeypatch.setattr(dispatch, "store", local_store)
    fn, dispatched_job = executor.submit.call_args.args
    fn(dispatched_job)
    generate.assert_called_once_with(local_store, auto)


def test_real_middleware_authorizes_before_totals_search_filter_and_worker_join(harness):
    client, store = harness
    a = job("A", "Спільний заголовок", "brand-a", JobStatus.SCRIPT_GENERATING, "a-task")
    b = job("B", "Прихований матеріал", "brand-b", JobStatus.SCRIPT_GENERATING, "b-task")
    store.jobs = {"A": a, "B": b}
    now = datetime.now(timezone.utc).isoformat()
    store.workers = [
        {"node_name": "work-a", "status": "BUSY", "current_job": "A", "current_task": "a-task", "last_seen": now},
        {"node_name": "work-b", "status": "BUSY", "current_job": "B", "current_task": "b-task", "last_seen": now},
        {"node_name": "wrong-job", "status": "BUSY", "current_job": "B", "current_task": "a-task", "last_seen": now},
    ]
    assert client.get(URL).status_code == 401
    assert read(client, "alice", brand_id="brand-b").status_code == 403
    reply = read(client, "alice", status="SCRIPT_GENERATING")
    assert reply.headers["Cache-Control"] == "private, no-store"
    assert reply.json()["brand_ids"] == ["brand-a"]
    assert lanes(reply)["active"]["total"] == 1
    assert lanes(reply)["active"]["cards"][0]["worker"] == {"node_name": "work-a"}
    assert "work-b" not in reply.text and "wrong-job" not in reply.text and "Прихований" not in reply.text
    assert lanes(read(client, "alice", q="Прихований"))["active"]["total"] == 0
    assert lanes(read(client, "bob", q="прихованИЙ"))["active"]["total"] == 1
    assert lanes(read(client))["active"]["total"] == 2


def test_stale_mismatched_completed_and_ambiguous_workers_never_report_progress(harness):
    client, store = harness
    moment = datetime.now(timezone.utc)
    a = job("A", "Завдання", "brand-a", JobStatus.ASSET_GENERATION, "a-task")
    a.active_task_ids["completed"] = "scene-one"
    a.completed_task_ids = ["completed"]
    store.jobs = {"A": a}
    def worker(name, task="a-task", timestamp=moment):
        return {"node_name": name, "status": "BUSY", "current_job": "A", "current_task": task,
                "last_seen": timestamp.isoformat()}
    store.workers = [worker("stale", timestamp=moment - timedelta(hours=1)),
                     worker("mismatch", "not-current"), worker("done", "completed")]
    card = lanes(read(client, "alice"))["active"]["cards"][0]
    assert card["worker"] is None
    assert "progress" not in card and "task_id" not in card
    store.workers.extend([worker("first"), worker("second")])
    assert lanes(read(client, "alice"))["active"]["cards"][0]["worker"] is None


def test_stable_page_tie_break_and_unknown_not_counted_in_five_lanes(harness):
    client, store = harness
    unknown = job("future", "Новий тип", "brand-a").model_copy(update={"status": "FUTURE_STATE"})
    store.jobs = {value.job_id: value for value in [job("A", "один", "brand-a"), unknown,
                                                    job("C", "два", "brand-a"), job("D", "три", "brand-a")]}
    first = read(client, "alice", limit=1)
    assert lanes(first)["planned"]["total"] == 3
    assert [card["job_id"] for card in lanes(first)["planned"]["cards"]] == ["D"]
    assert [card["job_id"] for card in lanes(read(client, "alice", limit=1, offset=1))["planned"]["cards"]] == ["C"]
    assert first.json()["unknown"]["total"] == 1
    assert first.json()["unknown"]["cards"][0]["status"] == "FUTURE_STATE"
    assert sum(value["total"] for value in lanes(first).values()) == 3
    assert all(route.methods == {"GET"} for route in board.router.routes)


def test_parallel_worker_assignments_use_task_keys_and_only_confirmed_current_rows(harness):
    client, store = harness
    now = datetime.now(timezone.utc).isoformat()
    value = job("A", "Work", "brand-a", JobStatus.ASSET_GENERATION)
    value.active_task_ids = {"task-a": "scene-a", "one-completed": "scene-old"}
    value.tts_active_task_ids = {"task-b": "scene-b"}
    value.publish_task_ids = {"task-c": "youtube"}
    value.completed_task_ids = ["one-completed"]
    value.scenes = [
        SceneRecord(scene_id="scene-a", index=1, prompt="a", status=StageStatus.READY),
        SceneRecord(scene_id="scene-b", index=2, prompt="b", status=StageStatus.RUNNING),
    ]
    value.stages = {
        StageName.ASSETS.value: StageRecord(name=StageName.ASSETS, status=StageStatus.RUNNING, attempts=[
            AttemptRecord(attempt=2, status="RUNNING", started_at=now),
        ]),
    }
    store.jobs = {"A": value}
    store.workers = [
        {"node_name": name, "status": "BUSY", "current_job": "A", "current_task": task, "last_seen": now}
        for name, task in (("worker-a", "task-a"), ("worker-b", "task-b"), ("worker-c", "task-c"),
                           ("wrong-scene", "scene-b"), ("wrong-channel", "youtube"),
                           ("complete", "one-completed"), ("conflicting", "task-c"))
    ]
    card = lanes(read(client, "alice"))["active"]["cards"][0]
    assert card["worker"] is None  # more than one verified worker, no arbitrary single winner
    assert card["assignments"] == [{"node_name": "worker-a", "task_id": "task-a"},
                                   {"node_name": "worker-b", "task_id": "task-b"}]
    assert card["progress"] == {"stage": "ASSETS", "attempt": 2, "ready_scenes": 1, "total_scenes": 2}
    assert "percent" not in repr(card["progress"])


def test_current_structured_failure_is_brand_scoped_and_secret_redacted(harness):
    client, store = harness
    a = job("A", "Failed work", "brand-a", JobStatus.SCRIPT_FAILED)
    b = job("B", "Other brand", "brand-b", JobStatus.FAILED)
    now = datetime.now(timezone.utc).isoformat()
    a.event_log = [
        JobEvent(type="status", state="SCRIPT_FAILED", timestamp=now, message="not parsed",
                 error="Rendering timed out; api_key=synthetic-secret", attempt=2),
        JobEvent(type="info", message="Not a lifecycle transition"),
    ]
    b.event_log = [JobEvent(type="status", state="FAILED", message="secret other brand", error="Other cause")]
    store.jobs = {"A": a, "B": b}
    response = read(client, "alice")
    card = lanes(response)["failed"]["cards"][0]
    assert card["failure"] == {
        "status": "SCRIPT_FAILED", "at": now, "attempt": 2,
        "summary": "Rendering timed out; api_key=[REDACTED]",
    }
    assert all(value not in response.text for value in ("synthetic-secret", "Other cause", "not parsed"))
    a.event_log.append(JobEvent(type="status", state="NEW", message="Retry started"))
    assert "failure" not in lanes(read(client, "alice"))["failed"]["cards"][0]


@pytest.mark.parametrize(("action", "before", "after"), [
    ("pause", JobStatus.SCRIPT_GENERATING, JobStatus.PAUSED),
    ("cancel", JobStatus.SCRIPT_GENERATING, JobStatus.CANCELLED),
    ("retry", JobStatus.SCRIPT_FAILED, JobStatus.NEW),
    ("resume", JobStatus.PAUSED, JobStatus.NEW),
])
def test_board_job_action_uses_observed_revision_and_audits_actor(harness, action, before, after):
    client, store = harness
    item = job("A", "Work", "brand-a", before)
    store.jobs = {"A": item}
    lane = board.STATUS_LANE[before.value]
    revision = lanes(read(client, "alice"))[lane]["cards"][0]["action_revision"]
    url = f"/api/jobs/A/{action}"
    denied = client.post(url, auth=("bob", "fixture-only"), headers={"If-Match": revision})
    assert denied.status_code == 403
    assert item.status == before and not item.event_log
    reply = client.post(url, auth=("alice", "fixture-only"), headers={"If-Match": revision})
    assert reply.status_code == 200 and item.status == after, reply.text
    assert [event.type for event in item.event_log] == ["status", "audit"]
    assert item.event_log[-1].message == f'Production board: {action} by "alice"'
    stale = client.post(url, auth=("alice", "fixture-only"), headers={"If-Match": revision})
    assert stale.status_code == 412 and len(item.event_log) == 2


@pytest.mark.parametrize(("cancelled_at", "restored"), [
    (JobStatus.SCRIPT_PENDING_APPROVAL, JobStatus.SCRIPT_PENDING_APPROVAL),
    (JobStatus.VIDEO_PENDING_APPROVAL, JobStatus.VIDEO_PENDING_APPROVAL),
    (JobStatus.PENDING_APPROVAL, JobStatus.PENDING_APPROVAL),
    (JobStatus.STORYBOARD_GENERATING, JobStatus.SCRIPT_APPROVED),
    (JobStatus.STORYBOARD_PENDING_APPROVAL, JobStatus.NEW),
    (JobStatus.ASSET_GENERATION, JobStatus.NEW),
    (JobStatus.PUBLISHED, None),
    (None, None),
])
def test_cancelled_job_returns_to_its_step_and_never_skips_a_review(harness, cancelled_at, restored):
    client, store = harness
    item = job("A", "Work", "brand-a", JobStatus.CANCELLED)
    item.script = {"scenes": [{"prompt": "one"}]}
    item.scenes = [SceneRecord(scene_id="scene-001", index=1, prompt="one", status=StageStatus.CANCELLED)]
    item.stages = {name.value: StageRecord(name=name) for name in StageName}
    item.stages["ASSETS"].status = StageStatus.CANCELLED
    item.assembly_cancel_requested = True
    if cancelled_at:
        store.event(item, "step", type="status", state=cancelled_at.value)
    store.event(item, "JOB CANCELLED", type="status", state="CANCELLED")
    store.jobs = {"A": item}
    revision = lanes(read(client))["terminal"]["cards"][0]["action_revision"]
    reply = client.post("/api/jobs/A/resume", auth=("alice", "fixture-only"), headers={"If-Match": revision})
    if restored is None:
        assert reply.status_code == 409 and item.status == JobStatus.CANCELLED
        return
    assert reply.status_code == 200 and item.status == restored, reply.text
    assert item.scenes[0].status == item.stages["ASSETS"].status == StageStatus.PENDING
    assert not item.assembly_cancel_requested


def test_same_status_new_revision_and_concurrent_clicks_are_safe(harness):
    client, store = harness
    item = job("A", "Work", "brand-a", JobStatus.SCRIPT_FAILED)
    store.jobs = {"A": item}

    def revision():
        return lanes(read(client))["failed"]["cards"][0]["action_revision"]

    def retry(token):
        return client.post("/api/jobs/A/retry", auth=("owner", "fixture-only"),
                           headers={"If-Match": token}).status_code

    older = revision()
    store.event(item, "new diagnostic from the latest attempt")
    assert retry(older) == 412
    fresh = revision()
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(retry, (fresh, fresh))) == [200, 412]
    assert item.status == JobStatus.NEW and item.retries == 1


def test_studio_observes_multicharacter_jobs_without_exposing_other_brand(harness, monkeypatch):
    client, store = harness
    now = datetime.now(timezone.utc)
    a = job("A", "editing", "brand-a", JobStatus.STORYBOARD_PENDING_APPROVAL)
    b = job("B", "scenes", "brand-a", JobStatus.ASSET_GENERATION)
    b.script = {"scenes": [{"characters": ["character", "guest"]}]}
    b.scenes = [
        SceneRecord(scene_id="scene-a", index=1, prompt="hidden-a", task_id="a2", attempts=[
            AttemptRecord(attempt=2, status="RUNNING", started_at=now.isoformat())]),
        SceneRecord(scene_id="scene-b", index=2, prompt="hidden-b", task_id="b1"),
    ]
    b.publication_results = {"facebook": {"status": "PUBLISHED", "video_version": 2, "token": "private-token"}}
    store.jobs = {"A": a, "B": b, "secret": job("secret", "private-topic", "brand-b")}
    store.workers = [
        {"node_name": "fresh", "status": "BUSY", "current_job": "B", "current_task": "a2",
         "last_seen": now.isoformat()},
        {"node_name": "stale", "status": "BUSY", "current_job": "B", "current_task": "b1",
         "last_seen": (now - timedelta(minutes=5)).isoformat()},
    ]
    monkeypatch.setattr(board, "task_queue", SimpleNamespace(
        ready_tasks=lambda: [{"job_id": "B", "task_id": "b1", "task": "image"}],
        inflight_tasks=lambda: [{"job_id": "B", "task_id": "a2", "task": "image", "version": 3}],
    ))
    path = "/api/production/virtual-studio"
    assert client.get(path).status_code == 401
    assert client.get(path, auth=("alice", "fixture-only"), params={"brand_id": "brand-b"}).status_code == 403
    response = client.get(path, auth=("alice", "fixture-only"))
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    rows = {x["job_id"]: x for x in response.json()["jobs"]}
    assert set(rows) == {"A", "B"}
    assert rows["A"]["lane"] == "decision"
    assert rows["B"]["character_ids"] == ["character", "guest"]
    tasks = {x["task_id"]: x for x in rows["B"]["tasks"]}
    assert tasks["a2"] == {"task_id": "a2", "stage": "image", "status": "RUNNING", "scene_id": "scene-a",
                           "attempt": 2, "version": 3, "worker": "fresh"}
    assert tasks["b1"]["status"] == "QUEUED" and tasks["b1"]["worker"] is None
    assert rows["B"]["channels"] == [{"channel": "facebook", "status": "PUBLISHED", "version": 2}]
    assert not any(word in response.text for word in ("private-token", "private-topic", "hidden-a", "stale"))
    store.workers.clear()
    response = client.get(path, auth=("alice", "fixture-only")).json()
    assert next(j for j in response["jobs"] if j["job_id"] == "B")["lane"] == "unknown"


def test_studio_deduplicates_legacy_workflow_and_preserves_owned_dag(harness, monkeypatch):
    client, store = harness
    store.jobs = {"A": job("A", "ordinary", "brand-a")}
    rows = {
        "legacy": {"execution_mode": "legacy", "params": {"legacy_job_id": "A", "brand_id": "brand-a"}},
        "workflow": {"owner": "alice", "status": "IN_PROGRESS",
                     "params": {"brand_id": "brand-a", "character_id": "character"},
                     "tasks": {"step": {"status": "RUNNING", "type": "tts", "dependencies": ["prepare"],
                                        "attempts": 2, "revision": 3}}},
        "private": {"owner": "bob", "params": {"brand_id": "brand-b"}, "status": "NEW"},
    }
    monkeypatch.setattr("core.workflow.runtime.workflow_runtime", lambda: SimpleNamespace(
        engine=SimpleNamespace(_lock=RLock(), _jobs=rows)))
    response = client.get("/api/production/virtual-studio", auth=("alice", "fixture-only")).json()
    assert [row["job_id"] for row in response["jobs"]] == ["A", "workflow"]
    task = response["jobs"][1]["tasks"][0]
    assert task["status"] == "UNKNOWN" and task["worker"] is None
    assert (task["dependencies"], task["attempt"], task["version"]) == (["prepare"], 2, 3)


def test_card_names_a_preview_frame_and_never_an_uploaded_input(harness):
    from core.models import ArtifactRecord, StoryboardScene, StoryboardVersion
    client, store = harness
    def image(name, kind="image"):
        return ArtifactRecord(artifact_id=name, kind=kind, path=name, filename=name, mime_type="image/png",
                              size=1, sha256="0" * 64, created_at="2026-12-30T00:00:00+00:00")
    a = job("A", "Кадр", "brand-a")
    a.artifacts = [image("old"), image("new"), image("reference", "input")]
    b = job("B", "Лише референс", "brand-a")
    b.artifacts = [image("reference", "input")]
    store.jobs = {"A": a, "B": b}
    cards = lambda: {card["job_id"]: card.get("preview_artifact_id") for card in lanes(read(client))["planned"]["cards"]}
    assert cards() == {"A": "new", "B": None}
    scene = lambda index, artifact: StoryboardScene(index=index, prompt="p", video_prompt="v", voiceover="", duration=5, image_artifact_id=artifact)
    a.storyboards = [StoryboardVersion(version=1, status="approved", title="t", description="", hashtags=[], scenes=[scene(1, None), scene(2, "frame")])]
    a.active_storyboard_version = 1
    assert cards()["A"] == "frame"
