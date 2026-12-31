"""#679: the update verifier may accept only the current, measured idle drain."""
from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest
from fastapi.testclient import TestClient

from core import health_checks
from core.app import app
from core.repository import FileRepository
from core.state import store
from core.system_state import SystemState, dispatch_allowed, set_system_state
from core.version import application_version
from core.update_drain_readiness import legacy_drained_health_ready

OP = "a" * 32
NODE = "local-worker"
VERSION = application_version()


def _now():
    return datetime.now(timezone.utc)


def _status(phase="VERIFYING", **fields):
    return {"state": "RUNNING", "phase": phase, "action": "update", "request_id": OP,
            "updated_at": (_now() - timedelta(seconds=2)).isoformat(), **fields}


def _worker(**fields):
    return {"node_name": NODE, "node_id": NODE, "is_core_local": True,
            "status": "DRAINING", "desired_state": "DRAINING", "drain_operation_id": OP,
            "worker_api": 2, "version": VERSION, "runtime_status": "ONLINE",
            "last_seen": _now().isoformat(),
            "self_test": {"status": "PASSED", "checked_at": _now().isoformat(), "module_results": {}},
            **fields}


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    config = tmp_path / "config"
    update = config / "update"
    update.mkdir(parents=True)
    (config / "installation.json").write_text('{"completed_at":"now"}')
    (config / "deployment-plan.json").write_text(json.dumps({
        "schema": 2, "system_components": ["core", "worker"], "selected_modules": [],
        "services": ["core", "worker"]}))
    monkeypatch.setenv("CONFIG_ROOT", str(config))
    monkeypatch.setenv("UPDATE_STATE_DIR", str(update))
    monkeypatch.setenv("VERTEP_ROOT", str(tmp_path))
    (tmp_path / "VERSION").write_text(VERSION)
    monkeypatch.setenv("SYSTEM_STATE_BACKEND", "file")
    monkeypatch.setenv("NODE_NAME", NODE)
    monkeypatch.setenv("NODE_API_TOKEN", "test-679-worker-token")
    monkeypatch.setenv("NODE_MTLS_REQUIRED", "false")
    monkeypatch.setenv("CORE_ADDRESS", "")
    monkeypatch.setattr(health_checks, "check_docker", lambda: (True, "ok"))
    monkeypatch.setattr(health_checks, "check_postgres", lambda: (True, "ok"))
    monkeypatch.setattr(health_checks, "check_redis", lambda: (True, "ok"))
    monkeypatch.setattr(store, "repository", FileRepository(tmp_path / "storage"))
    monkeypatch.setattr(store, "root", tmp_path / "storage")
    monkeypatch.setattr(store, "workers", {})
    monkeypatch.setattr(store, "jobs", {})
    from core import runtime as runtime_module
    from core.api import system as system_api
    from core import node_registry
    monkeypatch.setattr(runtime_module, "_preparing", set())
    monkeypatch.setattr(node_registry, "registered_nodes", lambda: [])
    monkeypatch.setattr(system_api, "registered_nodes", lambda: [])
    monkeypatch.setattr(system_api.task_queue, "inflight_depth", lambda: 0)
    set_system_state(SystemState.NORMAL, "initial", None)
    client = TestClient(app)
    return client, update


def _write(update_dir, value):
    (update_dir / "status.json").write_text(json.dumps(value))


def _persist(worker):
    store.save_worker(worker)
    store.workers[NODE] = worker


def _heartbeat(client):
    return client.post("/api/workers/heartbeat", headers={"x-vertep-token": "test-679-worker-token"},
                       json={"node_name": NODE, "worker_api": 2, "version": VERSION, "status": "READY",
                             "self_test": {"status": "PASSED", "checked_at": _now().isoformat(),
                                           "module_results": {}}})


@pytest.mark.parametrize("phase,mode", [("VERIFYING", SystemState.UPDATING),
                                       ("RECOVERING", SystemState.UPDATING),
                                       ("RECOVERING", SystemState.RECOVERING)])
def test_real_health_entrypoint_and_resume_only_after_normal(runtime, phase, mode):
    client, update = runtime
    # Actual CORE heartbeat, then actual drain route. The rollback case also
    # represents a persisted UPDATING snapshot with the same operation id.
    assert _heartbeat(client).status_code == 200
    assert client.get("/api/health/ready").status_code == 200
    set_system_state(SystemState.MAINTENANCE, "drain", OP)
    assert client.post("/api/system/update/drain").status_code == 200
    assert _heartbeat(client).status_code == 200
    assert store.workers[NODE]["status"] == "DRAINING"
    assert client.get("/api/health/ready").status_code == 503
    set_system_state(mode, "runtime replacement", OP)
    # New verification boundary newer than the stored heartbeat. An old
    # snapshot containing a still-fresh heartbeat must not be enough.
    _write(update, _status(phase, updated_at=_now().isoformat()))
    assert client.get("/api/health/ready").status_code == 503
    assert _heartbeat(client).status_code == 200
    response = client.get("/api/health/ready")
    assert response.status_code == 200, response.json()
    assert response.json()["checks"]["local_worker"] == [True, "health_worker_ready"]
    assert store.workers[NODE]["status"] == "DRAINING"
    assert not dispatch_allowed()
    claim = client.post("/api/tasks/claim", headers={"x-vertep-token": "test-679-worker-token"},
                        json={"node_name": NODE, "capabilities": []})
    assert claim.status_code == 200 and claim.json()["task"] is None
    set_system_state(SystemState.NORMAL, "verified", OP)
    # Until next real heartbeat clears system-owned drain it isn't dispatchable.
    assert client.get("/api/health/ready").status_code == 503
    assert _heartbeat(client).status_code == 200
    assert store.workers[NODE]["status"] == "READY"
    assert store.workers[NODE].get("desired_state") is None
    assert dispatch_allowed() and client.get("/api/health/ready").status_code == 200


@pytest.mark.parametrize("fault", ["wrong-op", "manual-drain", "unmatched-system", "normal",
    "emergency", "wrong-phase", "not-running", "wrong-action", "old-heartbeat", "stale-snapshot",
    "old-self-test", "failed-self-test", "active-task", "active-job", "wrong-version", "revoked",
    "other-node", "inflight"])
def test_failed_drained_evidence_does_not_hide_unhealthy_worker(runtime, monkeypatch, fault):
    client, update = runtime
    status, worker = _status(), _worker()
    mode, op = SystemState.UPDATING, OP
    if fault == "wrong-op": worker["drain_operation_id"] = "b" * 32
    if fault == "manual-drain": worker["drain_operation_id"] = None
    if fault == "unmatched-system": op = "b" * 32
    if fault == "normal": mode = SystemState.NORMAL
    if fault == "emergency": mode = SystemState.EMERGENCY
    if fault == "wrong-phase": status["phase"] = "DOWNLOADING"
    if fault == "not-running": status["state"] = "FAILED"
    if fault == "wrong-action": status["action"] = "restart"
    if fault == "old-heartbeat": worker["last_seen"] = (_now()-timedelta(minutes=2)).isoformat()
    if fault == "stale-snapshot": status["updated_at"] = (_now()+timedelta(seconds=1)).isoformat()
    if fault == "old-self-test": worker["self_test"]["checked_at"] = (_now()-timedelta(hours=1)).isoformat()
    if fault == "failed-self-test": worker["self_test"]["status"] = "FAILED"
    if fault == "active-task": worker["current_task"] = "task1"
    if fault == "active-job": worker["current_job"] = "job1"
    if fault == "wrong-version": worker["version"] = "0.0.0.0"
    if fault == "revoked": worker["revoked_at"] = _now().isoformat()
    if fault == "other-node": worker["node_name"] = "remote-worker"
    if fault == "inflight":
        from core.api import system
        monkeypatch.setattr(system.task_queue, "inflight_depth", lambda: 1)
    _write(update, status)
    _persist(worker)
    set_system_state(mode, "test", op)
    assert client.get("/api/health/ready").status_code == 503


def _legacy_endpoints():
    status = _status("RECOVERING")
    system = {"state": "UPDATING", "operation_id": OP}
    worker = _worker()
    worker["update_state"] = {"desired_state": worker.pop("desired_state")}
    payload = {"status": "UNHEALTHY", "checks": {
        "required": ["core_api", "docker", "postgres", "redis", "local_worker"],
        "core_api": [True, "ok"], "docker": [True, "ok"], "postgres": [True, "ok"],
        "redis": [True, "ok"], "local_worker": [False, "health_worker_not_ready"]}}
    endpoints = {"/api/system/update": {**status, "system": system},
                 "/api/system/update/readiness": {"queue_paused": True, "drain_operation_id": OP,
                    "inflight": 0, "active_jobs": [], "busy_workers": [], "acknowledged_workers": [NODE]},
                 "/api/nodes": [{"node_id": NODE, "is_core_local": True,
                                  "runtime_status": "ONLINE", "runtime": worker}],
                 "/api/system/state": system}
    return payload, endpoints, status


@pytest.mark.parametrize("application,ready", [
    ([True, "Application modules ready"], True),
    ([False, "Application modules not ready: brands"], True),  # 0.0.6.73-0.0.6.75 after a restart
    ([False, "Invalid application module state"], False)])
def test_legacy_rollback_probe_accepts_a_drained_gpu_host(application, ready):
    health, endpoints, status = _legacy_endpoints()
    checks = health["checks"]
    checks["gpu_worker"] = checks.pop("local_worker")
    checks["application_modules"] = application
    checks["required"] = ["core_api", "docker", "postgres", "redis", "gpu_worker", "application_modules"]
    assert legacy_drained_health_ready(health, endpoints.__getitem__, status, VERSION) is ready
    checks["gpu_worker"] = [False, "health_gpu_model_missing"]
    assert not legacy_drained_health_ready(health, endpoints.__getitem__, status, VERSION)


@pytest.mark.parametrize("fault", [None, "other-health", "missing-check", "another-op", "missing-local",
                                  "failed-test", "busy", "unpaused", "stale-heartbeat", "changed-state"])
def test_legacy_rollback_probe_requires_independent_evidence(fault):
    health, endpoints, status = _legacy_endpoints()
    if fault == "other-health": health["checks"]["redis"] = [False, "down"]
    if fault == "missing-check": health["checks"]["required"].remove("postgres")
    if fault == "another-op": endpoints["/api/nodes"][0]["runtime"]["drain_operation_id"] = "b" * 32
    if fault == "missing-local": endpoints["/api/nodes"][0]["is_core_local"] = False
    if fault == "failed-test": endpoints["/api/nodes"][0]["runtime"]["self_test"]["status"] = "FAILED"
    if fault == "busy": endpoints["/api/system/update/readiness"]["busy_workers"] = [NODE]
    if fault == "unpaused": endpoints["/api/system/update/readiness"]["queue_paused"] = False
    if fault == "stale-heartbeat":
        endpoints["/api/nodes"][0]["runtime"]["last_seen"] = (_now()-timedelta(seconds=3)).isoformat()
    if fault == "changed-state":
        endpoints["/api/system/state"] = {"state": "NORMAL", "operation_id": OP}
    assert legacy_drained_health_ready(health, endpoints.__getitem__, status, VERSION) is (fault is None)


def test_update_agent_accepts_legacy_503_only_with_matching_restored_drain(runtime, monkeypatch):
    client, update = runtime
    status = _status("RECOVERING")
    _write(update, status)
    set_system_state(SystemState.UPDATING, "restored old state", OP)
    _persist(_worker())
    from core.api import nodes
    monkeypatch.setattr(nodes, "registered_nodes", lambda: [
        {"node_id": NODE, "status": "READY", "runtime_status": "ONLINE"}])
    # Emulate exactly the unpatched old CORE health endpoint, keeping the real
    # worker/readiness/system APIs and authentication path.
    monkeypatch.setattr(health_checks, "_update_drained_worker_ready", lambda *args: False)
    assert client.get("/api/health/ready").status_code == 503
    spec = importlib.util.spec_from_file_location("update_agent_679", "scripts/update-agent.py")
    agent = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent)
    monkeypatch.setenv("INTERNAL_API_KEY", "test-679-internal-key")
    def core_json(path):
        response = client.get(path, headers={"Authorization": "",
                                             "X-Vertep-Internal-Key": "test-679-internal-key"})
        if response.status_code >= 400:
            raise HTTPError(path, response.status_code, "not ready", {}, io.BytesIO(response.content))
        return response.json()
    monkeypatch.setattr(agent, "core_json", core_json)
    monkeypatch.setattr(agent, "drain_is_coordinated_elsewhere", lambda: False)
    monkeypatch.setenv("UPDATE_ROLLBACK_HEALTH_TIMEOUT_SECONDS", "0")
    agent.verify_restored_release()
    assert not dispatch_allowed()
    _persist(_worker(current_task="still running"))
    with pytest.raises(RuntimeError, match="not healthy"):
        agent.verify_restored_release()


def test_legacy_shell_probe_uses_public_health_and_authenticated_node_read(tmp_path, monkeypatch):
    """Run the actual rollback shell verifier with real HTTP, including a 503."""

    import os
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import shutil
    import subprocess
    import threading

    if not shutil.which("bash") or not shutil.which("curl"):
        pytest.skip("bash and curl required")
    health, endpoints, status = _legacy_endpoints()
    secret = "test-679-internal-key"
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append(self.path)
            if self.path == "/api/health/ready":
                payload, code = health, 503
            elif self.headers.get("X-Vertep-Internal-Key") == secret and self.path in endpoints:
                payload, code = endpoints[self.path], 200
            else:
                payload, code = {}, 401
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        text = Path("scripts/vertep").read_text()
        start = text.index("    rollback_core_ready()")
        end = text.index("    rollback_ready=false", start)
        function = text[start:end]
        (tmp_path / "status.json").write_text(json.dumps(status))
        (tmp_path / "VERSION").write_text(VERSION)
        env = {**os.environ, "INTERNAL_API_KEY": secret,
               "VERTEP_UPDATE_STATUS_FILE": str(tmp_path / "status.json"),
               "probe_root": str(Path.cwd()), "restored_root": str(tmp_path),
               "base_url": f"http://127.0.0.1:{server.server_port}"}
        command = (
            'core_tls=(); core_url="$base_url"; rollback_probe_root="$probe_root"; '
            'release_root="$restored_root";' + chr(10) + function + chr(10) + "rollback_core_ready")
        result = subprocess.run(["bash", "-ec", command], env=env, capture_output=True, timeout=30)
        assert result.returncode == 0, result.stderr.decode()
        assert calls == ["/api/health/ready", "/api/system/update", "/api/system/update/readiness",
                         "/api/nodes", "/api/system/state"]
        endpoints["/api/nodes"][0]["runtime"]["current_task"] = "active"
        rejected = subprocess.run(["bash", "-ec", command], env=env, capture_output=True, timeout=30)
        assert rejected.returncode != 0
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
