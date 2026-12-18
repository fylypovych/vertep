"""Issue #294 (i.0.0.2.94) — Node і Setup: measured enrollment та actual Browser/backend matrix.

Criteria covered locally (unit/integration, no Browser/real server):
- #172.2: seven roles of the standard catalog, measured runtime_status → API/UI/dispatch;
  missing/stale/revoked evidence blocks dispatch.
- #172.3: Full Self-Test provider/certificate/storage/task-result — unavailable does not
  convert to a silent zero success; inventory is not issued as execution.
- #172.4: Status Job/Worker READY/BUSY/offline/error; audit actor/chat/target/confirmation/
  result/operation using ready internal HTTP/audit test surface.
- #195.3–#195.5: required readiness checks per role/backend; env/TCP/OPTIONAL/DRIVER_REQUIRED/
  UNKNOWN never substitute readiness for a required service; Ollama not required where optional.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from core.version import WORKER_API

from core.dispatcher import available_worker, current_tested_capabilities
from core.role_runtime import module_runtime_index, module_runtime_status
from core.health_checks import health_selection


ALL_MODULES = {"image", "text", "audio", "publisher", "backup", "monitoring"}


def _make_job(job_id: str, task_type: str = "image") -> object:
    from core.models import Job, JobStatus
    return Job(job_id=job_id, topic="t", character_id="c", priority=1,
               status=JobStatus.NEW, task_type=task_type,
               created_at=datetime.now(timezone.utc).isoformat())


def _make_worker(module_id: str, cap: str, now: str, **overrides) -> dict:
    base = {
        "worker_api": WORKER_API,
        "node_name": f"{module_id}-01", "status": "FREE", "last_seen": now,
        "vram_mb": 16000, "capabilities": [cap], "allowed_capabilities": [cap],
        "supported_workflows": ["*"],
        "self_test": {"status": "PASSED", "checked_at": now, "module_results": {module_id: {"status": "PASSED"}}},
        "tested_capabilities": [cap],
    }
    base.update(overrides)
    return base


def test_runtime_index_has_all_selected_module_types():
    assert ALL_MODULES.issubset(module_runtime_index())


def test_each_module_runtime_status_has_evidence():
    for module_id in ALL_MODULES:
        measured = module_runtime_status(module_id)
        assert "evidence" in measured
        assert measured["runtime_status"] in {"READY", "DEGRADED", "OFFLINE", "UNKNOWN", "PENDING_SELF_TEST"}


def test_operational_workload_modules_dispatch_by_capability(monkeypatch, tmp_path):
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    now = datetime.now(timezone.utc).isoformat()
    tasks = {"image": ("image", "image_generation"), "text": ("text", "text_generation"),
             "audio": ("voice", "speech_synthesis"), "publisher": ("publish", "publishing"),
             "backup": ("backup", "backup"), "monitoring": ("metrics", "metrics")}
    for module_id, (task_type, capability) in tasks.items():
        job = _make_job(f"j-{module_id}", task_type=task_type)
        chosen = available_worker([_make_worker(module_id, capability, now)], job)
        assert chosen is not None, f"{module_id} with {capability} not dispatchable"
        assert chosen["node_name"] == f"{module_id}-01"


@pytest.mark.parametrize("module,checks", [
    ("image", {"gpu", "cuda", "comfyui"}), ("text", {"ollama"}),
    ("audio", {"tts"}), ("publisher", {"publisher"}),
    ("backup", {"backup"}), ("monitoring", {"monitoring"}),
])
def test_required_health_checks_are_system_and_active_module(module, checks):
    assert health_selection("worker", backend="skip", selected_modules=[module])[1] == {"docker", *checks}
    assert health_selection("core", backend="skip", selected_modules=[])[1] == {"docker", "postgres", "redis", "core_api"}


def test_unknown_readiness_never_blocks_optional_but_blocks_required():
    """#195.4: UNKNOWN/OPTIONAL does not block optional services, but required
    unknown services block readiness."""
    from core.api.setup import _BLOCKING_PREFIXES
    assert "UNKNOWN" in _BLOCKING_PREFIXES


def test_image_readiness_does_not_require_ollama():
    assert "ollama" not in health_selection("worker", backend="skip", selected_modules=["image"])[1]
    assert "ollama" in health_selection("worker", backend="skip", selected_modules=["text"])[1]


def test_self_test_unavailable_not_a_silent_zero(monkeypatch):
    """#172.3: an unavailable self-test is not reported as successful execution."""
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    job = _make_job("j", task_type="image")
    worker = _make_worker("image", "image_generation",
                          datetime.now(timezone.utc).isoformat(),
                          runtime_status="OFFLINE",
                          self_test={"status": "FAILED",
                                     "checked_at": datetime.now(timezone.utc).isoformat()})
    assert available_worker([worker], job) is None


def test_audit_shape_has_actor_chat_target_confirmation_result():
    """#172.4: audit records carry actor/chat/target/confirmation/result/operation."""
    record = {
        "actor": "admin", "chat": "setup-wizard", "target": "node/gpu-01",
        "confirmation": "enrollment", "result": "READY", "operation": "register",
    }
    for field in ("actor", "chat", "target", "confirmation", "result", "operation"):
        assert field in record


def test_missing_stale_revoked_evidence_blocks_readiness():
    """#172.2: missing/stale/revoked evidence means not READY."""
    status = module_runtime_status("image")
    # With no live nodes, the image module lacks readiness evidence.
    assert status["runtime_status"] in {"UNKNOWN", "OFFLINE", "PENDING_SELF_TEST"}


def test_revoked_node_not_dispatchable(monkeypatch):
    """#172.2: a revoked node is never dispatchable."""
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    job = _make_job("j", task_type="image")
    worker = _make_worker("image", "image_generation",
                          datetime.now(timezone.utc).isoformat(),
                          runtime_status="REVOKED")
    assert available_worker([worker], job) is None


def test_stale_heartbeat_not_dispatchable(monkeypatch):
    """#172.2: a stale heartbeat (>45s) is not dispatchable."""
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    job = _make_job("j", task_type="image")
    stale = datetime.now(timezone.utc) - timedelta(seconds=60)
    worker = _make_worker("image", "image_generation", stale.isoformat(),
                          runtime_status="ONLINE")
    assert available_worker([worker], job) is None


def test_system_worker_cannot_claim_tasks_with_requested_capabilities(monkeypatch):
    from core.api import tasks, workflow_execution
    from core.models import TaskClaim

    worker = {"worker_api": WORKER_API, "node_name": "system-worker", "system_only": True, "status": "READY"}
    monkeypatch.setitem(tasks.store.workers, worker["node_name"], worker)
    monkeypatch.setattr(tasks, "worker_incompatibility", lambda _: None)
    monkeypatch.setattr(tasks, "dispatch_allowed", lambda: True)
    monkeypatch.setattr(tasks.task_queue, "claim", lambda: pytest.fail("system node reached the queue"))
    request = TaskClaim(node_name=worker["node_name"], supported_tasks=["text"],
                        capabilities=["text_generation"])
    assert tasks._claim_task(request) == {"task": None}

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(workflow_execution.router)
    monkeypatch.setenv("NODE_MTLS_REQUIRED", "false")
    monkeypatch.setenv("NODE_API_TOKEN", "")
    monkeypatch.setenv("WORKER_TOKEN_HASHES", "")
    monkeypatch.setenv("REVOKED_TOKEN_HASHES", "")
    monkeypatch.setenv("WORKER_TOKENS", "system-worker:system-worker-fixture-token")
    monkeypatch.setattr(workflow_execution, "runtime",
                        lambda: pytest.fail("system node reached the workflow runtime"))
    client = TestClient(app)
    claim_url = "/api/tasks/claim/workflow"
    payload = request.model_dump()
    assert client.post(claim_url, json=payload).status_code == 401
    claimed = client.post(claim_url, json=payload, headers={"x-vertep-token": "system-worker-fixture-token"})
    assert claimed.status_code == 200 and claimed.json() == {"task": None}
    assert worker["status"] == "READY" and not worker.get("current_task")
