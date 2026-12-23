"""Issue #671, CORE: cancellation retires all image storyboard leases and artifacts."""
import base64
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient

from core.app import app
from core.image_storyboard import queue_image_storyboard
from core.models import JobStatus, StoryboardScene, StoryboardVersion
from core.state import store, task_queue
from tests.media_harness import heartbeat, node_worker_headers


@pytest.fixture
def previews(monkeypatch):
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    client = TestClient(app)
    heartbeat(client, "gpu-owner", vram_mb=8192, capabilities=["image_generation"])
    heartbeat(client, "gpu-other", vram_mb=8192, capabilities=["image_generation"])
    job = store.create("Preview cancel", "did_samogon", 5)
    job.script = {"title": "Preview cancel", "scenes": [
        {"prompt": "One", "duration": 1}, {"prompt": "Two", "duration": 1}]}
    board = StoryboardVersion(version=1, title="Preview cancel", status="pending_approval",
                              scenes=[StoryboardScene(index=i, prompt=f"Scene {i}", video_prompt=f"Scene {i}", duration=1,
                                                       voiceover="") for i in (1, 2)])
    job.storyboards.append(board)
    store.update(job, JobStatus.STORYBOARD_PENDING_APPROVAL, "PREVIEWS")
    queue_image_storyboard(store, job, 1)
    return client, job, board


def _claim(client, worker="gpu-owner"):
    response = client.post("/api/tasks/claim", headers=node_worker_headers(worker),
                           json={"node_name": worker, "vram_mb": 8192})
    assert response.status_code == 200, response.text
    return response.json()["task"]


def _late(client, job, task_id, worker="gpu-owner", cancelled=False):
    ppm = b"P6\n2 2\n255\n" + bytes((30, 40, 50)) * 4
    return client.post("/api/tasks/result", headers=node_worker_headers(worker), json={
        "node_name": worker, "job_id": job.job_id, "task_id": task_id,
        "success": not cancelled, "cancelled": cancelled,
        "artifacts": [{"filename": "late.ppm", "data_base64": base64.b64encode(ppm).decode()}],
    })


@pytest.mark.parametrize("action, terminal", [("cancel", "CANCELLED"), ("pause", "PAUSED")])
@pytest.mark.parametrize("cancelled", [False, True])
def test_cancel_retires_claimed_and_queued_previews(previews, action, terminal, cancelled):
    client, job, board = previews
    old_ids = set(job.image_storyboard_task_ids)
    assert len(old_ids) == 2
    claimed = _claim(client)
    task_id = claimed["task_id"]
    assert task_id in old_ids
    assert client.post(f"/api/jobs/{job.job_id}/{action}").status_code == 200
    assert job.status.value == terminal
    assert not job.image_storyboard_task_ids and not job.image_storyboard_task_versions
    assert board.image_status == "pending"
    assert all(not task_queue.has_task(task) for task in old_ids)
    assert store.workers["gpu-owner"]["current_task"] == task_id
    cancelled_tasks = client.get("/api/tasks/cancellations/gpu-owner",
                                 headers=node_worker_headers("gpu-owner")).json()
    assert [row["task_id"] for row in cancelled_tasks] == [task_id]
    refused = _late(client, job, task_id, worker="gpu-other", cancelled=cancelled)
    assert refused.status_code == 409, refused.text
    assert store.workers["gpu-owner"]["current_task"] == task_id
    refused = _late(client, job, task_id, cancelled=cancelled)
    assert refused.status_code == 409, refused.text
    assert store.workers["gpu-owner"]["current_task"] is None
    assert store.workers["gpu-owner"]["status"] == "READY"
    assert not job.image_storyboard_cancelled_task_owners
    assert not job.artifacts
    assert all(not scene.image_artifact_id for scene in board.scenes)
    assert job.status.value == terminal
    assert not list((store.root / job.job_id / "storyboard").rglob("*"))
    history = [json.loads(line) for line in (store.root / ".tasks.jsonl").read_text().splitlines()]
    latest = {row["task"]["task_id"]: row for row in history}
    assert all(latest[task]["status"] == terminal for task in old_ids)


def test_late_callback_after_resume_cannot_clear_new_claim(previews):
    client, job, board = previews
    task_id = _claim(client)["task_id"]
    assert client.post(f"/api/jobs/{job.job_id}/pause").status_code == 200
    assert client.post(f"/api/jobs/{job.job_id}/resume").status_code == 200
    from core.state import executor
    executor.submit(lambda: None).result(timeout=10)
    # Wait for the new preview task; the old worker is still BUSY until its reply.
    from time import monotonic, sleep
    deadline = monotonic() + 10
    while not job.image_storyboard_task_ids and monotonic() < deadline:
        sleep(.01)
    assert job.status == JobStatus.STORYBOARD_PENDING_APPROVAL
    assert task_id not in job.image_storyboard_task_ids
    new_id = _claim(client, "gpu-other")["task_id"]
    assert new_id in job.image_storyboard_task_ids
    assert _late(client, job, task_id).status_code == 409
    assert store.workers["gpu-other"]["current_task"] == new_id
    assert _late(client, job, task_id).status_code == 409
    assert not job.artifacts and board.image_status == "generating"
    assert _late(client, job, new_id, "gpu-other").status_code == 200
    assert len(job.artifacts) == 1


def test_cancel_between_claim_selection_and_binding(previews, monkeypatch):
    client, job, _ = previews
    from core.api import tasks
    selected, proceed = Event(), Event()
    original = tasks._select_worker

    def blocked(*args, **kwargs):
        available = original(*args, **kwargs)
        selected.set()
        assert proceed.wait(10)
        return available

    monkeypatch.setattr(tasks, "_select_worker", blocked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_claim, client)
        try:
            assert selected.wait(10)
            assert client.post(f"/api/jobs/{job.job_id}/cancel").status_code == 200
        finally:
            proceed.set()
        assert future.result(timeout=10) is None
    assert not job.image_storyboard_task_ids
    assert store.workers["gpu-owner"].get("current_task") is None
    assert job.status == JobStatus.CANCELLED


def test_late_result_for_legacy_cancelled_job_is_fenced(previews):
    client, job, board = previews
    task_id = _claim(client)["task_id"]
    # Model a Job already cancelled on an earlier release that failed to clear
    # the image task map. Result fencing must not depend solely on new cancel.
    store.update(job, JobStatus.CANCELLED, "Legacy cancel")
    assert _late(client, job, task_id).status_code == 409
    assert not job.artifacts
    assert task_id not in job.image_storyboard_task_ids
    assert task_id not in job.image_storyboard_task_versions
    assert store.workers["gpu-owner"]["current_task"] is None
    assert job.status == JobStatus.CANCELLED
    assert all(not scene.image_artifact_id for scene in board.scenes)


def test_two_claimed_scenes_both_receive_cancel(previews):
    client, job, _ = previews
    first = _claim(client, "gpu-owner")["task_id"]
    second = _claim(client, "gpu-other")["task_id"]
    assert client.post(f"/api/jobs/{job.job_id}/cancel").status_code == 200
    for node, task_id in [("gpu-owner", first), ("gpu-other", second)]:
        cancellation = client.get(f"/api/tasks/cancellations/{node}",
                                  headers=node_worker_headers(node)).json()
        assert [row["task_id"] for row in cancellation] == [task_id]
        renew = client.post("/api/tasks/renew", headers=node_worker_headers(node),
                            json={"node_name": node, "task_id": task_id})
        assert renew.status_code == 409
        assert _late(client, job, task_id, worker=node).status_code == 409
        assert store.workers[node]["current_task"] is None
    assert not job.artifacts and not job.image_storyboard_cancelled_task_owners


def test_expired_preview_result_and_renew_rejected_before_new_worker_binding(previews, monkeypatch):
    client, job, _ = previews
    old_task = _claim(client, "gpu-owner")
    task_id = old_task["task_id"]
    # Leave only one ready item to force this exact ID to be reissued.
    from time import time
    other_id = next(item for item in job.image_storyboard_task_ids if item != task_id)
    task_queue.discard(other_id)
    assert task_queue.requeue_expired(now=time() + 3600)[0]["task_id"] == task_id
    from core.api import tasks
    selected, proceed = Event(), Event()
    original = tasks._select_worker

    def blocked(*args, **kwargs):
        available = original(*args, **kwargs)
        selected.set()
        assert proceed.wait(10)
        return available

    monkeypatch.setattr(tasks, "_select_worker", blocked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_claim, client, "gpu-other")
        try:
            assert selected.wait(10)
            assert store.workers["gpu-owner"]["current_task"] == task_id
            # The new queue lease is live but the previous owner must not be
            # allowed to renew/complete it while the new Worker is selecting.
            renew = client.post("/api/tasks/renew", headers=node_worker_headers("gpu-owner"),
                                json={"node_name": "gpu-owner", "task_id": task_id})
            assert renew.status_code == 409, renew.text
            assert _late(client, job, task_id, "gpu-owner").status_code == 409
            assert not job.artifacts
            assert task_queue.inflight_active(task_id, preview_owner="gpu-other")
        finally:
            proceed.set()
        assert future.result(timeout=10)["task_id"] == task_id
    assert _late(client, job, task_id, "gpu-other").status_code == 200
    assert len(job.artifacts) == 1


def test_reissued_lease_keeps_superseded_worker_busy_until_own_result(previews):
    client, job, _ = previews
    old_task = _claim(client, "gpu-owner")
    task_id = old_task["task_id"]
    other_id = next(item for item in job.image_storyboard_task_ids if item != task_id)
    task_queue.discard(other_id)
    from time import time
    task_queue.requeue_expired(now=time() + 3600)
    assert _claim(client, "gpu-other")["task_id"] == task_id
    assert store.workers["gpu-owner"]["status"] == "BUSY"
    assert client.get("/api/tasks/cancellations/gpu-owner",
                      headers=node_worker_headers("gpu-owner")).json()[0]["task_id"] == task_id
    assert _late(client, job, task_id, "gpu-owner").status_code == 409
    assert store.workers["gpu-owner"]["status"] == "READY"
    assert store.workers["gpu-other"]["current_task"] == task_id
    assert task_queue.inflight_active(task_id, preview_owner="gpu-other")
    assert _late(client, job, task_id, "gpu-other").status_code == 200
    assert len(job.artifacts) == 1


def test_restarted_previous_owner_reclaims_without_stale_cancel(previews):
    client, job, _ = previews
    old_task = _claim(client, "gpu-owner")
    task_id = old_task["task_id"]
    other_id = next(item for item in job.image_storyboard_task_ids if item != task_id)
    task_queue.discard(other_id)
    from time import time
    task_queue.requeue_expired(now=time() + 3600)
    assert _claim(client, "gpu-other")["task_id"] == task_id
    assert job.image_storyboard_cancelled_task_owners[task_id] == ["gpu-owner"]
    # Simulate the former process disappearing without delivering a result:
    # its authenticated fresh heartbeat/restart announces an idle Worker.
    heartbeat(client, "gpu-owner", vram_mb=8192, capabilities=["image_generation"])
    assert store.workers["gpu-owner"].get("current_task") is None
    task_queue.request_cancel("gpu-owner", "unrelated-task")
    task_queue.requeue_expired(now=time() + 3600)
    assert _claim(client, "gpu-owner")["task_id"] == task_id
    assert job.image_storyboard_cancelled_task_owners[task_id] == ["gpu-other"]
    assert client.get("/api/tasks/cancellations/gpu-owner",
                      headers=node_worker_headers("gpu-owner")).json() == [
                          {"task_id": "unrelated-task", "requested_at": pytest.approx(time(), abs=10)}]
    assert _late(client, job, task_id, "gpu-owner").status_code == 200
    assert len(job.artifacts) == 1
    assert _late(client, job, task_id, "gpu-other").status_code == 409
    assert store.workers["gpu-other"]["status"] == "READY"
