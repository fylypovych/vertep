"""Owner decision 30.12.2026: a queue recovered after a restart waits ten minutes."""
from threading import RLock
from types import SimpleNamespace

import pytest

from core import lifecycle, restart_hold
from core.models import JobStatus
from core.state import store, task_queue
from core.storyboard import StoryboardService
from core.workflow.engine import WorkflowEngine
from tests.test_queue_semantics import _text_worker, _worker_token, client  # noqa: F401 - fixtures


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(restart_hold, "time", SimpleNamespace(monotonic=lambda: now[0]))
    yield now
    restart_hold.begin(())


def _queued(topic):
    job = store.create(topic, "did_samogon", 5)
    StoryboardService(store).queue(job)
    return job


def test_recovered_queue_waits_but_new_work_starts_at_once(client, clock, monkeypatch):  # noqa: F811
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    _text_worker(client, "text-node")

    def claim():
        return client.post("/api/tasks/claim", json={"node_name": "text-node", "vram_mb": 0}).json()["task"]

    old = _queued("before restart")
    lifecycle._hold_recovered_queue()
    assert claim() is None
    assert old.storyboard_task_id in {task["task_id"] for task in task_queue.ready_tasks()}

    new = _queued("after restart")
    task = claim()
    assert task["job_id"] == new.job_id
    task_queue.ack(task["task_id"])
    store.workers["text-node"].update(status="READY", current_task=None, current_job=None)

    clock[0] += restart_hold.HOLD_SECONDS - 1
    assert claim() is None
    clock[0] += 1
    task = claim()
    assert task["job_id"] == old.job_id
    task_queue.ack(task["task_id"])


@pytest.mark.parametrize("status", [JobStatus.VIDEO_PENDING_APPROVAL, JobStatus.VIDEO_REVISION_REQUESTED,
                                    JobStatus.SCRIPT_REVISION_REQUESTED])
def test_replacement_tasks_of_active_jobs_wait_and_a_person_does_not(client, status):  # noqa: F811
    active = store.create("active", "did_samogon", 5)
    active.status = JobStatus.SCRIPT_GENERATING
    waiting = store.create("waiting", "did_samogon", 5)
    waiting.status = status
    lifecycle._hold_recovered_queue()
    assert restart_hold.held(active.job_id, "replacement-task")
    assert not restart_hold.held(waiting.job_id, "task-after-approval")


def test_recovered_workflow_is_not_dispatched_during_the_hold(monkeypatch):
    engine = WorkflowEngine.__new__(WorkflowEngine)
    engine._jobs = {"old": {"status": "IN_PROGRESS"}, "new": {"status": "IN_PROGRESS"}}
    seen = {}
    monkeypatch.setattr(engine, "_execute_tasks", seen.__setitem__)
    restart_hold.begin({"old"})
    engine.tick()
    assert seen == {"old": False, "new": True}


@pytest.mark.parametrize("act", [
    lambda engine: engine.approve_task("old", "script"),
    lambda engine: engine.resume_job("old"),
])
def test_a_person_acting_on_a_workflow_ends_its_hold(monkeypatch, act):
    engine = WorkflowEngine.__new__(WorkflowEngine)
    engine._lock = RLock()
    engine._jobs = {"old": {"status": "PAUSED", "tasks": {"script": {"status": "COMPLETED"}}}}
    engine.state = SimpleNamespace(save_job=lambda *_: None)
    monkeypatch.setattr(engine, "_execute_tasks", lambda *_: None)
    monkeypatch.setattr(engine, "get_job_status", lambda _: {})
    restart_hold.begin({"old", "other"})
    act(engine)
    assert not restart_hold.held("old")
    assert restart_hold.held("other")
