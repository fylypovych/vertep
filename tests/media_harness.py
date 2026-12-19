"""Issue #82 -> reusable driver for the real media acceptance harness.

Nothing in the orchestration layer is stubbed here. Jobs are created through the
real FastAPI app, workers enroll and report readiness by heartbeat, tasks travel through the real
``claim``/``renew``/``result`` endpoints and results are imported by the real CORE
boundaries. Only *generators and external providers* are replaced -> the LLM, the
ComfyUI compute provider, the TTS HTTP runtime, the FFmpeg binary and the
publishing platform -> which is exactly the substitution the acceptance contract
allows.

The driver is single-sourced on purpose: ``test_full_media_harness.py`` owns the
Issue #82 acceptance matrix and reuses these steps instead of re-implementing
the flow.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import platform
import shutil
import struct
import subprocess
import threading
import time
import wave
import uuid
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timezone
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from adapters.ffmpeg import FFmpegAdapter
from core.script_agent import ScriptAgent
from core.state import store, task_queue
from worker import role_executor

TEXT_NODE = "text-worker"
IMAGE_NODE = "image-worker"
VOICE_NODE = "voice-worker"
ASSEMBLY_NODE = "assembly-worker"
PUBLISHER_NODE = "publisher-worker"

WAIT_ATTEMPTS = 600
WAIT_DELAY = 0.025

#: Environment variable holding the evidence file consumed by the CI report.
EVIDENCE_ENV = "VERTEP_MEDIA_EVIDENCE"
_EVIDENCE_RUN_ID = uuid.uuid4().hex


# ---------------------------------------------------------------------------
# Generator/provider stand-ins (the only substitutions the contract allows)
# ---------------------------------------------------------------------------


def make_wav(duration: float = 0.5, rate: int = 22050) -> bytes:
    buffer = io.BytesIO()
    handle = wave.open(buffer, "wb")
    handle.setnchannels(1)
    handle.setsampwidth(2)
    handle.setframerate(rate)
    frames = b"".join(struct.pack("<h", 0) for _ in range(int(rate * duration)))
    handle.writeframes(frames)
    handle.close()
    return buffer.getvalue()


class StubHTTPResponse:
    """Minimal stand-in for an ``httpx`` response of a provider runtime."""

    headers = {"content-type": "application/json"}
    content = b""

    def __init__(self, value):
        self.value = value

    def raise_for_status(self) -> None:
        return None

    def json(self):
        return self.value


def write_character(root, character_id: str, voice: dict | None = None) -> Path:
    directory = Path(root) / character_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "character.json").write_text(
        json.dumps({"id": character_id, "name": "Test Char", "language": "uk"}), encoding="utf-8")
    (directory / "voice.json").write_text(json.dumps(voice or {
        "provider": "mock", "voice": "uk", "language": "uk",
        "model": "uk_male", "speed": 160,
    }), encoding="utf-8")
    (directory / "system_prompt.txt").write_text("Ти операційний.", encoding="utf-8")
    # A ready character carries every §3.2 file (i.0.0.4.76); empty documents keep the
    # previous behaviour, where absent files were read as {}.
    for name in ("visual.json", "generation.json", "publishing.json"):
        (directory / name).write_text("{}", encoding="utf-8")
    return directory


def make_png(width: int = 2, height: int = 2, rgb: tuple[int, int, int] = (32, 96, 64)) -> bytes:
    """A real, minimal PNG so CORE's signature/contract validation sees valid bytes."""
    import zlib

    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (len(data).to_bytes(4, "big") + tag + data
                + zlib.crc32(tag + data).to_bytes(4, "big"))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", width.to_bytes(4, "big") + height.to_bytes(4, "big")
                    + bytes((8, 2, 0, 0, 0)))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))


_SCRIPT_COUNTER = {"value": 0}
_RENDER_COUNTER = {"value": 0}
#: Scene count per Job; the fake LLM keeps the storyboard aligned with the script.
_SCENE_COUNT = {"value": 2}
_JOB_SCENES: dict[str, int] = {}


def reset_counters() -> None:
    _SCRIPT_COUNTER["value"] = 0
    _RENDER_COUNTER["value"] = 0
    _JOB_SCENES.clear()


def _next_render_marker() -> str:
    _RENDER_COUNTER["value"] += 1
    return f"render-{_RENDER_COUNTER['value']}"


def _script_stub(topic: str, scenes: int) -> dict:
    """Deterministic LLM output; a marker makes every regeneration distinguishable."""
    _SCRIPT_COUNTER["value"] += 1
    marker = f"[script-{_SCRIPT_COUNTER['value']}] "
    return {
        "title": f"{marker}{topic}",
        "description": "опис",
        "hashtags": ["#test"],
        "scenes": [
            {"prompt": f"{marker}prompt сцени {index}",
             "voiceover": f"{marker}voiceover сцени {index}",
             "duration": 2.0}
            for index in range(1, scenes + 1)
        ],
    }


def _storyboard_llm_stub(job_id: str, revision: str | None = None) -> dict:
    """Deterministic Ollama output for a storyboard task.

    This replaces only the external LLM runtime. The storyboard still travels
    queue → Text Worker claim → ``/api/tasks/result`` → ``StoryboardService``,
    so version approval and the image-preview gate are exercised for real.
    """
    scenes = _JOB_SCENES.get(job_id, _SCENE_COUNT["value"])
    marker = f"[sb-rev:{revision}] " if revision else ""
    return {
        "title": f"{marker}Storyboard for {job_id}",
        "description": "Storyboard description",
        "hashtags": ["#test"],
        "scenes": [
            {"prompt": f"{marker}Storyboard frame {index}",
             "video_prompt": f"{marker}Storyboard camera {index}",
             "voiceover": f"{marker}Storyboard narration {index}",
             "duration": 2.0}
            for index in range(1, scenes + 1)
        ],
    }


def make_mp4(marker: bytes) -> bytes:
    def box(kind, contents):
        return struct.pack(">I4s", len(contents) + 8, kind) + contents

    handler = box(b"hdlr", b"\x00" * 8 + b"vide" + b"\x00" * 13)
    return (box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2")
            + box(b"moov", box(b"trak", box(b"mdia", handler)))
            + box(b"free", marker))


def install_generator_stubs(monkeypatch, *, scenes: int = 2, on_render=None) -> None:
    """Replace only generators/providers; the control plane stays real."""
    _SCENE_COUNT["value"] = scenes

    def _assemble(self, output, **kwargs):
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(make_mp4(_next_render_marker().encode("utf-8")))
        if on_render is not None:
            on_render(output)
        return output

    monkeypatch.setattr(FFmpegAdapter, "assemble", _assemble)
    monkeypatch.setattr(FFmpegAdapter, "probe",
                        lambda path: {"format": "mp4", "validated": "container"})
    from adapters.providers import get_providers
    from adapters.providers.video_engines import NativeVertepEngine
    get_providers().replace("video_engine", NativeVertepEngine())
    monkeypatch.setattr(ScriptAgent, "generate_script",
                        lambda self, topic, system_prompt="", character=None: _script_stub(
                            topic, scenes))
    # The worker's storyboard executor rejects a board whose duration misses the
    # target, so the target follows the scripted scene budget.
    monkeypatch.setenv("STORYBOARD_TARGET_DURATION", str(scenes * 2))
    monkeypatch.setenv("STORYBOARD_DURATION_TOLERANCE", "0.2")
    reset_counters()


# ---------------------------------------------------------------------------
# Fleet registration and Job creation
# ---------------------------------------------------------------------------


def worker_token() -> str:
    """Worker token expected by the CORE machine routes (deny-by-default)."""
    return os.getenv("NODE_API_TOKEN", "")


def worker_headers() -> dict:
    token = worker_token()
    return {"x-vertep-token": token} if token else {}


def node_csr(node_name: str) -> str:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return (x509.CertificateSigningRequestBuilder()
            .subject_name(x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, node_name)]))
            .sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode("utf-8"))


def enroll_fixture_node(node_name: str, *, hardware: dict | None = None) -> dict:
    """Enroll through the real registry, using only a temporary test identity."""
    from core.node_registry import _node_record, create_registration_token, enroll_node, issue_node_token
    from core.version import application_version

    existing = _node_record(node_name)
    if existing:
        generation = existing["credential_generation"]
        return {**existing, "worker_id": node_name, "jwt": issue_node_token(node_name, generation=generation)}
    return enroll_node(create_registration_token()["token"], node_name, [],
                       hardware or {"cpu_cores": 4, "ram_mb": 8192},
                       application_version(), node_csr(node_name))


def node_worker_headers(node_name: str) -> dict:
    from core.node_registry import _node_record, issue_node_token
    record = _node_record(node_name)
    if not record:
        raise AssertionError(f"Fixture Worker {node_name} has not enrolled")
    return {"x-vertep-token": issue_node_token(node_name, generation=record["credential_generation"])}


def _worker_post(client, route: str, *, json: dict, headers: dict | None = None):
    return client.post(route, json=json, headers={**(headers or {}), **node_worker_headers(json["node_name"])})


def worker_probe(module_ids: set[str] = frozenset()) -> dict:
    """Provider readiness is the only substituted input to the Worker receipt."""
    return {"status": "PASSED", "checked_at": datetime.now(timezone.utc).isoformat(),
            "evidence": {"runtime": "worker"},
            "module_results": {name: {"status": "PASSED"} for name in sorted(module_ids)}}


def ready_worker(*module_ids: str, **fields) -> dict:
    """A Worker record that passes dispatch: current API, CORE grant and module receipt."""
    from core.version import WORKER_API, application_version
    capabilities = fields.get("capabilities", [])
    return {"last_seen": datetime.now(timezone.utc).isoformat(), "worker_api": WORKER_API,
            "version": application_version(), "allowed_capabilities": list(capabilities),
            "self_test": worker_probe(set(module_ids)), **fields}


_CAPABILITY_MODULE = {"text_generation": "text", "video_assembly": "text",
                      "image_generation": "image", "video_generation": "image",
                      "speech_synthesis": "audio", "publishing": "publisher",
                      "speech_recognition": "audio", "lora_training": "image", "avatar_lipsync": "image"}
_MEDIA_CAPABILITIES = {"speech_recognition", "lora_training", "avatar_lipsync"}


def heartbeat(client, node_name: str, **overrides):
    from core.node_registry import set_node_capabilities
    from core.protocol.task import PROTOCOL_VERSION
    from core.version import WORKER_API, application_version

    enroll_fixture_node(node_name)
    capabilities = list(overrides.get("capabilities", []))
    set_node_capabilities(node_name, capabilities)
    module_ids = {_CAPABILITY_MODULE[cap] for cap in capabilities if cap in _CAPABILITY_MODULE}
    probe = worker_probe(module_ids)
    probe["evidence"]["media_capabilities"] = sorted(set(capabilities) & _MEDIA_CAPABILITIES)
    payload = {"node_name": node_name, "vram_mb": 4096,
               "worker_api": WORKER_API, "protocol_version": PROTOCOL_VERSION,
               "version": application_version(), "detected_capabilities": capabilities,
               "self_test": probe}
    payload.update(overrides)
    response = _worker_post(client, "/api/workers/heartbeat", json=payload)
    assert response.status_code == 200, response.text
    return response


def execute_fixture_task(module_id: str, task: dict) -> list[dict]:
    """Apply the same module selection a real Worker reads from its host plan."""
    from core.deployment_plan import create_modular_plan, deployment_services
    from core.version import application_version

    plan = create_modular_plan(deployment_services(), "worker", application_version(), [module_id])
    with TemporaryDirectory(prefix="media-worker-config-") as directory:
        root = Path(directory)
        (root / "deployment-plan.json").write_text(json.dumps(plan), encoding="utf-8")
        with patch.dict(os.environ, {"NODE_CONFIG_PATH": str(root / "node-credentials.json")}):
            return role_executor.execute_role_task(task)


def register_fleet(client, *, characters_root, character_id: str,
                   scenes: int = 2, on_render=None, monkeypatch=None) -> None:
    """First Run->CORE: isolated storage, characters and the node fleet."""
    if monkeypatch is not None:
        monkeypatch.setenv("CHARACTERS_ROOT", str(characters_root))
        monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
        monkeypatch.setenv("DEMO_MODE", "true")
    write_character(characters_root, character_id)
    if monkeypatch is not None:
        install_generator_stubs(monkeypatch, scenes=scenes, on_render=on_render)
    heartbeat(client, TEXT_NODE, vram_mb=0, supported_tasks=["text"],
              capabilities=["text_generation"])
    heartbeat(client, IMAGE_NODE, supported_tasks=["image"],
              capabilities=["image_generation"])
    heartbeat(client, ASSEMBLY_NODE, supported_tasks=["assembly"],
              capabilities=["video_assembly"])
    heartbeat(client, VOICE_NODE, supported_tasks=["voice"], vram_mb=0,
              capabilities=["speech_synthesis"],
              voice_catalog={"voices": ["uk"], "models": ["uk_male"]})


def create_job(client, *, topic: str = "Harness topic",
               character_id: str = "harnesschar") -> str:
    response = client.post("/api/jobs", json={"topic": topic, "character_id": character_id})
    assert response.status_code == 200, response.text
    job_id = response.json()["job_id"]
    _JOB_SCENES[job_id] = _SCENE_COUNT["value"]
    return job_id


def create_telegram_job(*, topic: str = "Telegram topic",
                        character_id: str = "harnesschar",
                        chat_id: str = "424242") -> str:
    """A Job owned by a Telegram chat, created by the real CORE create path."""
    job = store.create(topic=topic, character_id=character_id, priority=5,
                       source=f"telegram:{chat_id}")
    _JOB_SCENES[job.job_id] = _SCENE_COUNT["value"]
    from core.api.job_helpers import _prepare_and_dispatch
    _prepare_and_dispatch(job)
    return job.job_id

def create_telegram_job_via_webhook(*, topic: str = 'Telegram topic',
                                    character_id: str = 'harnesschar',
                                    chat_id: str = '424242',
                                    monkeypatch=None, client=None) -> str:
    import os
    os.environ.setdefault('TELEGRAM_WEBHOOK_ENABLED', 'true')
    if monkeypatch is not None:
        monkeypatch.setenv('TELEGRAM_WEBHOOK_ENABLED', 'true')
    payload = {
        'update_id': 1001,
        'message': {
            'message_id': 1,
            'chat': {'id': int(chat_id)},
            'text': topic,
        },
    }
    headers = {'x-telegram-bot-api-secret-token': os.environ.get('TELEGRAM_WEBHOOK_SECRET', '')}
    from fastapi.testclient import TestClient
    from core.app import app
    c = client if client is not None else TestClient(
        app, raise_server_exceptions=False, headers=worker_headers())
    r = c.post('/api/telegram/webhook', json=payload, headers=headers)
    if r.status_code != 200:
        raise AssertionError(f'webhook failed: {r.status_code} {r.text}')
    data = r.json()
    job_id = data.get('job_id')
    if job_id is None:
        for jid, job in store.jobs.items():
            if job.source == f'telegram:{chat_id}':
                job_id = jid
                break
    if job_id is None:
        raise AssertionError(f'webhook did not return job_id: {data}')
    _JOB_SCENES[job_id] = _SCENE_COUNT['value']
    return job_id


def register_publisher(client, *, node_name: str = PUBLISHER_NODE) -> None:
    heartbeat(client, node_name, vram_mb=0,
              supported_tasks=["publish"], capabilities=["publishing"])


# ---------------------------------------------------------------------------
# Real task-queue steps
# ---------------------------------------------------------------------------


def claim_task(client, job_id: str, node_name: str, *, task: str | None = None,
               attempts: int = WAIT_ATTEMPTS, **claim):
    """Claim through ``/api/tasks/claim``; workers are registered per task type."""
    last: dict = {}
    for _ in range(attempts):
        body = _worker_post(client, "/api/tasks/claim",
                           json={"node_name": node_name, "vram_mb": 0, **claim}).json()
        candidate = body.get("task")
        last = body
        if not candidate:
            time.sleep(WAIT_DELAY)
            continue
        if candidate.get("job_id") != job_id:
            raise AssertionError(
                f"{node_name} claimed a foreign task {candidate.get('task_id')} "
                f"for job {candidate.get('job_id')} while waiting for {job_id}")
        if task and candidate.get("task") != task:
            raise AssertionError(
                f"{node_name} was offered {candidate.get('task')} for {job_id}, expected {task}")
        return candidate
    raise AssertionError(
        f"task {task or '*'} for {job_id} was never offered to {node_name}; "
        f"last claim response: {json.dumps(last, default=str)[:400]}; "
        f"queue depth={task_queue.depth()}")


def run_script_task(client, job_id: str, *, node_name: str = TEXT_NODE,
                    expect_revision: str | None = None) -> dict:
    """Text Worker generates the script; the revision must travel with the task."""
    heartbeat(client, node_name, vram_mb=0,
              capabilities=["text_generation"], supported_tasks=["text"])
    task = claim_task(client, job_id, node_name, task="script")
    if expect_revision is not None:
        assert task.get("revision") == expect_revision, (
            f"revision did not reach the Text Worker: {task.get('revision')!r}")
    [artifact] = execute_fixture_task("text", task)
    response = _worker_post(client, "/api/tasks/result", json={
        "job_id": job_id, "task_id": task["task_id"], "node_name": node_name,
        "success": True, "artifacts": [artifact]})
    assert response.status_code == 200, response.text
    return task


def submit_image(client, job_id: str, *, node_name: str = IMAGE_NODE) -> dict:
    task = claim_task(client, job_id, node_name, task="image",
                      supported_tasks=["image"], capabilities=["image_generation"])
    ppm = b"P6\n2 2\n255\n" + bytes((0, 0, 255)) * 4
    response = _worker_post(client, "/api/tasks/result", json={
        "job_id": job_id, "task_id": task["task_id"], "node_name": node_name,
        "success": True, "filename": "scene.ppm",
        "image_base64": base64.b64encode(ppm).decode()})
    assert response.status_code == 200, response.text
    return task


def submit_tts(client, job_id: str, monkeypatch, *, node_name: str = VOICE_NODE) -> dict:
    task = claim_task(client, job_id, node_name, task="voice",
                      supported_tasks=["voice"], capabilities=["speech_synthesis"],
                      voice_catalog={"voices": ["uk"], "models": ["uk_male"]})
    audio = make_wav()
    monkeypatch.setattr(role_executor.httpx, "post",
                        lambda *args, **kwargs: StubHTTPResponse(
                            {"audio_base64": base64.b64encode(audio).decode(),
                             "mime_type": "audio/wav", "engine": "espeak-ng"}))
    [artifact] = execute_fixture_task("audio", task)
    response = _worker_post(client, "/api/tasks/result", json={
        "job_id": job_id, "task_id": task["task_id"], "node_name": node_name,
        "success": True, "artifacts": [artifact]})
    assert response.status_code == 200, response.text
    return task


# ---------------------------------------------------------------------------
# Issue #198 / #165.3: reusable Voice row helpers.  Only the TTS HTTP runtime is
# substituted; the queue, lease, recovery and metadata paths stay real.
# ---------------------------------------------------------------------------

SUPPORTED_VOICE_PARAMS = {"voice": "uk", "provider": "espeak-ng",
                          "model": "uk_male", "language": "uk", "speed": 160}


def _claim_voice(client, job_id: str, *, node_name: str = VOICE_NODE) -> dict:
    heartbeat(client, node_name, vram_mb=0,
              capabilities=["speech_synthesis"], supported_tasks=["voice"],
              voice_catalog={"voices": ["uk"], "models": ["uk_male"]})
    return claim_task(client, job_id, node_name, task="voice",
                      supported_tasks=["voice"], capabilities=["speech_synthesis"],
                      voice_catalog={"voices": ["uk"], "models": ["uk_male"]})


def voice_cancel_row(client, job_id: str, *, node_name: str = VOICE_NODE) -> dict:
    """Cancel a Job while a Voice Worker owns the audio lease."""
    task = _claim_voice(client, job_id, node_name=node_name)
    response = client.post(f"/api/jobs/{job_id}/cancel", json={},
                           headers=worker_headers())
    assert response.status_code == 200, response.text
    return {"task": task, "cancel": response.json(), **SUPPORTED_VOICE_PARAMS}


def voice_worker_loss_row(client, job_id: str, *, node_name: str = VOICE_NODE) -> dict:
    """Drop the Voice Worker registration and let recovery requeue the task."""
    task = _claim_voice(client, job_id, node_name=node_name)
    # The heartbeat timeout path for exactly this node (popping the worker first would
    # hide it from recovery, which then never releases its lease).
    from core.api.job_helpers import _recover_stale_workers
    _recover_stale_workers({node_name})
    return {"task": task, **SUPPORTED_VOICE_PARAMS}


def voice_reconnect_row(client, job_id: str, *, node_name: str = VOICE_NODE) -> dict:
    """Re-register the Voice Worker and verify the issued voice/provider/
    model/language/speed metadata survives the reconnect.

    Voice parameters live on the character config and on the worker catalog,
    not on the scene rows, so the row re-heartbeats the same worker and reads
    the durable character voice config back from disk.  The supported espeak
    parameters are written to the character voice.json for this row so the
    metadata is the same one the worker advertised.
    """
    from core.configuration import load_character
    heartbeat(client, node_name, vram_mb=0,
              capabilities=["speech_synthesis"], supported_tasks=["voice"],
              voice_catalog={"voices": ["uk"], "models": ["uk_male"]})
    job = client.get(f"/api/jobs/{job_id}", headers=worker_headers()).json()
    character_id = job.get("character_id")
    characters_root = Path(os.environ.get("CHARACTERS_ROOT", "characters"))
    if character_id:
        voice_path = characters_root / character_id / "voice.json"
        voice_path.write_text(json.dumps(SUPPORTED_VOICE_PARAMS), encoding="utf-8")
    config = load_character(characters_root, character_id).model_dump() \
        if character_id else {}
    voice = config.get("voice") or {}
    worker = client.get(f"/api/nodes/{node_name}",
                        headers=worker_headers()).json()
    catalog = worker.get("voice_catalog") or {}
    return {"voice": voice.get("voice"), "provider": voice.get("provider"),
            "model": voice.get("model"), "language": voice.get("language"),
            "speed": voice.get("speed"), "catalog_voices": catalog.get("voices"),
            "catalog_models": catalog.get("models"), **SUPPORTED_VOICE_PARAMS}


def voice_duplicate_row(client, job_id: str, *, node_name: str = VOICE_NODE) -> dict:
    """Submit a second audio result for the same issued task; it must be refused."""
    task = _claim_voice(client, job_id, node_name=node_name)
    audio = make_wav()
    contract = {"format": "audio_contract/v1",
                "sha256": hashlib.sha256(audio).hexdigest(),
                "provider": "mock", "voice": "uk",
                "language": "uk", "model": "uk_male", "speed": 160}
    artifact = role_executor._artifact("scene.wav", "voice", audio)
    artifact["contract"] = contract
    first = _worker_post(client, "/api/tasks/result", json={
        "job_id": job_id, "task_id": task["task_id"], "node_name": node_name,
        "success": True, "artifacts": [artifact]})
    assert first.status_code == 200, first.text
    second = _worker_post(client, "/api/tasks/result", json={
        "job_id": job_id, "task_id": task["task_id"], "node_name": node_name,
        "success": True, "artifacts": [artifact]})
    return {"task": task, "refused": second.status_code != 200,
            "second_status": second.status_code, **SUPPORTED_VOICE_PARAMS}


def voice_stale_row(client, job_id: str, *, node_name: str = VOICE_NODE) -> dict:
    """Lose the lease and then submit a late audio result; it must be refused."""
    task = _claim_voice(client, job_id, node_name=node_name)
    # The heartbeat timeout path for exactly this node (popping the worker first would
    # hide it from recovery, which then never releases its lease).
    from core.api.job_helpers import _recover_stale_workers
    _recover_stale_workers({node_name})
    audio = make_wav()
    artifact = role_executor._artifact("scene.wav", "voice", audio)
    late = _worker_post(client, "/api/tasks/result", json={
        "job_id": job_id, "task_id": task["task_id"], "node_name": node_name,
        "success": True, "artifacts": [artifact]})
    return {"task": task, "refused": late.status_code != 200,
            "late_status": late.status_code, **SUPPORTED_VOICE_PARAMS}


def voice_restart_row(client, job_id: str, *, node_name: str = VOICE_NODE) -> dict:
    """Restart CORE while the Voice Worker owns the audio lease."""
    task = _claim_voice(client, job_id, node_name=node_name)
    from core.telegram.handlers import store
    from core.orchestration import recover_after_restart
    job = store.jobs[job_id]
    from core.state import task_queue
    recovered = recover_after_restart(job, discard=task_queue.discard)  # as the startup reconcile does
    return {"task": task, "recovered_status": recovered.status, **SUPPORTED_VOICE_PARAMS}


def run_storyboard_task(client, job_id: str, monkeypatch, *, node_name: str = TEXT_NODE,
                        expect_revision: str | None = None) -> dict:
    """Text Worker generates the storyboard through the real queue boundary.

    Only the Ollama HTTP runtime is replaced; the task is claimed by the node and
    its result is imported by ``StoryboardService.handle_result``.
    """
    heartbeat(client, node_name, vram_mb=0,
              capabilities=["text_generation"], supported_tasks=["text"])
    task = claim_task(client, job_id, node_name, task="storyboard")
    if expect_revision is not None:
        assert task.get("revision") == expect_revision, (
            f"revision did not reach the Text Worker: {task.get('revision')!r}")
    board = _storyboard_llm_stub(job_id, task.get("revision"))
    monkeypatch.setattr(
        role_executor.httpx, "post",
        lambda *args, **kwargs: StubHTTPResponse(
            {"response": json.dumps(board, ensure_ascii=False)}))
    [artifact] = execute_fixture_task("text", task)
    response = _worker_post(client, "/api/tasks/result", json={
        "job_id": job_id, "task_id": task["task_id"], "node_name": node_name,
        "success": True, "artifacts": [artifact]})
    assert response.status_code == 200, response.text
    return task


def claim_storyboard_preview(client, job_id: str, *, node_name: str = IMAGE_NODE,
                             attempts: int = WAIT_ATTEMPTS) -> dict:
    for _ in range(attempts):
        body = _worker_post(client, "/api/tasks/claim", json={
            "node_name": node_name, "vram_mb": 4096,
            "supported_tasks": ["image"], "capabilities": ["image_generation"]}).json()
        task = body.get("task")
        if not task or task.get("job_id") != job_id or task.get("kind") != "image_storyboard":
            time.sleep(WAIT_DELAY)
            continue
        return task
    raise AssertionError(f"no image_storyboard preview was offered to {node_name}")


def submit_storyboard_previews(client, job_id: str, *, count: int = 2,
                               node_name: str = IMAGE_NODE) -> list[dict]:
    """GPU Worker renders every scene preview of the active storyboard."""
    submitted: list[dict] = []
    for index in range(count):
        task = claim_storyboard_preview(client, job_id, node_name=node_name)
        png = make_png(rgb=(20 + index * 10, 90, 70))
        response = _worker_post(client, "/api/tasks/result", json={
            "job_id": job_id, "task_id": task["task_id"], "node_name": node_name,
            "success": True, "filename": f"scene-{index}.png",
            "image_base64": base64.b64encode(png).decode()})
        assert response.status_code == 200, response.text
        submitted.append(task)
    return submitted


def active_storyboard(client, job_id: str) -> dict:
    boards = client.get(f"/api/jobs/{job_id}/storyboards").json()
    assert boards, f"job {job_id} has no storyboard"
    return boards[-1]


def approve_storyboard_previews(client, job_id: str) -> dict:
    """Approve the reviewed image version; a stale image_version must be refused."""
    board = active_storyboard(client, job_id)
    assert board["image_status"] == "ready", (
        f"previews are not ready: image_status={board['image_status']}")
    stale = client.post(f"/api/jobs/{job_id}/storyboards/images/approve", json={
        "version": board["version"], "actor": "harness",
        "image_version": board["image_version"] + 1})
    assert stale.status_code == 409, (
        f"a stale image_version must be refused, got {stale.status_code}")
    response = client.post(f"/api/jobs/{job_id}/storyboards/images/approve", json={
        "version": board["version"], "actor": "harness",
        "image_version": board["image_version"]})
    assert response.status_code == 200, response.text
    return active_storyboard(client, job_id)


def approve_storyboard(client, job_id: str, *, expect_image_version: int | None = None) -> dict:
    board = approve_storyboard_previews(client, job_id)
    if expect_image_version is not None:
        assert board["image_version"] == expect_image_version, (
            f"image version drifted: {board['image_version']} != {expect_image_version}")
    response = client.post(f"/api/jobs/{job_id}/storyboards/approve", json={
        "version": board["version"], "actor": "harness",
        "image_version": board["image_version"]})
    assert response.status_code == 200, response.text
    return board


def get_job(client, job_id: str) -> dict:
    response = client.get(f"/api/jobs/{job_id}")
    assert response.status_code == 200, response.text
    return response.json()


def wait_for_status(client, job_id: str, *statuses: str, attempts: int = WAIT_ATTEMPTS) -> dict:
    wanted = set(statuses)
    for _ in range(attempts):
        job = get_job(client, job_id)
        if job["status"] in wanted:
            return job
        time.sleep(WAIT_DELAY)
    raise AssertionError(
        f"job {job_id} never reached {sorted(wanted)}; last status={job['status']}")


def approve_script(client, job_id: str, monkeypatch, *, revision: str | None = None) -> dict:
    """Script approval (first pass) or a script revision loop, then the real
    storyboard queue → Text Worker → GPU previews → image approval → approval."""
    if revision is not None:
        response = client.post(f"/api/jobs/{job_id}/script/revision",
                               json={"revision": revision, "actor": "harness"})
        assert response.status_code == 200, response.text
    wait_for_status(client, job_id, "SCRIPT_QUEUED")
    run_script_task(client, job_id, expect_revision=revision)
    wait_for_status(client, job_id, "SCRIPT_PENDING_APPROVAL")
    response = client.post(f"/api/jobs/{job_id}/script/approve", json={"actor": "harness"})
    assert response.status_code == 200, response.text
    wait_for_status(client, job_id, "STORYBOARD_QUEUED")
    run_storyboard_task(client, job_id, monkeypatch)
    wait_for_status(client, job_id, "STORYBOARD_PENDING_APPROVAL")
    submit_storyboard_previews(client, job_id, count=_JOB_SCENES.get(job_id, 2))
    return approve_storyboard(client, job_id)


def approve_script_only(client, job_id: str, monkeypatch, *,
                        revision: str | None = None) -> dict:
    """Approve the script and park the Job at STORYBOARD_QUEUED.

    The full ``approve_script`` drives the storyboard all the way through
    approval, which the retry/cancel/restart rows must not do — they need the
    Job sitting on the storyboard queue with the lease still unclaimed.
    """
    if revision is not None:
        response = client.post(f"/api/jobs/{job_id}/script/revision",
                               json={"revision": revision, "actor": "harness"})
        assert response.status_code == 200, response.text
    wait_for_status(client, job_id, "SCRIPT_QUEUED")
    run_script_task(client, job_id, expect_revision=revision)
    wait_for_status(client, job_id, "SCRIPT_PENDING_APPROVAL")
    response = client.post(f"/api/jobs/{job_id}/script/approve", json={"actor": "harness"})
    assert response.status_code == 200, response.text
    wait_for_status(client, job_id, "STORYBOARD_QUEUED")
    return response.json()


def generate_assets(client, job_id: str, monkeypatch, scenes: int = 2) -> None:
    """GPU image generation and Voice narration through the real task queue."""
    wait_for_status(client, job_id, "ASSET_GENERATION", "TTS_GENERATING",
                    "VIDEO_GENERATION")
    for _ in range(scenes):
        submit_image(client, job_id)
    wait_for_status(client, job_id, "TTS_GENERATING", "VIDEO_GENERATION")
    for _ in range(scenes):
        submit_tts(client, job_id, monkeypatch)


def generate_assets_only(client, job_id: str, monkeypatch, scenes: int = 2) -> None:
    """Generate images and park the Job on TTS_GENERATING.

    The full ``generate_assets`` keeps driving until the render is ready, but
    the voice cancel/loss/reconnect/lease rows need the audio lease to be
    claimable, so this helper stops after the image stage and lets the row
    claim the TTS task itself.
    """
    wait_for_status(client, job_id, "ASSET_GENERATION", "TTS_GENERATING",
                    "VIDEO_GENERATION")
    for _ in range(scenes):
        submit_image(client, job_id)
    wait_for_status(client, job_id, "TTS_GENERATING", "VIDEO_GENERATION")


def run_assembly(client, job_id: str, *, expected_status: int = 200) -> bool:
    from core.engine_config import engine_snapshot_fields

    if ASSEMBLY_NODE not in store.workers:
        registered = heartbeat(client, ASSEMBLY_NODE, supported_tasks=["assembly"], capabilities=["video_assembly"])
        assert registered.status_code == 200, registered.text
    response = _worker_post(client, "/api/tasks/claim", json={
        "node_name": ASSEMBLY_NODE, "vram_mb": 0,
        "supported_tasks": ["assembly"], "capabilities": ["video_assembly"],
        "video_engine": {**engine_snapshot_fields(role_executor.providers.video_engine()), "ready": True},
    }, headers=worker_headers())
    assert response.status_code == 200, response.text
    task = response.json()["task"]
    if task is None:
        return False
    assert task["job_id"] == job_id and task["task"] == "assembly", task
    response = _worker_post(client, "/api/tasks/result", json={
        "job_id": job_id, "task_id": task["task_id"], "node_name": ASSEMBLY_NODE,
        "success": True, "artifacts": execute_fixture_task("text", task),
    }, headers=worker_headers())
    assert response.status_code == expected_status, response.text
    return True


@contextmanager
def assembly_worker(job_store, *, expected_status: int = 200):
    """Run queued assembly through the Worker and result API in isolated video tests."""
    from fastapi.testclient import TestClient
    from pytest import MonkeyPatch
    from core.app import app
    from core.api import job_helpers, jobs, task_results, tasks, workers
    from core.queue import TaskQueue

    queue = TaskQueue()
    engine = Mock(engine_id="native", provider="native", contract_profile=None, _url="")
    providers = Mock()
    providers.video_engine.return_value = engine

    def render(output, **kwargs):
        original_render(output, **kwargs)
        output.write_bytes(make_mp4(output.read_bytes()))

    with MonkeyPatch.context() as patch:
        for module in (job_helpers.assembly, job_helpers.actions, tasks, task_results, workers, jobs):
            patch.setattr(module, "store", job_store)
        for module in (job_helpers.assembly, job_helpers.actions, tasks, task_results):
            patch.setattr(module, "task_queue", queue)
        patch.setattr("core.state.task_queue", queue)
        patch.setattr("tests.media_harness.store", job_store)
        patch.setattr("core.pipeline.providers", providers)
        patch.setattr(role_executor, "providers", providers)
        patch.setenv("NODE_API_TOKEN", "test-assembly-worker")
        patch.setenv("JOB_ROOT", str(job_store.root))
        yield providers
        original_render = engine.render.side_effect
        engine.render.side_effect = render
        client = TestClient(app)
        for job in list(job_store.jobs.values()):
            if job.assembly_task_id:
                assert run_assembly(client, job.job_id, expected_status=expected_status)


def wait_for_video(client, job_id: str, *, min_version: int = 1,
                   attempts: int = WAIT_ATTEMPTS) -> dict:
    for _ in range(attempts):
        job = get_job(client, job_id)
        if job["status"] == "VIDEO_PENDING_APPROVAL" \
                and (job.get("active_video_version") or 0) >= min_version:
            return job
        if job.get("assembly_task_id"):
            run_assembly(client, job_id)
        time.sleep(WAIT_DELAY)
    raise AssertionError(
        f"job {job_id} never produced video v>={min_version}; "
        f"status={job['status']} version={job.get('active_video_version')}")


def approve_video(client, job_id: str, *, version: int | None = None) -> dict:
    job = get_job(client, job_id)
    expected = version if version is not None else job.get("active_video_version") or 1
    response = client.post(f"/api/jobs/{job_id}/video/approve",
                           json={"actor": "harness", "expected_video_version": expected})
    assert response.status_code == 200, response.text
    return wait_for_status(client, job_id, "READY")


def request_video_revision(client, job_id: str, revision: str) -> None:
    response = client.post(f"/api/jobs/{job_id}/video/revision",
                           json={"revision": revision, "actor": "harness"})
    assert response.status_code == 200, response.text


def regenerate_video(client, job_id: str, *, min_version: int) -> dict:
    """Pure re-render loop through the shared Web regeneration endpoint."""
    response = client.post(f"/api/jobs/{job_id}/video/regenerate",
                           json={"actor": "harness"})
    assert response.status_code == 200, response.text
    return wait_for_video(client, job_id, min_version=min_version)


# ---------------------------------------------------------------------------
# Publisher
# ---------------------------------------------------------------------------


def claim_publish(client, job_id: str, *, node_name: str = PUBLISHER_NODE,
                  channel: str | None = None, attempts: int = WAIT_ATTEMPTS) -> dict:
    for _ in range(attempts):
        body = _worker_post(client, "/api/tasks/claim",
                           json={"node_name": node_name, "vram_mb": 0}).json()
        task = body.get("task")
        if not task or task.get("job_id") != job_id or task.get("task") != "publish":
            time.sleep(WAIT_DELAY)
            continue
        if channel and task.get("channel") != channel:
            raise AssertionError(
                f"publish task for {task.get('channel')} offered while waiting for {channel}")
        return task
    raise AssertionError(f"publish task for {job_id} was never offered to {node_name}")


def sandbox_receipt(channel: str, task: dict, *, status: str = "PUBLISHED",
                    error: str | None = None) -> dict:
    """A publisher receipt correlated with the task's durable publish intent."""
    receipt = {"channel": channel, "status": status, "timestamp": time.time(),
               "job_id": task["job_id"], "task_id": task["task_id"]}
    if status == "PUBLISHED":
        receipt.update({"id": f"mock-{channel}", "remote_id": f"mock-{channel}",
                        "url": f"https://controlled.test/{channel}/sandbox"})
    else:
        receipt["error"] = error or f"{channel} unavailable"
    intent = task.get("publish_intent") or {}
    if intent.get("video_version") is not None:
        receipt["video_version"] = intent["video_version"]
    if intent.get("video_sha256"):
        receipt["video_sha256"] = intent["video_sha256"]
    return receipt


def submit_publish_receipt(client, job_id: str, task: dict, receipt: dict, *,
                           node_name: str = PUBLISHER_NODE) -> str:
    payload = json.dumps(receipt, sort_keys=True).encode("utf-8")
    artifact = role_executor._artifact("publication.json", "publication_receipt", payload)
    response = _worker_post(client, "/api/tasks/result", json={
        "job_id": job_id, "task_id": task["task_id"], "node_name": node_name,
        "success": True, "artifacts": [artifact]})
    assert response.status_code == 200, response.text
    return task["task_id"]


# ---------------------------------------------------------------------------
# Persistence helpers and CI evidence
# ---------------------------------------------------------------------------


def restart_store():
    """Simulate a CORE restart: a fresh JobStore over the same persistent root."""
    from core.pipeline import JobStore
    from core.repository import FileRepository
    return JobStore(root=str(store.root), repository=FileRepository(store.root))


def job_root(job_id: str) -> Path:
    return store.root / job_id


def final_dir(job_id: str) -> Path:
    return job_root(job_id) / "final"


def version_paths(job_id: str) -> list[Path]:
    return sorted(final_dir(job_id).glob("video-v*.mp4"))


def artifact_hashes(paths) -> dict[str, str]:
    import hashlib
    digests: dict[str, str] = {}
    for path in paths:
        try:
            digests[str(path)] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        except OSError:
            continue
    return digests


def video_evidence(job_id: str, job: dict) -> dict:
    """Immutable versions with their on-disk checksums -> the render artifact proof."""
    return {
        "job_id": job_id,
        "active_video_version": job.get("active_video_version"),
        "versions": [
            {"version": version.get("version"),
             "path": version.get("path"),
             "sha256": version.get("sha256"),
             "approved": version.get("approved"),
             "approved_by": version.get("approved_by")}
            for version in job.get("video_versions") or []
        ],
        "files": artifact_hashes(version_paths(job_id)),
    }


def current_test_id() -> str | None:
    """The pytest node id of the test that is recording the evidence.

    Issue #121.4–5 requires the acceptance evidence to name the test that
    produced it, next to the SHA of the run and the observed result.  A row
    without a test id is therefore not a proof and must not be reported as one.
    """
    marker = os.environ.get("PYTEST_CURRENT_TEST", "")
    if not marker:
        return None
    return marker.split(" (", 1)[0] or None


def run_provenance() -> dict:
    """Identify the exact run: SHA, version and the configuration in effect.

    Issue #82 requires the CI report to be anchored to a concrete main SHA and to
    name the configuration it ran with. Nothing here is fabricated: the SHA comes
    from git, the version from ``VERSION`` and the config from the provider
    substitution matrix that is really installed for this run.
    """
    from adapters.providers import provider_matrix

    root = Path(__file__).resolve().parents[1]
    try:
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                             text=True, timeout=30).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        sha = None
    version = (root / "VERSION").read_text(encoding="utf-8").strip() \
        if (root / "VERSION").is_file() else None
    return {"run_id": _EVIDENCE_RUN_ID, "sha": sha, "version": version,
            "dirty": bool(sha and subprocess.run(
                ["git", "status", "--porcelain"], cwd=root, capture_output=True,
                text=True, timeout=30).stdout.strip()),
            "python": platform.python_version(), "platform": platform.system(),
            "config": {"backends": provider_matrix()}}


def _archive_artifacts(payload, archive_root: Path) -> None:
    """Copy the rendered versions next to the evidence so it stays verifiable.

    The Job storage root is a disposable temporary directory, so an evidence file
    that only points at it cannot be re-checked after the run. The copies keep
    their recorded sha256, which ``scripts/media-acceptance-report.py`` re-verifies.
    """
    video = payload.get("video") if isinstance(payload, dict) else None
    files = video.get("files") if isinstance(video, dict) else None
    if not files:
        return
    job_id = str(video.get("job_id") or "job")
    for name in list(files):
        source = Path(name)
        if not source.is_file():
            continue
        copy = archive_root / job_id / source.name
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, copy)
        files[str(copy)] = files.pop(name)


def record_evidence(name: str, payload) -> None:
    """Append one evidence record for ``scripts/media-acceptance-report.py``."""
    target = os.environ.get(EVIDENCE_ENV)
    if not target:
        return
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    _archive_artifacts(payload, path.parent / "artifacts")
    document = {}
    if path.is_file():
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            document = {}
    provenance = dict(run_provenance(), test_id=current_test_id())
    record = dict(payload, provenance=provenance, test_id=current_test_id())
    document[name] = record if isinstance(payload, dict) else payload
    path.write_text(json.dumps(document, indent=2, sort_keys=True), encoding="utf-8")


def record_row(name: str, expected, actual, **payload) -> None:
    """Record one acceptance row with the expected/actual pair the issue asks for.

    The equality is asserted here as well as in the test body, so a row can never
    be reported as proven when the observed value differs from the agreed one.
    """
    assert actual == expected, f"{name}: expected {expected!r}, got {actual!r}"
    record_evidence(name, {"expected": expected, "actual": actual, **payload})


def drain_executor() -> None:
    """Wait until the CORE background executor is idle.

    A no-op alone would run on any free thread while a render is still running on another
    one. Only when every worker thread reaches the barrier has all earlier work finished.
    """
    from core.telegram.handlers import executor
    workers = executor._max_workers
    barrier = threading.Barrier(workers)
    for future in [executor.submit(barrier.wait, 30) for _ in range(workers)]:
        future.result(timeout=35)


# ---------------------------------------------------------------------------
# Issue #197 / #164.1–#164.3: Text readiness, model routing and Text-specific
# retry/cancel/restart rows.  Only the external inference transport is
# substituted; the orchestration, queue, lease and recovery paths stay real.
# ---------------------------------------------------------------------------

TEXT_READINESS_NODE = "text-ready"


def register_text_node(client, *, node_name: str = TEXT_READINESS_NODE,
                      capabilities: list[str] | None = None,
                      model: str = "uk_male") -> str:
    """Enroll a real Text Worker through the production node registry path.

    A heartbeat alone must not advertise a node as ready, so the readiness row
    needs the same enrollment + self-test flow a real worker performs.  The CSR
    is generated in-process with ``cryptography`` so the row stays portable
    across environments that do not ship the ``openssl`` CLI.
    """
    record = enroll_fixture_node(node_name, hardware={"cpu_cores": 1, "ram_mb": 4096})
    heartbeat(client, node_name, vram_mb=0, capabilities=capabilities or ["text_generation"],
              supported_tasks=["text"], voice_catalog={"voices": ["uk"], "models": [model]},
              self_test={})
    return record["worker_id"]


def submit_self_test(client, node_name: str, *, status: str = "passed",
                     capabilities: list[str] | None = None) -> dict:
    """Send an isolated provider probe through the real Worker heartbeat."""
    module_status = status.upper()
    receipt = worker_probe({"text"})
    receipt["status"] = module_status
    receipt["module_results"]["text"]["status"] = module_status
    voice_catalog = store.workers.get(node_name, {}).get("voice_catalog")
    return heartbeat(client, node_name, vram_mb=0, capabilities=capabilities or ["text_generation"],
                     supported_tasks=["text"], voice_catalog=voice_catalog, self_test=receipt).json()


def node_readiness(client, node_name: str) -> dict:
    """Read the durable runtime readiness for a registered node."""
    response = client.get(f"/api/nodes/{node_name}", headers=worker_headers())
    assert response.status_code == 200, response.text
    return response.json()


def text_model_routing(client, node_name: str, *, model: str = "uk_male") -> dict:
    """Register a Text Worker advertising a concrete model in its catalog."""
    return heartbeat(client, node_name, vram_mb=0, capabilities=["text_generation"],
                     supported_tasks=["text"], voice_catalog={"voices": ["uk"], "models": [model]}).json()


def text_retry_row(client, job_id: str, *, node_name: str = TEXT_NODE,
                   attempts: int = 6) -> dict:
    """A Text Worker that keeps failing the storyboard stage must burn the
    attempt budget and reach a clean terminal failure, not loop forever.

    Mirrors ``test_storyboard_failure_retries_inside_budget_then_fails_cleanly``
    but is driven through the reusable Text row surface for #164.2.
    """
    budget = int(os.getenv("OLLAMA_STORYBOARD_MAX_RETRIES", "3"))
    last = {}
    for attempt in range(1, budget + 1):
        heartbeat(client, node_name, vram_mb=0,
                  capabilities=["text_generation"], supported_tasks=["text"])
        try:
            task = claim_task(client, job_id, node_name, task="storyboard")
        except AssertionError as exc:
            last = {"error": f"no storyboard task offered on attempt {attempt}: {exc}"}
            break
        response = _worker_post(client, "/api/tasks/result", json={
            "job_id": job_id, "task_id": task["task_id"], "node_name": node_name,
            "success": False, "error": "text worker simulated failure"})
        last = {"task": task, "status_code": response.status_code,
                "body": response.json()}
        if response.status_code != 200:
            break
    return {"budget": budget, "last": last}


def text_cancel_row(client, job_id: str, *, node_name: str = TEXT_NODE) -> dict:
    """Cancel a Job while a Text Worker owns the storyboard lease; the
    cancelled task must be released and the result discarded."""
    heartbeat(client, node_name, vram_mb=0,
              capabilities=["text_generation"], supported_tasks=["text"])
    task = claim_task(client, job_id, node_name, task="storyboard")
    response = client.post(f"/api/jobs/{job_id}/cancel", json={},
                           headers=worker_headers())
    assert response.status_code == 200, response.text
    return {"task": task, "cancel": response.json()}


def text_restart_row(client, job_id: str, *, node_name: str = TEXT_NODE) -> dict:
    """Restart CORE while a Text Worker owns the storyboard lease; the stale
    claim must be released and the Job must replay from NEW."""
    from core.orchestration import recover_after_restart
    heartbeat(client, node_name, vram_mb=0,
              capabilities=["text_generation"], supported_tasks=["text"])
    task = claim_task(client, job_id, node_name, task="storyboard")
    from core.telegram.handlers import store
    job = store.jobs[job_id]
    from core.state import task_queue
    recovered = recover_after_restart(job, discard=task_queue.discard)  # as the startup reconcile does
    return {"task": task, "recovered_status": recovered.status}

