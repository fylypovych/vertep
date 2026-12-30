"""Issue #122 P5/P6: one dispatch, one Worker attempt, one imported version.

The external engine is executed by a Worker, never inside CORE (P5). This module
covers the whole path CORE owns:

* ``finalize_job`` dispatches an assembly task instead of rendering locally, and
  delivers only Job-relative references (P3/P5);
* the attempt carries an immutable engine/config snapshot and one durable submit
  key (P6/P7), and the same key is reused by a retry of identical inputs;
* claim, renew, result import, fencing, rejection, retry, cancellation and stale
  recovery of that attempt (P5/P6).

Nothing here calls an external engine: the Worker side is faked at the boundary of
``worker.role_executor.execute_assembly``, which is what a real node runs.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import time
import zlib
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import HTTPException

from core.api import job_helpers, task_results, tasks as tasks_api
from core.artifacts import register_artifact
from core.models import (Job, JobStatus, StageName, StageStatus, TaskClaim, TaskRenew,
                         TaskResult, utc_now)
from core.pipeline import JobStore, finalize_job
from core.queue import TaskQueue
from core.deployment_plan import create_modular_plan, deployment_services
from core.version import WORKER_API, application_version
from tests.media_harness import worker_probe

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _png(path: Path) -> Path:
    """A real, decodable PNG so media validation is exercised end to end."""

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (struct.pack(">I", len(payload)) + kind + payload
                + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF))

    width = height = 2
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + bytes((30 + 40 * y,) * 3) * width for y in range(height))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    return path


def _box(box_type: bytes, payload: bytes) -> bytes:
    return len(payload).to_bytes(4, "big") + box_type + payload


def _mp4(path: Path, size: int = 512) -> Path:
    """A structurally valid minimal MP4 for the worker's box-tree media check.

    The Worker verifies the real box tree (ftyp + moov with a video track,
    Issue #178.3), so the stand-in carries that structure; a ``free`` box pads
    the payload to the requested total size (tests rely on distinct sizes).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    hdlr = _box(b"hdlr", b"\x00" * 8 + b"vide" + b"\x00" * 12 + b"\x00")
    body = (b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"
            + _box(b"moov", _box(b"trak", _box(b"mdia", hdlr))))
    if size > len(body) + 8:
        body += _box(b"free", bytes(size - len(body) - 8))
    path.write_bytes(body)
    return path


def _wav(path: Path, seconds: float = 3.0, rate: int = 16000) -> Path:
    """A real, decodable PCM WAV so an approved voice is genuine media.

    The MPT engine hands the approved voice to the runtime and mixes it in the
    post-step, so a stand-in that only looks like audio would not survive the route.
    """
    import math
    import wave

    path.parent.mkdir(parents=True, exist_ok=True)
    tone = b"".join(
        struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * index / rate)))
        for index in range(int(rate * seconds))
    )
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(tone)
    return path


def _real_mp4(path: Path, seconds: float = 3.0) -> Path:
    """A real, decodable MP4 so the MPT pre-cut and post-step FFmpeg stages run."""
    from adapters.providers import NativeVertepEngine

    path.parent.mkdir(parents=True, exist_ok=True)
    NativeVertepEngine().render(
        path,
        images=[_png(path.with_suffix(".png"))],
        durations=[seconds],
        audio=_wav(path.with_suffix(".wav"), seconds=seconds),
        aspect_ratio="16:9",
    )
    return path


class _ExternalEngine:
    """A stand-in external engine: identifiable, and never rendering in CORE."""

    engine_id = "money-printer"
    provider = "money-printer"
    name = "money-printer"

    def __init__(self) -> None:
        self.rendered = 0

    def render(self, *args, **kwargs):  # pragma: no cover - must never be called
        self.rendered += 1
        raise AssertionError("CORE must not execute an external engine")

    def capabilities(self) -> dict:
        return {"can_render": True}

    def cancel(self, job_id=None, *, submit_key=None) -> bool:
        return True


class _UnidentifiableEngine:
    """An engine without a usable id: CORE keeps its Native control-plane route."""

    engine_id = None
    provider = "native"

    def render(self, output: Path, **kwargs) -> Path:
        return _mp4(Path(output))


class _WorkerRenderer(_ExternalEngine):
    """The same engine, rendering where a real node renders it: inside the Worker.

    The Worker executor tests drive the node side of the route, so the render has to
    happen there. It carries the identical snapshot fields, which is what makes the
    delivery proofs comparable with the refusal tests above.
    """

    def render(self, output: Path, **kwargs) -> Path:
        return _mp4(Path(output))


class _Request:
    """Minimal request stand-in; no worker token is configured in the tests."""

    def __init__(self) -> None:
        self.headers: dict[str, str] = {"x-vertep-token": "worker-token"}
        self.client = None
        self.url = type("U", (), {"path": "/api/tasks"})()


def _job(job_id: str = "job-122", status: JobStatus = JobStatus.VIDEO_GENERATION) -> Job:
    return Job(
        job_id=job_id, topic="MoneyPrinter bridge", character_id="test_char", priority=5,
        status=status, created_at=utc_now(), source="web", aspect_ratio="16:9",
        task_type="video",
        script={"title": "Approved", "scenes": [
            {"prompt": "Shot", "text": "Approved first line", "duration": 3},
        ]},
    )


@pytest.fixture
def assembly_state(tmp_path, monkeypatch):
    """Isolate CORE state: a local queue and a JobStore whose Job has one scene."""
    monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path / "config"))
    job = _job()
    job_dir = tmp_path / "jobs" / job.job_id
    for name in ("references", "images", "video", "audio", "subtitles", "final", "frames",
                 "storyboard"):
        (job_dir / name).mkdir(parents=True, exist_ok=True)
    store = JobStore(root=str(tmp_path / "jobs"), repository=None)
    store.jobs[job.job_id] = job

    scene_clip = _mp4(job_dir / "video" / "scene-000.mp4")
    artifact = register_artifact(job, store.root, scene_clip, "video_scene", workflow="ffmpeg")
    job.scenes = job.scenes or []
    from core.orchestration import initialize_plan

    initialize_plan(job)
    job.scenes[0].artifact_ids.append(artifact.artifact_id)
    job.scenes[0].status = StageStatus.READY

    queue = TaskQueue()
    for module in (job_helpers.assembly, job_helpers.scene_tasks, job_helpers.tts,
                   job_helpers.recovery, job_helpers.dispatch, job_helpers.actions):
        monkeypatch.setattr(module, "store", store)
    for module in (job_helpers.assembly, job_helpers.scene_tasks, job_helpers.tts,
                   job_helpers.script, job_helpers.publish, job_helpers.recovery,
                   job_helpers.dispatch, job_helpers.actions):
        monkeypatch.setattr(module, "task_queue", queue)
    monkeypatch.setattr(tasks_api, "store", store)
    monkeypatch.setattr(tasks_api, "task_queue", queue)
    monkeypatch.setattr(task_results, "store", store)
    monkeypatch.setattr(task_results, "task_queue", queue)
    return {"store": store, "job": job, "queue": queue, "tmp_path": tmp_path,
            "materials": [scene_clip]}


def _dispatch(state, engine=None) -> Job:
    """Run finalize_job with the given effective engine."""
    store, job = state["store"], state["job"]
    monkey = pytest.MonkeyPatch()
    chosen = engine if engine is not None else _ExternalEngine()
    monkey.setattr("core.pipeline.providers", type("_P", (), {
        "video_engine": staticmethod(lambda: chosen),
    }))
    try:
        finalize_job(store, job, state["materials"])
    finally:
        monkey.undo()
    return store.jobs[job.job_id]


def _applied_worker_plan(root: Path, module: str = "text") -> str:
    root.mkdir(exist_ok=True, parents=True)
    plan = create_modular_plan(deployment_services(), "worker", application_version(), [module])
    (root / "deployment-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (root / "synced-node-config.json").write_text(json.dumps({
        "allowed_capabilities": plan["capabilities"],
    }), encoding="utf-8")
    return str(root / "node-credentials.json")


def _register_worker(store, name: str = "gpu-01", module: str = "image") -> dict:
    is_cpu = module == "text"
    capabilities = (["text_generation", "video_assembly"] if is_cpu else
                    ["video_assembly", "video_generation", "image_generation"])
    worker = {
        "node_name": name, "worker_api": WORKER_API, "status": "READY", "desired_state": None,
        "capabilities": capabilities, "allowed_capabilities": capabilities,
        "detected_capabilities": capabilities,
        "supported_tasks": (["text", "script", "storyboard", "assembly"] if is_cpu else
                            ["image", "video", "assembly"]), "current_job": None,
        "current_task": None, "last_seen": utc_now(), "tested_capabilities": capabilities,
        "self_test": worker_probe({module}),
        "vram_mb": 0 if is_cpu else 12288,
    }
    store.workers[name] = worker
    store.save_worker(worker)
    return worker


def test_cpu_text_worker_advertises_and_can_execute_assembly(monkeypatch, tmp_path):
    from worker import node_role, role_executor

    monkeypatch.setenv("NODE_CONFIG_PATH", _applied_worker_plan(tmp_path))
    assert node_role.effective_modules() == {"text"}
    assert "video_assembly" in node_role.node_capabilities({"gpu_available": False})
    assert "assembly" in node_role.supported_tasks()

    task = {"task": "assembly", "job_id": "cpu-assembly"}
    monkeypatch.setitem(role_executor.EXECUTORS, "assembly", lambda value: [value])
    assert role_executor.execute_role_task(task) == [task]


def test_cpu_text_worker_rejects_a_mismatched_assembly_engine(monkeypatch, tmp_path):
    from worker import node_role, service

    monkeypatch.setenv("NODE_CONFIG_PATH", _applied_worker_plan(tmp_path))
    monkeypatch.setattr(service, "providers", type("Providers", (), {
        "video_engine": staticmethod(_ForeignEngineWithoutId),
    }))
    assert "video_assembly" in node_role.node_capabilities({"gpu_available": False})
    assert service._executor_resolves("VERTEP_VIDEO_ENGINE", "native") is False


def _worker_engine_state(engine=None, *, ready: bool = True, reason: str | None = None) -> dict:
    """What a real Worker reports with every claim (Issue #122 P5/P7)."""
    from core.engine_config import engine_snapshot_fields

    return {**engine_snapshot_fields(engine if engine is not None else _ExternalEngine()),
            "ready": ready, "reason": reason}


def _claim(name: str = "gpu-01", *, video_engine: dict | None = None) -> dict:
    payload = TaskClaim(node_name=name, capabilities=[])
    # A real node always reports its effective engine configuration with a claim;
    # ``video_engine=None`` builds that report for the engine the tests dispatch with.
    payload.video_engine = (_worker_engine_state() if video_engine is None else video_engine)
    return tasks_api.claim_task(payload, _Request())


def _artifact_for(task_id: str, data: bytes, version: int = 1) -> dict:
    return {
        "kind": "video",
        "filename": f"video-v{version}.mp4",
        "data_base64": base64.b64encode(data).decode("ascii"),
        "contract": {
            "format": "media_contract/v1", "kind": "video", "task_type": "video",
            "mime_type": "video/mp4", "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "workflow": "money-printer", "video_version": version,
            "engine_id": "money-printer",
        },
    }


def _result(job_id: str, task_id: str, data: bytes, *, version: int = 1,
            node: str = "gpu-01") -> TaskResult:
    return TaskResult(job_id=job_id, task_id=task_id, node_name=node, success=True,
                      artifacts=[_artifact_for(task_id, data, version)])


# ---------------------------------------------------------------------------
# P5: dispatch to a Worker, never execution in CORE
# ---------------------------------------------------------------------------


def test_external_engine_dispatches_to_a_worker_without_rendering_in_core(assembly_state):
    store = assembly_state["store"]
    engine = _ExternalEngine()

    finalized = _dispatch(assembly_state, engine)

    assert engine.rendered == 0
    assert finalized.status == JobStatus.ASSEMBLY
    task_id = finalized.assembly_task_id
    assert task_id and task_id in finalized.assembly_task_ids
    # The decision is immutable and travels with the attempt.
    snapshot = finalized.video_engine_snapshot
    assert snapshot["engine_id"] == "money-printer"
    assert snapshot["video_version"] == 1
    assert snapshot["submit_key"]
    assert store.workers == {}, "no Worker is pre-assigned by CORE"
    assert assembly_state["queue"].find(task_id)["task"] == "assembly"

class _NativeEngine:
    """A stand-in native engine: renders on the control-plane route."""

    engine_id = "native"
    provider = "native"
    name = "native"

    def render(self, output, **kwargs) -> Path:
        return _mp4(Path(output))


class _ForeignEngineWithoutId:
    """A foreign engine hiding behind a missing engine_id (#104)."""

    engine_id = None
    provider = "money-printer"
    name = "money-printer"

    def render(self, *args, **kwargs):  # pragma: no cover - must never be called
        raise AssertionError("CORE must not execute a non-native engine")


def test_foreign_engine_without_id_is_refused_before_render(assembly_state):
    finalized = _dispatch(assembly_state, _ForeignEngineWithoutId())

    assert finalized.status == JobStatus.FAILED
    assert finalized.assembly_task_id is None


def test_dispatched_task_carries_only_job_relative_references(assembly_state):
    finalized = _dispatch(assembly_state)
    task = assembly_state["queue"].find(finalized.assembly_task_id)

    assert task["materials"] == ["video/scene-000.mp4"]
    assert task["output"] == "final/video-v1.mp4"
    for reference in [task["output"], *task["materials"], task["audio"], task["music"],
                      task["subtitles"], task["watermark"]]:
        if reference is None:
            continue
        assert not Path(reference).is_absolute()
        assert ".." not in Path(reference).parts
    # The approved narration is exactly the approved text; nothing is invented.
    assert task["script"] == "Approved first line"
    assert task["durations"] == [3.0]


def test_an_input_outside_the_job_directory_is_staged_not_leaked(assembly_state, tmp_path,
                                                                 monkeypatch):
    """A shared input becomes a Job-relative reference instead of a CORE path."""
    store, job = assembly_state["store"], assembly_state["job"]
    brand_root = tmp_path / "brands" / job.brand_id
    brand_root.mkdir(parents=True, exist_ok=True)
    watermark = _png(brand_root / "watermark.png")
    (brand_root / "brand.json").write_text(
        '{"metadata": {"watermark": "%s"}}' % watermark.as_posix(), encoding="utf-8",
    )
    monkeypatch.setenv("BRANDS_ROOT", str(tmp_path / "brands"))

    finalized = _dispatch(assembly_state)
    task = assembly_state["queue"].find(finalized.assembly_task_id)

    assert task["watermark"]
    assert not Path(task["watermark"]).is_absolute()
    assert task["watermark"].startswith(job_helpers.ASSEMBLY_STAGING_DIR)
    staged = store.root / job.job_id / task["watermark"]
    assert staged.is_file() and staged.read_bytes() == watermark.read_bytes()


def test_an_engine_without_a_usable_id_keeps_the_native_route(assembly_state):
    finalized = _dispatch(assembly_state, _UnidentifiableEngine())

    assert finalized.status == JobStatus.ASSEMBLY
    task = assembly_state["queue"].find(finalized.assembly_task_id)
    assert task["engine_snapshot"]["engine_id"] == "native"


# ---------------------------------------------------------------------------
# P5/P6: claim, renew, result
# ---------------------------------------------------------------------------


def test_a_worker_claims_the_attempt_and_fences_the_result(assembly_state):
    store, job = assembly_state["store"], assembly_state["job"]
    _register_worker(store)
    finalized = _dispatch(assembly_state)
    task_id = finalized.assembly_task_id

    claimed = _claim()
    assert claimed["task"]["task_id"] == task_id
    assert store.workers["gpu-01"]["current_task"] == task_id

    data = _mp4(assembly_state["tmp_path"] / "render.mp4").read_bytes()

    with pytest.raises(HTTPException) as refusal:
        tasks_api.task_result(_result(job.job_id, task_id, data, node="gpu-02"), _Request())
    assert refusal.value.status_code == 409
    assert store.jobs[job.job_id].active_video_version is None

    accepted = tasks_api.task_result(_result(job.job_id, task_id, data), _Request())
    assert accepted.status == JobStatus.VIDEO_PENDING_APPROVAL
    assert accepted.active_video_version == 1
    assert accepted.video_versions[0].sha256 == hashlib.sha256(data).hexdigest()
    imported = store.root / job.job_id / accepted.video_versions[0].path
    assert imported.is_file() and imported.read_bytes() == data
    # Staged inputs are released once the render was accepted.
    assert not (store.root / job.job_id / job_helpers.ASSEMBLY_STAGING_DIR).exists()


def test_a_result_for_another_version_is_rejected_and_keeps_the_current_one(assembly_state):
    store, job = assembly_state["store"], assembly_state["job"]
    _register_worker(store)
    first = _dispatch(assembly_state)
    _claim()
    v1 = _mp4(assembly_state["tmp_path"] / "v1.mp4", 600).read_bytes()
    tasks_api.task_result(_result(job.job_id, first.assembly_task_id, v1), _Request())
    assert store.jobs[job.job_id].active_video_version == 1

    # A revision produces version 2; a Worker that reports version 9 is refused.
    job = store.jobs[job.job_id]
    job.status = JobStatus.VIDEO_REVISION_REQUESTED
    second = _dispatch(assembly_state)
    assert second.assembly_task_ids[second.assembly_task_id] == 2
    _register_worker(store)
    _claim()
    v2 = _mp4(assembly_state["tmp_path"] / "v2.mp4", 700).read_bytes()
    rejected = tasks_api.task_result(
        _result(job.job_id, second.assembly_task_id, v2, version=9), _Request())

    assert rejected.active_video_version == 1, "a rejected result must not become current"
    assert not (store.root / job.job_id / "final" / "video-v2.mp4").exists()
    assert any("REJECTED" in event for event in rejected.events)
    # The rejected attempt is retried with the same durable key, so the runtime
    # cannot create a second upstream task for this render.
    retried = assembly_state["queue"].find(
        next(iter(rejected.assembly_task_ids), ""))
    assert retried is not None
    assert retried["submit_key"] == second.video_engine_snapshot["submit_key"]


def test_a_retry_of_identical_inputs_reuses_the_same_submit_key(assembly_state):
    finalized = _dispatch(assembly_state)
    first = assembly_state["queue"].find(finalized.assembly_task_id)
    key = finalized.video_engine_snapshot["submit_key"]

    retry = job_helpers._assembly_retry_task(assembly_state["store"].jobs[finalized.job_id])

    assert retry is not None
    assert retry["submit_key"] == key
    assert retry["version"] == first["version"]


def test_a_changed_input_produces_a_new_attempt_key(assembly_state):
    first_key = _dispatch(assembly_state).video_engine_snapshot["submit_key"]

    job = assembly_state["store"].jobs[assembly_state["job"].job_id]
    job.status = JobStatus.VIDEO_REVISION_REQUESTED
    job.script["scenes"][0]["text"] = "Approved but revised line"
    second_key = _dispatch(assembly_state).video_engine_snapshot["submit_key"]

    assert second_key != first_key


def test_a_failed_attempt_is_retried_and_then_fails_terminally(assembly_state):
    store, job = assembly_state["store"], assembly_state["job"]
    job.max_retries = 1
    _register_worker(store)
    _dispatch(assembly_state)
    key = store.jobs[job.job_id].video_engine_snapshot["submit_key"]

    seen_keys = []
    for _ in range(3):
        current = store.jobs[job.job_id]
        if current.status == JobStatus.FAILED:
            break
        _register_worker(store)
        claimed = _claim()
        if claimed["task"] is None:
            break
        task_id = claimed["task"]["task_id"]
        seen_keys.append(current.video_engine_snapshot["submit_key"])
        tasks_api.task_result(
            TaskResult(job_id=job.job_id, task_id=task_id, node_name="gpu-01",
                       success=False, error="engine refused the approved input"),
            _Request())

    assert store.jobs[job.job_id].status == JobStatus.FAILED
    assert seen_keys and set(seen_keys) == {key}, f"one render keeps one key: {seen_keys}"
    assert store.jobs[job.job_id].stages[StageName.ASSEMBLY.value].status == StageStatus.FAILED
    # No retry will ever reuse the staged copies of a terminally failed Job.
    assert not (store.root / job.job_id / job_helpers.ASSEMBLY_STAGING_DIR).exists()


def test_cancellation_fences_the_attempt_and_refuses_a_late_result(assembly_state):
    store, job = assembly_state["store"], assembly_state["job"]
    _register_worker(store)
    finalized = _dispatch(assembly_state)
    task_id = finalized.assembly_task_id
    _claim()

    job_helpers._job_action(job.job_id, JobStatus.CANCELLED, "JOB CANCELLED")

    cancelled = store.jobs[job.job_id]
    assert cancelled.status == JobStatus.CANCELLED
    assert cancelled.assembly_cancel_requested is True
    assert cancelled.assembly_task_ids == {}

    late = _mp4(assembly_state["tmp_path"] / "late.mp4").read_bytes()
    with pytest.raises(HTTPException) as refusal:
        tasks_api.task_result(_result(job.job_id, task_id, late), _Request())
    assert refusal.value.status_code == 409
    assert store.jobs[job.job_id].active_video_version is None
    assert not (store.root / job.job_id / "final" / "video-v1.mp4").exists()


def test_a_restart_drops_the_stale_attempt_and_replays_the_same_key(assembly_state):
    from core.orchestration import recover_after_restart

    store, job = assembly_state["store"], assembly_state["job"]
    _register_worker(store)
    finalized = _dispatch(assembly_state)
    key = finalized.video_engine_snapshot["submit_key"]

    recovered = recover_after_restart(store.jobs[job.job_id])

    assert recovered.assembly_task_ids == {}
    assert recovered.assembly_task_id is None
    assert recovered.video_engine_snapshot["submit_key"] == key, \
        "a replayed render keeps its submit key, so the runtime stays idempotent"


# ---------------------------------------------------------------------------
# P7: the Worker refuses a drifted effective configuration
# ---------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _worker_task(tmp_path: Path, **overrides) -> dict:
    """Build a Worker task carrying the snapshot CORE would really dispatch.

    The snapshot is recomputed with the shared engine contract instead of being
    written by hand, so a test can only prove drift by changing a field the real
    dispatch records.
    """
    from core.engine_config import engine_snapshot_fields

    job_id = "job-122"
    job_dir = tmp_path / "jobs" / job_id
    version = int(overrides.get("version", 1))
    submit_key = str(overrides.get("submit_key") or f"job-122-v{version}-abc")
    task_type = str(overrides.get("task_type") or "video")
    materials = list(overrides.get("materials") or ["video/scene-000.mp4"])
    audio = overrides.get("audio")
    task = {
        "job_id": job_id, "task_id": "tsk-assembly-1", "task": "assembly",
        "version": version, "output": "final/video-v1.mp4",
        "materials": materials, "durations": [3.0],
        "aspect_ratio": "16:9", "task_type": task_type, "script": "Approved first line",
        "submit_key": submit_key,
    }
    task.update(overrides)
    task["engine_snapshot"] = {
        **engine_snapshot_fields(_ExternalEngine()),
        "job_id": job_id,
        "video_version": version,
        "aspect_ratio": task["aspect_ratio"],
        "preset": task.get("preset"),
        "task_type": task_type,
        "submit_key": submit_key,
        "materials": [
            {"reference": reference, "sha256": _sha256(job_dir / reference)}
            for reference in materials
        ],
        "inputs": {
            "audio": ({"reference": audio, "sha256": _sha256(job_dir / audio)}
                      if audio else None),
            "music": None, "subtitles": None, "watermark": None,
        },
    }
    task["engine_snapshot"].update(overrides.get("engine_snapshot") or {})
    return task


def _worker_job_dir(tmp_path, monkeypatch) -> Path:
    from worker import role_executor

    monkeypatch.setenv("JOB_ROOT", str(tmp_path / "jobs"))
    (tmp_path / "jobs" / "job-122" / "final").mkdir(parents=True, exist_ok=True)
    _mp4(tmp_path / "jobs" / "job-122" / "video" / "scene-000.mp4")
    monkeypatch.setattr(role_executor, "providers", type("_P", (), {
        "video_engine": staticmethod(_ExternalEngine),
    }))
    return tmp_path


def test_worker_refuses_an_attempt_whose_engine_drifted(tmp_path, monkeypatch):
    from worker import role_executor

    _worker_job_dir(tmp_path, monkeypatch)

    with pytest.raises(RuntimeError, match="engine_snapshot_mismatch"):
        role_executor.execute_assembly(
            _worker_task(tmp_path, engine_snapshot={"engine_id": "retired-engine"}))


@pytest.mark.parametrize("field", ["config_revision", "bridge_schema_version",
                                   "upstream_reference", "endpoint_reference",
                                   "secret_reference"])
def test_worker_refuses_a_drifted_configuration_field(tmp_path, monkeypatch, field):
    """Issue #122 P5/P7: the whole snapshot is verified, not only the engine name.

    A node whose endpoint, revision or pinned upstream changed since the dispatch
    must refuse the attempt: rendering it would produce the Job with a
    configuration nobody approved.
    """
    from worker import role_executor

    _worker_job_dir(tmp_path, monkeypatch)

    with pytest.raises(RuntimeError, match=rf"engine_snapshot_mismatch.*{field}"):
        role_executor.execute_assembly(
            _worker_task(tmp_path, engine_snapshot={field: "drifted"}))


def test_worker_refuses_an_attempt_whose_task_contradicts_the_snapshot(tmp_path, monkeypatch):
    """The payload and the snapshot must describe one attempt, not two."""
    from worker import role_executor

    _worker_job_dir(tmp_path, monkeypatch)

    with pytest.raises(RuntimeError, match="engine_snapshot_mismatch.*aspect_ratio"):
        role_executor.execute_assembly(
            _worker_task(tmp_path, aspect_ratio="9:16",
                         engine_snapshot={"aspect_ratio": "16:9"}))


def test_worker_refuses_a_scene_that_is_not_the_approved_one(tmp_path, monkeypatch):
    """Issue #122 P3/P5: delivery is verified, so a substituted scene cannot render."""
    from worker import role_executor

    _worker_job_dir(tmp_path, monkeypatch)
    task = _worker_task(tmp_path)
    # The Job directory holds different bytes than the approved dispatch recorded.
    _mp4(tmp_path / "jobs" / "job-122" / "video" / "scene-000.mp4", size=4096)

    with pytest.raises(RuntimeError, match="does not match its approved digest"):
        role_executor.execute_assembly(task)


def test_worker_refuses_a_voice_that_is_not_the_approved_one(tmp_path, monkeypatch):
    from worker import role_executor

    _worker_job_dir(tmp_path, monkeypatch)
    _mp4(tmp_path / "jobs" / "job-122" / "audio" / "voice.wav")
    task = _worker_task(tmp_path, audio="audio/voice.wav")
    _mp4(tmp_path / "jobs" / "job-122" / "audio" / "voice.wav", size=4096)

    with pytest.raises(RuntimeError, match="audio does not match its approved digest"):
        role_executor.execute_assembly(task)


# ---------------------------------------------------------------------------
# P3: approved inputs reach a Worker whose storage root is not CORE's
# ---------------------------------------------------------------------------


@contextmanager
def _core_input_server(served: list[str]):
    """Serve CORE's input route over real HTTP, as a node on another host reaches it.

    The handler delegates to the same route function the API exposes, so a node proves
    itself against the production route instead of a test double of it.
    """
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from core.api import tasks as tasks_module

    class _Handler(BaseHTTPRequestHandler):
        def _dispatch(self, method: str) -> None:
            path = self.path.split("?")[0]
            prefix = "/api/tasks/"
            rest = path[len(prefix):] if path.startswith(prefix) else ""
            task_id, _, reference = rest.partition("/inputs/")
            request = _Request()
            request.headers = {key.lower(): value for key, value in self.headers.items()}
            try:
                response = tasks_module.task_input(task_id, reference, request)
            except HTTPException as error:
                self.send_response(error.status_code)
                self.send_header("content-length", "0")
                self.end_headers()
                return
            body = response.body if hasattr(response, "body") else b""
            if method == "HEAD":
                body = b""
            served.append(reference)
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            for name, value in response.headers.items():
                if name.lower() != "content-length":
                    self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - http.server API
            self._dispatch("GET")

        def do_HEAD(self) -> None:  # noqa: N802 - http.server API
            self._dispatch("HEAD")

        def log_message(self, *args):  # pragma: no cover - silence the test server
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def _delivering_worker(assembly_state, tmp_path_factory, monkeypatch):
    """A Worker that shares nothing with CORE but the approved references.

    Its ``JOB_ROOT`` is a different directory tree, so the only way it can render the
    attempt is the delivery route — exactly the topology of a Worker on another host.
    """
    from worker import role_executor

    node_root = tmp_path_factory.mktemp("worker-host")
    monkeypatch.setenv("JOB_ROOT", str(node_root / "jobs"))
    monkeypatch.setattr(role_executor, "providers", type("_P", (), {
        "video_engine": staticmethod(_WorkerRenderer),
    }))
    return role_executor, node_root


def test_approved_inputs_reach_a_worker_with_a_different_storage_root(
    assembly_state, monkeypatch, tmp_path_factory,
):
    """Issue #122 P3: delivery is proved across roots, not assumed from a shared volume.

    CORE serves the approved bytes of the attempt to the node that owns it; the Worker
writes them into its own Job directory, verifies the approved digests and renders.
    Nothing in the task carries a path of CORE's filesystem.
    """
    from core.api import tasks as tasks_module

    store = assembly_state["store"]
    _register_worker(store)
    finalized = _dispatch(assembly_state)
    task = assembly_state["queue"].find(finalized.assembly_task_id)
    _claim()  # the node owns the attempt, which is what authorises the delivery
    role_executor, node_root = _delivering_worker(assembly_state, tmp_path_factory,
                                                  monkeypatch)

    served: list[str] = []
    with _core_input_server(served) as base:
        monkeypatch.setenv("CORE_URL", base)
        monkeypatch.setenv("NODE_NAME", "gpu-01")
        monkeypatch.setenv("NODE_API_TOKEN", "worker-token")
        monkeypatch.setattr(tasks_module, "_valid_worker_request",
                            lambda node_name, request: True)

        artifacts = role_executor.execute_assembly(task)

    approved = ([entry["reference"] for entry in finalized.video_engine_snapshot["materials"]]
                + [entry["reference"] for entry in finalized.video_engine_snapshot["inputs"].values()
                   if entry])
    assert sorted(served) == sorted(approved), \
        "every approved input was pulled by reference, and nothing else"
    assert len(served) == len(set(served)), "no approved input was fetched twice"
    for reference in approved:
        delivered = node_root / "jobs" / finalized.job_id / reference
        assert delivered.is_file(), f"{reference} did not land in the Worker's own root"
        assert _sha256(delivered) == _sha256(Path(store.root) / finalized.job_id / reference), \
            f"{reference} differs from the approved bytes"
    assert artifacts[0]["contract"]["video_version"] == 1
    # The attempt still carried no path of CORE's filesystem.
    assert not Path(task["materials"][0]).is_absolute()


def test_the_delivery_base_is_the_core_address_the_worker_registered_at(monkeypatch):
    """Issue #122 P3: delivery resolves the variable the stock Worker configuration sets.

    ``worker/service.py`` registers with ``CORE_ADDRESS`` and ``docker-compose.worker.yml``
    requires it, while the delivery base used to read only ``CORE_URL``/``CORE_API_URL``/
    ``VERTEP_CORE_URL``. On a stock configuration that resolved to an empty string and the
    approved inputs could never reach a node with a different ``JOB_ROOT``.
    """
    from worker import role_executor

    for name in ("CORE_URL", "CORE_API_URL", "VERTEP_CORE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CORE_ADDRESS", "http://core:8080/")

    assert role_executor._core_base_url() == "http://core:8080"

    monkeypatch.delenv("CORE_ADDRESS")
    monkeypatch.setenv("VERTEP_CORE_URL", "http://fallback:8080")
    assert role_executor._core_base_url() == "http://fallback:8080"


def test_the_input_route_refuses_anything_but_the_owning_node_and_approved_inputs(
    assembly_state, monkeypatch,
):
    """Access and ownership: only the rendering node reads only the approved references."""
    store = assembly_state["store"]
    _register_worker(store)
    _register_worker(store, "gpu-02")
    finalized = _dispatch(assembly_state)
    _claim()

    def request_for(node: str) -> _Request:
        request = _Request()
        request.headers = {"x-vertep-node": node, "x-vertep-token": "worker-token"}
        return request

    monkeypatch.setattr(tasks_api, "_valid_worker_request", lambda node_name, req: True)
    reference = finalized.video_engine_snapshot["materials"][0]["reference"]

    # An unauthenticated or nameless caller never reaches the storage.
    monkeypatch.setattr(tasks_api, "_valid_worker_request", lambda node_name, req: False)
    with pytest.raises(HTTPException) as anonymous:
        tasks_api.task_input(finalized.assembly_task_id, reference, request_for("gpu-01"))
    assert anonymous.value.status_code == 401

    monkeypatch.setattr(tasks_api, "_valid_worker_request", lambda node_name, req: True)
    # Another registered node may not read the inputs of an attempt it does not own.
    with pytest.raises(HTTPException) as foreign:
        tasks_api.task_input(finalized.assembly_task_id, reference, request_for("gpu-02"))
    assert foreign.value.status_code == 409

    # A file of the same Job that the approved snapshot does not pin stays private.
    (Path(store.root) / finalized.job_id / "audio").mkdir(parents=True, exist_ok=True)
    secret = Path(store.root) / finalized.job_id / "audio" / "other.wav"
    secret.write_bytes(b"not-approved")
    with pytest.raises(HTTPException) as unapproved:
        tasks_api.task_input(finalized.assembly_task_id, "audio/other.wav",
                             request_for("gpu-01"))
    assert unapproved.value.status_code == 403
    # A path that escapes the Job directory is refused before it is read.
    with pytest.raises(HTTPException) as escaping:
        tasks_api.task_input(finalized.assembly_task_id, "../../secret.key",
                             request_for("gpu-01"))
    assert escaping.value.status_code == 403

    # The owning node receives exactly the approved bytes.
    response = tasks_api.task_input(finalized.assembly_task_id, reference,
                                    request_for("gpu-01"))
    body = response.body
    assert hashlib.sha256(body).hexdigest() == _sha256(
        Path(store.root) / finalized.job_id / reference)


def test_a_worker_without_core_delivery_refuses_instead_of_rendering(tmp_path, monkeypatch):
    """No CORE_ADDRESS means no delivery: the attempt is refused, never approximated."""
    from worker import role_executor

    _worker_job_dir(tmp_path, monkeypatch)
    task = _worker_task(tmp_path)
    # The node's own root does not hold the approved scene, and nothing can fetch it.
    monkeypatch.setenv("JOB_ROOT", str(tmp_path / "worker-jobs"))
    for name in ("CORE_ADDRESS", "CORE_URL", "CORE_API_URL", "VERTEP_CORE_URL", "NODE_NAME"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(RuntimeError, match="not configured for its delivery"):
        role_executor.execute_assembly(task)


def test_worker_refuses_a_reference_that_escapes_the_job_directory(tmp_path, monkeypatch):
    from worker import role_executor

    _worker_job_dir(tmp_path, monkeypatch)
    _mp4(tmp_path / "outside" / "secret.mp4")

    with pytest.raises(RuntimeError, match="must be a Job-scoped relative path"):
        role_executor.execute_assembly(
            _worker_task(tmp_path, materials=["../../outside/secret.mp4"]))


def test_worker_renders_the_dispatched_version_and_returns_a_verifiable_contract(
    tmp_path, monkeypatch
):
    from worker import role_executor

    _worker_job_dir(tmp_path, monkeypatch)
    seen: dict = {}

    class _Renderer(_ExternalEngine):
        def render(self, output: Path, **kwargs) -> Path:
            seen.update(kwargs)
            seen["output"] = Path(output)
            return _mp4(Path(output))

    monkeypatch.setattr(role_executor, "providers", type("_P", (), {
        "video_engine": staticmethod(_Renderer),
    }))

    artifacts = role_executor.execute_assembly(
        _worker_task(tmp_path, version=2, output="final/video-v2.mp4",
                     submit_key="job-122-v2-abc"))

    assert len(artifacts) == 1
    artifact = artifacts[0]
    assert artifact["contract"]["video_version"] == 2
    assert artifact["contract"]["engine_id"] == "money-printer"
    assert artifact["contract"]["sha256"] == hashlib.sha256(
        base64.b64decode(artifact["data_base64"])).hexdigest()
    # The Worker renders into an attempt-scoped temporary file: CORE promotes the
    # verified bytes into the immutable version itself.
    assert seen["output"].name.startswith(".") and seen["output"].name.endswith(".part.mp4")
    assert not (tmp_path / "jobs" / "job-122" / "final" / "video-v2.mp4").exists()
    assert seen["submit_key"] == "job-122-v2-abc"


# ---------------------------------------------------------------------------
# P5/P7: the executor in the separate process a Worker node really is
# ---------------------------------------------------------------------------


_WORKER_EXECUTOR = r'''
"""Run the assembly route the way a Worker node runs it: task in, artifacts out."""

import json
import sys
from pathlib import Path

from worker import role_executor


class _NodeEngine:
    """The node's own engine implementation; the render happens where the node is."""

    engine_id = "money-printer"
    provider = "money-printer"
    name = "money-printer"

    def render(self, output, **kwargs):
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)

        def box(kind, payload):
            return len(payload).to_bytes(4, "big") + kind + payload

        hdlr = box(b"hdlr", b"\x00" * 8 + b"vide" + b"\x00" * 12 + b"\x00")
        body = (b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"
                + box(b"moov", box(b"trak", box(b"mdia", hdlr))))
        body += box(b"free", bytes(512 - len(body)))
        path.write_bytes(body)
        return path

    def capabilities(self):
        return {"can_render": True}

    def cancel(self, job_id=None, *, submit_key=None):
        return True


role_executor.providers = type("_P", (), {"video_engine": staticmethod(_NodeEngine)})

json.dump({"artifacts": role_executor.execute_assembly(json.loads(sys.stdin.read()))},
          sys.stdout)
'''


def _run_worker_executor(task: dict, env: dict[str, str]) -> subprocess.CompletedProcess:
    """Execute the assembly route in a separate process, as a node does.

    The process shares nothing with CORE but the environment it registered with, its
    own ``JOB_ROOT`` and the dispatched task: nothing of CORE's state is importable in
    it, so a route that only works because CORE's objects are in memory cannot pass.
    """
    process_env = {**os.environ, **env}
    process_env["PYTHONPATH"] = str(REPO_ROOT)
    process_env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, "-c", _WORKER_EXECUTOR],
                          input=json.dumps(task), capture_output=True, text=True,
                          cwd=str(REPO_ROOT), env=process_env, timeout=300)


_WORKER_READINESS = """
\"\"\"Report this node's effective engine readiness, as a Worker reports it with a claim.\"\"\"

import json

from worker.service import claim_video_engine_state

json.dump(claim_video_engine_state(), sys.stdout)
"""


def _run_worker_readiness(env: dict[str, str]) -> subprocess.CompletedProcess:
    process_env = {**os.environ, **env}
    process_env["PYTHONPATH"] = str(REPO_ROOT)
    process_env["PYTHONIOENCODING"] = "utf-8"
    program = "import sys\n" + _WORKER_READINESS
    return subprocess.run([sys.executable, "-c", program], capture_output=True, text=True,
                          cwd=str(REPO_ROOT), env=process_env, timeout=300)


def test_a_worker_process_reports_an_unreachable_runtime_as_not_ready():
    """Issue #122 P5/P7: the readiness self-test belongs to the node that renders.

    CORE can only refuse to hand the attempt over to a node that reports a ready runtime,
    so the probe has to happen in the Worker process against its own endpoint. A runtime
    that cannot be reached is reported not ready with the pinned reason, and the reported
    engine stays the selected one: there is no silent fallback to Native (§9.12).
    """
    from adapters.providers.video_engines import MoneyPrinterEngine

    completed = _run_worker_readiness({
        "VERTEP_VIDEO_ENGINE": "money-printer",
        MoneyPrinterEngine.env_url: "http://127.0.0.1:1",
        MoneyPrinterEngine.env_token: "worker-token",
    })

    assert completed.returncode == 0, completed.stderr
    state = json.loads(completed.stdout)
    assert state["engine_id"] == "money-printer"
    assert state["ready"] is False
    # The reason is the one the engine reports for a runtime that cannot be reached, not
    # a generic "unavailable": the claim gate and the operator see why.
    assert state["reason"] == "wrapper_unreachable", state
    # The claim gate compares the same non-secret facts, so they travel with the verdict.
    for field in ("bridge_schema_version", "config_revision", "endpoint_reference",
                  "secret_reference"):
        assert field in state, f"{field} is missing from the reported engine state"
    assert state["secret_reference"]["configured"] is True
    assert "worker-token" not in completed.stdout


def _claimed_attempt(assembly_state):
    """A real dispatch and claim, i.e. an attempt a node is allowed to render."""
    store = assembly_state["store"]
    _register_worker(store)
    finalized = _dispatch(assembly_state)
    task = assembly_state["queue"].find(finalized.assembly_task_id)
    _claim()
    return finalized, task


def test_native_ffmpeg_cpu_worker_loss_recovers_the_same_assembly_attempt(
        assembly_state, monkeypatch, tmp_path_factory):
    from adapters.providers.video_engines import NativeVertepEngine
    from core.api.job_helpers import recovery
    from core.engine_config import engine_snapshot_fields

    store, job, queue = (assembly_state["store"], assembly_state["job"], assembly_state["queue"])
    job_dir = store.root / job.job_id
    scene_clip = _real_mp4(job_dir / "video" / "scene-native.mp4", seconds=1.0)
    artifact = register_artifact(job, store.root, scene_clip, "video_scene", workflow="native")
    job.scenes[0].artifact_ids = [artifact.artifact_id]
    assembly_state["materials"] = [scene_clip]
    _wav(job_dir / "audio" / "voice.wav", seconds=1.0)

    engine = NativeVertepEngine()
    engine.render = lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("CORE must not render assembly"))
    _register_worker(store, "cpu-first", "text")
    _register_worker(store, "cpu-second", "text")
    monkeypatch.setattr(recovery, "store", store)
    monkeypatch.setattr(recovery, "task_queue", queue)
    monkeypatch.setattr(tasks_api, "_valid_worker_request", lambda node_name, request: True)

    finalized = _dispatch(assembly_state, engine)
    submit_key = finalized.video_engine_snapshot["submit_key"]
    claim = _claim("cpu-first", video_engine={
        **engine_snapshot_fields(engine), "ready": True, "reason": None,
    })
    task = claim["task"]
    node_root = tmp_path_factory.mktemp("cpu-assembly-worker")
    binary_dir = node_root / "bin"
    binary_dir.mkdir()
    marker = node_root / "ffmpeg-started"
    release = node_root / "ffmpeg-release"
    real_ffmpeg = shutil.which("ffmpeg") or __import__("adapters.ffmpeg", fromlist=["FFmpegAdapter"]).FFmpegAdapter()._executable()
    wrapper = binary_dir / "ffmpeg"
    wrapper.write_text(
        "#!/bin/sh\n"
        ": > \"$FFMPEG_STARTED\"\n"
        "while [ ! -e \"$FFMPEG_RELEASE\" ]; do sleep 0.02; done\n"
        "exec \"$REAL_FFMPEG\" \"$@\"\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    process_env = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT),
        "PYTHONIOENCODING": "utf-8",
        "CORE_ADDRESS": "http://worker-inputs",
        "JOB_ROOT": str(node_root / "jobs"),
        "NODE_NAME": "cpu-first",
        "NODE_API_TOKEN": "worker-token",
        "NODE_CONFIG_PATH": _applied_worker_plan(node_root / "config"),
        "PATH": f"{binary_dir}:{os.environ.get('PATH', '')}",
        "FFMPEG_STARTED": str(marker),
        "FFMPEG_RELEASE": str(release),
        "REAL_FFMPEG": real_ffmpeg,
    }
    program = (
        "import json, sys; from worker.role_executor import execute_role_task; "
        "print(json.dumps(execute_role_task(json.load(sys.stdin))))"
    )
    with _core_input_server([]) as base:
        process_env["CORE_ADDRESS"] = base
        process = subprocess.Popen(
            [sys.executable, "-c", program], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, cwd=str(REPO_ROOT), env=process_env,
            start_new_session=True,
        )
        process.stdin.write(json.dumps(task))
        process.stdin.close()
        process.stdin = None
        deadline = time.monotonic() + 30
        while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        if not marker.is_file():
            stdout, stderr = process.communicate(timeout=10)
            pytest.fail(f"CPU Worker exited before FFmpeg (code={process.returncode}): {stderr or stdout}")
        # The whole group: a killed Worker alone leaves its waiting FFmpeg polling forever.
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate(timeout=10)

    recovery._recover_stale_workers(lost_nodes={"cpu-first"})
    assert store.jobs[job.job_id].active_video_version is None
    retry_id = store.jobs[job.job_id].assembly_task_id
    assert retry_id and retry_id != task["task_id"]
    assert queue.find(task["task_id"]) is None
    retry = queue.find(retry_id)
    assert retry["submit_key"] == submit_key

    second = _claim("cpu-second", video_engine={
        **engine_snapshot_fields(NativeVertepEngine()), "ready": True, "reason": None,
    })["task"]
    assert second["task_id"] == retry_id
    assert second["submit_key"] == submit_key
    retry_root = tmp_path_factory.mktemp("cpu-assembly-worker-retry")
    successful_env = {**process_env, "NODE_NAME": "cpu-second", "JOB_ROOT": str(retry_root / "jobs"),
                      "PATH": os.environ.get("PATH", ""),
                      "NODE_CONFIG_PATH": _applied_worker_plan(retry_root / "config")}
    served: list[str] = []
    with _core_input_server(served) as base:
        successful_env["CORE_ADDRESS"] = base
        completed = subprocess.run(
            [sys.executable, "-c", program], input=json.dumps(second), capture_output=True,
            text=True, cwd=str(REPO_ROOT), env=successful_env, timeout=120,
        )
    assert completed.returncode == 0, completed.stderr
    artifacts = json.loads(completed.stdout)
    accepted = tasks_api.task_result(TaskResult(
        job_id=job.job_id, task_id=retry_id, node_name="cpu-second", success=True,
        artifacts=artifacts,
    ), _Request())
    assert accepted.status == JobStatus.VIDEO_PENDING_APPROVAL
    assert accepted.active_video_version == 1
    assert accepted.video_versions[0].sha256 == hashlib.sha256(
        base64.b64decode(artifacts[0]["data_base64"])).hexdigest()
    output_path = store.root / job.job_id / accepted.video_versions[0].path
    assert output_path.is_file()
    assert served, "the CPU Worker must fetch approved inputs through the CORE route"

    reference_path = node_root / "native-reference.mp4"
    NativeVertepEngine().render(
        reference_path,
        clips=[scene_clip],
        durations=[float(value) for value in second["durations"]],
        audio=job_dir / "audio" / "voice.wav",
        subtitles=job_dir / second["subtitles"] if second.get("subtitles") else None,
        aspect_ratio=second["aspect_ratio"],
        preset=second["preset"],
        watermark=job_dir / second["watermark"] if second.get("watermark") else None,
        task_type=second["task_type"],
        script=second["script"],
        submit_key=second["submit_key"],
    )

    def decoded_stream(path: Path, stream: str) -> bytes:
        command = [real_ffmpeg, "-v", "error", "-i", str(path), "-map", f"0:{stream}"]
        if stream == "v:0":
            command.extend(["-vf", "scale=32:32,fps=2", "-frames:v", "2", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
        else:
            command.extend(["-ac", "1", "-ar", "16000", "-f", "s16le", "-"])
        return subprocess.run(command, capture_output=True, check=True, timeout=30).stdout

    assert decoded_stream(output_path, "v:0") == decoded_stream(reference_path, "v:0")
    # AAC is lossy, and its last frames can differ slightly across invocations
    # when FFmpeg terminates the padded audio at the last video frame. Compare
    # decoded duration and waveform, rather than requiring identical PCM bytes.
    actual_pcm = decoded_stream(output_path, "a:0")
    expected_pcm = decoded_stream(reference_path, "a:0")
    actual_samples = [sample for (sample,) in struct.iter_unpack("<h", actual_pcm)]
    expected_samples = [sample for (sample,) in struct.iter_unpack("<h", expected_pcm)]
    # One native AAC frame at the 16 kHz sample rate used by this fixture.
    assert abs(len(actual_samples) - len(expected_samples)) <= 1024
    for start in range(0, min(len(actual_samples), len(expected_samples)), 1600):
        actual_window = actual_samples[start:start + 1600]
        expected_window = expected_samples[start:start + 1600]
        pairs = list(zip(actual_window, expected_window))
        expected_energy = sum(expected ** 2 for _, expected in pairs)
        error_energy = sum((actual - expected) ** 2 for actual, expected in pairs)
        # 20 dB minimum signal-to-error ratio (10% RMS waveform error), with
        # a small absolute noise allowance for an encoder's silent padding.
        assert error_energy <= expected_energy / 100 + len(pairs) * 32 ** 2, (
            f"audio differs at {start / 16000:.2f}s: {error_energy=} {expected_energy=}"
        )


def test_a_separate_worker_process_renders_the_dispatched_attempt(
    assembly_state, monkeypatch, tmp_path_factory
):
    """Issue #122 P5: the executor is proved as the separate process it is in production.

    CORE dispatches and hands the attempt over its own queue route; another process
    pulls the approved bytes over HTTP into its own ``JOB_ROOT``, which shares no
    filesystem with CORE, and returns the verifiable contract of its render.
    """
    finalized, task = _claimed_attempt(assembly_state)
    node_root = tmp_path_factory.mktemp("node-host")
    for name in ("CORE_URL", "CORE_API_URL", "VERTEP_CORE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(tasks_api, "_valid_worker_request", lambda node_name, req: True)

    served: list[str] = []
    with _core_input_server(served) as base:
        completed = _run_worker_executor(task, {
            "CORE_ADDRESS": base,
            "JOB_ROOT": str(node_root / "jobs"),
            "NODE_NAME": "gpu-01",
            "NODE_API_TOKEN": "worker-token",
        })

    assert completed.returncode == 0, completed.stderr
    artifact = json.loads(completed.stdout)["artifacts"][0]
    contract = artifact["contract"]
    snapshot = finalized.video_engine_snapshot
    approved = ([entry["reference"] for entry in snapshot["materials"]]
                + [entry["reference"] for entry in snapshot["inputs"].values() if entry])
    assert sorted(served) == sorted(approved), \
        "every approved input was pulled over HTTP, and nothing else"
    core_job_dir = Path(assembly_state["store"].root) / finalized.job_id
    for reference in approved:
        delivered = node_root / "jobs" / finalized.job_id / reference
        assert _sha256(delivered) == _sha256(core_job_dir / reference), \
            f"{reference} differs from the approved bytes"
    assert contract["sha256"] == hashlib.sha256(
        base64.b64decode(artifact["data_base64"])).hexdigest()
    assert contract["video_version"] == 1
    assert contract["engine_id"] == "money-printer"
    assert contract["engine_snapshot"]["submit_key"] == task["submit_key"]
    # The render stayed on the node: CORE promotes the bytes itself, from the contract.
    assert not (node_root / "jobs" / finalized.job_id / "final" / "video-v1.mp4").exists()


_WORKER_MPT_EXECUTOR = r'''
"""Run the assembly route on the *real* MoneyPrinterEngine, as a node does.

Only the upstream HTTP transport is stubbed (the node's own pinned runtime is a
service the test cannot host); every other byte of the route is the engine's own
code: task-local voice probe, material upload, approved-voice staging, submit,
poll and verified import.
"""

import hashlib
import json
import os
import sys
from pathlib import Path

import httpx

from adapters.providers import MoneyPrinterEngine
from adapters.providers.base import BRIDGE_SCHEMA_VERSION
from adapters.providers.video_engines import MONEY_PRINTER_CONTRACT
from publishers.transport import FakeTransport
from worker import role_executor


def _staged_voice(digest):
    """The wrapper's content-addressed answer to the approved-voice staging call.

    The digest is the one of the approved voice CORE holds; delivery is
    byte-identical, so the node's own bytes carry the same digest.
    """
    return httpx.Response(200, json={
        "status": 200, "message": "success",
        "data": {"voice": f"vertep-voice:{digest}.wav", "sha256": digest},
    })


task = json.loads(sys.stdin.read())
digest = os.environ["MPT_VOICE_DIGEST"]
result = Path(os.environ["MPT_RESULT_PATH"]).read_bytes()

runtime_body = {
    "service": "vertep-moneyprinter",
    "upstream_commit": MONEY_PRINTER_CONTRACT.upstream_reference.split("@")[1],
    "bridge_schema_version": BRIDGE_SCHEMA_VERSION,
    "capabilities": {"task_local_voice": True, "reason": None},
}

engine = MoneyPrinterEngine(transport=FakeTransport([
    httpx.Response(200, json=runtime_body),
    httpx.Response(200, json={"status": 200, "data": {"file": "uploaded-scene.mp4"}}),
    _staged_voice(digest),
    httpx.Response(200, json={"status": 200, "data": {"task_id": "mpt-1"}}),
    httpx.Response(200, json={"data": {"state": 1,
                                      "videos": ["tasks/mpt-1/final-1.mp4"]}}),
    httpx.Response(200, content=result),
]))

role_executor.providers = type("_P", (), {"video_engine": staticmethod(lambda: engine)})

json.dump({"artifacts": role_executor.execute_assembly(task)}, sys.stdout)
'''


def test_a_separate_worker_process_renders_through_the_real_moneyprinter_engine(
    assembly_state, monkeypatch, tmp_path_factory,
):
    """Issue #125: the separate Worker process runs the *real* MoneyPrinterEngine.

    The route tests already prove the separate process with a node stand-in engine,
    and the bridge tests prove the real engine in-process: neither proves the two
    together. Here CORE dispatches an attempt whose snapshot names the real
    ``MoneyPrinterEngine``, another process pulls the approved inputs over HTTP into
    its own root, and *that* process renders through the engine's own code against
    the pinned contract, returning the verifiable contract of its render. The
    approved inputs are genuine media, because the engine's pre-cut and post-step
    are real FFmpeg stages the route must survive.
    """
    from adapters.providers import MoneyPrinterEngine
    from core.engine_config import engine_snapshot_fields

    state = assembly_state
    store = state["store"]
    job_dir = Path(store.root) / state["job"].job_id

    # Replace the fixture's signature-only clip and add the approved voice: the real
    # engine's FFmpeg stages need media that actually decodes.
    _real_mp4(state["materials"][0], seconds=3.0)
    _wav(job_dir / "audio" / "voice.wav", seconds=3.0)

    monkeypatch.setenv("VERTEP_VIDEO_ENGINE", "money-printer")
    monkeypatch.setenv(MoneyPrinterEngine.env_url, "http://127.0.0.1:8199")
    monkeypatch.setenv(MoneyPrinterEngine.env_token, "worker-token")
    monkeypatch.setattr(tasks_api, "_valid_worker_request", lambda node_name, req: True)

    engine = MoneyPrinterEngine()
    _register_worker(store)
    finalized = _dispatch(state, engine)
    task = state["queue"].find(finalized.assembly_task_id)
    _claim(video_engine={**engine_snapshot_fields(engine), "ready": True, "reason": None})

    result = tmp_path_factory.mktemp("mpt") / "result.mp4"
    _real_mp4(result, seconds=3.0)
    node_root = tmp_path_factory.mktemp("node-host")
    for name in ("CORE_URL", "CORE_API_URL", "VERTEP_CORE_URL"):
        monkeypatch.delenv(name, raising=False)
    voice_digest = hashlib.sha256((job_dir / "audio" / "voice.wav").read_bytes()).hexdigest()

    served: list[str] = []
    with _core_input_server(served) as base:
        completed = subprocess.run(
            [sys.executable, "-c", _WORKER_MPT_EXECUTOR],
            input=json.dumps(task), capture_output=True, text=True, cwd=str(REPO_ROOT),
            env={**os.environ,
                 "PYTHONPATH": str(REPO_ROOT), "PYTHONIOENCODING": "utf-8",
                 "CORE_ADDRESS": base, "JOB_ROOT": str(node_root / "jobs"),
                 "NODE_NAME": "gpu-01", "NODE_API_TOKEN": "worker-token",
                 "MPT_RESULT_PATH": str(result), "MPT_VOICE_DIGEST": voice_digest},
            timeout=300,
        )

    assert completed.returncode == 0, completed.stderr
    artifact = json.loads(completed.stdout)["artifacts"][0]
    contract = artifact["contract"]
    # The engine that rendered is the pinned one, and its contract is verifiable.
    assert contract["engine_id"] == "money-printer"
    assert contract["sha256"] == hashlib.sha256(
        base64.b64decode(artifact["data_base64"])).hexdigest()
    assert contract["video_version"] == 1
    assert contract["engine_snapshot"]["submit_key"] == task["submit_key"]
    # Every approved input reached the node, and nothing else was fetched.
    approved = ([entry["reference"] for entry in finalized.video_engine_snapshot["materials"]]
                + [entry["reference"] for entry in finalized.video_engine_snapshot["inputs"].values()
                   if entry])
    assert sorted(served) == sorted(approved)
    # The render stayed on the node: CORE promotes the bytes from the contract.
    assert not (node_root / "jobs" / finalized.job_id / "final" / "video-v1.mp4").exists()


def test_a_separate_worker_process_refuses_an_attempt_whose_engine_drifted(
    assembly_state, monkeypatch, tmp_path_factory
):
    """Issue #122 P7: drift is refused by the node itself, before it pulls anything.

    The refusal is the node's own decision from its own configuration, so it has to
    happen in the process that renders; an in-process call could be refused by CORE.
    """
    finalized, task = _claimed_attempt(assembly_state)
    node_root = tmp_path_factory.mktemp("node-host")
    for name in ("CORE_URL", "CORE_API_URL", "VERTEP_CORE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(tasks_api, "_valid_worker_request", lambda node_name, req: True)
    task["engine_snapshot"] = {**task["engine_snapshot"], "config_revision": "drifted"}

    served: list[str] = []
    with _core_input_server(served) as base:
        completed = _run_worker_executor(task, {
            "CORE_ADDRESS": base,
            "JOB_ROOT": str(node_root / "jobs"),
            "NODE_NAME": "gpu-01",
            "NODE_API_TOKEN": "worker-token",
        })

    assert completed.returncode != 0
    assert "engine_snapshot_mismatch" in completed.stderr
    assert "config_revision" in completed.stderr
    assert served == [], "a refused attempt must not pull a single approved input"
    assert not (node_root / "jobs" / finalized.job_id / "final").exists()


def test_an_expired_lease_is_reassigned_and_the_late_owner_is_fenced(assembly_state):
    """#395 M3: after lease expiry the attempt moves to another node with the same
    submit key; the previous owner can neither renew nor import a late result."""
    store, job = assembly_state["store"], assembly_state["job"]
    queue = assembly_state["queue"]
    _register_worker(store, "gpu-01")
    _register_worker(store, "gpu-02")
    task_id = _dispatch(assembly_state).assembly_task_id
    first = _claim("gpu-01")["task"]

    assert [item["task_id"] for item in queue.requeue_expired(now=time.time() + 3600)] == [task_id]
    second = _claim("gpu-02")["task"]
    assert second["task_id"] == task_id
    assert second["submit_key"] == first["submit_key"], "reassignment must not resubmit upstream"
    assert store.workers["gpu-01"]["current_task"] is None

    with pytest.raises(HTTPException) as late_renew:
        tasks_api.renew_task(TaskRenew(node_name="gpu-01", task_id=task_id), _Request())
    assert late_renew.value.status_code == 409
    data = _mp4(assembly_state["tmp_path"] / "render.mp4").read_bytes()
    with pytest.raises(HTTPException) as late_result:
        tasks_api.task_result(_result(job.job_id, task_id, data, node="gpu-01"), _Request())
    assert late_result.value.status_code == 409
    assert store.jobs[job.job_id].active_video_version is None

    accepted = tasks_api.task_result(_result(job.job_id, task_id, data, node="gpu-02"), _Request())
    assert accepted.active_video_version == 1
    with pytest.raises(HTTPException) as duplicate:
        tasks_api.task_result(_result(job.job_id, task_id, data, node="gpu-02"), _Request())
    assert duplicate.value.status_code == 409
    assert len(store.jobs[job.job_id].video_versions) == 1


def test_renew_requires_the_owning_worker(assembly_state):
    store, job = assembly_state["store"], assembly_state["job"]
    _register_worker(store)
    task_id = _dispatch(assembly_state).assembly_task_id
    _claim()

    with pytest.raises(HTTPException) as refusal:
        tasks_api.renew_task(TaskRenew(node_name="gpu-02", task_id=task_id), _Request())
    assert refusal.value.status_code == 409

    assert tasks_api.renew_task(TaskRenew(node_name="gpu-01", task_id=task_id), _Request())["renewed"]


def test_image_storyboard_scene_lease_is_renewable(assembly_state):
    """A 409 here made the worker cancel every storyboard image right after the claim."""
    store, job = assembly_state["store"], assembly_state["job"]
    worker = _register_worker(store)
    job.image_storyboard_task_ids["sb-task-1"] = "sb-1-1"
    worker.update(current_task="sb-task-1", current_job=job.job_id)
    queue = assembly_state["queue"]
    queue.enqueue({"task_id": "sb-task-1", "job_id": job.job_id, "kind": "image_storyboard"})
    queue.claim(node_name="gpu-01")

    assert tasks_api.renew_task(TaskRenew(node_name="gpu-01", task_id="sb-task-1"), _Request()) == {"renewed": True}
    with pytest.raises(HTTPException) as refusal:
        tasks_api.renew_task(TaskRenew(node_name="gpu-02", task_id="sb-task-1"), _Request())
    assert refusal.value.status_code == 409


# ---------------------------------------------------------------------------
# P5/P7: CORE hands the attempt only to a node that can prove it runs the exact
# configuration the attempt was dispatched with
# ---------------------------------------------------------------------------


def test_a_node_that_reports_a_drifted_configuration_is_not_handed_the_attempt(assembly_state):
    """The claim is refused before any node spends an upstream render (Issue #122 P5)."""
    store, job = assembly_state["store"], assembly_state["job"]
    _register_worker(store)
    finalized = _dispatch(assembly_state)
    snapshot = finalized.video_engine_snapshot
    drifted = _worker_engine_state()
    drifted["config_revision"] = "0" * 16

    assert _claim(video_engine=drifted)["task"] is None
    assert any("config_revision_mismatch" in event for event in store.jobs[job.job_id].events), \
        "the operator must see why the attempt is not running"
    assert assembly_state["queue"].find(finalized.assembly_task_id) is not None, \
        "the attempt stays queued instead of being handed to a mismatched node"


def test_a_node_whose_runtime_is_not_ready_is_not_handed_the_attempt(assembly_state):
    store = assembly_state["store"]
    _register_worker(store)
    finalized = _dispatch(assembly_state)

    assert _claim(video_engine=_worker_engine_state(ready=False,
                                                   reason="runtime_not_ready"))["task"] is None
    assert assembly_state["queue"].find(finalized.assembly_task_id) is not None


def test_a_node_that_reports_no_engine_state_is_not_handed_the_attempt(assembly_state):
    _register_worker(assembly_state["store"])
    finalized = _dispatch(assembly_state)

    assert _claim(video_engine={})["task"] is None
    assert assembly_state["queue"].find(finalized.assembly_task_id) is not None


def test_a_matching_node_is_handed_the_attempt(assembly_state):
    _register_worker(assembly_state["store"])
    _dispatch(assembly_state)

    assert _claim()["task"]["task"] == "assembly"


@pytest.mark.parametrize("field", [
    "endpoint_reference", "secret_reference", "engine_id", "bridge_schema_version",
])
def test_a_node_that_reports_a_drifted_external_reference_is_not_handed_the_attempt(
    assembly_state, field,
):
    """A repointed endpoint, another pinned upstream or another bridge keeps the task queued.

    Comparing only the engine name would hand a node with a different runtime — or one
    pointed at another endpoint with the same name — an attempt decided against this exact
    configuration (Issue #122 P5/P7).
    """
    store, job = assembly_state["store"], assembly_state["job"]
    _register_worker(store)
    finalized = _dispatch(assembly_state)
    snapshot = finalized.video_engine_snapshot
    assert snapshot.get(field) not in (None, ""), f"{field} is pinned by this snapshot"
    drifted = _worker_engine_state()
    drifted[field] = "reference-of-another-node"

    assert _claim(video_engine=drifted)["task"] is None
    assert any(f"{field}_mismatch" in event for event in store.jobs[job.job_id].events), \
        f"the operator must see the {field} drift that blocks the attempt"
    assert assembly_state["queue"].find(finalized.assembly_task_id) is not None


def test_a_node_that_does_not_report_a_pinned_reference_is_not_handed_the_attempt(
    assembly_state,
):
    """Reporting only part of the snapshot is not a proof of the whole configuration."""
    store = assembly_state["store"]
    _register_worker(store)
    finalized = _dispatch(assembly_state)
    incomplete = _worker_engine_state()
    incomplete.pop("endpoint_reference", None)

    assert _claim(video_engine=incomplete)["task"] is None
    assert assembly_state["queue"].find(finalized.assembly_task_id) is not None


def test_the_claim_gate_covers_every_pinned_reference():
    """The gate itself, including the pinned upstream the fake engine does not carry.

    A real external engine pins an upstream commit in its contract profile; a node built
    from another tarball reports a different one and must not be handed the attempt.
    """
    from core.api.job_helpers import assembly_worker_mismatch

    snapshot = {
        "engine_id": "money-printer",
        "bridge_schema_version": "v1",
        "config_revision": "471bbd668dbe951c",
        "upstream_reference": "fylypovych/moneyprinter@2e1b3039",
        "endpoint_reference": {"configured": True, "endpoint": "http://runtime:8098",
                               "env": "MONEY_PRINTER_URL"},
        "secret_reference": {"configured": True, "env": "MONEY_PRINTER_TOKEN"},
    }

    assert assembly_worker_mismatch(dict(snapshot, ready=True), snapshot) is None
    for field in ("upstream_reference", "endpoint_reference", "secret_reference",
                  "engine_id", "bridge_schema_version", "config_revision"):
        drifted = dict(snapshot, ready=True)
        drifted[field] = "something-else"
        assert assembly_worker_mismatch(drifted, snapshot) == f"{field}_mismatch"

    # A node that omits a pinned reference cannot prove it runs the same configuration.
    incomplete = dict(snapshot, ready=True)
    incomplete.pop("secret_reference")
    assert assembly_worker_mismatch(incomplete, snapshot) == "engine_state_incomplete"
    # Readiness is still part of the proof: a configured node that is not ready is refused.
    assert assembly_worker_mismatch(
        dict(snapshot, ready=False, reason="runtime_not_ready"), snapshot,
    ) == "engine_not_ready:runtime_not_ready"


# ---------------------------------------------------------------------------
# P7: the snapshot describes the engine it was handed, with references only
# ---------------------------------------------------------------------------


def test_the_snapshot_records_the_dispatched_engine_and_its_revision(assembly_state, monkeypatch):
    monkeypatch.setenv("MONEY_PRINTER_URL", "http://user:secret@runtime:8098/internal")
    monkeypatch.setenv("MONEY_PRINTER_TOKEN", "token-value")

    engine = _ExternalEngine()
    engine._url = "http://user:secret@runtime:8098/internal"
    finalized = _dispatch(assembly_state, engine)

    snapshot = finalized.video_engine_snapshot
    assert snapshot["engine_id"] == "money-printer"
    # The revision describes the engine this attempt was dispatched with, even
    # though the global registry still resolves the Native engine.
    assert snapshot["config_revision"] == job_helpers.engine_config_revision(engine)
    assert snapshot["config_revision"] != job_helpers.engine_config_revision()
    # Only references travel with the task: no endpoint credential, no token.
    assert snapshot["endpoint_reference"] == {
        "env": "MONEY_PRINTER_URL", "endpoint": "http://runtime:8098", "configured": True}
    assert snapshot["secret_reference"] == {
        "env": "MONEY_PRINTER_TOKEN", "configured": True, "source": "env"}
    serialized = json.dumps(snapshot)
    assert "secret" not in serialized.replace("secret_reference", "") \
        and "token-value" not in serialized


def test_a_native_attempt_snapshot_carries_no_external_reference(assembly_state, monkeypatch):
    monkeypatch.setattr("core.pipeline.providers", type("_P", (), {
        "video_engine": staticmethod(lambda: _UnidentifiableEngine()),
    }))

    finalized = _dispatch(assembly_state, _UnidentifiableEngine())

    snapshot = finalized.video_engine_snapshot
    assert snapshot["engine_id"] == "native"
    assert "endpoint_reference" not in snapshot
    assert "secret_reference" not in snapshot


def test_a_switch_during_an_active_attempt_does_not_change_the_dispatched_snapshot(
    assembly_state, monkeypatch
):
    """P8: the effective configuration may change while an attempt is in flight.

    The attempt keeps the engine and the revision it was dispatched with — its snapshot
    is immutable, and a Worker already holding it is not re-routed. The next attempt is
    decided by the configuration that is effective at that moment.
    """
    store = assembly_state["store"]
    job = assembly_state["job"]
    monkeypatch.setenv("MONEY_PRINTER_URL", "http://runtime:8098")
    monkeypatch.setenv("MONEY_PRINTER_TOKEN", "token")

    first_engine = _ExternalEngine()
    first_engine._url = "http://runtime:8098"
    dispatched = _dispatch(assembly_state, first_engine)
    first_revision = dispatched.video_engine_snapshot["config_revision"]
    assert first_revision
    _register_worker(store)
    claim = _claim(video_engine=_worker_engine_state(first_engine))["task"]
    assert claim["task_id"]
    in_flight = assembly_state["queue"].find(claim["task_id"])
    assert in_flight["engine_snapshot"]["engine_id"] == "money-printer"
    assert in_flight["engine_snapshot"]["config_revision"] == first_revision

    # The operator applies a different configuration in Settings while the attempt runs.
    monkeypatch.setenv("MONEY_PRINTER_URL", "http://other-runtime:8098")
    second_engine = _ExternalEngine()
    second_engine._url = "http://other-runtime:8098"

    assert assembly_state["queue"].find(claim["task_id"])["engine_snapshot"] == \
        in_flight["engine_snapshot"], \
        "an attempt that was already dispatched keeps the snapshot it was given"

    job.status = JobStatus.VIDEO_REVISION_REQUESTED
    later = _dispatch(assembly_state, second_engine)
    assert later.video_engine_snapshot["engine_id"] == "money-printer"
    assert later.video_engine_snapshot["config_revision"] != first_revision, \
        "a new attempt is decided by the configuration that is effective now"
    assert job.assembly_task_id != claim["task_id"]


# ---------------------------------------------------------------------------
# P9: the external engine passes through the same approval gates and history
# ---------------------------------------------------------------------------


class _RecordingPublisher:
    """A Publisher stand-in: the route may reach it only through a queued task."""

    def __init__(self) -> None:
        self.published: list[Path] = []
        self.channels = ["youtube"]

    def available_channels(self) -> list[str]:
        return list(self.channels)

    def configured(self, channel: str) -> bool:
        return True

    def publish(self, channel: str, output: Path, metadata: dict | None = None, **kwargs):
        self.published.append(Path(output))
        return {"status": "PUBLISHED", "channel": channel}

    def cancel(self, *args, **kwargs) -> bool:  # pragma: no cover - not used here
        return True


def _publish_route(assembly_state, monkeypatch):
    """Point the publish route at the isolated store, queue and publisher of this test."""
    from core.api import jobs as jobs_api

    publisher = _RecordingPublisher()
    monkeypatch.setattr(jobs_api, "store", assembly_state["store"])
    monkeypatch.setattr(jobs_api, "task_queue", assembly_state["queue"])
    monkeypatch.setattr(jobs_api, "providers", type("_P", (), {
        "publisher": staticmethod(lambda: publisher),
    }))
    monkeypatch.setattr(job_helpers.publish, "task_queue", assembly_state["queue"])
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    return jobs_api.publish_job, publisher


def _queued_tasks(queue) -> list[dict]:
    """Every task the isolated local queue currently holds, ready or in flight."""
    return [row[2] for row in queue._local] + [entry[1] for entry in queue._inflight.values()]


def _publish_tasks(assembly_state, job) -> list[dict]:
    return [task for task in _queued_tasks(assembly_state["queue"])
            if task.get("task_type") == "publish" and task.get("job_id") == job.job_id]


def _publish_contract(assembly_state, job) -> dict:
    """The delivery contract of the publish task the route queued for this Job."""
    tasks = _publish_tasks(assembly_state, job)
    assert len(tasks) == 1, f"expected one publish task for {job.job_id}, got {len(tasks)}"
    return tasks[0]["delivery_contract"]


def _render_v(assembly_state, job, data: bytes, node: str = "gpu-01") -> Job:
    """Claim and accept the Job's current external render."""
    store = assembly_state["store"]
    _register_worker(store, node)
    current = job.assembly_task_id
    claimed = _claim(node)["task"]
    assert claimed is not None, "the dispatched assembly attempt was not claimable"
    assert claimed["task_id"] == current, \
        f"CORE offered attempt {claimed['task_id']} instead of the current {current}"
    return tasks_api.task_result(
        _result(job.job_id, current, data,
                version=job.assembly_task_ids[current], node=node),
        _Request())


def test_an_external_render_cannot_be_published_before_approval(assembly_state, monkeypatch):
    """P9: the external engine does not own publication and cannot skip approval.

    A Worker may return a finished render, but the imported version stops at
    ``VIDEO_PENDING_APPROVAL``; publishing is refused until a reviewer accepted that
    exact version.
    """
    from core.pipeline import approve_video

    store, job = assembly_state["store"], assembly_state["job"]
    publish_job, _publisher = _publish_route(assembly_state, monkeypatch)
    accepted = _render_v(assembly_state, _dispatch(assembly_state),
                         _mp4(assembly_state["tmp_path"] / "v1.mp4").read_bytes())

    assert accepted.status == JobStatus.VIDEO_PENDING_APPROVAL
    with pytest.raises(HTTPException) as refusal:
        publish_job(job.job_id)
    assert refusal.value.status_code == 409
    assert _publish_tasks(assembly_state, job) == [], \
        "an unapproved external render was handed to the Publisher"

    approve_video(store, store.jobs[job.job_id], "reviewer")
    publish_job(job.job_id)
    delivery = _publish_contract(assembly_state, store.jobs[job.job_id])
    assert delivery["version"] == 1
    assert delivery["sha256"] == accepted.video_versions[0].sha256


def test_only_the_current_approved_artifact_is_publishable(assembly_state, monkeypatch):
    """P9: an approval covers one version; a newer render invalidates it.

    While the newer version waits for approval nothing is handed to the Publisher, and
    the delivery contract that finally leaves CORE pins the approved version — never
    the earlier one that the previous approval covered.
    """
    from core.pipeline import approve_video, request_video_revision

    store, job = assembly_state["store"], assembly_state["job"]
    publish_job, _publisher = _publish_route(assembly_state, monkeypatch)
    first = _render_v(assembly_state, _dispatch(assembly_state),
                      _mp4(assembly_state["tmp_path"] / "v1.mp4", 600).read_bytes())
    v1_hash = first.video_versions[0].sha256
    request_video_revision(store, first, "regenerate", "reviewer")
    second = _render_v(assembly_state, _dispatch(assembly_state),
                       _mp4(assembly_state["tmp_path"] / "v2.mp4", 700).read_bytes())
    v2_hash = second.video_versions[1].sha256

    assert second.status == JobStatus.VIDEO_PENDING_APPROVAL
    with pytest.raises(HTTPException) as refusal:
        publish_job(job.job_id)
    assert refusal.value.status_code == 409
    assert "approval" in refusal.value.detail
    assert _publish_tasks(assembly_state, job) == [], \
        "the superseded version was handed to the Publisher while v2 waits for approval"

    approve_video(store, second, "reviewer")
    publish_job(job.job_id)
    delivery = _publish_contract(assembly_state, store.jobs[job.job_id])
    assert delivery["version"] == 2
    assert delivery["sha256"] == v2_hash
    assert delivery["sha256"] != v1_hash


def test_two_revision_loops_keep_every_accepted_version_immutable(assembly_state, monkeypatch):
    """P9: two revision loops keep the accepted renders and their history intact."""
    from core.pipeline import approve_video, request_video_revision

    store, job = assembly_state["store"], assembly_state["job"]
    first = _render_v(assembly_state, _dispatch(assembly_state),
                      _mp4(assembly_state["tmp_path"] / "v1.mp4", 600).read_bytes())
    assert first.status == JobStatus.VIDEO_PENDING_APPROVAL
    v1 = first.video_versions[0]
    v1_bytes = (store.root / job.job_id / v1.path).read_bytes()

    request_video_revision(store, first, "regenerate", "reviewer")
    second = _render_v(assembly_state, _dispatch(assembly_state),
                       _mp4(assembly_state["tmp_path"] / "v2.mp4", 700).read_bytes())

    request_video_revision(store, second, "regenerate", "reviewer")
    third = _render_v(assembly_state, _dispatch(assembly_state),
                      _mp4(assembly_state["tmp_path"] / "v3.mp4", 800).read_bytes())

    # Every accepted render is still on disk with its own hash, and none of them was
    # accepted without a reviewer: only the last one carries the approval.
    assert [v.version for v in third.video_versions] == [1, 2, 3]
    assert third.video_versions[0].sha256 == hashlib.sha256(v1_bytes).hexdigest()
    assert (store.root / job.job_id / v1.path).read_bytes() == v1_bytes
    assert [v.approved for v in third.video_versions] == [False, False, False]
    assert third.active_video_version == 3

    approve_video(store, third, "reviewer")
    final = store.jobs[job.job_id]
    assert final.active_video_version == 3
    assert final.status == JobStatus.READY
    assert (store.root / job.job_id / v1.path).read_bytes() == v1_bytes
    assert final.video_versions[0].approved is False, \
        "an old version must not inherit the approval given to the current one"


def test_a_stale_or_duplicate_approval_cannot_accept_a_superseded_version(
    assembly_state, monkeypatch
):
    """P9: a late approval targets the version that was reviewed, not the current one."""
    from core.pipeline import approve_video, request_video_revision

    store, job = assembly_state["store"], assembly_state["job"]
    first = _render_v(assembly_state, _dispatch(assembly_state),
                      _mp4(assembly_state["tmp_path"] / "v1.mp4", 600).read_bytes())
    v1_hash = first.video_versions[0].sha256
    request_video_revision(store, first, "regenerate", "reviewer")
    second = _render_v(assembly_state, _dispatch(assembly_state),
                       _mp4(assembly_state["tmp_path"] / "v2.mp4", 700).read_bytes())

    # The reviewer still looks at the v1 they were sent.
    with pytest.raises(ValueError, match="Stale video approval"):
        approve_video(store, second, "reviewer", expected_version=1)
    with pytest.raises(ValueError, match="Stale video approval"):
        approve_video(store, second, "reviewer", expected_sha256=v1_hash)
    assert second.active_video_version == 2
    assert not any(v.approved for v in second.video_versions)

    approve_video(store, second, "reviewer", expected_version=2,
                  expected_sha256=second.video_versions[1].sha256)
    # A duplicate approval after READY is refused instead of approving again.
    with pytest.raises(ValueError, match="Cannot approve video"):
        approve_video(store, store.jobs[job.job_id], "reviewer")


def test_a_late_result_of_a_superseded_attempt_cannot_overwrite_the_accepted_version(
    assembly_state, monkeypatch
):
    """P9: a straggling Worker result never replaces what was already accepted."""
    store, job = assembly_state["store"], assembly_state["job"]
    first = _dispatch(assembly_state)
    stale_task_id = first.assembly_task_id
    stale_key = first.video_engine_snapshot["submit_key"]

    # An approved input changes, so the next attempt is a different render: a new
    # version, a new submit key, and the previous attempt is no longer the current one.
    job.status = JobStatus.VIDEO_REVISION_REQUESTED
    job.script = dict(job.script, scenes=[
        {"prompt": "Shot", "text": "Approved but changed line", "duration": 3},
    ])
    second = _dispatch(assembly_state)
    assert second.assembly_task_id != stale_task_id
    assert second.video_engine_snapshot["submit_key"] != stale_key, \
        "a changed approved input must produce a new attempt key"

    accepted = _render_v(assembly_state, second,
                         _mp4(assembly_state["tmp_path"] / "v2.mp4", 700).read_bytes())
    assert accepted.active_video_version == 1
    accepted_bytes = (store.root / job.job_id / accepted.video_versions[0].path).read_bytes()

    with pytest.raises(HTTPException) as refusal:
        tasks_api.task_result(
            _result(job.job_id, stale_task_id,
                    _mp4(assembly_state["tmp_path"] / "late.mp4", 600).read_bytes(),
                    version=1), _Request())
    assert refusal.value.status_code == 409

    final = store.jobs[job.job_id]
    assert final.active_video_version == 1
    assert len(final.video_versions) == 1
    assert (store.root / job.job_id / final.video_versions[0].path).read_bytes() \
        == accepted_bytes, "a late result replaced the accepted artifact"


def test_a_superseded_attempt_is_not_offered_to_a_worker(assembly_state):
    """P5/P9: a node never spends an upstream render on an attempt that was replaced.

    The superseded task is still mapped to a version, so only the current attempt may
    be leased; the old one is dropped from the queue instead of being executed and
    refused later.
    """
    store, job = assembly_state["store"], assembly_state["job"]
    _register_worker(store)
    first = _dispatch(assembly_state)
    stale_task_id = first.assembly_task_id

    job.status = JobStatus.VIDEO_REVISION_REQUESTED
    job.script = dict(job.script, scenes=[
        {"prompt": "Shot", "text": "Approved but changed line", "duration": 3},
    ])
    second = _dispatch(assembly_state)
    current_task_id = second.assembly_task_id
    assert stale_task_id in second.assembly_task_ids, "the superseded attempt is still mapped"

    claimed = _claim()["task"]

    assert claimed is not None and claimed["task_id"] == current_task_id
    assert assembly_state["queue"].find(stale_task_id) is None, \
        "the superseded attempt stayed claimable after the revision"

# ---------------------------------------------------------------------------
# P6 §5: what is known about the compute of a cancelled attempt
# ---------------------------------------------------------------------------


class _RefusesAbortEngine(_ExternalEngine):
    """A runtime whose abort is refused while the upstream task is busy (§9.8)."""

    def __init__(self, runtime_state: str = "running") -> None:
        super().__init__()
        self.runtime_state = runtime_state
        self.cancelled_with: list[str] = []

    def cancel(self, job_id=None, *, submit_key=None) -> bool:
        self.cancelled_with.append(submit_key or "")
        return False

    def release_state(self, submit_key: str | None = None) -> str:
        from adapters.providers.base import RELEASE_RELEASED, RELEASE_UNCONFIRMED

        return RELEASE_RELEASED if self.runtime_state == "absent" else RELEASE_UNCONFIRMED


@contextmanager
def _effective_engine(engine):
    """Install ``engine`` as the effective engine, leaving no stale registry behind.

    ``adapters.providers.providers`` is a lazy proxy, so patching the attribute through
    it and then undoing the patch would write a bound method of whichever registry
    existed at that moment onto the proxy — pinning every later caller, in this process,
    to an engine built from an unrelated environment. The real registry object is
    therefore patched directly and the instance attribute is removed again afterwards.
    """
    from adapters.providers import get_providers

    registry = get_providers()
    existed = "video_engine" in registry.__dict__
    previous = registry.__dict__.get("video_engine")
    registry.video_engine = lambda: engine
    try:
        yield
    finally:
        if existed:
            registry.video_engine = previous
        else:
            del registry.__dict__["video_engine"]


def _cancel_job(state, engine) -> dict:
    """Cancel the Job with ``engine`` as the effective runtime of the attempt."""
    with _effective_engine(engine):
        job_helpers._job_action(state["job"].job_id, JobStatus.CANCELLED, "JOB CANCELLED")
    return state["store"].jobs[state["job"].job_id].assembly_releases


def test_a_refused_abort_is_recorded_as_an_unconfirmed_release(assembly_state):
    """A logical cancel must not be read as released compute (§5).

    The pinned runtime answers 409 while it is busy, so the attempt is fenced and the
    release stays unconfirmed with its reason instead of being assumed.
"""
    store, job = assembly_state["store"], assembly_state["job"]
    _register_worker(store)
    finalized = _dispatch(assembly_state)
    key = finalized.video_engine_snapshot["submit_key"]
    attempt_id = finalized.assembly_task_id
    engine = _RefusesAbortEngine()

    releases = _cancel_job(assembly_state, engine)

    assert set(releases) == {key}
    record = releases[key]
    assert record["state"] == "unconfirmed"
    assert record["reason"] == "abort_refused_or_still_running"
    assert record["engine_id"] == "money-printer"
    assert record["task_id"] == attempt_id, \
        "the release must be addressable by the attempt it belongs to"
    assert engine.cancelled_with == [key], "the abort must be addressed to the durable key"
    assert any("RELEASE" in event for event in store.jobs[job.job_id].events)


def test_a_runtime_whose_task_is_gone_is_recorded_as_released(assembly_state):
    """Only what the runtime reports may release it (§5, §9.8)."""
    _register_worker(assembly_state["store"])
    _dispatch(assembly_state)
    engine = _RefusesAbortEngine(runtime_state="absent")

    releases = _cancel_job(assembly_state, engine)

    assert [record["state"] for record in releases.values()] == ["released"]
    assert releases[next(iter(releases))]["reason"] == \
        "abort_refused_but_runtime_reports_no_running_task"


def test_an_accepted_abort_is_recorded_as_released(assembly_state):
    _register_worker(assembly_state["store"])
    _dispatch(assembly_state)
    engine = _ExternalEngine()  # confirms the abort

    releases = _cancel_job(assembly_state, engine)

    assert [record["state"] for record in releases.values()] == ["released"]
    assert list(releases.values())[0]["reason"] == "abort_accepted"


def test_an_unreachable_runtime_never_reports_a_release(assembly_state):
    """Silence is not a confirmation: an unreadable engine stays unconfirmed."""
    _register_worker(assembly_state["store"])
    _dispatch(assembly_state)

    class _BrokenEngine(_ExternalEngine):
        def cancel(self, job_id=None, *, submit_key=None) -> bool:
            raise ConnectionError("runtime unreachable")

    releases = _cancel_job(assembly_state, _BrokenEngine())

    assert [record["state"] for record in releases.values()] == ["unconfirmed"]
    assert "cancel_unconfirmed" in list(releases.values())[0]["reason"]


def test_a_lease_is_not_handed_to_another_job_while_the_release_is_unproven(assembly_state):
    """§5: the runtime is not offered another render on the strength of a cancel."""
    store, job = assembly_state["store"], assembly_state["job"]
    _register_worker(store)

    # Another Job holds this very runtime with a release it could not prove.
    other = _job(job_id="job-122-b")
    store.jobs[other.job_id] = other
    engine = _RefusesAbortEngine()
    job_helpers.record_assembly_release(
        other, submit_key="job-122-b-v1-older",
        snapshot={"engine_id": "money-printer", "endpoint_reference": {"endpoint": ""}},
        state="unconfirmed", reason="abort_refused_or_still_running",
        task_id="task-older",
    )

    _dispatch(assembly_state)
    finalized = store.jobs[job.job_id]
    finalized.video_engine_snapshot["job_id"] = job.job_id

    claimed = _claim()

    assert claimed.get("task") is None, \
        "an attempt must not be handed to a runtime with an unconfirmed release"
    assert any("unconfirmed release" in event for event in finalized.events), \
        "the hold must say why the attempt is not leased"
    assert job_helpers.engine_release_hold(finalized.video_engine_snapshot)["job_id"] == other.job_id


def test_a_release_of_another_runtime_does_not_hold_this_one(assembly_state):
    """The hold belongs to one runtime: repointing the engine is not blocked by it."""
    store, job = assembly_state["store"], assembly_state["job"]
    _register_worker(store)
    other = _job(job_id="job-122-b")
    store.jobs[other.job_id] = other
    job_helpers.record_assembly_release(
        other, submit_key="job-122-b-v1-other-endpoint",
        snapshot={"engine_id": "money-printer",
                  "endpoint_reference": {"endpoint": "http://mpt-old:8080"}},
        state="unconfirmed", reason="abort_refused_or_still_running",
        task_id="task-other-endpoint",
    )

    _dispatch(assembly_state)
    finalized = store.jobs[job.job_id]

    assert job_helpers.engine_release_hold(finalized.video_engine_snapshot) is None, \
        "an unproven release of a different endpoint must not block this runtime"


def test_the_hold_is_released_when_the_late_render_proves_the_release(assembly_state):
    """A cancelled attempt that comes back finished is the proof a cancel was not."""
    from adapters.providers.base import RELEASE_UNCONFIRMED

    store, job = assembly_state["store"], assembly_state["job"]
    _register_worker(store)
    finalized = _dispatch(assembly_state)
    task_id = finalized.assembly_task_id
    key = finalized.video_engine_snapshot["submit_key"]
    _cancel_job(assembly_state, _RefusesAbortEngine())
    assert store.jobs[job.job_id].assembly_releases[key]["state"] == RELEASE_UNCONFIRMED

    late = _mp4(assembly_state["tmp_path"] / "late-release.mp4").read_bytes()
    with pytest.raises(HTTPException) as refusal:
        tasks_api.task_result(_result(job.job_id, task_id, late), _Request())

    assert refusal.value.status_code == 409, "a late artifact of a cancelled attempt is refused"
    assert store.jobs[job.job_id].assembly_releases[key]["state"] == "released"
    assert job_helpers.engine_release_hold(job.video_engine_snapshot) is None
