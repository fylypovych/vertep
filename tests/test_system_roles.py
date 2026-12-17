import json

from fastapi.testclient import TestClient

from core.app import app
from core.deployment_plan import create_plan
from core.version import application_version


def test_core_roles_api_exposes_and_queues_composite_plan(tmp_path, monkeypatch):
    config = tmp_path / "config"
    config.mkdir()
    roles = {
        "core": {"label": "Core", "services": ["core", "proxy"],
                 "capabilities": ["scheduling"], "modules": ["core"]},
        "text": {"label": "Text", "services": ["worker", "ollama"],
                 "capabilities": ["text_generation"], "modules": ["worker"]},
    }
    roles_path = config / "node_roles.json"
    roles_path.write_text(json.dumps(roles), encoding="utf-8")
    base = create_plan(roles, "core", application_version())
    (config / "deployment-plan.json").write_text(json.dumps(base), encoding="utf-8")
    (config / "installation.json").write_text(json.dumps({"completed_at": "2026-01-01T00:00:00Z",
                                                             "node_role": "core"}), encoding="utf-8")
    monkeypatch.setenv("CONFIG_ROOT", str(config))
    monkeypatch.setenv("NODE_ROLES_FILE", str(roles_path))
    monkeypatch.delenv("USERS_JSON", raising=False)

    client = TestClient(app)
    status = client.get("/api/system/roles")
    assert status.status_code == 200
    assert status.json()["available_roles"][0]["id"] == "text"
    response = client.post("/api/system/roles", json={"roles": ["text"]})
    assert response.status_code == 200
    assert response.json()["state"] == "QUEUED"
    request = json.loads((config / "deployment-request.json").read_text(encoding="utf-8"))
    expected = create_plan(roles, "core", application_version(), ["text"])
    assert request["additional_roles"] == ["text"]
    assert request["plan_sha256"] == expected["sha256"]


def test_core_roles_api_rejects_unknown_role(tmp_path, monkeypatch):
    config = tmp_path / "config"
    config.mkdir()
    roles = {"core": {"label": "Core", "services": ["core"],
                      "capabilities": [], "modules": ["core"]}}
    roles_path = config / "node_roles.json"
    roles_path.write_text(json.dumps(roles), encoding="utf-8")
    (config / "installation.json").write_text(json.dumps({"completed_at": "2026-01-01T00:00:00Z",
                                                             "node_role": "core"}), encoding="utf-8")
    monkeypatch.setenv("CONFIG_ROOT", str(config))
    monkeypatch.setenv("NODE_ROLES_FILE", str(roles_path))
    monkeypatch.delenv("USERS_JSON", raising=False)
    response = TestClient(app).post("/api/system/roles", json={"roles": ["unknown"]})
    assert response.status_code == 422


def test_schema_two_roles_api_keeps_native_module_ids_across_deployment(tmp_path, monkeypatch):
    from pathlib import Path
    from core.api import system
    from core.deployment_plan import create_modular_plan, deployment_services

    inventory_path = Path("config/deployment-services.json").resolve()
    inventory = deployment_services(inventory_path)
    version = application_version()
    base = create_modular_plan(inventory, "core", version, ["image"])
    (tmp_path / "deployment-plan.json").write_text(json.dumps(base), encoding="utf-8")
    (tmp_path / "installation.json").write_text(json.dumps({"completed_at": "2026-01-01T00:00:00Z",
                                                           "node_role": "core"}), encoding="utf-8")
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("VERTEP_DEPLOYMENT_FILE", str(inventory_path))
    monkeypatch.delenv("USERS_JSON", raising=False)
    monkeypatch.setattr(system, "update_status", lambda: {})
    monkeypatch.setattr("core.role_runtime.role_runtime_status",
                        lambda role: {"runtime_status": "READY", "evidence": {"id": role}})
    client = TestClient(app)
    status = client.get("/api/system/roles").json()
    assert status["active_roles"] == ["image"]
    assert {"image", "audio"} <= {role["id"] for role in status["available_roles"]}
    assert {"gpu", "voice"}.isdisjoint(status["role_runtime_status"])
    unchanged = client.post("/api/system/roles", json={"roles": ["image"]}).json()
    assert unchanged["state"] == "UNCHANGED" and unchanged["active_roles"] == ["image"]

    queued = client.post("/api/system/roles", json={"roles": ["image", "voice", "audio"]}).json()
    assert queued["state"] == "QUEUED"
    assert queued["active_roles"] == ["image"] and queued["requested_roles"] == ["audio", "image"]
    request = json.loads((tmp_path / "deployment-request.json").read_text(encoding="utf-8"))
    assert request["selected_modules"] == ["audio", "image"]
    status = client.get("/api/system/roles").json()
    assert status["requested_roles"] == ["audio", "image"]
    assert status["deployment"]["additional_roles"] == ["audio", "image"]

    staged = create_modular_plan(inventory, "core", version, ["image", "audio"])
    (tmp_path / "deployment-plan.json").write_text(json.dumps(staged), encoding="utf-8")
    (tmp_path / "deployment-status.json").write_text(json.dumps({
        "state": "APPLYING", "request_id": request["request_id"],
        "system_components": ["core", "worker"], "selected_modules": ["image", "audio"],
        "previous_selected_modules": ["image"],
    }), encoding="utf-8")
    status = client.get("/api/system/roles").json()
    assert status["active_roles"] == ["image"]
    assert status["deployment"]["previous_roles"] == ["image"]
