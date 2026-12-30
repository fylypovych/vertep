"""Tests for #544 (i.0.0.5.44): local faster-whisper STT service, STTProvider, and Worker execution."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from adapters.providers import FasterWhisperProvider, STTProvider, get_providers, provider_matrix
from core.outbound_only import inbound_port_violations
from services import stt_service
from core.protocol.task import PROTOCOL_VERSION
from core.version import WORKER_API, application_version
from tests.media_harness import enroll_fixture_node, execute_fixture_task, heartbeat, node_worker_headers, worker_probe

ROOT = Path(__file__).resolve().parents[1]


class _FakeWhisperModel:
    last_call: dict = {}

    def __init__(self, model_name, device="cpu", compute_type="int8", download_root=None):
        self.model_name = model_name
        self.device = device
        self.compute_type = compute_type
        self.download_root = download_root

    def transcribe(self, audio_path: str, language=None, vad_filter=True):
        data = Path(audio_path).read_bytes()
        _FakeWhisperModel.last_call = {
            "size": len(data),
            "language": language,
            "vad_filter": vad_filter,
            "model": self.model_name,
        }
        segments = [
            SimpleNamespace(start=0.0, end=1.45, text=" Привіт, Україно! "),
            SimpleNamespace(start=1.5, end=2.8, text=" Тест розпізнавання. "),
        ]
        info = SimpleNamespace(language=language or "uk", language_probability=0.9876, duration=2.8)
        return iter(segments), info


def test_stt_service_health_and_transcribe_uk_and_auto(monkeypatch):
    stt_service._model_cache.clear()
    monkeypatch.setattr(stt_service, "_whisper_model_class", lambda: _FakeWhisperModel)
    client = TestClient(stt_service.app)

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "HEALTHY"
    assert health.json()["engine"] == "faster-whisper"

    sample_wav = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32
    expected_sha = hashlib.sha256(sample_wav).hexdigest()
    b64 = base64.b64encode(sample_wav).decode("ascii")

    # Explicit Ukrainian language
    resp_uk = client.post(
        "/transcribe",
        json={"audio_base64": b64, "filename": "clip.wav", "language": "uk", "model": "small"},
    )
    assert resp_uk.status_code == 200
    body = resp_uk.json()
    assert body["format"] == "stt_contract/v1"
    assert body["engine"] == "faster-whisper"
    assert body["language"] == "uk"
    assert body["text"] == "Привіт, Україно! Тест розпізнавання."
    assert len(body["segments"]) == 2
    assert body["segments"][0]["start"] == 0.0
    assert body["audio_sha256"] == expected_sha
    assert _FakeWhisperModel.last_call["language"] == "uk"

    # Auto language detection
    resp_auto = client.post("/transcribe", json={"audio_base64": b64, "filename": "voice.ogg", "language": "auto"})
    assert resp_auto.status_code == 200
    assert resp_auto.json()["language"] == "uk"
    assert _FakeWhisperModel.last_call["language"] is None


def test_stt_service_fail_closed_validation_and_unavailable_backend(monkeypatch):
    stt_service._model_cache.clear()
    monkeypatch.setattr(stt_service, "_whisper_model_class", lambda: None)
    client = TestClient(stt_service.app)

    assert client.get("/health").status_code == 503
    sample_b64 = base64.b64encode(b"RIFFWAVE").decode("ascii")
    assert client.post("/transcribe", json={"audio_base64": sample_b64}).status_code == 503

    monkeypatch.setattr(stt_service, "_whisper_model_class", lambda: _FakeWhisperModel)
    assert client.post("/transcribe", json={"audio_base64": "!!!not-base64!!!"}).status_code == 422
    assert client.post("/transcribe", json={"audio_base64": sample_b64, "filename": "bad.exe"}).status_code == 422
    assert client.post("/transcribe", json={"audio_base64": sample_b64, "language": "12345"}).status_code == 422
    assert client.post("/transcribe", json={"audio_base64": sample_b64, "model": "../escape"}).status_code == 422


def test_faster_whisper_provider_and_registry(monkeypatch, tmp_path):
    audio_file = tmp_path / "sample.wav"
    audio_bytes = b"RIFF\x00\x00\x00\x00WAVE"
    audio_file.write_bytes(audio_bytes)
    expected_sha = hashlib.sha256(audio_bytes).hexdigest()

    monkeypatch.delenv("STT_URL", raising=False)
    assert FasterWhisperProvider().configured() is False

    monkeypatch.setenv("STT_URL", "http://stt:8099")
    reg = get_providers()
    prov = reg.stt("faster-whisper")
    assert isinstance(prov, STTProvider)
    assert isinstance(prov, FasterWhisperProvider)
    assert prov.configured() is True
    assert provider_matrix()["stt"]["backend"] == "faster-whisper"
    assert provider_matrix()["stt"]["configured"] is True

    captured = {}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "format": "stt_contract/v1",
                "engine": "faster-whisper",
                "model": "small",
                "language": "uk",
                "language_probability": 0.99,
                "duration": 1.5,
                "text": "Добрий день",
                "segments": [{"id": 0, "start": 0.0, "end": 1.5, "text": "Добрий день"}],
                "audio_sha256": expected_sha,
            }

    def fake_post(url, json=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        return _Resp()

    monkeypatch.setattr(httpx, "post", fake_post)
    result = prov.transcribe(audio_file, language="uk", model="small")
    assert captured["url"] == "http://stt:8099/transcribe"
    assert captured["json"]["language"] == "uk"
    assert result["text"] == "Добрий день"
    assert result["audio_sha256"] == expected_sha


def test_worker_executes_stt_through_execute_role_task_and_enforces_module_auth(monkeypatch):
    stt_service._model_cache.clear()
    monkeypatch.setattr(stt_service, "_whisper_model_class", lambda: _FakeWhisperModel)
    client = TestClient(stt_service.app)

    def fake_post(url, json=None, timeout=None):
        assert url.endswith("/transcribe")
        return client.post("/transcribe", json=json)

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setenv("STT_URL", "http://stt:8099")

    sample_wav = b"RIFF\x10\x00\x00\x00WAVEfmt " + b"\x01" * 16
    task = {
        "task": "stt",
        "scene_id": "scene-1",
        "filename": "scene-1.wav",
        "language": "uk",
        "audio_base64": base64.b64encode(sample_wav).decode("ascii"),
    }

    artifacts = execute_fixture_task("audio", task)
    assert len(artifacts) == 1
    art = artifacts[0]
    assert art["kind"] == "transcript"
    assert art["filename"] == "transcript-scene-1.json"
    assert art["contract"]["format"] == "stt_contract/v1"
    assert art["contract"]["engine"] == "faster-whisper"
    assert art["contract"]["audio_sha256"] == hashlib.sha256(sample_wav).hexdigest()
    parsed = json.loads(base64.b64decode(art["data_base64"]).decode("utf-8"))
    assert parsed["text"] == "Привіт, Україно! Тест розпізнавання."

    # Worker without audio cannot execute stt
    with pytest.raises(PermissionError):
        execute_fixture_task("backup", task)


def test_stt_dockerfile_and_compose_profile_preserve_outbound_only():
    dockerfile = (ROOT / "docker" / "stt" / "Dockerfile").read_text(encoding="utf-8")
    assert "faster-whisper==1.2.1 av==16.1.0" in dockerfile
    for key in ("HF_HOME", "HF_HUB_CACHE", "HF_XET_CACHE", "XDG_CACHE_HOME"):
        assert key + "=/data/models/stt/" in dockerfile
    assert "USER 10001:10001" in dockerfile
    assert "uvicorn" in dockerfile
    assert "services.stt_service:app" in dockerfile

    compose_path = ROOT / "deploy" / "docker-compose.yml"
    compose_text = compose_path.read_text(encoding="utf-8")
    assert 'profiles: ["stt"]' in compose_text
    assert "http://localhost:8099/health" in compose_text
    stt_block = compose_text.split("  stt:\n", 1)[1].split("  lora-trainer:", 1)[0]
    assert "read_only: true" in stt_block and 'cap_drop: ["ALL"]' in stt_block
    for key in ("HF_HOME", "HF_HUB_CACHE", "HF_XET_CACHE", "XDG_CACHE_HOME"):
        assert key + ": /data/models/stt/" in stt_block
    # Ensure compose remains compliant with outbound-only policy
    violations = inbound_port_violations(compose_path)
    assert violations == [], f"Outbound-only violations: {violations}"

    # Release workflow, bootstrap, and runtime-env updater must ship stt in the signed image lock
    release_yml = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "name: stt" in release_yml and "docker/stt/Dockerfile" in release_yml
    bootstrap_sh = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
    assert "VERTEP_STT_IMAGE=$(optional_image stt)" in bootstrap_sh
    updater = (ROOT / "scripts" / "update-runtime-env.py").read_text(encoding="utf-8")
    assert '"stt": "VERTEP_STT_IMAGE"' in updater


def test_dispatcher_routes_stt_tasks_only_to_speech_recognition_workers():
    from datetime import datetime, timezone
    from core.dispatcher import available_worker
    from core.models import Job, JobStatus

    now = datetime.now(timezone.utc).isoformat()
    job = Job(
        job_id="job-stt-1",
        topic="transcribe",
        character_id="c1",
        priority=5,
        status=JobStatus.NEW,
        task_type="stt",
        created_at=now,
    )
    voice_only = {
        "worker_api": WORKER_API, "protocol_version": PROTOCOL_VERSION, "version": application_version(),
        "node_name": "voice-only",
        "status": "READY",
        "capabilities": ["speech_synthesis"],
        "allowed_capabilities": ["speech_synthesis"],
        "self_test": {**worker_probe({'audio'}), "evidence": {"media_capabilities": []}},
        "tested_capabilities": ["speech_synthesis"],
        "supported_tasks": ["voice"],
        "last_seen": now,
    }
    voice_with_stt = {
        "worker_api": WORKER_API, "protocol_version": PROTOCOL_VERSION, "version": application_version(),
        "node_name": "voice-stt",
        "status": "READY",
        "capabilities": ["speech_synthesis", "speech_recognition"],
        "allowed_capabilities": ["speech_synthesis", "speech_recognition"],
        "self_test": {**worker_probe({'audio'}), "evidence": {"media_capabilities": ['speech_recognition']}},
        "tested_capabilities": ["speech_synthesis", "speech_recognition"],
        "supported_tasks": ["voice", "stt"],
        "last_seen": now,
    }
    assert available_worker([voice_only], job, task_type="stt") is None
    assert available_worker([voice_only, voice_with_stt], job, task_type="stt")["node_name"] == "voice-stt"


def test_core_dispatches_and_persists_transcription(monkeypatch):
    from core.app import app
    from core.artifacts import register_artifact
    from core.state import store

    monkeypatch.setenv("NODE_API_TOKEN", "stt-integration-token")
    monkeypatch.setenv("STT_URL", "http://stt:8099")
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "false")
    client = TestClient(app, headers={"x-vertep-token": "stt-integration-token"})
    job = store.create("Transcribe this job's audio", "did_samogon", 5)
    audio_path = store.root / job.job_id / "audio" / "input.wav"
    audio_path.write_bytes(b"RIFF\x10\x00\x00\x00WAVEfmt " + b"\x01" * 16)
    audio = register_artifact(job, store.root, audio_path, "audio")

    response = client.post(f"/api/jobs/{job.job_id}/transcriptions",
                           json={"artifact_id": audio.artifact_id, "language": "uk"})
    assert response.status_code == 202, response.text
    task_id = response.json()["task_id"]
    worker = {"node_name": "test-stt", "vram_mb": 0,
              "capabilities": ["speech_recognition"], "supported_tasks": ["stt"]}
    heartbeat(client, **worker)
    worker_client = TestClient(app, headers=node_worker_headers(worker["node_name"]))
    response = worker_client.post("/api/tasks/claim", json=worker)
    assert response.status_code == 200, response.text
    task = response.json()["task"]
    assert task["task_id"] == task_id
    assert base64.b64decode(task["audio_base64"]) == audio_path.read_bytes()

    assert worker_client.post("/api/tasks/renew", json={
        "node_name": "test-stt", "task_id": task_id,
    }).json() == {"renewed": True}
    stt_service._model_cache.clear()
    monkeypatch.setattr(stt_service, "_whisper_model_class", lambda: _FakeWhisperModel)
    runtime = TestClient(stt_service.app)
    monkeypatch.setattr(httpx, "post", lambda url, json, timeout: runtime.post("/transcribe", json=json))
    artifacts = execute_fixture_task("audio", task)
    body = {"job_id": job.job_id, "task_id": task_id, "success": True, "artifacts": artifacts}
    enroll_fixture_node("other-node")
    rejected = client.post("/api/tasks/result", json={**body, "node_name": "other-node"},
                           headers=node_worker_headers("other-node"))
    assert rejected.status_code == 409
    response = worker_client.post("/api/tasks/result", json={**body, "node_name": "test-stt"})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "COMPLETED"
    artifact_id = response.json()["artifact_id"]
    transcript = client.get(f"/api/jobs/{job.job_id}/artifacts/{artifact_id}/download")
    assert transcript.json()["text"] == "Привіт, Україно! Тест розпізнавання."


def test_stt_service_imports_in_isolated_dockerfile_context(tmp_path):
    import os
    import re
    import shutil
    import subprocess
    import sys

    dockerfile = (ROOT / "docker" / "stt" / "Dockerfile").read_text(encoding="utf-8")
    copied = re.findall(r"^COPY\s+(\S+)\s+/app/(\S+)\s*$", dockerfile, re.MULTILINE)
    assert copied, "docker/stt/Dockerfile must declare COPY instructions"
    for src, dst in copied:
        src_path = ROOT / src
        dst_path = tmp_path / dst
        if src_path.is_dir():
            shutil.copytree(src_path, dst_path)
        else:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_path, dst_path)

    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, "-c", "import services.stt_service as m; assert m.app is not None"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_691_audio_stt_opt_in_reaches_real_worker_and_respects_grants(monkeypatch, tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from core.app import app
    from core.artifacts import register_artifact
    from core.state import store
    from core.deployment_plan import create_modular_plan, deployment_services, verify_plan, sync_plan_for_release
    from core.node_registry import _node_record, set_node_capabilities
    from worker.node_role import node_capabilities, supported_tasks
    from worker.service import worker_self_test
    from worker.role_executor import execute_role_task
    from tests.media_harness import enroll_fixture_node, node_worker_headers
    from core.dispatcher import current_tested_capabilities

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass

        def send_json(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            assert self.path == "/health"
            self.send_json({"status": "HEALTHY"})

        def do_POST(self):
            assert self.path == "/transcribe"
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            raw = base64.b64decode(payload["audio_base64"])
            self.send_json({"format": "stt_contract/v1", "engine": "faster-whisper",
                            "model": "small", "language": "uk", "language_probability": 0.99,
                            "duration": 1.0, "text": "test transcription",
                            "segments": [{"id": 0, "start": 0.0, "end": 1.0, "text": "test transcription"}],
                            "audio_sha256": hashlib.sha256(raw).hexdigest()})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setenv("STT_URL", url)
        monkeypatch.setenv("TTS_HEALTH_URL", url + "/health")
        monkeypatch.setenv("TTS_PROVIDER", "mock")
        monkeypatch.setenv("NODE_CONFIG_PATH", str(tmp_path / "node-credentials.json"))
        monkeypatch.setenv("NODE_API_TOKEN", "stt-691-test")
        monkeypatch.delenv("REQUIRE_WORKER_SELF_TEST", raising=False)
        monkeypatch.setenv("COMPOSE_PROFILES", "stt")
        inventory = deployment_services()
        plan = create_modular_plan(inventory, "core", application_version(), ["audio"])
        assert verify_plan(plan) and "stt" in plan["services"]
        path = tmp_path / "deployment-plan.json"
        path.write_text(json.dumps(plan))
        assert "speech_recognition" in node_capabilities() and "stt" in supported_tasks()
        assert "speech_recognition" not in create_modular_plan(inventory, "core", application_version(), ["text"])["capabilities"]
        node = "stt-691-node"
        enroll_fixture_node(node)
        worker = TestClient(app, headers=node_worker_headers(node))
        client = TestClient(app, headers={"x-vertep-token": "stt-691-test"})
        job = store.create("STT 691", "did_samogon", 5)
        audio = store.root / job.job_id / "audio" / "input.wav"
        audio.write_bytes(b"RIFFWAVEtest")
        artifact = register_artifact(job, store.root, audio, "audio")
        queued = client.post(f"/api/jobs/{job.job_id}/transcriptions", json={"artifact_id": artifact.artifact_id, "language": "uk"})
        assert queued.status_code == 202, queued.text

        def report():
            caps = node_capabilities()
            receipt = worker_self_test({"gpu_available": False}, plan=json.loads(path.read_text()))
            payload = {"node_name": node, "version": application_version(), "worker_api": WORKER_API,
                       "protocol_version": PROTOCOL_VERSION, "status": "READY", "vram_mb": 0,
                       "capabilities": caps, "detected_capabilities": caps,
                       "supported_tasks": supported_tasks(), "self_test": receipt}
            response = worker.post("/api/workers/heartbeat", json=payload)
            assert response.status_code == 200, response.text
            return next(row for row in store.load_workers() if row["node_name"] == node)

        record = report()
        assert _node_record(node)["capabilities_managed"] is not True
        assert "speech_recognition" in current_tested_capabilities(record)
        # Re-read plan and produce a fresh receipt, as a restarted Worker does.
        assert "speech_recognition" in current_tested_capabilities(report())
        claimed = worker.post("/api/tasks/claim", json={"node_name": node, "vram_mb": 0,
                                "capabilities": node_capabilities(), "supported_tasks": supported_tasks()})
        assert claimed.status_code == 200, claimed.text
        task = claimed.json()["task"]
        assert task["task_id"] == queued.json()["task_id"]
        artifacts = execute_role_task(task)
        assert artifacts[0]["contract"]["audio_sha256"] == hashlib.sha256(audio.read_bytes()).hexdigest()
        result = worker.post("/api/tasks/result", json={"node_name": node, "job_id": job.job_id,
                             "task_id": task["task_id"], "success": True, "artifacts": artifacts})
        assert result.status_code == 200, result.text
        set_node_capabilities(node, ["speech_synthesis"])
        assert "speech_recognition" not in current_tested_capabilities(report())
        monkeypatch.delenv("STT_URL")
        monkeypatch.delenv("COMPOSE_PROFILES")
        disabled = create_modular_plan(inventory, "core", application_version(), ["audio"])
        assert "stt" not in disabled["services"] and "speech_recognition" not in disabled["capabilities"]
        assert "speech_recognition" not in sync_plan_for_release(plan, inventory, application_version())["capabilities"]
        path.write_text(json.dumps(disabled))
        assert "stt" not in supported_tasks() and "speech_recognition" not in node_capabilities()
        assert "speech_recognition" not in current_tested_capabilities(report())
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=3)


def test_691_core_host_plan_hash_matches_persisted_stt_opt_in(monkeypatch, tmp_path):
    from core.deployment_plan import create_modular_plan, deployment_services, stt_selection_from_env_file
    host = tmp_path / ".env"
    monkeypatch.setenv("VERTEP_STT_HOST_ENV", str(host))
    monkeypatch.setenv("COMPOSE_PROFILES", "")  # stale container environment
    monkeypatch.setenv("STT_URL", "")
    catalog = deployment_services()
    for entry, expect_service, expect_cap in [
            ('COMPOSE_PROFILES="lab,stt"\n', True, True),
            ('STT_URL=https://speech.example.invalid\n', False, True),
            ('COMPOSE_PROFILES=lab\nSTT_URL=\n', False, False)]:
        host.write_text(entry)
        core = create_modular_plan(catalog, "core", application_version(), ["audio"])
        applied = create_modular_plan(catalog, "core", application_version(), ["audio"],
                                      stt=stt_selection_from_env_file(host))
        assert core == applied
        assert ("stt" in applied["services"]) is expect_service
        assert ("speech_recognition" in applied["capabilities"]) is expect_cap
