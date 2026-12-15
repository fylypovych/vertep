"""Local publishing and scene lease contracts; all receipts are synthetic."""

import base64
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from core import queue as queue_module, state
from core.api import task_results, tasks
from core.models import Job, JobStatus, SceneRecord, StageName, StageStatus, TaskRenew, TaskResult, utc_now
from core.orchestration import initialize_plan, transition_stage
from core.queue import TaskQueue


def _job(status):
    job = Job(job_id="job-lease", topic="fixture", character_id="hero",
              priority=1, status=status, created_at=utc_now())
    initialize_plan(job)
    return job


def test_publish_worker_renews_a_live_claim(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(queue_module.time, "time", lambda: clock[0])
    queue = TaskQueue()
    job = _job(JobStatus.PUBLISHING)
    item = queue.enqueue({"job_id": job.job_id, "task": "publish"})
    queue.claim(lease_seconds=10)
    task_id = item["task_id"]
    job.publish_task_ids[task_id] = "youtube"
    worker = {"current_task": task_id, "current_job": job.job_id}
    monkeypatch.setattr(tasks, "store", SimpleNamespace(jobs={job.job_id: job}, workers={"pub": worker}))
    monkeypatch.setattr(tasks, "task_queue", queue)
    monkeypatch.setattr(tasks, "_valid_worker_request", lambda *_: True)
    monkeypatch.setenv("TASK_LEASE_SECONDS", "10")
    clock[0] = 1008.0
    payload = TaskRenew(node_name="pub", task_id=task_id)
    assert tasks.renew_task(payload, None) == {"renewed": True}
    assert queue.inflight_active(task_id, now=1017.0)
    clock[0] = 1019.0
    assert tasks.renew_task(payload, None) == {"renewed": False}


def test_publisher_drains_remaining_channels_before_aggregate_failure(monkeypatch):
    queue = TaskQueue()
    job = _job(JobStatus.PUBLISHING)
    transition_stage(job, StageName.PUBLISH, StageStatus.RUNNING)
    job.max_retries = 0
    host = Mock()
    host.workers = {"pub": {}}

    def update(job, status, _):
        job.status = status

    host.update.side_effect = update
    monkeypatch.setattr(task_results, "store", host)
    monkeypatch.setattr(task_results, "task_queue", queue)
    monkeypatch.setattr(state, "task_queue", queue)
    for channel in ("youtube", "tiktok"):
        item = queue.enqueue({"task": "publish", "job_id": job.job_id, "channel": channel})
        job.publish_task_ids[item["task_id"]] = channel

    first = queue.claim()
    host.workers["pub"].update(current_task=first["task_id"], current_job=job.job_id)
    failed = TaskResult(job_id=job.job_id, task_id=first["task_id"], node_name="pub",
                        success=False, error="synthetic delivery failure")
    task_results.publish_result(job, failed)
    assert job.status == JobStatus.PUBLISHING
    assert job.publication_results["youtube"]["status"] == "FAILED"
    assert list(job.publish_task_ids.values()) == ["tiktok"]

    second = queue.claim()
    host.workers["pub"].update(current_task=second["task_id"], current_job=job.job_id)
    receipt = {"channel": "tiktok", "status": "PUBLISHED", "remote_id": "fixture",
               "permalink_available": False, "timestamp": 1.0, "job_id": job.job_id,
               "task_id": second["task_id"]}
    artifact = {"kind": "publication_receipt",
                "data_base64": base64.b64encode(json.dumps(receipt).encode()).decode()}
    success = TaskResult(job_id=job.job_id, task_id=second["task_id"], node_name="pub",
                         success=True, artifacts=[artifact])
    task_results.publish_result(job, success)
    assert job.status == JobStatus.FAILED
    assert job.publication_results["tiktok"]["status"] == "PUBLISHED"
    assert job.published_to == ["tiktok"]
    assert not job.publish_task_ids


def test_video_scene_rejects_a_result_after_its_lease_expires(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(queue_module.time, "time", lambda: clock[0])
    queue = TaskQueue()
    job = _job(JobStatus.ASSET_GENERATION)
    job.task_type = "video"
    item = queue.enqueue({"job_id": job.job_id, "task": "video"})
    queue.claim(lease_seconds=1)
    job.scenes = [SceneRecord(scene_id="scene-1", index=0, prompt="fixture", task_id=item["task_id"],
                              assigned_worker="video-worker")]
    job.active_task_ids[item["task_id"]] = "scene-1"
    monkeypatch.setattr(task_results, "task_queue", queue)
    clock[0] = 1002.0
    result = TaskResult(job_id=job.job_id, task_id=item["task_id"], node_name="video-worker", success=True)
    with pytest.raises(HTTPException, match="active task lease") as expired:
        task_results.scene_result(job, result)
    assert expired.value.status_code == 409
    assert job.active_task_ids[item["task_id"]] == "scene-1"
