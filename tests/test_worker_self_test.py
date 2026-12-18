import json
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

from adapters.comfyui import ComfyUIAdapter
from core.dispatcher import available_worker, current_tested_capabilities
from core.version import WORKER_API
from core.models import Job, JobStatus, worker_transition_allowed
from worker.service import request_local_update, worker_self_test


def job() -> Job:
    return Job(job_id="job-1", topic="test", character_id="character", priority=5,
               status=JobStatus.NEW, created_at="2026-08-25T00:00:00+00:00")


def test_worker_and_module_self_tests_are_independent(monkeypatch, tmp_path):
    from worker import service

    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("BACKUP_ROOT", str(tmp_path))
    planned = {"schema": 2, "system_components": ["worker"],
               "selected_modules": ["image", "backup"], "capabilities": []}
    monkeypatch.setattr(service, "effective_modules", lambda *_args: {"backup", "image"})
    result = worker_self_test({"gpu_name": "Test GPU"}, ComfyUIAdapter(), plan=planned)
    assert result["status"] == "PASSED"
    assert result["module_results"]["image"]["status"] == "PASSED"
    assert result["module_results"]["backup"]["status"] == "PASSED"
    assert "role" not in result
    assert not list(tmp_path.iterdir())

    planned["selected_modules"] = []
    assert worker_self_test({}, plan=planned)["module_results"] == {}
    assert worker_self_test({}, plan={"schema": 1})["status"] == "FAILED"


def _image_receipt(now):
    return {"status": "PASSED", "checked_at": now.isoformat(),
            "module_results": {"image": {"status": "PASSED"}}}


def test_dispatch_requires_successful_self_test(monkeypatch):
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    now = datetime.now(timezone.utc)
    base = {"worker_api": WORKER_API, "node_name": "gpu-01", "status": "FREE", "last_seen": now.isoformat(),
            "vram_mb": 16000, "capabilities": ["image_generation"], "allowed_capabilities": ["image_generation"], "supported_workflows": ["*"]}
    assert available_worker([base], job()) is None
    base["self_test"] = _image_receipt(now)
    base["tested_capabilities"] = ["image_generation"]
    assert available_worker([base], job())["node_name"] == "gpu-01"


def test_attestation_expires_and_cannot_add_capabilities(monkeypatch):
    monkeypatch.setenv("WORKER_SELF_TEST_MAX_AGE_SECONDS", "60")
    now = datetime.now(timezone.utc)
    worker = {"worker_api": WORKER_API, "capabilities": ["image_generation"], "allowed_capabilities": ["image_generation"],
              "tested_capabilities": ["image_generation", "publishing"],
              "self_test": _image_receipt(now)}
    assert current_tested_capabilities(worker, now) == {"image_generation"}
    worker["self_test"]["checked_at"] = (now - timedelta(seconds=61)).isoformat()
    assert not current_tested_capabilities(worker, now)


def test_unconfirmed_capabilities_are_not_dispatchable(monkeypatch):
    """Missing tested_capabilities must not fall back to declared capabilities."""
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    now = datetime.now(timezone.utc)
    worker = {"worker_api": WORKER_API, "capabilities": ["image_generation", "video_generation"],
              "allowed_capabilities": ["image_generation"],
              "self_test": _image_receipt(now)}
    worker["self_test"]["module_results"] = {}
    assert current_tested_capabilities(worker, now) == set()
    # A module proof keeps only the capability the administrator actually enabled.
    worker["self_test"] = _image_receipt(now)
    assert current_tested_capabilities(worker, now) == {"image_generation"}
    assert "video_generation" not in current_tested_capabilities(worker, now)


def test_dispatch_respects_runtime_status(monkeypatch):
    """The durable self-test runtime_status gates dispatch when present."""
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    now = datetime.now(timezone.utc)
    base = {"worker_api": WORKER_API, "node_name": "gpu-01", "status": "FREE", "last_seen": now.isoformat(),
            "vram_mb": 16000, "capabilities": ["image_generation"], "allowed_capabilities": ["image_generation"], "supported_workflows": ["*"],
            "self_test": _image_receipt(now),
            "tested_capabilities": ["image_generation"]}
    # A node whose durable self-test outcome is not ready is never selected.
    offline = {**base, "runtime_status": "OFFLINE"}
    assert available_worker([offline], job()) is None
    pending = {**base, "runtime_status": "PENDING_SELF_TEST"}
    assert available_worker([pending], job()) is None
    # A runtime-ready node (or a record without the field) is selected.
    online = {**base, "runtime_status": "ONLINE"}
    assert available_worker([online], job())["node_name"] == "gpu-01"


def test_worker_state_machine_rejects_privilege_transitions():
    assert worker_transition_allowed("READY", "BUSY")
    assert worker_transition_allowed("ONLINE", "READY")
    assert not worker_transition_allowed("QUARANTINED", "READY")
    assert not worker_transition_allowed("REVOKED", "READY")


def test_scheduler_scores_healthy_candidates(monkeypatch):
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    now = datetime.now(timezone.utc)
    attestation = _image_receipt(now)
    common = {"worker_api": WORKER_API, "status": "READY", "last_seen": now.isoformat(),
              "capabilities": ["image_generation"], "allowed_capabilities": ["image_generation"], "tested_capabilities": ["image_generation"],
              "supported_workflows": ["*"], "self_test": attestation}
    busy_gpu = {**common, "node_name": "gpu-busy", "vram_mb": 24000,
                "free_vram_mb": 8000, "gpu_load": 90}
    idle_gpu = {**common, "node_name": "gpu-idle", "vram_mb": 16000,
                "free_vram_mb": 12000, "gpu_load": 10}
    assert available_worker([busy_gpu, idle_gpu], job())["node_name"] == "gpu-idle"


def test_dispatch_requires_the_requested_module_to_pass(monkeypatch):
    """A Worker check and an unrelated successful test cannot authorize image work."""
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    now = datetime.now(timezone.utc)
    worker = {"worker_api": WORKER_API, "node_name": "image-01", "node_id": "image-01", "status": "FREE",
              "last_seen": now.isoformat(), "vram_mb": 16000,
              "capabilities": ["image_generation"], "allowed_capabilities": ["image_generation"], "supported_workflows": ["*"],
              "self_test": _image_receipt(now),
              "tested_capabilities": ["image_generation"], "runtime_status": "ONLINE"}
    worker["self_test"]["module_results"]["image"]["status"] = "FAILED"
    worker["self_test"]["module_results"]["backup"] = {"status": "PASSED"}
    assert available_worker([worker], job()) is None
    worker["self_test"]["module_results"]["image"]["status"] = "PASSED"
    assert available_worker([worker], job())["node_name"] == "image-01"


def test_coordinated_update_request_is_idempotent(monkeypatch, tmp_path):
    request_root = tmp_path / "update" / "requests"
    monkeypatch.setenv("UPDATE_REQUEST_DIR", str(request_root))
    request_local_update("1.2.3")
    request_local_update("1.2.3")
    assert len(list(request_root.glob("*.json"))) == 1
    assert (request_root.parent / "worker-update-target").read_text() == "1.2.3"


def test_rollback_request_is_idempotent(monkeypatch, tmp_path):
    request_root = tmp_path / "update" / "requests"
    monkeypatch.setenv("UPDATE_REQUEST_DIR", str(request_root))
    request_local_update("1.1.0", action="rollback")
    request_local_update("1.1.0", action="rollback")
    request = json.loads(next(request_root.glob("*.json")).read_text())
    assert request["action"] == "rollback"
    assert len(list(request_root.glob("*.json"))) == 1


def test_claim_guard_excludes_disabled_restarting_revoked(monkeypatch):
    """Workers with DISABLED/RESTARTING/REVOKED desired_state must not claim tasks."""
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    now = datetime.now(timezone.utc)
    attestation = _image_receipt(now)
    for state in ("DISABLED", "RESTARTING", "REVOKED"):
        worker = {"worker_api": WORKER_API, "node_name": f"gpu-{state}", "status": "OFFLINE", "last_seen": now.isoformat(),
                  "vram_mb": 16000, "capabilities": ["image_generation"], "allowed_capabilities": ["image_generation"],
                  "tested_capabilities": ["image_generation"], "supported_workflows": ["*"],
                  "self_test": attestation, "desired_state": state}
        assert available_worker([worker], job()) is None


def test_worker_keeps_last_confirmed_provider_config(monkeypatch, tmp_path):
    from core.provider_switch import provider_config_revision
    from worker import service

    monkeypatch.setenv("VERTEP_LLM_PROVIDER", "ollama")
    monkeypatch.setattr(service, "_PROVIDER_CONFIG_REVISION", "")
    monkeypatch.setattr(service, "_PROVIDER_ACTIVATION_ERROR", False)
    monkeypatch.setattr(service, "_executor_resolves", lambda _, value: value != "unsupported")
    snapshot = tmp_path / "worker-provider-config.json"

    def update(config):
        service._sync_provider_config({"provider_config": config,
                                       "provider_config_revision": provider_config_revision(config)}, snapshot)

    accepted = {"VERTEP_LLM_PROVIDER": "openai"}
    update(accepted)
    assert service._provider_snapshot(snapshot) == {"config": accepted, "revision": provider_config_revision(accepted)}
    if os.name == "posix":
        assert stat.S_IMODE(snapshot.stat().st_mode) == 0o600

    update({"VERTEP_LLM_PROVIDER": "unsupported"})
    assert service._provider_snapshot(snapshot)["config"] == accepted
    assert service.executor_provider_config()["VERTEP_LLM_PROVIDER"] == "openai"

    snapshot.write_text(json.dumps({"config": accepted, "revision": "invalid"}))
    assert service._provider_snapshot(snapshot) == {}
