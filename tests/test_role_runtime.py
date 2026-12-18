"""Measure assembly services and worker module readiness from current evidence."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from core.version import WORKER_API

from core import role_runtime


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("VERTEP_DEPLOYMENT_FILE", str(Path("config/deployment-services.json").resolve()))
    monkeypatch.setattr("core.node_registry.registered_nodes", lambda: [])
    monkeypatch.setattr(role_runtime.store, "load_workers", lambda: [], raising=False)
    return tmp_path


def _write_plan(config, modules: list[str]):
    from core.deployment_plan import create_modular_plan, deployment_services

    value = create_modular_plan(deployment_services(), "core", "1.2.3", modules)
    (config / "deployment-plan.json").write_text(json.dumps(value), encoding="utf-8")


def _worker(node_id: str, now: datetime, *, passed: bool = True, old: bool = False) -> dict:
    checked_at = now.isoformat()
    return {"worker_api": WORKER_API, "node_id": node_id, "status": "READY", "runtime_status": "ONLINE",
            "capabilities": ["image_generation"],
            "tested_capabilities": ["image_generation"] if passed else [],
            "self_test": {"status": "PASSED", "checked_at": checked_at,
                          "module_results": {"image": {"status": "PASSED" if passed else "FAILED",
                                                       "capabilities": ["image_generation"] if passed else []}}},
            "last_seen": (now - timedelta(hours=5) if old else now).isoformat()}


def _record(node_id: str, status: str, *, revoked: bool = False) -> dict:
    return {"node_id": node_id, "status": "REVOKED" if revoked else "READY",
            "runtime_status": status, "capabilities": ["image_generation"],
            "revoked_at": "2026-09-29T00:00:00+00:00" if revoked else None}


def test_declared_execution_modules_have_measured_status(config):
    from core.deployment_plan import deployment_services

    index = role_runtime.module_runtime_index()
    assert set(deployment_services()["modules"]) <= set(index)
    assert all(state in {"READY", "DEGRADED", "OFFLINE", "UNKNOWN"} for state in index.values())
    assert all("role" not in entry for entry in role_runtime.module_runtime_matrix())


def test_registry_unavailability_does_not_report_publisher_ready(config, monkeypatch):
    def unavailable():
        raise RuntimeError("registry down")

    monkeypatch.setattr("core.node_registry.registered_nodes", unavailable)
    measured = role_runtime.module_runtime_status("publisher")
    assert measured["runtime_status"] == "UNKNOWN"
    assert measured["evidence"]["nodes"] == []


def test_remote_module_requires_fresh_heartbeat_and_successful_self_test(config, monkeypatch):
    now = datetime.now(timezone.utc)
    records = [_record("image-01", "ONLINE"), _record("image-02", "PENDING_SELF_TEST"),
               _record("image-03", "ONLINE")]
    received = [_worker("image-01", now), _worker("image-02", now, passed=False),
                _worker("image-03", now, old=True)]
    monkeypatch.setattr("core.node_registry.registered_nodes", lambda: records)
    monkeypatch.setattr(role_runtime.store, "load_workers", lambda: received, raising=False)

    measured = role_runtime.module_runtime_status("image")
    nodes = {entry["node_id"]: entry for entry in measured["evidence"]["nodes"]}
    assert measured["runtime_status"] == "READY"
    assert nodes["image-01"]["live"] is True
    assert nodes["image-02"]["live"] is False
    assert nodes["image-03"]["live"] is False
    assert nodes["image-03"]["heartbeat"] == "OFFLINE"


def test_revoked_node_does_not_count_as_live_module(config, monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr("core.node_registry.registered_nodes",
                        lambda: [_record("image-01", "ONLINE", revoked=True)])
    monkeypatch.setattr(role_runtime.store, "load_workers", lambda: [_worker("image-01", now)], raising=False)

    measured = role_runtime.module_runtime_status("image")
    assert measured["runtime_status"] == "OFFLINE"
    assert measured["evidence"]["nodes"][0]["runtime_status"] == "REVOKED"


def test_module_with_no_node_has_no_readiness_evidence(config):
    assert role_runtime.module_runtime_status("monitoring")["runtime_status"] == "UNKNOWN"


def test_failed_local_module_does_not_disable_an_independent_worker(config, monkeypatch):
    now = datetime.now(timezone.utc)
    _write_plan(config, ["image"])
    # Healthy-looking worker is not dispatchable while only the local module is
    # deployed but there's no evidence that the worker can serve it independently.
    monkeypatch.setattr(role_runtime, "_local_evidence", lambda _module: None)
    assert role_runtime.module_blocks_dispatch("image")
    assert not role_runtime.module_blocks_dispatch("audio")

    monkeypatch.setattr("core.node_registry.registered_nodes", lambda: [_record("image-01", "ONLINE")])
    monkeypatch.setattr(role_runtime.store, "load_workers", lambda: [_worker("image-01", now)], raising=False)
    assert not role_runtime.module_blocks_dispatch("image", "image-01")
    assert role_runtime.module_blocks_dispatch("image", "unmeasured-remote")


def test_system_modules_endpoint_exposes_runtime_status(config):
    from core.api.system import local_modules_status

    payload = local_modules_status()
    assert isinstance(payload["module_status"], dict)
    assert payload["active_modules"] == []
    assert {"active_roles", "node_role", "role_runtime_status"}.isdisjoint(payload)
    for entry in payload["available_modules"]:
        assert entry["runtime_status"] in {"READY", "DEGRADED", "OFFLINE", "UNKNOWN"}
        assert "runtime_evidence" in entry
        assert "modules" in entry


def test_node_summary_does_not_override_pending_self_test(config, monkeypatch):
    from core.api import nodes as nodes_api

    node = {**_record("image-01", "PENDING_SELF_TEST"), "self_test_capabilities": [],
            "last_self_test_at": None}
    monkeypatch.setattr(nodes_api, "registered_nodes", lambda: [node])
    listing = nodes_api.nodes()
    assert listing[0]["runtime_status"] == "PENDING_SELF_TEST"
    assert listing[0]["self_test_capabilities"] == []

    measurement = _worker("image-01", datetime.now(timezone.utc))
    monkeypatch.setattr(nodes_api, "workers", lambda: [measurement])
    context = nodes_api._node_context({**listing[0], "runtime": {"status": "READY"}})
    assert context["runtime_status"] == "PENDING_SELF_TEST"
