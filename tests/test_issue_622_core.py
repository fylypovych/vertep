"""Contract checks for the watchdog and terminal queue recovery (#622)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from core import lifecycle, runtime
from core.api import tasks
from core.api.job_helpers import script
from core.models import JobStatus
from core.queue import TaskQueue


def test_watchdog_survives_single_iteration_failure(monkeypatch, caplog):
    tick_count = 0

    async def tick():
        nonlocal tick_count
        tick_count += 1
        if tick_count == 1:
            raise RuntimeError("temporary dependency error")
        raise asyncio.CancelledError

    monkeypatch.setenv("WATCHDOG_INTERVAL", "0")
    monkeypatch.setattr(runtime, "_watchdog_tick", tick)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(runtime._watchdog())
    assert tick_count == 2
    assert "Watchdog iteration failed" in caplog.text


def test_supervisor_restores_unexpectedly_stopped_watchdog(monkeypatch, caplog):
    watchdog_calls = 0

    async def watchdog():
        nonlocal watchdog_calls
        watchdog_calls += 1
        if watchdog_calls == 2:
            raise asyncio.CancelledError

    async def yield_control(_):
        pass

    monkeypatch.setattr(lifecycle, "_watchdog", watchdog)
    monkeypatch.setattr(lifecycle.asyncio, "sleep", yield_control)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(lifecycle._supervise_watchdog())
    assert watchdog_calls == 2
    assert "Watchdog exited unexpectedly" in caplog.text


@pytest.mark.parametrize("route", ["failure", "missing-artifact", "malformed-artifact", "lease"])
def test_profile_lookup_failure_reaches_terminal_script_state(monkeypatch, route):
    queue = TaskQueue()
    state = Mock()
    state.workers = {}
    job = SimpleNamespace(job_id="fixture", script_task_id="task-1", active_task_id="task-1",
                          assigned_worker="worker", script_attempt=0, max_retries=2,
                          status=JobStatus.SCRIPT_GENERATING)
    state.jobs = {job.job_id: job}
    monkeypatch.setattr(script, "task_queue", queue)
    monkeypatch.setattr(runtime, "task_queue", queue)
    monkeypatch.setattr(runtime, "store", state)
    monkeypatch.setattr(script, "_load_character_prompt", Mock(side_effect=RuntimeError("unavailable")))
    enqueue = Mock()
    monkeypatch.setattr(script, "_enqueue_script_task", enqueue)
    if route == "lease":
        assert runtime.handle_expired_script_lease(
            {"task_id": "task-1", "task": "script", "job_id": job.job_id})
    else:
        script._handle_script_result(state, job, {"task_id": "task-1", "success": route != "failure"},
                                     [{"kind": "script"}] if route == "malformed-artifact" else [])
    assert state.update.call_args.args[1] == JobStatus.SCRIPT_FAILED
    assert (job.script_task_id, job.active_task_id, job.assigned_worker) == (None, None, None)
    assert job.script_attempt == 1
    assert queue.dead_letters()[0]["task_id"] == "task-1"
    enqueue.assert_not_called()


@pytest.mark.parametrize("kind", ["script", "publish", "video"])
def test_unsupported_retry_keeps_dead_letter_and_does_not_queue(monkeypatch, kind):
    queue = TaskQueue()
    item = {"job_id": "missing", "task_id": "task-1", "task": kind}
    if kind == "video":
        item["scene_id"] = "scene-1"
    queue.dead_letter(item, "fixture")
    before = queue.dead_letters()
    monkeypatch.setattr(tasks, "task_queue", queue)
    monkeypatch.setattr(tasks, "store", SimpleNamespace(jobs={}))
    with pytest.raises(HTTPException) as unavailable:
        tasks.retry_dead_letter_task("task-1")
    assert unavailable.value.status_code == 409
    assert queue.dead_letters() == before
    assert queue.depth() == 0


def test_supported_scene_retry_updates_queue_and_job(monkeypatch):
    from core.models import StageStatus

    queue = TaskQueue()
    queue.dead_letter({"job_id": "job-1", "task_id": "task-1", "task": "video",
                       "scene_id": "scene-1"}, "fixture")
    scene = SimpleNamespace(scene_id="scene-1")
    job = SimpleNamespace(scenes=[scene], active_task_ids={},
                          stages={"ASSETS": SimpleNamespace(status=StageStatus.RUNNING)})
    state = Mock()
    state.jobs = {"job-1": job}
    monkeypatch.setattr(tasks, "task_queue", queue)
    monkeypatch.setattr(tasks, "store", state)
    retry = tasks.retry_dead_letter_task("task-1")
    assert retry["task_id"] != "task-1"
    assert not queue.dead_letters()
    assert queue.ready_tasks() == [retry]
    assert job.active_task_ids == {retry["task_id"]: "scene-1"}
    assert scene.task_id == retry["task_id"]
    assert state.update.call_args.args[1] == JobStatus.ASSET_GENERATION
    state.repository.record_task.assert_called_once_with(retry, "QUEUED")
