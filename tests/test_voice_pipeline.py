"""Integration coverage for Issue i.0.0.0.6 — TTS pipeline on the Voice Worker.

Verifies that:

1. The character voice configuration (provider / voice / language / model /
   speed) flows into the dispatched voice task delivered to the Voice Worker.
2. The Voice Worker ``execute_role_task`` produces a real audio artifact that
   carries a verifiable ``audio_contract`` (provider / voice / sha256 ...).
3. CORE persists and validates that contract as a sidecar artifact, rejecting a
   tampered payload (sha256 mismatch).

The Text/Storyboard → Voice Worker → audio → downstream video-pipeline chain is
exercised end-to-end by ``tests/test_features.py``; this module focuses on the
voice contract seam added for this issue.
"""

import hashlib
import json
import math
import struct
import time
import os
import base64
import io
import wave
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from adapters.ffmpeg import FFmpegAdapter
from tests import media_harness

from core.app import app
from core.telegram.handlers import store
from core.dispatcher import available_worker
from core.models import (Job, JobStatus, StageName, StageStatus, StoryboardScene,
                         StoryboardVersion, utc_now)
from core.script_agent import ScriptAgent
from core.storyboard import StoryboardService

from worker import role_executor
from core.api.job_helpers import _persist_tts_contract, _tts_task_for
from core.orchestration import initialize_plan
from tests.character_files import complete_character


# Worker-facing machine routes authenticate the worker token themselves and
# deny by default when no token is configured (since 0.0.2.51).
_WORKER_TOKEN = "voice-pipeline-worker-token"


@pytest.fixture(autouse=True)
def _worker_token(monkeypatch):
    monkeypatch.setenv("NODE_API_TOKEN", _WORKER_TOKEN)


def _worker_headers():
    return {"x-vertep-token": _WORKER_TOKEN}


def _complete_script_task(client, job_id, node_name="text-worker"):
    """Simulate a Text Worker claiming, executing, and submitting a script task."""
    _heartbeat(client, node_name, vram_mb=0, capabilities=["text_generation"],
               supported_tasks=["script", "storyboard"])
    task = None
    for _ in range(100):
        resp = client.post("/api/tasks/claim", json={"node_name": node_name, "vram_mb": 0})
        task = resp.json().get("task")
        if task and task.get("task") == "script" and task.get("job_id") == job_id:
            break
        time.sleep(0.01)
    assert task and task.get("task") == "script"
    [artifact] = media_harness.execute_fixture_task("text", task)
    response = client.post("/api/tasks/result", json={
        "job_id": job_id, "task_id": task["task_id"], "node_name": node_name,
        "success": True, "artifacts": [artifact]})
    assert response.status_code == 200


def _write_character(root: Path, character_id: str) -> Path:
    directory = root / character_id
    directory.mkdir(parents=True, exist_ok=True)
    complete_character(directory)
    (directory / "character.json").write_text(
        json.dumps({"id": character_id, "name": "Voice Char", "language": "uk"}), encoding="utf-8")
    (directory / "voice.json").write_text(json.dumps({
        "provider": "mock", "voice": "uk", "language": "uk",
        "model": "uk_male", "speed": 160}), encoding="utf-8")
    (directory / "system_prompt.txt").write_text("Ти ведучий.", encoding="utf-8")
    return directory


def _new_job_with_voiceover(character_id: str):
    job = store.create(topic="привіт світе", character_id=character_id, priority=1)
    job.script = {"title": "Привіт", "scenes": [
        {"prompt": "кадр", "voiceover": "озвучка одна", "duration": 1}]}
    initialize_plan(job)
    store.save_worker({"node_name": "voice-worker",
                       "capabilities": ["speech_synthesis"], "status": "ONLINE",
                       "last_seen": "2026-01-01T00:00:00+00:00"})
    return job, store.jobs[job.job_id].scenes[0]


class _Response:
    headers = {"content-type": "application/json"}
    content = b""

    def __init__(self, value):
        self.value = value

    def raise_for_status(self):
        return None

    def json(self):
        return self.value


def test_character_voice_config_reaches_voice_task(monkeypatch, tmp_path):
    monkeypatch.setenv("CHARACTERS_ROOT", str(tmp_path))
    character_id = "voicechar"
    _write_character(tmp_path, character_id)
    job, scene = _new_job_with_voiceover(character_id)
    task = _tts_task_for(job, scene)
    assert task["task"] == "voice"
    assert task["character_id"] == character_id
    assert task["provider"] == "mock"
    assert task["voice"] == "uk"
    assert task["language"] == "uk"
    assert task["model"] == "uk_male"
    assert task["speed"] == 160
    assert task["topic"] == "озвучка одна"


def test_worker_audio_contract_is_validated_and_persisted_by_core(
        monkeypatch, tmp_path):
    monkeypatch.setenv("CHARACTERS_ROOT", str(tmp_path))
    character_id = "voicechar"
    _write_character(tmp_path, character_id)
    job, scene = _new_job_with_voiceover(character_id)
    task = _tts_task_for(job, scene)

    # Voice Worker produces the artifact + contract from the character config.
    audio = b"RIFF\x0c\x00\x00\x00WAVE\x00\x00\x00\x00"
    monkeypatch.setattr(role_executor.httpx, "post", lambda *args, **kwargs:
                        _Response({"audio_base64": __import__("base64").b64encode(audio).decode(),
                                   "mime_type": "audio/wav", "engine": "espeak-ng"}))
    [artifact] = media_harness.execute_fixture_task("audio", task)
    data = __import__("base64").b64decode(artifact["data_base64"])
    assert data == audio
    contract = artifact["contract"]

    # CORE validates + persists the contract as a sidecar artifact.
    result = SimpleNamespace(task_id="task-1", node_name="voice-worker")
    audio_path = store.root / job.job_id / "audio" / "voice-scene-001.wav"
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(data)
    created = _persist_tts_contract(store, job, scene, result, audio_path, data, contract)
    assert len(created) == 1 and created[0].kind == "audio_contract"
    sidecar = audio_path.with_suffix(".contract.json")
    assert sidecar.exists()
    written = json.loads(sidecar.read_text(encoding="utf-8"))
    assert written["provider"] == "mock"
    assert written["voice"] == "uk"
    assert written["sha256"] == hashlib.sha256(audio).hexdigest()


def test_core_rejects_tampered_audio_contract(monkeypatch, tmp_path):
    monkeypatch.setenv("CHARACTERS_ROOT", str(tmp_path))
    character_id = "voicechar"
    _write_character(tmp_path, character_id)
    job, scene = _new_job_with_voiceover(character_id)
    audio = b"RIFF\x0c\x00\x00\x00WAVE\x00\x00\x00\x00"
    result = SimpleNamespace(task_id="task-1", node_name="voice-worker")
    audio_path = store.root / job.job_id / "audio" / "voice-scene-001.wav"
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(audio)
    # A contract that omits the required format is rejected first.
    with pytest.raises(ValueError, match="format"):
        _persist_tts_contract(store, job, scene, result, audio_path, audio,
                              {"provider": "mock", "voice": "uk",
                               "sha256": hashlib.sha256(b"different").hexdigest()})
    # A contract that declares the format but carries a wrong sha256 is rejected
    # for the digest mismatch.
    with pytest.raises(ValueError, match="sha256"):
        _persist_tts_contract(store, job, scene, result, audio_path, audio,
                              {"format": "audio_contract/v1", "provider": "mock",
                               "voice": "uk",
                               "sha256": hashlib.sha256(b"different").hexdigest()})
def _voice_worker(name: str, catalog: dict) -> dict:
    from core.version import WORKER_API, application_version

    return {
        "node_name": name,
        "last_seen": datetime.now(timezone.utc).isoformat(),
        "status": "FREE",
        "capabilities": ["speech_synthesis"],
        "supported_tasks": ["voice"],
        "voice_catalog": catalog,
        "vram_mb": 0,
        "worker_api": WORKER_API,
        "version": application_version(),
        "allowed_capabilities": ["speech_synthesis"],
        "self_test": media_harness.worker_probe({"audio"}),
    }


def test_dispatcher_selects_voice_worker_by_catalog():
    job = Job(job_id="2026-000001", topic="t", character_id="c", priority=1,
              status=JobStatus.NEW, created_at=utc_now())
    uk = _voice_worker("uk-voice", {"voices": ["uk"], "models": ["uk_male"]})
    en = _voice_worker("en-voice", {"voices": ["en"], "models": ["en_female"]})
    wildcard = _voice_worker("any-voice", {"voices": ["*"]})
    chosen = available_worker([uk, en], job, task_type="voice",
                              voice_requirements={"voice": "uk", "model": "uk_male"})
    assert chosen and chosen["node_name"] == "uk-voice"
    assert available_worker([uk, en], job, task_type="voice",
                            voice_requirements={"voice": "de", "model": "de_female"}) is None
    assert available_worker([wildcard], job, task_type="voice",
                            voice_requirements={"voice": "de"})["node_name"] == "any-voice"
    # Issue i.0.0.1.5: a worker that *declares* an empty catalog has no voices
    # at all, so it is refused instead of being silently trusted.  Missing
    # evidence is not readiness either (#165.1).
    bare = _voice_worker("bare-voice", {})
    assert available_worker([bare], job, task_type="voice",
                            voice_requirements={"voice": "uk"}) is None
    undeclared = _voice_worker("undeclared-voice", None)
    assert available_worker([undeclared], job, task_type="voice",
                            voice_requirements={"voice": "uk"}) is None
    # A catalog that declares the required language is honoured.
    lang = _voice_worker("lang-voice", {"voices": ["uk"], "languages": ["uk"]})
    assert available_worker([lang], job, task_type="voice",
                            voice_requirements={"voice": "uk", "language": "uk"})["node_name"] == "lang-voice"
    wrong_lang = _voice_worker("wrong-lang-voice", {"voices": ["uk"], "languages": ["en"]})
    assert available_worker([wrong_lang], job, task_type="voice",
                            voice_requirements={"voice": "uk", "language": "uk"}) is None
    # Issue i.0.0.1.5: provider/model/language/speed readiness is reconciled
    # end-to-end — only supported combinations pass, unsupported are refused.
    full = _voice_worker("full-voice", {"voices": ["uk"], "models": ["uk_male"],
                                          "languages": ["uk"], "providers": ["mock"]})
    assert available_worker([full], job, task_type="voice",
                             voice_requirements={"voice": "uk", "model": "uk_male",
                                                 "provider": "mock", "language": "uk"})["node_name"] == "full-voice"
    assert available_worker([full], job, task_type="voice",
                             voice_requirements={"voice": "uk", "provider": "other"}) is None
    assert available_worker([full], job, task_type="voice",
                             voice_requirements={"voice": "uk", "speed": 500}) is None
    assert available_worker([full], job, task_type="voice",
                             voice_requirements={"voice": "uk", "speed": 160})["node_name"] == "full-voice"
    # Issue #198/#165.1: the real espeak runtime catalog advertises ONLY the
    # synthesizer it actually is.  A job that asks for a provider the runtime
    # never advertised ("none" / "mock") must therefore be refused at dispatch
    # time instead of being accepted by a catalog gate and failing later at
    # synthesis time.  The catalog is a contract: every advertised value must be
    # backed by the runtime, so an unbacked request has no matching node.
    real = _voice_worker("real-voice", {"voices": ["uk"], "providers": ["espeak-ng"]})
    assert available_worker([real], job, task_type="voice",
                            voice_requirements={"voice": "uk", "provider": "none"}) is None
    assert available_worker([real], job, task_type="voice",
                            voice_requirements={"voice": "uk", "provider": "mock"}) is None
    assert available_worker([real], job, task_type="voice",
                            voice_requirements={"voice": "uk",
                                                "provider": "espeak-ng"})["node_name"] == "real-voice"


def _make_wav(duration: float = 0.5, rate: int = 22050) -> bytes:
    buffer = io.BytesIO()
    w = wave.open(buffer, "wb")
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(rate)
    frames = []
    samples = int(rate * duration)
    for i in range(samples):
        frames.append(struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / rate))))
    w.writeframes(b"".join(frames))
    w.close()
    return buffer.getvalue()
def _heartbeat(client, node_name, **overrides):
    return media_harness.heartbeat(client, node_name, **overrides)


def _wait_for(client, job_id, statuses=("READY", "FAILED")):
    job = None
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


def _approve_script(client, job_id):
    local_fallback = os.getenv("LOCAL_WORKER_FALLBACK", "true").lower() == "true"
    for _ in range(200):
        job = client.get(f"/api/jobs/{job_id}").json()
        if not local_fallback and job["status"] == "SCRIPT_QUEUED":
            _complete_script_task(client, job_id)
        if job["status"] == "SCRIPT_PENDING_APPROVAL":
            break
        time.sleep(0.025)
    assert job["status"] == "SCRIPT_PENDING_APPROVAL"
    response = client.post(f"/api/jobs/{job_id}/script/approve", json={"actor": "test"})
    assert response.status_code == 200
    for _ in range(200):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] == "STORYBOARD_PENDING_APPROVAL":
            break
        time.sleep(0.025)
    assert job["status"] == "STORYBOARD_PENDING_APPROVAL"
    storyboards = client.get(f"/api/jobs/{job_id}/storyboards").json()
    version = storyboards[-1]["version"] if storyboards else 1
    response = client.post(f"/api/jobs/{job_id}/storyboards/approve", json={"version": version, "actor": "test"})
    assert response.status_code == 200
    return version


def _fake_script(self, topic, system_prompt="", character=None):
    return {"title": topic, "description": "опис", "hashtags": ["#t"],
            "scenes": [{"prompt": "кадр", "voiceover": "озвучка персонажа", "duration": 1}]}


def _fake_storyboard_queue(self, job, revision=None):
    script = job.script or {"title": job.topic, "scenes": []}
    scenes = []
    source = script.get("scenes") or [{"prompt": job.topic, "voiceover": "", "duration": 1}]
    for index, item in enumerate(source, 1):
        scenes.append(StoryboardScene(
            index=index, prompt=item.get("prompt", ""), video_prompt=item.get("prompt", ""),
            voiceover=item.get("voiceover", item.get("text", "")),
            duration=float(item.get("duration", 1)),
        ))
    version = (job.storyboards[-1].version + 1 if job.storyboards else 1)
    storyboard = StoryboardVersion(
        version=version, title=script.get("title", job.topic), description=script.get("description", ""),
        hashtags=script.get("hashtags", []), scenes=scenes, status="pending_approval",
        image_status="approved", image_version=1,
    )
    for scene in storyboard.scenes:
        scene.scene_id = f"sb-{version}-{scene.index}"
        scene.image_prompt = scene.prompt
        scene.image_version = 1
        scene.image_artifact_id = f"mock-art-{scene.index}"
        scene.artifact_id = scene.image_artifact_id
    job.storyboards.append(storyboard)
    job.active_storyboard_version = version
    job.active_image_version = storyboard.image_version
    job.storyboard_error = None
    self.store.update(job, JobStatus.STORYBOARD_PENDING_APPROVAL, f"STORYBOARD {version} PENDING APPROVAL")
    return storyboard


def test_full_voice_dispatch_end_to_end(monkeypatch, tmp_path):
    """Text/Storyboard → Voice Worker → audio(contract) → video pipeline."""
    monkeypatch.setenv("CHARACTERS_ROOT", str(tmp_path))
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setenv("DEMO_MODE", "true")
    _write_character(tmp_path, "voicechar")
    monkeypatch.setattr(ScriptAgent, "generate_script", _fake_script)
    monkeypatch.setattr(StoryboardService, "queue", _fake_storyboard_queue)

    def _fake_assemble(self, output, **kwargs):
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(media_harness.make_mp4(b"voice"))
        return output

    def _fake_probe(self, path):
        return {"format": "mp4", "validated": "container"}

    monkeypatch.setattr(FFmpegAdapter, "assemble", _fake_assemble)
    monkeypatch.setattr(FFmpegAdapter, "probe", _fake_probe)
    # Pin the final render to the native engine so the assembly uses the mocked
    # FFmpegAdapter (and never a leaked remote engine left in the module-level
    # providers registry by an earlier test in the suite — those engines call
    # httpx.post, which is temporarily patched below and would break status_code).
    from adapters.providers import get_providers
    from adapters.providers.video_engines import NativeVertepEngine
    get_providers().replace("video_engine", NativeVertepEngine())

    client = TestClient(app, headers=_worker_headers())
    _heartbeat(client, "image-worker", supported_tasks=["image"],
               capabilities=["image_generation"])
    _heartbeat(client, "voice-worker", supported_tasks=["voice"],
               capabilities=["speech_synthesis"], voice_catalog={"voices": ["uk"], "models": ["uk_male"]})

    job_id = client.post("/api/jobs", json={"topic": "Voice e2e", "character_id": "voicechar"}).json()["job_id"]
    _approve_script(client, job_id)

    # Image worker generates the storyboard scene.
    image_task = None
    for _ in range(300):
        body = client.post("/api/tasks/claim", json={"node_name": "image-worker", "vram_mb": 4096}).json()
        image_task = body.get("task")
        if image_task and image_task.get("job_id") == job_id:
            break
        time.sleep(0.02)
    assert image_task and image_task.get("task") == "image"
    ppm = b"P6\n2 2\n255\n" + bytes((0, 0, 255)) * 4
    image_result = client.post("/api/tasks/result", json={
        "job_id": job_id, "task_id": image_task["task_id"], "node_name": "image-worker",
        "success": True, "filename": "scene.ppm", "image_base64": base64.b64encode(ppm).decode()})
    assert image_result.status_code == 200

    # Voice Worker claims the TTS task; the character voice config reached it.
    claim_body = {"node_name": "voice-worker", "vram_mb": 0, "supported_tasks": ["voice"],
                  "capabilities": ["speech_synthesis"],
                  "voice_catalog": {"voices": ["uk"], "models": ["uk_male"]}}
    tts_task = None
    for _ in range(300):
        tts_task = client.post("/api/tasks/claim", json=claim_body).json().get("task")
        if tts_task and tts_task.get("job_id") == job_id:
            break
        time.sleep(0.02)
    assert tts_task
    assert tts_task.get("task") == "voice"
    assert tts_task.get("provider") == "mock"
    assert tts_task.get("voice") == "uk"
    assert tts_task.get("model") == "uk_male"

    # The real Voice Worker executor produces audio + a verifiable contract.
    wav = _make_wav()
    monkeypatch.setattr(role_executor.httpx, "post", lambda *a, **k: _Response(
        {"audio_base64": base64.b64encode(wav).decode(), "mime_type": "audio/wav", "engine": "espeak-ng"}))
    [artifact] = media_harness.execute_fixture_task("audio", tts_task)
    assert artifact["contract"]["provider"] == "mock"
    assert artifact["contract"]["voice"] == "uk"
    assert artifact["contract"]["sha256"] == hashlib.sha256(wav).hexdigest()

    tts_result = client.post("/api/tasks/result", json={
        "job_id": job_id, "task_id": tts_task["task_id"], "node_name": "voice-worker",
        "success": True, "artifacts": [artifact]})
    assert tts_result.status_code == 200

    completed = _wait_for(client, job_id)
    if completed["status"] != "READY":
        import sys
        print(f"JOB FAILED: {json.dumps(completed, ensure_ascii=False)}", file=sys.stderr)
        pytest.fail(f"job did not reach READY: {json.dumps(completed, ensure_ascii=False)}")
    audio = [item for item in completed["artifacts"] if item["kind"] == "audio"]
    contracts = [item for item in completed["artifacts"] if item["kind"] == "audio_contract"]
    assert audio and contracts
    audio_path = Path(store.root) / job_id / "audio" / audio[0]["filename"]
    assert audio_path.exists()
    assert audio_path.read_bytes() == wav
    contract_path = audio_path.with_suffix(".contract.json")
    assert contract_path.exists()
    assert json.loads(contract_path.read_text(encoding="utf-8"))["sha256"] == hashlib.sha256(wav).hexdigest()


# ---------------------------------------------------------------------------
# Issue i.0.0.1.5: separate TTS attempt budget, bounded backoff, exhaustion
# ---------------------------------------------------------------------------

def _voice_job_with_budget(monkeypatch, tmp_path, character_id="voicechar",
                           tts_max_retries=3, tts_backoff_base="2", tts_backoff_cap="30"):
    monkeypatch.setenv("CHARACTERS_ROOT", str(tmp_path))
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("TTS_MAX_RETRIES", str(tts_max_retries))
    monkeypatch.setenv("TTS_RETRY_BACKOFF_BASE", tts_backoff_base)
    monkeypatch.setenv("TTS_RETRY_BACKOFF_CAP", tts_backoff_cap)
    _write_character(tmp_path, character_id)
    job = store.create(topic="budget", character_id=character_id, priority=1)
    job.script = {"title": "b", "scenes": [
        {"prompt": "кадр", "voiceover": "озвучка", "duration": 1}]}
    from core.orchestration import initialize_plan
    initialize_plan(job)
    scene = job.scenes[0]
    return job, scene


def test_tts_budget_is_scene_scoped_and_persisted(monkeypatch, tmp_path):
    job, scene = _voice_job_with_budget(monkeypatch, tmp_path, tts_max_retries=2)
    from core.api.job_helpers import _dispatch_tts
    from core.state import task_queue
    _dispatch_tts(store, job)
    assert job.tts_max_retries == 2
    assert scene.scene_id in job.tts_active_task_ids.values()
    # The first attempt is due at once: only a retry waits for the backoff.
    task = next(iter(job.tts_active_task_ids))
    queued = task_queue.find(task)
    assert queued is not None
    assert "not_before" not in queued
    # The scene budget is persisted with the Job, not only held in memory.
    persisted = {item.job_id: item for item in store.repository.load_jobs()}[job.job_id]
    assert persisted.tts_max_retries == 2
    assert scene.scene_id in persisted.tts_active_task_ids.values()


def test_tts_backoff_delay_is_carried_into_enqueue(monkeypatch, tmp_path):
    job, scene = _voice_job_with_budget(monkeypatch, tmp_path, tts_max_retries=5)
    job.tts_attempts[scene.scene_id] = 1
    from core.api.job_helpers import _enqueue_tts_task, _tts_backoff_seconds
    expected = _tts_backoff_seconds(job, scene)
    assert expected > 0
    queued = _enqueue_tts_task(job, scene, delay=expected)
    assert "not_before" in queued
    assert queued["not_before"] >= time.time() + expected - 1


def test_tts_budget_exhaustion_fails_the_job(monkeypatch, tmp_path):
    job, scene = _voice_job_with_budget(monkeypatch, tmp_path, tts_max_retries=1)
    job.tts_attempts[scene.scene_id] = 1  # already spent its only allowed attempt
    from core.api.job_helpers import _dispatch_tts
    from core.state import task_queue
    _dispatch_tts(store, job)
    assert job.status == JobStatus.FAILED
    assert job.stages["TTS"].status == StageStatus.FAILED
    assert scene.scene_id not in job.tts_active_task_ids.values()
    assert any(item.get("scene_id") == scene.scene_id for item in task_queue.dead_letters())


def test_tts_retry_uses_bounded_backoff_and_caps(monkeypatch, tmp_path):
    job, scene = _voice_job_with_budget(monkeypatch, tmp_path, tts_max_retries=5,
                                        tts_backoff_base="2", tts_backoff_cap="4")
    from core.api.job_helpers import _tts_backoff_seconds, _tts_attempts_used
    delays = []
    for _ in range(5):
        delays.append(_tts_backoff_seconds(job, scene))
        job.tts_attempts[scene.scene_id] = _tts_attempts_used(job, scene) + 1
    # Bounded exponential: 1, 2, 4, 4, 4 (cap applies).
    assert delays == [1.0, 2.0, 4.0, 4.0, 4.0]


def test_tts_worker_loss_charges_the_scene_budget(monkeypatch, tmp_path):
    job, scene = _voice_job_with_budget(monkeypatch, tmp_path, tts_max_retries=1)
    from core.api.job_helpers import _dispatch_tts
    _dispatch_tts(store, job)
    job = store.jobs[job.job_id]
    job.status = JobStatus.TTS_GENERATING
    task_id = next(iter(job.tts_active_task_ids))
    worker = {"node_name": "voice-worker", "status": "BUSY", "current_job": job.job_id,
              "current_task": task_id, "last_seen": "2000-01-01T00:00:00+00:00"}
    store.save_worker(worker)
    store.workers[worker["node_name"]] = worker
    from core.api.job_helpers import _recover_stale_workers
    _recover_stale_workers()
    # The lost lease charged the scene's only attempt: the budget is now spent
    # and the scene is not re-dispatched.
    assert job.tts_attempts[scene.scene_id] == 1
    assert scene.scene_id not in job.tts_active_task_ids.values()
    assert job.status == JobStatus.FAILED


def test_tts_resume_resets_the_scene_budget(monkeypatch, tmp_path):
    job, scene = _voice_job_with_budget(monkeypatch, tmp_path, tts_max_retries=2)
    job.tts_attempts[scene.scene_id] = 2  # spent
    job.status = JobStatus.TTS_GENERATING
    from core.orchestration import transition_stage
    transition_stage(job, StageName.TTS, StageStatus.RUNNING)
    transition_stage(job, StageName.TTS, StageStatus.PAUSED)
    job.status = JobStatus.NEW
    from core.api.job_helpers import _job_action
    _job_action(job.job_id, JobStatus.NEW, "RESUMED")
    assert job.tts_attempts == {}

def test_tts_character_profile_outage_never_marks_voice_ready(monkeypatch, tmp_path):
    from core.api.job_helpers import dispatch
    job, _ = _voice_job_with_budget(monkeypatch, tmp_path)
    job.status = JobStatus.TTS_GENERATING

    def unavailable(*_args, **_kwargs):
        raise OSError("Characters service is offline")

    monkeypatch.setattr(dispatch, "job_character", unavailable)
    dispatch._dispatch_tts(store, job)
    assert job.status == JobStatus.FAILED
    assert job.stages["TTS"].status == StageStatus.FAILED
    assert "voice profile unavailable" in job.stages["TTS"].attempts[-1].error
    assert not job.tts_active_task_ids


def test_tts_explicit_none_is_a_valid_skip(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from core.api.job_helpers import dispatch

    job, _ = _voice_job_with_budget(monkeypatch, tmp_path)
    job.status = JobStatus.TTS_GENERATING
    monkeypatch.setattr(dispatch, "job_character", lambda *_args, **_kwargs: SimpleNamespace(voice={"provider": "none"}))
    monkeypatch.setattr(dispatch, "_ordered_scene_files", lambda _job: [])
    dispatch._dispatch_tts(store, job)
    assert job.status == JobStatus.TTS_READY
    assert job.stages["TTS"].status == StageStatus.READY
    assert not job.tts_active_task_ids
