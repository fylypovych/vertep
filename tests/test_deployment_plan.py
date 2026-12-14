import importlib.util
import json
from pathlib import Path

import pytest


def module():
    spec = importlib.util.spec_from_file_location("deployment_plan", Path("scripts/deployment-plan.py"))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def test_each_role_has_an_isolated_valid_plan():
    from core.deployment_plan import deployment_services, execution_profiles
    planner = module()
    roles = execution_profiles(deployment_services(Path("config/deployment-services.json")))
    for role, definition in roles.items():
        if not isinstance(definition, dict):
            continue
        plan = planner.create_plan(roles, role, "1.2.3")
        assert planner.verify_plan(plan)
        assert plan["services"] == definition["services"]
    assert "postgres" not in planner.create_plan(roles, "gpu", "1.2.3")["services"]
    assert "worker" not in planner.create_plan(roles, "core", "1.2.3")["services"]
    assert {"ollama", "backup-service", "monitoring"}.isdisjoint(
        planner.create_plan(roles, "core", "1.2.3")["services"])


def test_plan_tampering_and_unknown_roles_fail():
    from core.deployment_plan import deployment_services, execution_profiles
    planner = module()
    roles = execution_profiles(deployment_services(Path("config/deployment-services.json")))
    plan = planner.create_plan(roles, "core", "1.2.3")
    plan["services"].append("worker")
    assert not planner.verify_plan(plan)
    with pytest.raises(ValueError):
        planner.create_plan(roles, "unknown", "1.2.3")


def test_packaged_service_inventory_writes_plans_without_role_fields():
    from core.deployment_plan import MODULE_ROLES, execution_profiles, plan_scope
    planner = module()
    inventory = json.loads(Path("config/deployment-services.json").read_text())
    roles = execution_profiles(inventory)
    selections = [(role, []) for role, definition in roles.items() if isinstance(definition, dict)]
    selections.append(("core", ["image", "text", "audio", "backup", "monitoring", "publisher"]))
    for role, extras in selections:
        expected = planner.create_plan(roles, role, "1.2.3", extras)
        actual = planner.create_plan(roles, role, "1.2.3", extras, inventory=inventory)
        if role == "core" and not extras:
            assert actual["services"] == list(dict.fromkeys(expected["services"] + inventory["worker"]))
            assert actual["system_components"] == ["core", "worker"]
        else:
            assert actual["services"] == expected["services"]
        assert actual["capabilities"] == expected["capabilities"]
        assert actual["schema"] == 2 and planner.verify_plan(actual)
        assert {"role", "additional_roles"}.isdisjoint(actual)
        assert plan_scope(actual) == (role, sorted(MODULE_ROLES.get(item, item) for item in extras))


def test_unassigned_worker_plan_has_only_system_services():
    from core.deployment_plan import plan_scope

    planner = module()
    inventory = json.loads(Path("config/deployment-services.json").read_text())
    plan = planner.create_plan({}, "worker", "1.2.3", inventory=inventory)
    assert plan_scope(plan) == ("worker", [])
    assert plan["services"] == inventory["worker"]
    assert plan["selected_modules"] == plan["capabilities"] == []
    assert planner.verify_plan(plan)
    with pytest.raises(ValueError, match="unassigned node"):
        planner.create_plan({}, "worker", "1.2.3", ["image"], inventory=inventory)


def test_core_plan_can_combine_modules_deterministically():
    from core.deployment_plan import deployment_services, execution_profiles
    planner = module()
    inventory = deployment_services(Path("config/deployment-services.json"))
    roles = execution_profiles(inventory)
    plan = planner.create_plan(roles, "core", "1.2.3", ["text", "image", "text"], inventory=inventory)
    assert plan["selected_modules"] == ["image", "text"]
    assert {"core", "worker", "comfyui", "ollama"} <= set(plan["services"])
    assert {"image_generation", "text_generation"} <= set(plan["capabilities"])
    assert planner.verify_plan(plan)
    with pytest.raises(ValueError, match="only be activated on Core"):
        planner.create_plan(roles, "gpu", "1.2.3", ["text"])


def test_update_agent_has_no_docker_socket():
    compose = Path("deploy/docker-compose.yml").read_text(encoding="utf-8")
    assert "/var/run/docker.sock" not in compose
    assert "no-new-privileges:true" in compose
    proxy = Path("deploy/proxy.conf").read_text(encoding="utf-8")
    assert "ssl_crl /etc/vertep/revocation/node-ca.crl;" in proxy


def test_proxy_uses_a_standalone_entrypoint():
    compose = Path("deploy/docker-compose.yml").read_text(encoding="utf-8")
    entrypoint = Path("docker/proxy/entrypoint.sh").read_text(encoding="utf-8")
    dockerfile = Path("docker/proxy/Dockerfile").read_text(encoding="utf-8")
    assert 'entrypoint: ["/usr/local/bin/vertep-proxy-entrypoint"]' in compose
    assert 'environment: {WEB_DOMAIN: "${WEB_DOMAIN}"}' in compose
    assert "https://127.0.0.1:8443/api/health" in compose
    assert "https://localhost:8443/api/health" not in compose
    assert "unexpected end of file" not in entrypoint
    assert "COPY docker/proxy/entrypoint.sh /usr/local/bin/vertep-proxy-entrypoint" in dockerfile
    assert "nginx -s reload" in entrypoint


def test_appliance_images_can_be_pinned_by_signed_contract():
    compose = Path("deploy/docker-compose.yml").read_text(encoding="utf-8")
    for variable in ("VERTEP_PROXY_IMAGE", "VERTEP_CORE_IMAGE", "VERTEP_WORKER_IMAGE",
                     "VERTEP_COMFYUI_IMAGE", "VERTEP_TTS_IMAGE", "VERTEP_PUBLISHER_WORKER_IMAGE",
                     "VERTEP_BACKUP_SERVICE_IMAGE", "VERTEP_POSTGRES_IMAGE", "VERTEP_REDIS_IMAGE",
                     "VERTEP_OLLAMA_IMAGE", "VERTEP_MONITORING_IMAGE", "VERTEP_GRAFANA_IMAGE",
                     "VERTEP_LOG_STORE_IMAGE", "VERTEP_LOG_COLLECTOR_IMAGE",
                     "VERTEP_UPDATE_AGENT_IMAGE", "VERTEP_LICENSE_MANAGER_IMAGE",
                     "VERTEP_DISPATCHER_IMAGE", "VERTEP_SCHEDULER_IMAGE",
                     "VERTEP_CERTIFICATE_MANAGER_IMAGE"):
        assert "${" + variable in compose


def test_host_identity_comes_from_applied_system_components(tmp_path):
    from core.deployment_plan import deployed_node_kind

    path = tmp_path / "deployment-plan.json"
    assert deployed_node_kind(tmp_path) is None
    path.write_text(json.dumps({"role": "gpu"}))
    assert deployed_node_kind(tmp_path) is None
    path.write_text(json.dumps({"schema": 2, "system_components": ["worker"], "selected_modules": ["image"]}))
    assert deployed_node_kind(tmp_path) == "worker"
    path.write_text(json.dumps({"schema": 2, "system_components": ["core", "worker"]}))
    assert deployed_node_kind(tmp_path) == "core"


def test_packaged_execution_profiles_operate_without_legacy_role_catalog(tmp_path, monkeypatch):
    from core.deployment_plan import create_plan
    from core.node_registry import node_roles

    location = tmp_path / "signed-deployment.json"
    inventory = json.loads(Path("config/deployment-services.json").read_text())
    location.write_text(json.dumps(inventory))
    monkeypatch.setenv("NODE_ROLES_FILE", str(tmp_path / "missing-catalog.json"))
    monkeypatch.setenv("VERTEP_DEPLOYMENT_FILE", str(location))
    assert node_roles()["gpu"]["capabilities"] == inventory["execution"]["image"]["capabilities"]
    plan = create_plan({}, "core", "1.2.3", ["text", "voice"], inventory=inventory)
    assert plan["selected_modules"] == ["audio", "text"]
    assert {"text_generation", "speech_synthesis"} <= set(plan["capabilities"])
    assert "worker" in plan["services"]
