import base64
import json
import subprocess
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from adapters.ffmpeg import FFmpegAdapter
from tests import media_harness

from core.app import app
from core.telegram.handlers import store
from core.models import JobStatus, StoryboardScene, StoryboardVersion
from core.script_agent import ScriptAgent
from core.storyboard import StoryboardService as _StoryboardServiceOrig
from worker import role_executor


def _complete_script_task(client, job_id, node_name="text-worker"):
    """Simulate a Text Worker claiming, executing, and submitting a script task."""
    client.post("/api/workers/heartbeat", json={"node_name": node_name, "vram_mb": 0,
                 "role": "text",
                 "capabilities": ["text_generation"], "supported_tasks": ["text"]},
                headers={"X-Vertep-Token": "worker-token"})
    task = None
    for _ in range(100):
        resp = client.post("/api/tasks/claim", json={"node_name": node_name, "vram_mb": 0},
                           headers={"X-Vertep-Token": "worker-token"})
        task = resp.json().get("task")
        if task and task.get("task") == "script" and task.get("job_id") == job_id:
            break
        time.sleep(0.01)
    assert task and task.get("task") == "script"
    [artifact] = role_executor.execute_role_task("text", task)
    response = client.post("/api/tasks/result", json={
        "job_id": job_id, "task_id": task["task_id"], "node_name": node_name,
        "success": True, "artifacts": [artifact]}, headers={"X-Vertep-Token": "worker-token"})
    assert response.status_code == 200
    return artifact


def _complete_storyboard_task(client, job_id, node_name="text-worker"):
    """Simulate a Text Worker claiming, executing, and submitting a storyboard task."""
    import base64 as _b64
    task = None
    for _ in range(100):
        resp = client.post("/api/tasks/claim", json={"node_name": node_name, "vram_mb": 0},
                           headers={"X-Vertep-Token": "worker-token"})
        task = resp.json().get("task")
        if task and task.get("task") == "storyboard" and task.get("job_id") == job_id:
            break
        time.sleep(0.01)
    if not task:
        return None
    job_data = client.get(f"/api/jobs/{job_id}").json()
    script = job_data.get("script") or {"title": job_data["topic"], "scenes": [
        {"prompt": job_data["topic"], "voiceover": "", "duration": 5}]}
    storyboard_data = {
        "version": task.get("storyboard_version", 1),
        "title": script.get("title", job_data["topic"]),
        "description": script.get("description", ""),
        "hashtags": script.get("hashtags", []),
        "scenes": [{"index": i + 1, "prompt": s.get("prompt", ""), "video_prompt": s.get("prompt", ""),
                     "voiceover": s.get("voiceover", ""), "duration": float(s.get("duration", 5)),
                     "image_prompt": s.get("prompt", "")}
                    for i, s in enumerate(script.get("scenes", []))],
        "prompt_version": "1", "model": "test",
        "image_version": task.get("image_version", 1),
    }
    artifact = {"kind": "storyboard", "filename": "storyboard.json",
                "data_base64": _b64.b64encode(json.dumps(storyboard_data).encode()).decode()}
    response = client.post("/api/tasks/result", json={
        "job_id": job_id, "task_id": task["task_id"], "node_name": node_name,
        "success": True, "artifacts": [artifact]})
    assert response.status_code == 200
    return artifact


def _mock_storyboard_queue(self, job, revision=None):
    target_store = getattr(self, "store", store)
    if not hasattr(job, "job_id"):
        job = target_store.jobs.get(job)
    if not job:
        raise ValueError("Job not found")
    script = job.script or {"title": job.topic, "scenes": [{"prompt": job.topic, "voiceover": "", "duration": 1}]}
    scenes = []
    for i, s in enumerate(script.get("scenes", []), 1):
        scenes.append(StoryboardScene(
            index=i, prompt=s.get("prompt", ""), video_prompt=s.get("prompt", ""),
            voiceover=s.get("voiceover", ""), duration=float(s.get("duration", 1)),
        ))
    storyboard = StoryboardVersion(
        version=(job.storyboards[-1].version + 1 if job.storyboards else 1),
        title=script.get("title", job.topic), description=script.get("description", ""),
        hashtags=script.get("hashtags", []), scenes=scenes, status="pending_approval",
        image_status="approved", image_version=1,
    )
    # Mock image previews as already approved so video generation is not blocked (Issue #6)
    for scene in storyboard.scenes:
        scene.scene_id = f"sb-{storyboard.version}-{scene.index}"
        scene.image_prompt = scene.prompt
        scene.image_version = 1
        scene.image_artifact_id = f"mock-art-{scene.index}"
        scene.artifact_id = scene.image_artifact_id
    job.storyboards.append(storyboard)
    job.active_storyboard_version = storyboard.version
    job.active_image_version = storyboard.image_version
    job.storyboard_error = None
    job.storyboard_task_id = "mock-task-id"
    target_store.update(job, JobStatus.STORYBOARD_PENDING_APPROVAL, f"STORYBOARD {storyboard.version} PENDING APPROVAL")
    return storyboard


import pytest


@pytest.fixture(autouse=True)
def _enable_local_fallback(monkeypatch):
    """Enable LOCAL_WORKER_FALLBACK for tests that rely on local script/publish generation."""
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "true")


@pytest.fixture(autouse=True)
def _mock_storyboard_for_features(monkeypatch):
    monkeypatch.setattr(_StoryboardServiceOrig, "queue", _mock_storyboard_queue)


def wait_for(client, job_id, statuses=("READY", "FAILED")):
    for _ in range(600):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job.get("assembly_task_id"):
            media_harness.run_assembly(client, job_id)
            continue
        if job["status"] == "VIDEO_PENDING_APPROVAL":
            client.post(f"/api/jobs/{job_id}/video/approve",
                        json={"actor": "test", "expected_video_version": job["active_video_version"]})
            continue
        if job["status"] in statuses:
            return job
        time.sleep(0.025)
    return job


def approve_script(client, job_id):
    local_fallback = os.getenv("LOCAL_WORKER_FALLBACK", "true").lower() == "true"
    for _ in range(200):
        job = client.get(f"/api/jobs/{job_id}").json()
        if not local_fallback and job["status"] in ("SCRIPT_QUEUED", "SCRIPT_GENERATING"):
            _complete_script_task(client, job_id)
        if job["status"] == "SCRIPT_PENDING_APPROVAL":
            break
        time.sleep(0.01)
    assert job["status"] == "SCRIPT_PENDING_APPROVAL"
    resp = client.post(f"/api/jobs/{job_id}/script/approve", json={"actor": "test"})
    assert resp.status_code == 200
    for _ in range(200):
        job = client.get(f"/api/jobs/{job_id}").json()
        if not local_fallback and job["status"] == "STORYBOARD_QUEUED":
            _complete_storyboard_task(client, job_id)
        if job["status"] == "STORYBOARD_PENDING_APPROVAL":
            break
        time.sleep(0.025)
    assert job["status"] == "STORYBOARD_PENDING_APPROVAL"
    storyboards = client.get(f"/api/jobs/{job_id}/storyboards").json()
    version = storyboards[-1]["version"] if storyboards else 1
    resp = client.post(f"/api/jobs/{job_id}/storyboards/approve", json={"version": version, "actor": "test"})
    assert resp.status_code == 200
    return resp.json()


def heartbeat(client, node_name, **overrides):
    payload = {"node_name": node_name, "vram_mb": 4096}
    payload.update(overrides)
    response = client.post("/api/workers/heartbeat", json=payload,
                           headers={"X-Vertep-Token": "worker-token"})
    assert response.status_code == 200


def test_multiscene_ffmpeg(tmp_path):
    images = []
    for index, color in enumerate(((255, 0, 0), (0, 255, 0))):
        path = tmp_path / f"scene-{index}.ppm"
        path.write_bytes(b"P6\n4 4\n255\n" + bytes(color) * 16)
        images.append(path)
    output = FFmpegAdapter().assemble(tmp_path / "video.mp4", images=images, durations=[0.2, 0.2], aspect_ratio="9:16")
    assert output.stat().st_size > 100
    assert b"ftyp" in output.read_bytes()[:32]


def test_ffmpeg_concatenates_video_clips(tmp_path):
    clips = []
    for index, color in enumerate(((120, 10, 20), (10, 120, 20))):
        image = tmp_path / f"clip-{index}.ppm"
        image.write_bytes(b"P6\n4 4\n255\n" + bytes(color) * 16)
        clips.append(FFmpegAdapter().assemble(tmp_path / f"clip-{index}.mp4", images=[image], durations=[0.2]))
    output = FFmpegAdapter().assemble_clips(tmp_path / "joined.mp4", clips)
    assert output.stat().st_size > 100
    assert b"ftyp" in output.read_bytes()[:32]


def test_platform_preset_and_watermark(tmp_path):
    scene = tmp_path / "scene.ppm"
    logo = tmp_path / "logo.ppm"
    scene.write_bytes(b"P6\n4 4\n255\n" + bytes((20, 30, 40)) * 16)
    logo.write_bytes(b"P6\n2 2\n255\n" + bytes((255, 255, 255)) * 4)
    adapter = FFmpegAdapter()
    output = adapter.assemble(tmp_path / "square.mp4", images=[scene], durations=[0.2],
                              preset="square", watermark=logo)
    assert output.stat().st_size > 100
    # The square preset is applied to the encoded stream, not only requested.
    info = subprocess.run([adapter._executable(), "-hide_banner", "-i", str(output)],
                          capture_output=True, text=True)
    assert "1080x1080" in info.stderr, info.stderr


def test_publisher_never_fakes_success(monkeypatch):
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "true")
    monkeypatch.setenv("PUBLISHER_MOCK", "false")
    client = TestClient(app)
    job_id = client.post("/api/jobs", json={"topic": "Publish test"}).json()["job_id"]
    approve_script(client, job_id)
    assert wait_for(client, job_id)["status"] == "READY"
    published = client.post(f"/api/jobs/{job_id}/publish", json=["youtube"]).json()
    assert published["status"] == "FAILED"
    assert published["publication_results"]["youtube"]["status"] == "NOT_CONFIGURED"
    assert published["stages"]["PUBLISH"]["status"] == "FAILED"
    assert len(published["stages"]["PUBLISH"]["attempts"]) == 1


def _heartbeat_publisher(client, node_name="pub-worker"):
    client.post("/api/workers/heartbeat", json={
        "node_name": node_name, "vram_mb": 0, "role": "publisher",
        "capabilities": ["publishing"], "supported_tasks": ["publish"]},
        headers={"X-Vertep-Token": "worker-token"})


def _claim_publish_task(client, job_id, node_name="pub-worker"):
    for _ in range(100):
        resp = client.post("/api/tasks/claim", json={"node_name": node_name, "vram_mb": 0},
                           headers={"X-Vertep-Token": "worker-token"})
        task = resp.json().get("task")
        if task and task.get("task") == "publish" and task.get("job_id") == job_id:
            return task
        time.sleep(0.01)
    return None


def test_publish_via_publisher_worker_returns_receipt(monkeypatch):
    """Full publish flow: dispatch → claim → execute → result → receipt."""
    monkeypatch.setenv("PUBLISHER_MOCK", "true")
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    client = TestClient(app)
    job_id = client.post("/api/jobs", json={"topic": "Publish via worker"}).json()["job_id"]
    approve_script(client, job_id)
    assert wait_for(client, job_id)["status"] == "READY"
    _heartbeat_publisher(client)
    published = client.post(f"/api/jobs/{job_id}/publish", json=["youtube"]).json()
    assert published["status"] == "PUBLISHING"
    task = _claim_publish_task(client, job_id)
    assert task is not None
    [artifact] = role_executor.execute_role_task("publisher", task)
    response = client.post("/api/tasks/result", json={
        "job_id": job_id, "task_id": task["task_id"], "node_name": "pub-worker",
        "success": True, "artifacts": [artifact]}, headers={"X-Vertep-Token": "worker-token"})
    assert response.status_code == 200
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["status"] == "PUBLISHED"
    receipt = job["publication_results"]["youtube"]
    assert receipt["status"] == "PUBLISHED"
    assert receipt.get("id") or receipt.get("remote_id")
    assert receipt.get("url")
    assert job["published_to"] == ["youtube"]


def test_publish_partial_failure_mixed_channels(monkeypatch):
    """Publishing two channels: mock succeeds for youtube, worker fails for tiktok."""
    monkeypatch.setenv("PUBLISHER_MOCK", "true")
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    client = TestClient(app)
    job_id = client.post("/api/jobs", json={"topic": "Partial publish"}).json()["job_id"]
    approve_script(client, job_id)
    assert wait_for(client, job_id)["status"] == "READY"
    _heartbeat_publisher(client)
    published = client.post(f"/api/jobs/{job_id}/publish", json=["youtube", "tiktok"]).json()
    assert published["status"] == "PUBLISHING"
    headers = {"X-Vertep-Token": "worker-token"}
    for _ in range(200):
        task = _claim_publish_task(client, job_id)
        if task is None:
            time.sleep(0.05)
            job = client.get(f"/api/jobs/{job_id}").json()
            if job["status"] in ("PUBLISHED", "FAILED", "CANCELLED"):
                break
            continue
        if task["channel"] == "tiktok":
            client.post("/api/tasks/result", json={
                "job_id": job_id, "task_id": task["task_id"], "node_name": "pub-worker",
                "success": False, "artifacts": [], "error": "TikTok API error"}, headers=headers)
        else:
            [artifact] = role_executor.execute_role_task("publisher", task)
            client.post("/api/tasks/result", json={
                "job_id": job_id, "task_id": task["task_id"], "node_name": "pub-worker",
                "success": True, "artifacts": [artifact]}, headers=headers)
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["publication_results"]["youtube"]["status"] == "PUBLISHED"
    assert "youtube" in job["published_to"]
    # The failed channel is not reported as published.
    assert "tiktok" not in job["published_to"]
    assert job["publication_results"].get("tiktok", {}).get("status") != "PUBLISHED"
    assert job["status"] in ("FAILED", "PUBLISHING")


def test_publish_retry_skips_channels_already_published(monkeypatch):
    """#538 AC3: a retry after partial success re-queues only the channels that failed."""
    monkeypatch.setenv("PUBLISHER_MOCK", "true")
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    client = TestClient(app)
    job_id = client.post("/api/jobs", json={"topic": "Retry partial publish"}).json()["job_id"]
    approve_script(client, job_id)
    assert wait_for(client, job_id)["status"] == "READY"
    _heartbeat_publisher(client)
    job = store.jobs[job_id]
    job.publication_results = {
        "youtube": {"channel": "youtube", "status": "PUBLISHED", "video_version": job.active_video_version},
        "tiktok": {"channel": "tiktok", "status": "FAILED", "error": "TikTok API error"}}
    job.status = JobStatus.FAILED
    queued = []
    monkeypatch.setattr("core.api.job_helpers._enqueue_publish_task",
                        lambda job_store, job, channel, *args, **kwargs:
                        queued.append(channel) or {"task_id": f"task-{channel}"})
    response = client.post(f"/api/jobs/{job_id}/publish", json=["youtube", "tiktok"])
    assert response.status_code == 200, response.text
    assert queued == ["tiktok"]


def test_publish_retry_on_worker_failure(monkeypatch):
    """Publish task failure triggers retry; succeeds on second attempt."""
    monkeypatch.setenv("PUBLISHER_MOCK", "true")
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    client = TestClient(app)
    job_id = client.post("/api/jobs", json={"topic": "Retry publish"}).json()["job_id"]
    approve_script(client, job_id)
    assert wait_for(client, job_id)["status"] == "READY"
    _heartbeat_publisher(client)
    client.post(f"/api/jobs/{job_id}/publish", json=["youtube"])
    attempts = 0
    headers = {"X-Vertep-Token": "worker-token"}
    for _ in range(300):
        task = _claim_publish_task(client, job_id)
        if task is None:
            time.sleep(0.05)
            job = client.get(f"/api/jobs/{job_id}").json()
            if job["status"] == "PUBLISHED":
                break
            continue
        attempts += 1
        if attempts == 1:
            client.post("/api/tasks/result", json={
                "job_id": job_id, "task_id": task["task_id"], "node_name": "pub-worker",
                "success": False, "artifacts": [], "error": "transient network error"}, headers=headers)
        else:
            [artifact] = role_executor.execute_role_task("publisher", task)
            client.post("/api/tasks/result", json={
                "job_id": job_id, "task_id": task["task_id"], "node_name": "pub-worker",
                "success": True, "artifacts": [artifact]}, headers=headers)
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["status"] == "PUBLISHED"
    assert job["publication_results"]["youtube"]["status"] == "PUBLISHED"
    assert attempts >= 2


def test_publish_cancels_pending_tasks_on_job_cancel(monkeypatch):
    """Cancelling a job in PUBLISHING discards publish tasks."""
    monkeypatch.setenv("PUBLISHER_MOCK", "true")
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    client = TestClient(app)
    job_id = client.post("/api/jobs", json={"topic": "Cancel publish"}).json()["job_id"]
    approve_script(client, job_id)
    assert wait_for(client, job_id)["status"] == "READY"
    _heartbeat_publisher(client)
    published = client.post(f"/api/jobs/{job_id}/publish", json=["youtube"]).json()
    assert published["status"] == "PUBLISHING"
    assert published["publish_task_ids"]  # a publish task is pending
    client.post(f"/api/jobs/{job_id}/cancel")
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["status"] == "CANCELLED"
    assert job["publish_task_ids"] == {}
    assert _claim_publish_task(client, job_id) is None  # the discarded task is never handed out


def _heartbeat_text_worker(client, node_name="text-worker"):
    client.post("/api/workers/heartbeat", json={
        "node_name": node_name, "vram_mb": 0, "role": "text",
        "capabilities": ["text_generation"], "supported_tasks": ["text"]},
        headers={"X-Vertep-Token": "worker-token"})


def test_script_generation_via_text_worker(monkeypatch):
    """CORE → Text Worker → result → SCRIPT_PENDING_APPROVAL (no LLM in CORE)."""
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    from core.script_agent import ScriptAgent
    monkeypatch.setattr(ScriptAgent, "generate_script",
                        lambda self, topic, sp="", ch=None: {
                            "title": topic,
                            "scenes": [{"prompt": topic, "voiceover": "", "duration": 1}]})
    client = TestClient(app)
    _heartbeat_text_worker(client)
    job_id = client.post("/api/jobs", json={"topic": "Script via worker"}).json()["job_id"]
    _complete_script_task(client, job_id)
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["status"] == "SCRIPT_PENDING_APPROVAL"


def test_script_task_failure_retries_then_fails():
    """Script task failure triggers retry; after max_retries, job → SCRIPT_FAILED."""
    from core.api.job_helpers import _handle_script_result
    from core.models import Job, JobStatus
    from unittest.mock import MagicMock, patch
    job = Job(job_id="job-fail", topic="fail", character_id="c", priority=5,
              status=JobStatus.SCRIPT_GENERATING, created_at="2024-01-01T00:00:00Z",
              script_task_id="task-1", script_attempt=0, max_retries=1, publish_task_ids={},
              publication_results={}, published_to=[])
    store = MagicMock()
    store.update = lambda j, status=None, msg="": setattr(j, "status", status)
    with patch("core.api.job_helpers.script._enqueue_script_task") as mock_enqueue, \
         patch("core.api.job_helpers.script._load_character_prompt", return_value=("", None)):
        _handle_script_result(store, job, {"success": False, "task_id": "task-1", "error": "LLM timeout"}, [])
        assert job.script_attempt == 1
        assert mock_enqueue.called
        _handle_script_result(store, job, {"success": False, "task_id": "task-2", "error": "LLM timeout again"}, [])
        assert job.status == JobStatus.SCRIPT_FAILED


def test_script_retry_carries_revision_and_dead_letters():
    """Issue #69 T3/T4: retry passes job.revision forward, and exhausting the
    attempt budget dead-letters the script task instead of silently dropping it."""
    from core.api.job_helpers import _handle_script_result
    from core.models import Job, JobStatus
    from core.state import task_queue
    from unittest.mock import MagicMock, patch
    task_queue._dead_letters.clear()
    job = Job(job_id="job-rev", topic="rev", character_id="c", priority=5,
              status=JobStatus.SCRIPT_GENERATING, created_at="2024-01-01T00:00:00Z",
              script_task_id="task-1", script_attempt=0, max_retries=1,
              revision="поправка: додати кадр", publish_task_ids={},
              publication_results={}, published_to=[])
    store = MagicMock()
    store.update = lambda j, status=None, msg="": setattr(j, "status", status)
    captured = {}
    def _capture_enqueue(job_store, job, system_prompt="", character=None, revision=None):
        captured["revision"] = revision
        captured["task_id"] = "retry-task"
        return {"task_id": "retry-task"}
    with patch("core.api.job_helpers.script._enqueue_script_task", side_effect=_capture_enqueue), \
         patch("core.api.job_helpers.script._load_character_prompt", return_value=("", None)):
        _handle_script_result(store, job, {"success": False, "task_id": "task-1", "error": "timeout"}, [])
        assert captured["revision"] == "поправка: додати кадр"
        _handle_script_result(store, job, {"success": False, "task_id": "retry-task", "error": "timeout again"}, [])
        assert job.status == JobStatus.SCRIPT_FAILED
    dead = task_queue.dead_letters()
    assert any(d.get("task_id") == "retry-task" and d.get("task") == "script" for d in dead)


def test_script_task_cancellation_via_api(monkeypatch):
    """Cancelling a job in SCRIPT_GENERATING discards the script task via API."""
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setenv("DEMO_MODE", "true")
    from core.script_agent import ScriptAgent
    monkeypatch.setattr(ScriptAgent, "generate_script",
                        lambda self, topic, sp="", ch=None: {
                            "title": topic,
                            "scenes": [{"prompt": topic, "voiceover": "", "duration": 1}]})
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    client = TestClient(app)
    _heartbeat_text_worker(client)
    job_id = client.post("/api/jobs", json={"topic": "Cancel script"}).json()["job_id"]
    deadline = time.monotonic() + 5
    while True:
        response = client.post("/api/tasks/claim", json={"node_name": "text-worker", "vram_mb": 0},
                               headers={"X-Vertep-Token": "worker-token"})
        assert response.status_code == 200
        claimed = response.json()["task"]
        if claimed is not None or time.monotonic() >= deadline:
            break
        time.sleep(0.01)
    assert claimed is not None, "script task did not reach the queue"
    assert claimed["task"] == "script" and claimed["job_id"] == job_id
    assert client.get(f"/api/jobs/{job_id}").json()["status"] == "SCRIPT_GENERATING"
    client.post(f"/api/jobs/{job_id}/cancel")
    updated = client.get(f"/api/jobs/{job_id}").json()
    assert updated["status"] == "CANCELLED"
    assert updated["script_task_id"] is None


def test_character_crud_validation(monkeypatch, tmp_path):
    monkeypatch.setenv("CHARACTERS_ROOT", str(tmp_path))
    client = TestClient(app)
    config = {"id": "tester", "name": "Tester", "language": "uk", "enabled": True,
              "system_prompt": "Prompt", "voice": {}, "visual": {"aspect_ratio": "9:16"},
              "generation": {"workflow": "workflows/image/demo.json"}, "publishing": {}}
    assert client.put("/api/characters/tester", json=config).status_code == 200
    assert client.get("/api/characters/tester").json()["visual"]["aspect_ratio"] == "9:16"
    # httpx normalizes "../" away before the request, so an unsafe id is checked directly.
    refused = client.put("/api/characters/bad.id", json=dict(config, id="bad.id"))
    assert refused.status_code == 422 and "string_pattern_mismatch" in refused.text
    assert not (tmp_path / "bad.id").exists()


def test_job_rejects_workflow_outside_registry(monkeypatch):
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "true")
    client = TestClient(app)
    job_id = client.post("/api/jobs", json={"topic": "Workflow validation"}).json()["job_id"]
    approve_script(client, job_id)
    wait_for(client, job_id)
    response = client.patch(f"/api/jobs/{job_id}", json={"workflow": "../../secret.json"})
    assert response.status_code == 400


def test_duplicate_worker_result_is_idempotent(monkeypatch):
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    client = TestClient(app)
    headers = {"X-Vertep-Token": "worker-token"}
    heartbeat(client, "idem-worker")
    job_id = client.post("/api/jobs", json={"topic": "Idempotency", "min_vram_mb": 1}).json()["job_id"]
    approve_script(client, job_id)
    task = None
    for _ in range(100):
        task = client.post("/api/tasks/claim", json={"node_name": "idem-worker", "vram_mb": 4096}, headers=headers).json().get("task")
        if task and task["job_id"] == job_id:
            break
        time.sleep(0.01)
    ppm = b"P6\n2 2\n255\n" + bytes((0, 0, 255)) * 4
    payload = {"job_id": job_id, "task_id": task["task_id"], "node_name": "idem-worker", "success": True,
               "filename": "scene.ppm", "image_base64": base64.b64encode(ppm).decode()}
    assert client.post("/api/tasks/result", json=payload, headers=headers).status_code == 200
    assert client.post("/api/tasks/result", json=payload, headers=headers).status_code == 409


def test_multiscene_job_fans_out_to_distinct_tasks(monkeypatch):
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    monkeypatch.setattr(ScriptAgent, "generate_script", lambda self, topic, system_prompt="", character=None: {
        "title": topic, "scenes": [
            {"prompt": "first", "voiceover": "one", "duration": 1},
            {"prompt": "second", "voiceover": "two", "duration": 1},
        ]})
    client = TestClient(app)
    job_id = client.post("/api/jobs", json={"topic": "Two scenes"}).json()["job_id"]
    approve_script(client, job_id)
    for _ in range(100):
        job = client.get(f"/api/jobs/{job_id}").json()
        if len(job.get("active_task_ids", {})) == 2:
            break
        time.sleep(0.01)
    assert sorted(job["active_task_ids"].values()) == ["scene-001", "scene-002"]
    assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 200


def test_worker_cannot_submit_another_workers_task(monkeypatch):
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    client = TestClient(app)
    headers = {"X-Vertep-Token": "worker-token"}
    heartbeat(client, "owner")
    job_id = client.post("/api/jobs", json={"topic": "Lease owner"}).json()["job_id"]
    approve_script(client, job_id)
    task = None
    for _ in range(100):
        task = client.post("/api/tasks/claim", json={"node_name": "owner", "vram_mb": 4096}, headers=headers).json().get("task")
        if task and task["job_id"] == job_id:
            break
        time.sleep(0.01)
    ppm = b"P6\n2 2\n255\n" + bytes((10, 20, 30)) * 4
    response = client.post("/api/tasks/result", json={"job_id": job_id, "task_id": task["task_id"],
                           "node_name": "intruder", "success": True, "filename": "scene.ppm",
                           "image_base64": base64.b64encode(ppm).decode()}, headers=headers)
    assert response.status_code == 409
    client.post(f"/api/jobs/{job_id}/cancel")


def test_invalid_artifact_batch_is_not_partially_written(monkeypatch):
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    client = TestClient(app)
    headers = {"X-Vertep-Token": "worker-token"}
    heartbeat(client, "atomic-worker")
    job_id = client.post("/api/jobs", json={"topic": "Atomic artifacts"}).json()["job_id"]
    approve_script(client, job_id)
    task = None
    for _ in range(100):
        task = client.post("/api/tasks/claim", json={"node_name": "atomic-worker", "vram_mb": 4096}, headers=headers).json().get("task")
        if task and task["job_id"] == job_id:
            break
        time.sleep(0.01)
    ppm = b"P6\n2 2\n255\n" + bytes((10, 20, 30)) * 4
    response = client.post("/api/tasks/result", json={"job_id": job_id, "task_id": task["task_id"],
                           "node_name": "atomic-worker", "success": True,
                           "images": [{"filename": "one.ppm", "image_base64": base64.b64encode(ppm).decode()},
                                      {"filename": "two.png", "image_base64": base64.b64encode(b"not-png").decode()}]}, headers=headers)
    assert response.status_code == 400
    assert not list((store.root / job_id / "images").glob("scene-001*"))
    client.post(f"/api/jobs/{job_id}/cancel")


def test_exhausted_scene_cancels_parallel_sibling(monkeypatch):
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setenv("MAX_RETRIES", "1")
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    monkeypatch.setattr(ScriptAgent, "generate_script", lambda self, topic, system_prompt="", character=None: {
        "title": topic, "scenes": [{"prompt": "first", "duration": 1},
                                     {"prompt": "second", "duration": 1}]})
    client = TestClient(app)
    headers = {"X-Vertep-Token": "worker-token"}
    heartbeat(client, "fatal-worker")
    heartbeat(client, "sibling-worker")
    job_id = client.post("/api/jobs", json={"topic": "Sibling cancellation"}).json()["job_id"]
    approve_script(client, job_id)
    claimed = []
    for worker in ("fatal-worker", "sibling-worker"):
        for _ in range(100):
            task = client.post("/api/tasks/claim", json={"node_name": worker, "vram_mb": 4096}, headers=headers).json().get("task")
            if task and task["job_id"] == job_id:
                claimed.append((worker, task))
                break
            time.sleep(0.01)
    assert len(claimed) == 2
    worker, failed_task = claimed[0]
    failed = client.post("/api/tasks/result", json={"job_id": job_id, "task_id": failed_task["task_id"],
                                                    "node_name": worker, "success": False, "error": "fatal"}, headers=headers)
    assert failed.json()["status"] == "FAILED"
    sibling_worker, sibling_task = claimed[1]
    cancellations = client.get(f"/api/tasks/cancellations/{sibling_worker}", headers=headers).json()
    assert any(item["task_id"] == sibling_task["task_id"] for item in cancellations)


def test_parallel_results_trigger_single_assembly(monkeypatch):
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    monkeypatch.setattr(ScriptAgent, "generate_script", lambda self, topic, system_prompt="", character=None: {
        "title": topic, "scenes": [{"prompt": "first", "duration": .2},
                                     {"prompt": "second", "duration": .2}]})
    client = TestClient(app)
    headers = {"X-Vertep-Token": "worker-token"}
    heartbeat(client, "parallel-a")
    heartbeat(client, "parallel-b")
    job_id = client.post("/api/jobs", json={"topic": "Parallel fan-in"}).json()["job_id"]
    approve_script(client, job_id)
    claimed = []
    for worker in ("parallel-a", "parallel-b"):
        for _ in range(100):
            task = client.post("/api/tasks/claim", json={"node_name": worker, "vram_mb": 4096}, headers=headers).json().get("task")
            if task and task["job_id"] == job_id:
                claimed.append((worker, task))
                break
            time.sleep(.01)
    assert len(claimed) == 2
    ppm = b"P6\n2 2\n255\n" + bytes((30, 40, 50)) * 4

    def submit(item):
        worker, task = item
        return client.post("/api/tasks/result", json={"job_id": job_id, "task_id": task["task_id"],
                           "node_name": worker, "success": True, "filename": "scene.ppm",
                           "image_base64": base64.b64encode(ppm).decode()}, headers=headers).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(submit, claimed)) == [200, 200]
    completed = wait_for(client, job_id)
    assert completed["status"] == "READY"
    assert sum("ASSEMBLY STARTED" in event for event in completed["events"]) == 1


def test_pause_requests_worker_cancellation(monkeypatch):
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    client = TestClient(app)
    headers = {"X-Vertep-Token": "worker-token"}
    heartbeat(client, "cancel-worker")
    job_id = client.post("/api/jobs", json={"topic": "Cancel active", "min_vram_mb": 1}).json()["job_id"]
    approve_script(client, job_id)
    task = None
    for _ in range(100):
        task = client.post("/api/tasks/claim", json={"node_name": "cancel-worker", "vram_mb": 4096}, headers=headers).json().get("task")
        if task and task["job_id"] == job_id:
            break
        time.sleep(0.01)
    assert task
    renewed = client.post("/api/tasks/renew", json={"node_name": "cancel-worker", "task_id": task["task_id"]}, headers=headers)
    assert renewed.json()["renewed"] is True
    assert client.post(f"/api/jobs/{job_id}/pause").json()["status"] == "PAUSED"
    cancellations = client.get("/api/tasks/cancellations/cancel-worker", headers=headers).json()
    assert cancellations[0]["task_id"] == task["task_id"]


def test_cookie_session_requires_csrf(monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "strong-admin-password-for-tests")
    client = TestClient(app)
    session = client.post("/api/session", auth=("admin", "strong-admin-password-for-tests"))
    assert session.status_code == 200
    csrf = client.cookies.get("vertep_csrf")
    client.auth = None
    assert client.post("/api/jobs", json={"topic": "No CSRF"}).status_code == 403
    response = client.post("/api/jobs", json={"topic": "With CSRF"}, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200
    assert client.delete("/api/session", headers={"X-CSRF-Token": csrf}).status_code == 200


def test_distributed_video_artifact_reaches_final_assembly(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    image = tmp_path / "video-source.ppm"
    image.write_bytes(b"P6\n4 4\n255\n" + bytes((20, 40, 80)) * 16)
    clip = FFmpegAdapter().assemble(tmp_path / "worker-clip.mp4", images=[image], durations=[0.25])
    client = TestClient(app)
    headers = {"X-Vertep-Token": "worker-token"}
    heartbeat(client, "text-worker", capabilities=[], supported_tasks=["script", "storyboard"],
              supported_workflows=["*"])
    heartbeat(client, "video-worker", capabilities=[], supported_tasks=["video"],
              supported_workflows=["*"])
    response = client.post("/api/jobs", json={"topic": "Video worker contract", "task_type": "video",
                                                "workflow": "workflows/video/demo.json"})
    assert response.status_code == 200
    job_id = response.json()["job_id"]
    approve_script(client, job_id)
    task = None
    for _ in range(100):
        task = client.post("/api/tasks/claim", json={"node_name": "video-worker", "vram_mb": 4096,
                           "supported_tasks": ["video"], "supported_workflows": ["*"]}, headers=headers).json().get("task")
        if task and task["job_id"] == job_id:
            break
        time.sleep(0.01)
    assert task
    result = client.post("/api/tasks/result", json={"job_id": job_id, "task_id": task["task_id"],
                         "node_name": "video-worker", "success": True,
                         "artifacts": [{"filename": "scene.mp4", "kind": "video",
                                        "data_base64": base64.b64encode(clip.read_bytes()).decode()}]}, headers=headers)
    assert result.status_code == 200
    completed = wait_for(client, job_id)
    assert completed["status"] == "READY"
    assert any(item["kind"] == "video_scene" for item in completed["artifacts"])
    assert b"ftyp" in client.get(f"/api/jobs/{job_id}/final/video.mp4").content[:32]


def test_tts_pipeline_routes_to_voice_worker_and_produces_audio(monkeypatch):
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")

    def _fake_assemble(self, output, **kwargs):
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(media_harness.make_mp4(b"voice"))
        return output

    def _fake_probe(self, path):
        return {"format": "mp4", "validated": "container"}

    monkeypatch.setattr(FFmpegAdapter, "assemble", _fake_assemble)
    monkeypatch.setattr(FFmpegAdapter, "probe", _fake_probe)
    client = TestClient(app)
    headers = {"X-Vertep-Token": "worker-token"}
    heartbeat(client, "image-worker", supported_tasks=["image"], capabilities=["image_generation"])
    heartbeat(client, "voice-worker", supported_tasks=["voice"], capabilities=["speech_synthesis"], voice_catalog={"voices": ["*"]}, role="voice")
    job_id = client.post("/api/jobs", json={"topic": "TTS pipeline test",
                                            "character_id": "did_samogon"}).json()["job_id"]
    approve_script(client, job_id)
    image_task = None
    for _ in range(100):
        resp = client.post("/api/tasks/claim", json={"node_name": "image-worker", "vram_mb": 4096}, headers=headers)
        body = resp.json()
        image_task = body.get("task")
        print(f"CLAIM iteration={_}, status={resp.status_code}, task_job={image_task.get('job_id') if image_task else None}, task_type={image_task.get('task') if image_task else None}")
        if image_task and image_task.get("job_id") == job_id:
            break
        time.sleep(0.01)
    print(f"FINAL image_task={image_task}")
    assert image_task
    ppm = b"P6\n2 2\n255\n" + bytes((0, 0, 255)) * 4
    image_result = client.post("/api/tasks/result", json={"job_id": job_id, "task_id": image_task["task_id"],
                               "node_name": "image-worker", "success": True,
                               "filename": "scene.ppm", "image_base64": base64.b64encode(ppm).decode()}, headers=headers)
    assert image_result.status_code == 200
    tts_task = None
    for _ in range(100):
        tts_task = client.post("/api/tasks/claim", json={"node_name": "voice-worker", "vram_mb": 0}, headers=headers).json().get("task")
        if tts_task and tts_task["job_id"] == job_id:
            break
        time.sleep(0.01)
    assert tts_task
    assert tts_task.get("task") == "voice"
    assert tts_task.get("provider") == "none"
    assert tts_task.get("voice") is None
    import io as _io
    import math as _math
    import struct as _struct
    import wave as _wave
    _buf = _io.BytesIO()
    _w = _wave.open(_buf, "wb")
    _w.setnchannels(1); _w.setsampwidth(2); _w.setframerate(44100)
    _w.writeframes(b"".join(_struct.pack("<h", int(12000 * _math.sin(2 * _math.pi * 440 * i / 44100))) for i in range(44100))); _w.close()
    wav = _buf.getvalue()
    import hashlib as _hashlib
    contract = {"format": "audio_contract/v1", "provider": "none", "voice": "default",
                "language": "uk", "model": None, "engine": None, "mime_type": "audio/wav",
                "size": len(wav), "sha256": _hashlib.sha256(wav).hexdigest(),
                "text_sha256": _hashlib.sha256(b"TTS pipeline test").hexdigest(),
                "duration": None, "speed": 150,
                "scene_id": None, "character_id": None}
    tts_result = client.post("/api/tasks/result", json={"job_id": job_id, "task_id": tts_task["task_id"],
                                 "node_name": "voice-worker", "success": True,
                                 "artifacts": [{"filename": "speech.wav", "data_base64": base64.b64encode(wav).decode(),
                                                "contract": contract}]}, headers=headers)
    assert tts_result.status_code == 200
    completed = wait_for(client, job_id)
    assert completed["status"] == "READY"
    audio_artifacts = [item for item in completed["artifacts"] if item["kind"] == "audio"]
    assert audio_artifacts
    audio_path = Path(store.root) / job_id / "audio" / audio_artifacts[0]["filename"]
    assert audio_path.exists()
    assert audio_path.read_bytes() == wav


def test_recover_stale_workers_releases_orphaned_asset_task():
    """Issue #69 T4: worker loss during ASSET_GENERATION where the scene-to-task
    mapping is already cleared must still release the lease and re-dispatch via
    the fallback path, instead of stranding the job."""
    from core.api.job_helpers import _recover_stale_workers
    from core.models import Job, JobStatus, utc_now
    from datetime import datetime, timezone
    from unittest.mock import MagicMock, patch
    from core.state import task_queue
    task_queue._inflight.clear()
    task_queue._local.clear()
    task_id = "orphan-asset"
    task_queue.enqueue({"job_id": "job-orphan", "task": "image", "task_id": task_id,
                        "priority": 5, "topic": "x"}, new_attempt=True)
    job = Job(job_id="job-orphan", topic="x", character_id="c", priority=5,
              status=JobStatus.ASSET_GENERATION, created_at=utc_now(),
              active_task_id=task_id)
    job.scenes = []
    stale_iso = datetime.now(timezone.utc).timestamp() - 100
    mock_store = MagicMock()
    mock_store.jobs = {"job-orphan": job}
    mock_store.workers = {
        "dead-worker": {
            "node_name": "dead-worker", "status": "BUSY",
            "current_job": "job-orphan", "current_task": task_id,
            "last_seen": datetime.fromtimestamp(stale_iso, tz=timezone.utc).isoformat(),
        }
    }
    mock_store.repository.record_task = lambda task, status, node=None, error=None: None
    mock_store.update = lambda j, status=None, event=None: None
    mock_store.event = lambda j, msg, **kw: None
    mock_store.transition = lambda j, status, msg: None
    original_store = _recover_stale_workers.__globals__["store"]
    original_dispatch = _recover_stale_workers.__globals__["_prepare_and_dispatch"]
    original_executor = _recover_stale_workers.__globals__["executor"]
    try:
        _recover_stale_workers.__globals__["store"] = mock_store
        _mock_exec = MagicMock()
        _recover_stale_workers.__globals__["executor"] = _mock_exec
        _recover_stale_workers()
        assert not task_queue.inflight_has(task_id)
        assert _mock_exec.submit.called
    finally:
        _recover_stale_workers.__globals__["store"] = original_store
        _recover_stale_workers.__globals__["_prepare_and_dispatch"] = original_dispatch
        _recover_stale_workers.__globals__["executor"] = original_executor


def test_claim_task_skips_busy_or_draining_text_worker(monkeypatch):
    """Issue #69 T6: a Text Worker that is busy (current_task set) or draining
    must refuse a script-task claim so it is not over-subscribed."""
    from core.app import app
    from fastapi.testclient import TestClient
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    headers = {"X-Vertep-Token": "worker-token"}
    client = TestClient(app)

    def text_worker(name, **extra):
        response = client.post("/api/workers/heartbeat", headers=headers, json={
            "node_name": name, "vram_mb": 0, "role": "text", "capabilities": ["text_generation"],
            "supported_tasks": ["text"], **extra})
        assert response.status_code == 200, response.text

    def claim(name):
        return client.post("/api/tasks/claim", json={"node_name": name, "vram_mb": 0}, headers=headers).json()

    text_worker("text-busy", current_task="other-task")
    text_worker("text-draining")
    assert client.post("/api/nodes/text-draining/actions", json={"action": "drain"}).status_code == 200
    job_id = client.post("/api/jobs", json={"topic": "t6"}).json()["job_id"]  # queues its script task
    # Case 1: busy worker -> no task
    assert claim("text-busy").get("task") is None
    # Case 2: draining worker (set through the node action, as the administrator does) -> no task
    assert claim("text-draining").get("task") is None
    # Control: an idle Text Worker does get the same script task, so the refusals above
    # come from the busy/draining state and not from a mismatch of role or task type.
    text_worker("text-idle")
    task = claim("text-idle")["task"]
    assert task["task"] == "script" and task["job_id"] == job_id


def _repo_task_record(store, task_id: str) -> dict | None:
    """Read the latest repository record for a task (mirrors test_api.py)."""
    repo = store.repository
    path = getattr(repo, "root", None)
    if path is not None:
        file_path = path / ".tasks.jsonl"
        if file_path.exists():
            latest = None
            for line in file_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                candidate = json.loads(line)
                if candidate.get("task", {}).get("task_id") == task_id:
                    latest = candidate
            if latest:
                return latest
    tasks = getattr(repo, "tasks", None)
    if isinstance(tasks, dict) and task_id in tasks:
        return tasks[task_id]
    return None


def test_recover_stale_script_worker_charges_attempt_budget(monkeypatch, tmp_path):
    """Issue #197/#163.3: a script worker that loses its heartbeat must burn
    the script attempt budget, exactly like ``_handle_script_result`` does for
    a failed result.  Without this a node that keeps dropping its heartbeat
    re-dispatches forever without ever exhausting ``max_retries``.
    """
    from core.api.job_helpers import _recover_stale_workers
    from core.models import Job, JobStatus, utc_now
    from core.state import task_queue
    monkeypatch.setenv("CHARACTERS_ROOT", str(tmp_path))
    character = tmp_path / "ch"
    character.mkdir(parents=True)
    (character / "character.json").write_text(
        json.dumps({"id": "ch", "name": "C"}, ensure_ascii=False), encoding="utf-8")
    (character / "system_prompt.txt").write_text("Ти ведучий.", encoding="utf-8")
    task_queue._inflight.clear()
    task_queue._local.clear()
    task_id = "script-stale"
    task_queue.enqueue({"job_id": "job-script-stale", "task": "script", "task_id": task_id,
                        "priority": 5, "topic": "x"}, new_attempt=True)
    job = Job(job_id="job-script-stale", topic="x", character_id="ch", priority=5,
              status=JobStatus.SCRIPT_GENERATING, created_at=utc_now(),
              script_task_id=task_id, active_task_id=task_id,
              script_attempt=0, max_retries=2)
    store.jobs[job.job_id] = job
    worker = {"node_name": "text-stale", "status": "BUSY", "current_job": job.job_id,
              "current_task": task_id, "last_seen": "2000-01-01T00:00:00+00:00",
              "capabilities": ["text_generation"], "role": "text"}
    store.save_worker(worker)

    _recover_stale_workers()
    recovered = store.jobs[job.job_id]
    assert recovered.script_attempt == 1
    assert recovered.script_task_id is not None
    assert recovered.script_task_id != task_id
    assert store.workers["text-stale"]["current_task"] is None
    assert store.workers["text-stale"]["status"] == "OFFLINE"
    lost = _repo_task_record(store, task_id)
    assert lost is not None and lost["status"] == "RELEASED", lost


def test_recover_stale_storyboard_worker_enforces_budget_on_heartbeat_loss(
    monkeypatch, tmp_path
):
    """Issue #197/#163.3: a storyboard worker that loses its heartbeat must burn
    the storyboard attempt budget; once exhausted, the Job reaches
    STORYBOARD_FAILED instead of re-queueing forever.
    """
    from core.api.job_helpers import _recover_stale_workers
    from core.models import Job, JobStatus, StageStatus, StageName, utc_now
    from core.state import task_queue

    task_queue._inflight.clear()
    task_queue._local.clear()
    task_id = "storyboard-stale"
    task_queue.enqueue(
        {"job_id": "job-stale-sb", "task": "storyboard", "task_id": task_id,
         "priority": 5, "topic": "x"},
        new_attempt=True,
    )
    job = Job(
        job_id="job-stale-sb", topic="x", character_id="ch", priority=5,
        status=JobStatus.STORYBOARD_GENERATING, created_at=utc_now(),
        storyboard_task_id=task_id, active_task_id=task_id,
        storyboard_attempt=0, max_retries=2,
    )
    store.jobs[job.job_id] = job
    worker = {
        "node_name": "storyboard-stale", "status": "BUSY",
        "current_job": job.job_id, "current_task": task_id,
        "last_seen": "2000-01-01T00:00:00+00:00",
        "capabilities": ["storyboard_generation"], "role": "storyboard",
    }
    store.save_worker(worker)

    _recover_stale_workers()
    recovered = store.jobs[job.job_id]
    assert recovered.storyboard_attempt == 1
    assert store.workers["storyboard-stale"]["status"] == "OFFLINE"
    lost = _repo_task_record(store, task_id)
    assert lost is not None and lost["status"] == "RELEASED", lost


def test_recover_after_restart_clears_all_inflight_task_pointers():
    """Issue #197/#163.3: ``recover_after_restart`` must clear every in-flight
    task pointer, otherwise a Job persisted in TTS_GENERATING/PUBLISHING
    reloads with pointers at queue tasks that no longer exist and can be
    re-claimed or double-published.
    """
    from core.orchestration import recover_after_restart
    from core.models import Job, JobStatus, utc_now
    job = Job(job_id="job-restart", topic="x", character_id="c", priority=5,
              status=JobStatus.TTS_GENERATING, created_at=utc_now(),
              tts_active_task_ids={"tts-1": "sc-1"},
              voice_task_snapshot={"tts-1": {"task_id": "tts-1"}},
              publish_task_ids={"pub-1": "youtube"},
              publish_intent={"pub-1": {"channel": "youtube"}},
              image_storyboard_task_ids={"img-1": "sc-1"},
              image_storyboard_task_versions={"img-1": {"storyboard_version": 1}},
              storyboard_task_id="sb-1", script_task_id="sc-1",
              active_task_id="sc-1", assembly_task_ids={"asm-1": 1},
              assembly_task_id="asm-1")
    recovered = recover_after_restart(job)
    assert recovered.tts_active_task_ids == {}
    assert recovered.voice_task_snapshot == {}
    assert recovered.publish_task_ids == {}
    assert recovered.publish_intent == {}
    assert recovered.image_storyboard_task_ids == {}
    assert recovered.image_storyboard_task_versions == {}
    assert recovered.storyboard_task_id is None
    assert recovered.script_task_id is None
    assert recovered.assembly_task_ids == {}
    assert recovered.assembly_task_id is None
    assert recovered.active_task_id is None


def test_recovery_after_restart_removes_the_stale_queue_claims(monkeypatch, tmp_path):
    """#520: a Job recovered at startup drops its queue tasks; the stale claims leave the
    queue at once instead of staying leased until they expire."""
    from core.models import JobStatus
    from core.orchestration import recover_after_restart
    from core.pipeline import JobStore
    from core.queue import TaskQueue
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")  # the local queue
    queue = TaskQueue()
    for task_id in ("asm-1", "pub-1", "other"):
        queue.enqueue({"task_id": task_id})
    claimed = {queue.claim()["task_id"] for _ in range(2)}  # two of them are in flight

    first = JobStore(root=str(tmp_path / "jobs"))
    job = first.create("restart", "did_samogon", 5)
    job.status = JobStatus.ASSEMBLY
    job.assembly_task_ids = {"asm-1": 1}
    job.publish_task_ids = {"pub-1": "youtube"}
    first.repository.save_job(job)

    restarted = JobStore(root=str(tmp_path / "jobs"))  # a CORE restart loads the persisted Job
    assert restarted.jobs[job.job_id].status == JobStatus.NEW
    assert sorted(restarted.restart_dropped_tasks) == ["asm-1", "pub-1"]
    for task_id in restarted.restart_dropped_tasks:  # what core.state does once the queue exists
        queue.discard(task_id)
    remaining = {item[2]["task_id"] for item in queue._local} | set(queue._inflight)
    assert remaining == {"other"}, (claimed, remaining)

    # The same drop through the recovery function directly.
    dropped = []
    recover_after_restart(job.model_copy(update={"publish_task_ids": {"pub-2": "tiktok"}}), discard=dropped.append)
    assert "pub-2" in dropped
