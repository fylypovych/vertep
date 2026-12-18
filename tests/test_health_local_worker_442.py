"""#442 D13: health of a CORE host with modules is not HEALTHY while its Worker is offline."""
import json
from datetime import datetime, timezone

from core import health_checks


def test_core_modules_need_the_live_local_worker(monkeypatch, tmp_path):
    (tmp_path / "deployment-plan.json").write_text(json.dumps({"schema": 2, "system_components": ["core", "worker"], "selected_modules": ["text", "backup"]}))
    (tmp_path / "installation.json").write_text(json.dumps({"completed_at": "2026-11-24T00:00:00Z"}))
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("NODE_NAME", "vertep")
    workers = []
    monkeypatch.setattr("core.state.store.load_workers", lambda: workers)
    checks = health_checks.run_checks("core")
    assert "local_worker" in checks["required"] and checks["local_worker"] == (False, "health_worker_not_ready")
    assert health_checks.health_status(checks) == "UNHEALTHY"
    now = datetime.now(timezone.utc).isoformat()
    workers.append({"node_name": "vertep", "status": "FREE", "last_seen": now, "worker_api": 2})
    assert health_checks.run_checks("core")["local_worker"] == (False, "health_worker_not_ready")
    workers[0]["self_test"] = {"status": "PASSED", "checked_at": now, "module_results": {}}
    assert health_checks.run_checks("core")["local_worker"] == (True, "health_worker_ready")
    (tmp_path / "deployment-plan.json").write_text(json.dumps({"schema": 2, "system_components": ["core"], "selected_modules": []}))
    assert "local_worker" not in health_checks.run_checks("core")   # This CORE has no deployed Worker.


def test_packaged_core_needs_its_system_worker_without_selected_modules(monkeypatch, tmp_path):
    plan = {"schema": 2, "system_components": ["core", "worker"], "selected_modules": []}
    (tmp_path / "deployment-plan.json").write_text(json.dumps(plan))
    (tmp_path / "installation.json").write_text(json.dumps({"completed_at": "now"}))
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("NODE_CONFIG_PATH", str(tmp_path / "node-credentials.json"))
    monkeypatch.setenv("NODE_CAPABILITIES", "text_generation")
    monkeypatch.setenv("SUPPORTED_TASKS", "text")
    monkeypatch.setattr(health_checks, "check_local_worker", lambda: (False, "health_worker_not_ready"))
    checks = health_checks.run_checks("core")
    assert "local_worker" in checks["required"]
    assert checks["local_worker"] == (False, "health_worker_not_ready")

    from worker.node_role import node_capabilities, supported_tasks
    from worker.service import worker_self_test

    assert worker_self_test({})["status"] == "PASSED"
    assert node_capabilities() == supported_tasks() == []
