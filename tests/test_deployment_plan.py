import json
import subprocess
import sys
from pathlib import Path

import pytest

from core.deployment_plan import verify_plan


def test_native_plan_command_uses_module_ids(tmp_path):
    output = tmp_path / "deployment-plan.json"
    subprocess.run([sys.executable, "scripts/deployment-plan.py",
                    "config/deployment-services.json", "--node-kind", "worker",
                    "--version", "1.2.3", "--modules", "audio", "image",
                    "--output", str(output)], check=True)
    plan = json.loads(output.read_text(encoding="utf-8"))
    assert plan["system_components"] == ["worker"]
    assert plan["selected_modules"] == ["audio", "image"]
    assert verify_plan(plan)


def test_each_module_has_a_valid_worker_plan():
    from core.deployment_plan import create_modular_plan, deployment_services

    inventory = deployment_services(Path("config/deployment-services.json"))
    for module_id, services in inventory["modules"].items():
        plan = create_modular_plan(inventory, "worker", "1.2.3", [module_id])
        assert verify_plan(plan)
        assert plan["system_components"] == ["worker"]
        assert plan["selected_modules"] == [module_id]
        assert set(plan["services"]) == set(inventory["worker"]) | set(services)
        assert set(plan["capabilities"]) == set(inventory["execution"][module_id]["capabilities"])
        assert "postgres" not in plan["services"]


def test_plan_tampering_and_unknown_modules_fail():
    from core.deployment_plan import create_modular_plan, deployment_services

    inventory = deployment_services(Path("config/deployment-services.json"))
    plan = create_modular_plan(inventory, "core", "1.2.3", [])
    plan["services"].append("worker")
    assert not verify_plan(plan)
    with pytest.raises(ValueError):
        create_modular_plan(inventory, "core", "1.2.3", ["unknown"])
    with pytest.raises(ValueError):
        create_modular_plan(inventory, "unknown", "1.2.3", [])


def test_native_plan_schema_and_digest_do_not_change():
    from core.deployment_plan import create_modular_plan, deployment_request_fields, deployment_services

    inventory = deployment_services(Path("config/deployment-services.json"))
    expected = {'core': '36d6bf8ba72080456b8cf01a2938851616d546ab357630c691ca290467449d57', 'worker': '7c42f1f2846c9a59cd9da2db9071b48c27b4183d5a921b2dfeb114a2c12ba940'}
    for component, previous_digest in expected.items():
        plan = create_modular_plan(inventory, component, "1.2.3", [])
        assert plan["schema"] == 2 and verify_plan(plan)
        assert plan["sha256"] == previous_digest
        assert {"role", "additional_roles"}.isdisjoint(plan)
        assert deployment_request_fields(plan) == {
            "schema": 2, "version": "1.2.3", "plan_sha256": previous_digest,
            "system_components": plan["system_components"], "selected_modules": [],
        }


def test_unassigned_worker_plan_has_only_system_services():
    from core.deployment_plan import create_modular_plan, deployment_services, plan_scope

    inventory = deployment_services(Path("config/deployment-services.json"))
    plan = create_modular_plan(inventory, "worker", "1.2.3", [])
    assert plan_scope(plan) == ("worker", [])
    assert plan["services"] == inventory["worker"]
    assert plan["selected_modules"] == plan["capabilities"] == []
    assert verify_plan(plan)


def test_core_plan_can_combine_modules_deterministically():
    from core.deployment_plan import create_modular_plan, deployment_services

    inventory = deployment_services(Path("config/deployment-services.json"))
    plan = create_modular_plan(inventory, "core", "1.2.3", ["text", "image", "text"])
    assert plan["selected_modules"] == ["image", "text"]
    assert {"core", "worker", "comfyui", "ollama"} <= set(plan["services"])
    assert {"image_generation", "text_generation"} <= set(plan["capabilities"])
    assert verify_plan(plan)
    assert plan == create_modular_plan(inventory, "core", "1.2.3", ["image", "text"])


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
                     "VERTEP_CERTIFICATE_MANAGER_IMAGE"):
        assert "${" + variable in compose


def test_host_identity_comes_from_applied_system_components(tmp_path):
    from core.deployment_plan import deployed_node_kind

    path = tmp_path / "deployment-plan.json"
    assert deployed_node_kind(tmp_path) is None
    path.write_text(json.dumps({"schema": 1}))
    assert deployed_node_kind(tmp_path) is None
    path.write_text(json.dumps({"schema": 2, "system_components": ["worker"], "selected_modules": ["image"]}))
    assert deployed_node_kind(tmp_path) == "worker"
    path.write_text(json.dumps({"schema": 2, "system_components": ["core", "worker"]}))
    assert deployed_node_kind(tmp_path) == "core"


def test_packaged_execution_profiles_use_exact_module_ids(tmp_path, monkeypatch):
    from core.deployment_plan import create_modular_plan, deployment_services, execution_profiles

    location = tmp_path / "signed-deployment.json"
    location.write_bytes(Path("config/deployment-services.json").read_bytes())
    monkeypatch.setenv("VERTEP_DEPLOYMENT_FILE", str(location))
    inventory = deployment_services()
    assert execution_profiles(inventory)["image"]["capabilities"] == inventory["execution"]["image"]["capabilities"]
    plan = create_modular_plan(inventory, "core", "1.2.3", ["text", "audio"])
    assert plan["selected_modules"] == ["audio", "text"]
    assert {"text_generation", "speech_synthesis"} <= set(plan["capabilities"])
    assert "worker" in plan["services"]


def test_release_refresh_preserves_capabilities_and_removes_only_retired_services():
    from core import deployment_plan as deployment

    inventory = deployment.deployment_services()
    plan = deployment.create_modular_plan(inventory, "core", "0.0.5.18", ["audio"])
    plan["services"] += ["dispatcher", "scheduler"]
    plan["sha256"] = deployment._plan_digest({k: v for k, v in plan.items() if k != "sha256"})
    updated = deployment.sync_plan_for_release(plan, inventory, "0.0.6.37")
    assert deployment.verify_plan(updated)
    assert updated["version"] == "0.0.6.37"
    assert updated["services"] == plan["services"][:-2]
    assert updated["selected_modules"] == plan["selected_modules"]
    assert updated["capabilities"] == plan["capabilities"]
