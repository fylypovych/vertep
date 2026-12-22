"""Regressions #655/#657: the stock Worker main loop and authenticated CORE control."""
import base64
import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from core import provider_switch
from core.deployment_plan import create_modular_plan, deployment_services
from core.version import application_version
from tests.media_harness import enroll_fixture_node, make_wav
from tests.test_provider_switch import _live_core
from worker import service


def _configure_worker(monkeypatch, tmp_path, capabilities, tasks):
    monkeypatch.setenv("CORE_ADDRESS", "http://core.test")
    monkeypatch.setenv("NODE_NAME", "test-worker")
    monkeypatch.setenv("NODE_CONFIG_PATH", str(tmp_path / "node-credentials.json"))
    monkeypatch.setattr(service, "gpu_info", lambda: {
        "gpu_available": False, "gpu_name": "none", "vram_mb": 0})
    monkeypatch.setattr(service, "host_metrics", lambda: {})
    monkeypatch.setattr(service, "worker_self_test", lambda *_: {"status": "PASSED", "module_results": {}})
    monkeypatch.setattr(service, "detect_hardware_capabilities", lambda *_: capabilities)
    monkeypatch.setattr(service, "supported_tasks", lambda: tasks)
    monkeypatch.setattr(service, "enroll", lambda *_: "worker-token")
    monkeypatch.setattr(service, "renew_if_needed", lambda *_: "worker-token")
    monkeypatch.setattr(service, "refresh_node_token", lambda *_: "worker-token")
    monkeypatch.setattr(service, "text_model_catalog", lambda: [])
    monkeypatch.setattr("worker.module_runtime.inventory", lambda: [])
    monkeypatch.setattr("worker.application_supervisor.enabled", lambda: False)


class StopWorker(BaseException):
    pass


def test_dynamic_claim_conflict_does_not_starve_heartbeat_or_static_tasks(monkeypatch, tmp_path):
    """The actual service.main sees a 409 racing mode disable and then claims again.

    A running static Task spans a mode switch; one result, not a second lease.
    The mocked HTTP transport retains httpx's real raise_for_status behaviour.
    """
    _configure_worker(monkeypatch, tmp_path, ["text_generation"], ["script"])
    requests, heartbeats, executed, results = [], [], [], []
    mode = "static"
    raced = False
    next_task = False
    static_seen_after_conflict = False
    release = threading.Event()
    entered = threading.Event()
    finished = threading.Event()

    def generator(_adapter, task, node):
        executed.append(task["task_id"])
        entered.set()
        try:
            assert release.wait(5)
            return {"job_id": task["job_id"], "task_id": task["task_id"],
                    "node_name": node, "success": True, "artifacts": []}
        finally:
            finished.set()

    def core(request):
        nonlocal mode, raced, next_task, static_seen_after_conflict
        path = request.url.path
        requests.append(path)
        payload = json.loads(request.content)
        if path == "/api/workers/heartbeat":
            heartbeats.append(payload)
            if payload["status"] == "READY" and not raced:
                mode = "dynamic"
            elif raced and mode == "static":
                static_seen_after_conflict = True
            return httpx.Response(200, json={
                "workflow_execution_enabled": mode == "dynamic",
                "configuration": {"allowed_capabilities": ["text_generation"]}})
        if path == "/api/tasks/claim":
            if static_seen_after_conflict and not next_task:
                next_task = True
                return httpx.Response(200, json={"task": {
                    "job_id": "job-static", "task_id": "script-1", "task": "script"}})
            return httpx.Response(200, json={"task": None})
        if path == "/api/tasks/claim/workflow":
            if not raced:
                # The mode changes after the last heartbeat response.
                raced = True
                mode = "static"
                return httpx.Response(409, json={"detail": "Workflow templates are not configured"})
            if mode == "static":
                return httpx.Response(409, json={"detail": "Workflow templates are not configured"})
            return httpx.Response(200, json={"task": None})
        if path == "/api/tasks/renew":
            return httpx.Response(200, json={"renewed": True})
        if path == "/api/tasks/result":
            results.append(payload)
            return httpx.Response(200, json={"accepted": True})
        return httpx.Response(200, json={})

    def handler(request):
        if request.url.path.startswith("/api/tasks/cancellations"):
            requests.append(request.url.path)
            return httpx.Response(200, json=[])
        return core(request)

    real_client = httpx.Client
    monkeypatch.setattr(service.httpx, "Client", lambda **kwargs:
                        real_client(transport=httpx.MockTransport(handler), **kwargs))
    monkeypatch.setattr(service, "execute_task", generator)
    ticks = 0

    def pause(_):
        nonlocal mode, ticks
        ticks += 1
        if entered.is_set() and not release.is_set():
            # Switch during a leased task, allowing it to complete naturally.
            mode = "dynamic"
            if any(beat.get("current_task") == "script-1" for beat in heartbeats):
                mode = "static"
                release.set()
        if results and heartbeats[-1]["status"] == "READY":
            raise StopWorker()
        if ticks >= 60:
            raise StopWorker()
        time.sleep(0.01)

    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=time.monotonic, sleep=pause))
    try:
        with pytest.raises(StopWorker):
            service.main()
    finally:
        release.set()
        if entered.is_set():
            assert finished.wait(2)

    assert raced and next_task, requests
    stale = requests.index("/api/tasks/claim/workflow")
    assert "/api/workers/heartbeat" in requests[stale + 1:]
    assert requests.count("/api/tasks/claim/workflow") == 1
    assert executed == ["script-1"]
    assert [r["task_id"] for r in results] == ["script-1"]
    assert any(beat["status"] == "BUSY" and beat["current_task"] == "script-1" for beat in heartbeats)
    assert heartbeats[-1]["status"] == "READY" and not heartbeats[-1].get("current_task")


@contextlib.contextmanager
def _tts_runtime(ready: bool):
    """Real HTTP contract of the external TTS service; no physical model needed."""
    audio = make_wav()
    syntheses = []

    class Handler(BaseHTTPRequestHandler):
        def answer(self, status, body):
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            if self.path == "/voices":
                self.answer(200, {"voices": [{"id": "uk"}], "languages": ["uk"],
                                  "providers": ["piper"] if ready else ["espeak-ng"]})
            elif self.path == "/api/tags":
                self.answer(200, {"models": []})
            else:
                self.answer(200, {"status": "HEALTHY"})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/synthesize":
                syntheses.append(body)
                if ready:
                    self.answer(200, {"audio_base64": base64.b64encode(audio).decode(), "engine": "piper",
                                      "mime_type": "audio/wav"})
                else:
                    self.answer(503, {"error": "Provider unavailable"})
            else:
                self.answer(200, {"response": "OK"})

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", audio, syntheses
        finally:
            server.shutdown()
            thread.join(timeout=3)


def _until(predicate, process, log, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end and process.poll() is None:
        if predicate():
            return
        time.sleep(0.05)
    pytest.fail("Worker did not reach expected state: " + log.read_text(encoding="utf-8")[-5000:])


@pytest.mark.parametrize("piper_ready", [True, False])
def test_stock_worker_applies_and_acknowledges_tts_revision_between_photo_polls(
        monkeypatch, tmp_path, piper_ready):
    """None -> Piper with an idle Voice+Publisher stock Worker.

    Real process boundary, real CORE heartbeat, provider switch and preview
    routes, and loopback TTS runtime. No manual apply/restart/heartbeat shim.
    """
    from core import state
    from core.node_registry import set_node_capabilities

    core_config = tmp_path / "core-config"
    core_config.mkdir()
    (core_config / "installation.json").write_text('{"completed_at":"2026-01-01"}')
    (core_config / "users.json").write_text("{}")
    monkeypatch.setenv("CONFIG_ROOT", str(core_config))
    monkeypatch.setenv("TTS_PROVIDER", "none")
    monkeypatch.setenv("PROVIDER_ACTIVATION_TIMEOUT_SECONDS", "6")
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.delenv("WORKFLOW_DEFINITIONS_ROOT", raising=False)
    monkeypatch.setenv("VERTEP_MODULE_LIFECYCLE_ROOT", str(tmp_path / "lifecycle"))
    monkeypatch.setenv("VERTEP_MODULE_PLACEMENT_FILE", str(tmp_path / "placement.json"))
    node = "voice-publisher-657"
    with _tts_runtime(piper_ready) as (runtime, audio, synthesis), _live_core() as (base, auth):
        monkeypatch.setenv("TTS_URL", runtime)
        monkeypatch.setenv("PIPER_URL", runtime)
        credentials = enroll_fixture_node(node)
        set_node_capabilities(node, ["speech_synthesis", "publishing"])

        worker_dir = tmp_path / "worker"
        worker_dir.mkdir()
        plan = create_modular_plan(deployment_services(), "worker", application_version(), ["audio", "publisher"])
        (worker_dir / "deployment-plan.json").write_text(json.dumps(plan))
        (worker_dir / "node-credentials.json").write_text(json.dumps({"jwt": credentials["jwt"]}))
        snapshot = worker_dir / "worker-provider-config.json"
        snapshot.write_text(json.dumps({"config": {}, "revision": provider_switch.provider_config_revision({})}), encoding="utf-8")
        env = {**os.environ, "NODE_NAME": node, "CORE_ADDRESS": base, "NODE_CONFIG_PATH": str(worker_dir / "node-credentials.json"),
               "CONFIG_ROOT": str(worker_dir), "LOG_ROOT": str(worker_dir / "logs"), "TTS_PROVIDER": "none", "TTS_URL": runtime,
               "TTS_HEALTH_URL": runtime + "/health", "PUBLISHER_HEALTH_URL": runtime + "/health",
               "OLLAMA_URL": runtime, "WORKER_POLL_INTERVAL_SECONDS": "0.05",
               "VERTEP_APPLICATION_MODULES": "false", "VERTEP_VERSION": application_version(),
               "WORKER_REQUIRE_GPU": "false", "VERTEP_MODULE_ROOT": str(worker_dir / "modules")}
        for key in ("REGISTRATION_TOKEN", "PIPER_URL", "CORE_CA_PATH"):
            env.pop(key, None)
        log = worker_dir / "worker.log"
        with log.open("w") as stream:
            process = subprocess.Popen([sys.executable, "-m", "worker.service"],
                                       cwd=Path(__file__).resolve().parents[1], env=env,
                                       stdout=stream, stderr=stream)
            try:
                def worker():
                    return state.store.workers.get(node, {})

                _until(lambda: (worker().get("status") == "READY"
                                and {"publishing", "speech_synthesis"} <= set(worker().get("capabilities", []))
                                and bool(worker().get("provider_config_revision"))
                                and worker().get("self_test", {}).get("module_results", {}).get("audio", {}).get("reason") == "tts_disabled"),
                       process, log)
                before = worker()["last_seen"]
                response = httpx.post(base + "/api/settings/providers/tts",
                                      headers={"Authorization": auth}, json={"backend": "piper"}, timeout=20)
                assert worker()["last_seen"] != before
                if piper_ready:
                    assert response.status_code == 200, response.text
                    applied = json.loads(snapshot.read_text())
                    assert applied["config"]["TTS_PROVIDER"] == "piper"
                    assert applied["revision"] == worker()["provider_config_revision"]
                    assert applied["revision"] == provider_switch.provider_config_revision()
                    assert worker()["self_test"]["module_results"]["audio"]["status"] == "PASSED"
                    preview = httpx.post(base + "/api/models/voices/preview",
                                         headers={"Authorization": auth}, json={"text": "Test", "voice": "uk"}, timeout=20)
                    assert preview.status_code == 200, preview.text
                    assert preview.content == audio and preview.headers["content-type"].startswith("audio/wav")
                    assert len(synthesis) == 1 and synthesis[0]["provider"] == "piper"
                else:
                    assert response.status_code == 409, response.text
                    assert provider_switch.provider_activation()["status"] == "ROLLED_BACK"
                    _until(lambda: worker().get("provider_config", {}).get("TTS_PROVIDER") == "none"
                           and not worker().get("provider_activation_error"), process, log)
                    assert json.loads(snapshot.read_text())["config"].get("TTS_PROVIDER") == "none"
                    assert worker()["status"] == "READY"
                    assert not synthesis
                assert process.poll() is None
            finally:
                process.terminate()
                process.wait(timeout=10)
        provider_switch.reset_provider_registry()
