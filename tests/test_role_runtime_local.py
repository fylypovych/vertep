"""Additional modules run on this node; leftover containers do not degrade it."""

import json
from pathlib import Path

import pytest

from core import role_runtime


@pytest.fixture
def inventory(monkeypatch, tmp_path):
    path = tmp_path / "inventory.json"
    monkeypatch.setenv("RUNTIME_INVENTORY_PATH", str(path))
    monkeypatch.setenv("NODE_ROLE", "core")
    monkeypatch.setenv("NODE_ADDITIONAL_ROLES", "gpu")
    monkeypatch.setenv("VERTEP_DEPLOYMENT_FILE", str(Path(__file__).resolve().parents[1] / "config/deployment-services.json"))
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    (tmp_path / "deployment-plan.json").write_text(json.dumps({
        "schema": 2, "system_components": ["core", "worker"], "selected_modules": ["audio"],
    }))
    from core import health_checks
    monkeypatch.setattr(health_checks, "run_checks", lambda role, **_kwargs: {
        "tts": (True, "ready"), "required": ["tts"]})
    monkeypatch.setattr(role_runtime, "node_roles", lambda: {
        "voice": {"services": ["worker", "tts"]}, "gpu": {"services": ["worker", "comfyui"]}})

    def write(states):
        path.write_text(json.dumps({"services": list(states), "containers": [
            {"service": name, "state": state, "health": "healthy"} for name, state in states.items()]}), encoding="utf-8")
    return write


def test_running_additional_module_is_ready(inventory):
    inventory({"worker": "running", "tts": "running"})
    assert role_runtime.role_runtime_status("audio")["runtime_status"] == "READY"


@pytest.mark.parametrize("states", [{"worker": "running"}, {"worker": "running", "tts": "exited"}])
def test_missing_or_stopped_service_degrades_the_module(inventory, states):
    inventory(states)
    assert role_runtime.role_runtime_status("audio")["runtime_status"] == "DEGRADED"


def test_additional_module_without_inventory_is_unknown(inventory):
    assert role_runtime.role_runtime_status("audio")["runtime_status"] == "UNKNOWN"


def test_unselected_module_is_not_measured_locally(inventory):
    inventory({"worker": "running"})
    assert role_runtime.role_runtime_status("image")["evidence"]["source"] == "nodes"
    assert "gpu" not in role_runtime.locally_deployed_roles()
