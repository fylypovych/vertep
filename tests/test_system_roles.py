import json
from pathlib import Path

from fastapi.testclient import TestClient

from core.app import app
from core.deployment_plan import create_modular_plan, deployment_services
from core.version import application_version


def _setup(config, monkeypatch, modules):
    from core.api import system

    inventory_path = Path("config/deployment-services.json").resolve()
    inventory = deployment_services(inventory_path)
    base = create_modular_plan(inventory, "core", application_version(), modules)
    (config / "deployment-plan.json").write_text(json.dumps(base), encoding="utf-8")
    (config / "installation.json").write_text(json.dumps({
        "completed_at": "2026-01-01T00:00:00Z",
        "system_components": ["core", "worker"], "selected_modules": modules,
    }), encoding="utf-8")
    monkeypatch.setenv("CONFIG_ROOT", str(config))
    monkeypatch.setenv("VERTEP_DEPLOYMENT_FILE", str(inventory_path))
    monkeypatch.delenv("USERS_JSON", raising=False)
    monkeypatch.setattr(system, "update_status", lambda: {})
    monkeypatch.setattr("core.role_runtime.module_runtime_status",
                        lambda module_id: {"runtime_status": "READY", "evidence": {"id": module_id}})
    return inventory


def test_core_modules_api_exposes_and_queues_composite_plan(tmp_path, monkeypatch):
    inventory = _setup(tmp_path, monkeypatch, [])
    client = TestClient(app)
    status = client.get("/api/system/modules")
    assert status.status_code == 200
    assert "text" in {entry["id"] for entry in status.json()["available_modules"]}
    response = client.post("/api/system/modules", json={"selected_modules": ["text"]})
    assert response.status_code == 200
    assert response.json()["state"] == "QUEUED"
    request = json.loads((tmp_path / "deployment-request.json").read_text(encoding="utf-8"))
    expected = create_modular_plan(inventory, "core", application_version(), ["text"])
    assert request["selected_modules"] == ["text"]
    assert request["plan_sha256"] == expected["sha256"]
    assert {"role", "additional_roles"}.isdisjoint(request)


def test_core_modules_api_rejects_unknown_module(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, [])
    response = TestClient(app).post("/api/system/modules", json={"selected_modules": ["unknown"]})
    assert response.status_code == 422


def test_schema_two_api_keeps_native_module_ids_across_deployment(tmp_path, monkeypatch):
    inventory = _setup(tmp_path, monkeypatch, ["image"])
    client = TestClient(app)
    status = client.get("/api/system/modules").json()
    assert status["active_modules"] == ["image"]
    assert {"image", "audio"} <= {entry["id"] for entry in status["available_modules"]}
    assert {"gpu", "voice"}.isdisjoint(status["module_status"])
    assert {"node_role", "active_roles", "requested_roles"}.isdisjoint(status)
    unchanged = client.post("/api/system/modules", json={"selected_modules": ["image"]}).json()
    assert unchanged["state"] == "UNCHANGED" and unchanged["active_modules"] == ["image"]

    queued = client.post("/api/system/modules", json={"selected_modules": ["image", "audio"]}).json()
    assert queued["state"] == "QUEUED"
    assert queued["active_modules"] == ["image"] and queued["requested_modules"] == ["audio", "image"]
    request = json.loads((tmp_path / "deployment-request.json").read_text(encoding="utf-8"))
    assert request["selected_modules"] == ["audio", "image"]
    status = client.get("/api/system/modules").json()
    assert status["requested_modules"] == ["audio", "image"]
    assert status["deployment"]["selected_modules"] == ["audio", "image"]

    staged = create_modular_plan(inventory, "core", application_version(), ["image", "audio"])
    (tmp_path / "deployment-plan.json").write_text(json.dumps(staged), encoding="utf-8")
    (tmp_path / "deployment-status.json").write_text(json.dumps({
        "state": "APPLYING", "request_id": request["request_id"],
        "system_components": ["core", "worker"], "selected_modules": ["image", "audio"],
        "previous_selected_modules": ["image"],
    }), encoding="utf-8")
    status = client.get("/api/system/modules").json()
    assert status["active_modules"] == ["image"]
    assert status["deployment"]["previous_selected_modules"] == ["image"]
