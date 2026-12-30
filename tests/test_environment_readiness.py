"""#445: automated consumer-level readiness, not physical GPU acceptance."""
import importlib.util
import json
import subprocess
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.module_postgres import module_postgres  # noqa: F401 (fixture)
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import health_checks as hc
from core.health_observation import read_observation, write_observation

ROOT = Path(__file__).resolve().parents[1]


def load_script(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), ROOT / 'scripts' / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def client(monkeypatch, tmp_path):
    from core.api import setup, observability
    monkeypatch.setenv('CONFIG_ROOT', str(tmp_path))
    monkeypatch.setenv('UPDATE_STATE_DIR', str(tmp_path / 'update'))
    monkeypatch.setattr(hc, 'check_postgres', lambda: (True, 'ok'))
    monkeypatch.setattr(hc, 'check_redis', lambda: (True, 'ok'))
    monkeypatch.setattr(hc, 'check_ollama', lambda url=None: (False, 'health_endpoint_unavailable'))
    monkeypatch.setattr(hc, 'check_comfyui', lambda: (True, 'ok'))
    monkeypatch.setattr(hc, 'check_gpu_worker', lambda: (True, 'health_worker_ready'))
    monkeypatch.setattr(observability, '_run_health_checks', hc.run_checks)
    monkeypatch.setattr(observability, '_health_status', hc.health_status)
    monkeypatch.delenv('CORE_ADDRESS', raising=False)
    from core import node_registry
    from core.state import store
    from core.version import WORKER_API, application_version
    from datetime import datetime, timezone

    monkeypatch.setenv("NODE_NAME", "local-worker")
    stamp = datetime.now(timezone.utc).isoformat()
    monkeypatch.setattr(node_registry, "registered_nodes", lambda: [{"node_id": "local-worker", "status": "READY"}])
    monkeypatch.setattr(store, "load_workers", lambda: [{
        "node_name": "local-worker", "status": "READY", "last_seen": stamp,
        "worker_api": WORKER_API, "version": application_version(),
        "self_test": {"status": "PASSED", "checked_at": stamp, "module_results": {}},
    }])
    path = tmp_path / 'host-health' / 'observation.json'
    monkeypatch.setenv('HOST_HEALTH_OBSERVATION', str(path))
    write_observation(path, {'docker': True, 'gpu': True, 'cuda': True})
    app = FastAPI()
    app.include_router(setup.router)
    app.include_router(observability.router)
    return TestClient(app), tmp_path, path


@pytest.mark.parametrize('fault', ['missing', 'stale', 'future', 'malformed', 'negative', 'boolean_time', 'nan', 'missing_check', 'wrong_schema', 'oversized'])
def test_observation_failure_and_recovery_reaches_all_consumers(client, fault):
    api, root, path = client
    good = {'schema': 1, 'observed_at': time.time(), 'checks': {'docker': True}}
    if fault == 'missing':
        path.rename(path.with_suffix('.saved'))
    else:
        if fault == 'stale': good['observed_at'] -= 100
        if fault == 'future': good['observed_at'] += 100
        if fault == 'negative': good['checks']['docker'] = False
        if fault == 'boolean_time': good['observed_at'] = True
        if fault == 'nan': good['observed_at'] = float('nan')
        if fault == 'missing_check': good['checks'] = {}
        if fault == 'wrong_schema': good['schema'] = 2
        path.write_text('bad-json' if fault == 'malformed' else 'x' * 20000 if fault == 'oversized' else json.dumps(good), encoding='utf-8')
    setup = api.get('/api/setup/health').json()
    assert not setup['ready'] and setup['status'] == 'UNHEALTHY'
    assert setup['details']['docker']['required']
    # Information endpoint remains compatible, but the actual gate is 503.
    assert api.get('/api/health').status_code == 200
    assert api.get('/api/health').json()['status'] == 'UNHEALTHY'
    assert api.get('/api/health/ready').status_code == 503
    write_observation(path, {'docker': True})
    assert api.get('/api/setup/health').json()['ready']
    assert api.get('/api/health/ready').status_code == 200


def test_stopped_probe_expires_even_when_last_result_was_success(client, monkeypatch):
    import core.health_observation as observation
    api, _, path = client
    stamp = json.loads(path.read_text())['observed_at']
    monkeypatch.setattr(observation.time, 'time', lambda: stamp + 91)
    assert api.get('/api/health/ready').status_code == 503


def test_native_host_still_runs_real_cli_boundary(monkeypatch):
    monkeypatch.delenv('HOST_HEALTH_OBSERVATION', raising=False)
    monkeypatch.setattr(hc.Path, 'exists', lambda self: False)
    calls = []
    monkeypatch.setattr(hc.subprocess, 'run', lambda cmd, **kw: calls.append((cmd, kw)))
    assert hc.check_docker()[0]
    assert calls[0][0] == ['docker', 'info'] and calls[0][1]['check']
    def unavailable(*args, **kwargs):
        raise subprocess.TimeoutExpired('docker', 10)
    monkeypatch.setattr(hc.subprocess, 'run', unavailable)
    assert not hc.check_docker()[0]


def test_container_without_host_source_does_not_fallback_to_local_cli(monkeypatch):
    monkeypatch.delenv('HOST_HEALTH_OBSERVATION', raising=False)
    monkeypatch.setattr(hc.Path, 'exists', lambda self: True)
    monkeypatch.setattr(hc.subprocess, 'run', lambda *a, **k: pytest.fail('local CLI used'))
    assert not hc.check_docker()[0]


@pytest.mark.parametrize('backend,extras,ollama_required', [
    ('skip', ['image'], False), ('external', ['image'], False), ('openai', [], False),
    ('ollama', [], True), ('external', ['text'], True),
])
def test_selected_modules_and_backend_drive_api_gate(client, backend, extras, ollama_required):
    from core.deployment_plan import create_modular_plan, deployment_services
    api, root, _ = client
    plan = create_modular_plan(deployment_services(), 'core', '0.0.3.57', extras)
    (root / 'deployment-plan.json').write_text(json.dumps(plan), encoding='utf-8')
    (root / 'installation.json').write_text(json.dumps({'ai_backend': {'type': backend}}), encoding='utf-8')
    report = api.get('/api/setup/health').json()
    assert ('ollama' in report['required']) is ollama_required
    assert report['ready'] is (not ollama_required)
    if not ollama_required:
        assert report['checks']['ollama'] == 'OPTIONAL'
    assert api.get('/api/health/ready').status_code == (503 if ollama_required else 200)


def test_wizard_selection_changes_and_preserves_additional_gpu(client, monkeypatch):
    from core.deployment_plan import create_modular_plan, deployment_services
    api, root, _ = client
    monkeypatch.setenv('VERTEP_VERSION', '0.0.3.57')
    plan = create_modular_plan(deployment_services(), 'core', '0.0.3.57', ['image'])
    (root / 'deployment-plan.json').write_text(json.dumps(plan), encoding='utf-8')
    for backend in ['skip', 'ollama', 'external']:
        response = api.post('/api/setup/selection', json={'setup_action': 'install_core', 'ai_backend': backend})
        assert response.status_code == 200
        request = json.loads((root / 'deployment-request.json').read_text())
        assert 'image' in request['selected_modules']
        report = api.get('/api/setup/health', params={'backend': backend}).json()
        assert ('ollama' in report['required']) is (backend == 'ollama')
        assert report['deployment']['state'] == 'PENDING' and report['ready'] is False
        assert not (root / 'installation.json').exists()
    # The pending selection does not overwrite the executor's applied plan.
    assert json.loads((root / 'deployment-plan.json').read_text()) == plan


def test_selected_gpu_failure_is_required_and_worker_separate(client):
    api, _, path = client
    write_observation(path, {'docker': True, 'gpu': True, 'cuda': False})
    report = api.get('/api/setup/health?selected_modules=image&backend=skip').json()
    assert not report['ready']
    assert report['checks']['gpu'] == 'OK' and report['checks']['comfyui'] == 'OK'
    assert report['checks']['cuda'].startswith('OFFLINE')
    assert report['details']['cuda']['required']
    assert report['checks']['gpu_worker'] == 'OPTIONAL'  # Enrollment follows setup.


def test_wizard_checks_contain_only_probes_not_selection_metadata(client):
    api, _, _ = client
    report = api.get('/api/setup/health?selected_modules=image&backend=skip').json()
    assert report['ready'] is True
    assert 'selected_modules' not in report['checks'] and 'selected_modules' not in report['details']
    assert all(value == 'OK' or value == 'OPTIONAL' for value in report['checks'].values())


def test_applied_plan_supersedes_stale_environment_and_pending_selection(client, monkeypatch):
    from core.deployment_plan import create_modular_plan, deployment_services
    api, root, _ = client
    monkeypatch.setenv('NODE_ADDITIONAL_ROLES', 'gpu,text')
    (root / 'installation.json').write_text(json.dumps({'completed_at': 'now', 'ai_backend': {'type': 'external'}}))
    (root / 'setup-selection.json').write_text(json.dumps({'setup_action': 'install_core', 'selected_modules': ['image', 'text']}))
    (root / 'deployment-plan.json').write_text(json.dumps(create_modular_plan(deployment_services(), 'core', '0.0.3.57', [])))
    report = api.get('/api/setup/health').json()
    assert report['ready'] and 'cuda' not in report['required'] and 'ollama' not in report['required']


@pytest.mark.parametrize('selected,backend_url,ollama_required', [
    ([], None, False),
    (['text'], None, True),
    ([], 'http://ollama-remote:11434', True),
])
def test_completed_core_managed_ollama_follows_applied_plan(client, selected, backend_url, ollama_required):
    from core.deployment_plan import create_modular_plan, deployment_services
    api, root, _ = client
    plan_doc = create_modular_plan(deployment_services(), 'core', '0.0.3.57', selected)
    ai_backend = {'type': 'ollama', 'url': backend_url, 'model': 'llama3.2'}
    (root / 'deployment-plan.json').write_text(json.dumps(plan_doc), encoding='utf-8')
    (root / 'installation.json').write_text(
        json.dumps({'completed_at': 'now', 'setup_action': 'install_core', 'ai_backend': ai_backend}),
        encoding='utf-8',
    )
    ready = api.get('/api/health/ready')
    assert ready.status_code == (503 if ollama_required else 200)
    assert ('ollama' in ready.json()['checks']['required']) is ollama_required


def test_selection_refuses_the_gpu_module_on_a_host_without_gpu(client):
    """A failed ComfyUI start rolls back every other selected service, so the wizard
    must not stage the GPU module where bootstrap detected no GPU."""
    api, root, _ = client
    (root / 'hardware.json').write_text(json.dumps({'gpu': {'vendor': 'none'}}))
    response = api.post('/api/setup/selection', json={'setup_action': 'install_core', 'ai_backend': 'skip',
                                                       'selected_modules': ['image', 'audio']})
    assert response.status_code == 422 and 'GPU' in response.json()['detail']
    assert not (root / 'deployment-request.json').exists()
    assert api.post('/api/setup/selection', json={'setup_action': 'install_core', 'ai_backend': 'skip',
                                                  'selected_modules': ['audio']}).status_code == 200


def test_health_reports_the_deployment_state_of_the_selected_services(client):
    api, root, _ = client
    (root / 'deployment-status.json').write_text(json.dumps(
        {'state': 'FAILED', 'phase': 'VERIFYING', 'error': 'Вибрані сервіси не в робочому стані: comfyui'}))
    report = api.get('/api/setup/health', params={'backend': 'skip', 'selected_modules': ''}).json()
    assert report['deployment'] == {'state': 'FAILED', 'phase': 'VERIFYING',
                                    'error': 'Вибрані сервіси не в робочому стані: comfyui'}
    (root / 'deployment-request.json').write_text('{}')
    assert api.get('/api/setup/health', params={'backend': 'skip', 'selected_modules': ''}).json()[
        'deployment']['state'] == 'PENDING'


def test_wizard_selection_does_not_persist_backend_key(client):
    api, root, _ = client
    response = api.post('/api/setup/selection', json={'setup_action': 'install_core', 'ai_backend': 'external', 'backend_api_key': 'secret-key'})
    assert response.status_code == 200
    assert 'secret-key' not in response.text
    for path in root.glob('*.json'):
        assert 'secret-key' not in path.read_text(encoding='utf-8')


def test_gpu_worker_registration_and_self_test_remain_required_after_setup(client, monkeypatch):
    api, root, _ = client
    (root / 'installation.json').write_text(json.dumps({'completed_at': 'now'}))
    _gpu_plan(root, monkeypatch)
    monkeypatch.setattr(hc, 'check_gpu_worker', lambda: (False, 'health_worker_not_ready'))
    report = api.get('/api/setup/health').json()
    assert not report['ready'] and report['details']['gpu_worker']['required']


def test_native_cuda_computes_without_nvcc(monkeypatch):
    monkeypatch.delenv('HOST_HEALTH_OBSERVATION', raising=False)
    monkeypatch.setattr(hc.subprocess, 'run', lambda *a, **k: pytest.fail('nvcc called'))
    class Tensor:
        def __matmul__(self, other): return self
        def __eq__(self, other): return self
        def all(self): return self
        def item(self): return True
    tensor = Tensor()
    torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True, synchronize=lambda: None),
                            ones=lambda *a, **k: tensor)
    monkeypatch.setitem(sys.modules, 'torch', torch)
    assert hc.check_cuda()[0]
    torch.cuda.synchronize = lambda: (_ for _ in ()).throw(RuntimeError('driver failure'))
    assert not hc.check_cuda()[0]


def test_host_probe_runs_inside_actual_comfyui_and_publishes_no_secrets(tmp_path, monkeypatch):
    module = load_script('host-health.py')
    (tmp_path / 'config').mkdir()
    (tmp_path / 'config/deployment-plan.json').write_text(json.dumps({'services': ['core', 'worker', 'comfyui']}))
    calls = []
    def runner(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(stdout=json.dumps({'gpu': True, 'cuda': False, 'password': 'must-not-leak'}))
    monkeypatch.setattr(module.subprocess, 'run', runner)
    result = module.observe(tmp_path)
    assert result == {'docker': True, 'gpu': True, 'cuda': False}
    assert calls[0] == ['docker', 'info']
    # The ComfyUI images ship only python3 (no "python"): the probe must call it by that name.
    assert calls[1][-6:-2] == ['exec', '-T', 'comfyui', 'python3']
    for dockerfile in ('docker/comfyui-nvidia/Dockerfile', 'docker/comfyui-amd/Dockerfile'):
        assert 'python3 -m pip install' in (Path(__file__).parents[1] / dockerfile).read_text(encoding='utf-8')
    assert 'nvcc' not in module.GPU_PROBE and 'synchronize' in module.GPU_PROBE
    assert 'must-not-leak' not in json.dumps(result)


def test_invalid_selection_does_not_write_request(client):
    api, root, _ = client
    for body in ({'setup_action': 'bogus'}, {'ai_backend': 'unknown'},
                 {'backend_url': 'https://user:password@example.com'}):
        assert api.post('/api/setup/selection', json=body).status_code == 422
    assert not (root / 'deployment-request.json').exists()
    assert not (root / 'setup-selection.json').exists()


def test_setup_selects_modules_from_the_packaged_inventory(client, monkeypatch):
    from core import deployment_plan

    api, root, _ = client
    inventory = json.loads((ROOT / "config/deployment-services.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(deployment_plan, "deployment_services", lambda: inventory)
    status = api.get("/api/setup").json()
    assert set(status["deployment_modules"]) == set(inventory["modules"]) | {"brands", "characters", "storyboard"}
    assert status["deployment_module_permissions"]["characters"]
    assert {item["id"]: item["availability"] for item in status["other_official_modules"]} == {
        "web-ui": "system", "lab": "separate", "real_tests": "catalog", "telegram": "catalog",
    }
    payload = {"setup_action": "install_core", "ai_backend": "skip"}
    assert api.post("/api/setup/selection", json={**payload, "selected_modules": ["core"]}).status_code == 422
    assert api.post("/api/setup/selection", json={**payload, "selected_modules": ["text"]}).status_code == 200
    request = json.loads((root / "deployment-request.json").read_text(encoding="utf-8"))
    assert request["selected_modules"] == ["text"]
    assert request["request_id"]
    assert api.post("/api/setup/selection", json={**payload, "selected_modules": ["text"]}).status_code == 200
    assert json.loads((root / "deployment-request.json").read_text()) == request
    response = api.get("/api/setup/health", params={"setup_action": "install_core", "backend": "skip",
                                                    "selected_modules": "text,brands,characters,storyboard"})
    assert response.status_code == 200 and "ollama" in response.json()["required"]


def test_setup_default_selects_all_application_modules(client, monkeypatch):
    """All application modules (brands, characters, storyboard, monitoring) are enabled by default
    on a clean install (owner decision: «усі»)."""
    from core import deployment_plan

    api, root, _ = client
    inventory = json.loads((ROOT / "config/deployment-services.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(deployment_plan, "deployment_services", lambda: inventory)
    status = api.get("/api/setup").json()
    expected = set(inventory["modules"]) | {"brands", "characters", "storyboard", "monitoring"}
    assert set(status["deployment_modules"]) == expected
    assert set(status["selected_modules"]) == {"brands", "characters", "storyboard", "monitoring"}


def test_character_engine_wizard_offer_is_opt_in_and_bound_to_signed_digest(client, monkeypatch):
    from core import deployment_plan
    from core.api import setup

    api, root, _ = client
    inventory = json.loads((ROOT / "config/deployment-services.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(deployment_plan, "deployment_services", lambda: inventory)
    monkeypatch.setattr(setup, "_character_engine_offer", lambda: None)
    assert "character_engine" not in api.get("/api/setup").json()["deployment_modules"]
    offer = {"manifest": {"permissions": ["character_engine.characters.read"]}, "package_sha256": "a" * 64}
    monkeypatch.setattr(setup, "_character_engine_offer", lambda: offer)
    status = api.get("/api/setup").json()
    assert "character_engine" in status["deployment_modules"]
    assert "character_engine" not in status["selected_modules"]
    assert status["deployment_module_permissions"]["character_engine"] == offer["manifest"]["permissions"]
    digests = status["deployment_signed_package_sha256"]
    selection = {"setup_action": "install_core", "ai_backend": "skip", "selected_modules": ["character_engine"]}
    assert api.post("/api/setup/selection", json=selection).status_code == 409
    assert api.post("/api/setup/selection", json={**selection, "signed_package_sha256": digests}).status_code == 422
    selection["selected_modules"] += ["characters", "text"]
    assert api.post("/api/setup/selection", json={**selection, "signed_package_sha256": digests}).status_code == 200
    saved = json.loads((root / "setup-selection.json").read_text())
    assert saved["module_permissions"]["character_engine"] == offer["manifest"]["permissions"]
    assert saved["signed_package_sha256"] == digests
    assert "character_engine" not in saved["selected_modules"]  # not a compose service
    assert "character_engine" in api.get("/api/setup").json()["selected_modules"]
    offer["package_sha256"] = "b" * 64
    assert "character_engine" not in api.get("/api/setup").json()["selected_modules"]
    assert api.post("/api/setup/selection", json={**selection, "signed_package_sha256": digests}).status_code == 409


def test_setup_keeps_saved_empty_application_module_choice(client, monkeypatch):
    """An explicit choice of no application modules survives reopening the wizard."""
    from core import deployment_plan

    api, root, _ = client
    inventory = json.loads((ROOT / "config/deployment-services.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(deployment_plan, "deployment_services", lambda: inventory)
    (root / "setup-selection.json").write_text(json.dumps({"role": "core", "module_permissions": {}}))
    assert not {"brands", "characters", "storyboard"} & set(api.get("/api/setup").json()["selected_modules"])


def test_reconcile_initial_modules_continues_after_module_failure(client, monkeypatch):
    """A failed module installation is marked failed and does not block other modules
    (owner decision: «відключати його і продовжувати інсталяцію»)."""
    from core import deployment_plan, node_registry, system_state
    from core.first_run import _read, _write
    from core.module.first_run import module_setup_progress, reconcile_initial_modules
    from core.module.lifecycle import LifecycleError
    from core.state import store
    from core.workflow.runtime import module_runtime

    api, root, _ = client
    inventory = json.loads((ROOT / "config/deployment-services.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(deployment_plan, "deployment_services", lambda: inventory)
    monkeypatch.setenv("WORKFLOW_STATE_ROOT", str(root / "workflow-state"))
    monkeypatch.setenv("VERTEP_MODULE_LIFECYCLE_ROOT", str(root / "module-lifecycle"))
    monkeypatch.setenv("VERTEP_MODULE_PLACEMENT_FILE", str(root / "module-placement.json"))
    monkeypatch.setenv("NODE_NAME", "local-worker")
    monkeypatch.setattr(system_state, "dispatch_allowed", lambda: True)
    node = {"node_id": "local-worker", "status": "READY"}
    monkeypatch.setattr(node_registry, "registered_nodes", lambda: [node])
    worker = {**node, "node_name": "local-worker", "status": "READY"}
    monkeypatch.setattr(store, "load_workers", lambda: [worker])

    response = api.post("/api/setup/selection", json={"setup_action": "install_core", "ai_backend": "skip",
                                                     "selected_modules": ["text", "monitoring", "brands"]})
    assert response.status_code == 200, response.text
    password = "Strong-setup-password-2026"
    response = api.post("/api/setup/complete", json={"setup_action": "install_core", "ai_backend": "skip",
                        "installation_name": "Test CORE", "username": "admin", "password": password,
                        "password_confirmation": password})
    assert response.status_code == 200, response.text
    request_id = _read("deployment-request.json")["request_id"]
    assert _read("installation.json")["initial_modules"] == {
        "deployment_request_id": request_id, "permissions": {"text": [], "monitoring": ["monitoring.read"], "brands": []},
    }

    runtime = module_runtime()
    lifecycle = runtime.lifecycle

    # Make brands installation fail by raising from install_bundled.
    original_install = lifecycle.install_bundled
    def failing_install(name):
        if name == "brands":
            raise LifecycleError("brands installation failed")
        return original_install(name)
    monkeypatch.setattr(lifecycle, "install_bundled", failing_install)

    _write("deployment-status.json", {"state": "SUCCEEDED", "request_id": request_id, "runtime_set_verified": True})
    reconcile_initial_modules()

    # brands has no record (install_bundled raised before saving); text and monitoring are installed.
    assert lifecycle.record("brands") is None
    assert lifecycle.record("text") is not None
    assert lifecycle.record("monitoring") is not None

    progress = module_setup_progress()
    assert progress["brands"]["state"] == "failed"
    assert progress["text"]["state"] in {"installing", "installed", "waiting"}
    assert progress["monitoring"]["state"] in {"installing", "installed", "waiting"}


def test_setup_activates_all_selected_application_modules_only_after_the_local_worker_is_ready(client, monkeypatch, module_postgres):
    from core import deployment_plan, node_registry, system_state
    from core.first_run import _read, _write
    from core.module.first_run import module_setup_progress, reconcile_initial_modules
    from core.module.lifecycle import bundled_manifest
    from core.state import store
    from core.workflow.runtime import module_runtime

    api, root, _ = client
    inventory = json.loads((ROOT / "config/deployment-services.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(deployment_plan, "deployment_services", lambda: inventory)
    monkeypatch.setenv("WORKFLOW_STATE_ROOT", str(root / "workflow-state"))
    monkeypatch.setenv("VERTEP_MODULE_LIFECYCLE_ROOT", str(root / "module-lifecycle"))
    monkeypatch.setenv("VERTEP_MODULE_PLACEMENT_FILE", str(root / "module-placement.json"))
    monkeypatch.setenv("NODE_NAME", "local-worker")
    monkeypatch.setenv("VERTEP_MODULE_DATABASE_URL", module_postgres)
    monkeypatch.setattr(system_state, "dispatch_allowed", lambda: True)
    node = {"node_id": "local-worker", "status": "READY"}
    monkeypatch.setattr(node_registry, "registered_nodes", lambda: [node])
    worker = {**node, "node_name": "local-worker", "status": "READY"}
    monkeypatch.setattr(store, "load_workers", lambda: [worker])

    selected_modules = ["brands", "characters", "storyboard", "monitoring"]
    response = api.post("/api/setup/selection", json={"setup_action": "install_core", "ai_backend": "skip",
                                                     "selected_modules": selected_modules})
    assert response.status_code == 200, response.text
    assert set(api.get("/api/setup").json()["selected_modules"]) == set(selected_modules)
    deployed_modules = set(_read("deployment-request.json")["selected_modules"])
    assert not {"brands", "characters", "storyboard"} & deployed_modules
    assert "monitoring" in deployed_modules
    password = "Strong-setup-password-2026"
    response = api.post("/api/setup/complete", json={"setup_action": "install_core", "ai_backend": "skip",
                        "installation_name": "Test CORE", "username": "admin", "password": password,
                        "password_confirmation": password})
    assert response.status_code == 200, response.text
    request_id = _read("deployment-request.json")["request_id"]
    assert _read("installation.json")["initial_modules"] == {
        "deployment_request_id": request_id,
        "permissions": {
            "brands": [],
            "characters": ["characters.read", "characters.write", "characters.collaborate", "characters.files"],
            "storyboard": ["storyboard.read"],
            "monitoring": ["monitoring.read"],
        },
    }
    from hashlib import sha256
    from core.api.auth import AdminAuthMiddleware
    monkeypatch.setenv("SETUP_TOKEN_HASH", sha256(b"setup-test-code").hexdigest())
    app = FastAPI()
    from core.api.setup import router
    app.include_router(router)
    app.add_middleware(AdminAuthMiddleware)
    secured = TestClient(app, headers={"Authorization": ""})
    assert secured.get("/api/setup/module-progress").status_code == 401
    assert secured.post("/api/setup/selection", headers={"X-Vertep-Setup-Token": "setup-test-code"},
                        json={}).status_code == 401
    assert secured.get("/api/setup/module-progress", headers={"X-Vertep-Setup-Token": "setup-test-code"}).json()[
        "modules"]["brands"] == {"state": "pending"}
    runtime = module_runtime()
    reconcile_initial_modules()
    assert set(runtime.lifecycle.records()) == set(selected_modules)
    assert {state["state"] for state in runtime.lifecycle.records().values()} == {"INSTALLED"}
    assert not runtime.modules.placement.placement

    _write("deployment-status.json", {"state": "SUCCEEDED", "request_id": request_id, "runtime_set_verified": True})
    reconcile_initial_modules()
    assert not runtime.modules.placement.placement
    from datetime import datetime, timezone
    from core.version import WORKER_API, application_version
    worker["last_seen"] = datetime.now(timezone.utc).isoformat()
    worker.update(worker_api=WORKER_API, version=application_version(),
                  self_test={"status": "PASSED", "checked_at": worker["last_seen"], "module_results": {}})
    reconcile_initial_modules()
    assert runtime.modules.placement.placement == {name: ["local-worker"] for name in selected_modules}
    assert runtime.modules.placement.approvals["monitoring"] == ["monitoring.read"]

    import psycopg

    # No module runs behind these endpoints; the real file migration (#651) is covered by
    # tests/test_characters_module.py and tests/test_characters_browser_rbac.py.
    monkeypatch.setattr("core.module.gateway.migrate_character_files", lambda instance: None)
    reports = []
    for name in selected_modules:
        reports.append({**bundled_manifest(name), "ready": True, "origin": "bundled", "enabled": False,
                        "endpoint": f"http://vertep-mod-{name}:8080"})
    runtime.modules.report_node("other-worker", reports)
    reconcile_initial_modules()
    assert all(runtime.lifecycle.record(name)["state"] == "INSTALLED" for name in selected_modules)
    runtime.modules.report_node("local-worker", reports)
    reconcile_initial_modules()
    states = {name: runtime.lifecycle.record(name)["state"] for name in selected_modules}
    reasons = {name: [(item.node_id, item.reported_ready, item.reasons)
                       for item in runtime.modules.instances(name)] for name in selected_modules}
    assert all(state == "ACTIVE" for state in states.values()), (states, reasons)
    assert all(state["state"] == "complete" for state in module_setup_progress().values())

    with psycopg.connect(module_postgres) as database:
        schemas = {row[0] for row in database.execute("SELECT schema_name FROM information_schema.schemata")}
    assert {f"mod_{name}" for name in selected_modules} <= schemas

    original_records = runtime.lifecycle.records()
    reconcile_initial_modules()
    assert runtime.lifecycle.records() == original_records
    assert all(runtime.lifecycle.record(name)["state"] == "ACTIVE" for name in selected_modules)

    runtime.lifecycle.deactivate("brands")
    reconcile_initial_modules()
    assert runtime.lifecycle.record("brands")["state"] == "INACTIVE"


@pytest.mark.parametrize('fault', ['none', 'http_only', 'stale', 'revoked', 'missing_registration', 'unrelated_node'])
def test_gpu_worker_gate_uses_local_enrollment_and_measured_self_test(monkeypatch, fault):
    from datetime import datetime, timedelta, timezone
    from core import node_registry
    from core.state import store
    stamp = datetime.now(timezone.utc)
    checked_at = stamp - timedelta(hours=1) if fault == 'stale' else stamp
    from core.version import WORKER_API, application_version
    worker = {'node_name': 'local-worker', 'status': 'READY', 'worker_api': WORKER_API,
              'version': application_version(),
              'last_seen': stamp.isoformat(), 'capabilities': ['image_generation'],
              'tested_capabilities': ['image_generation'],
              'self_test': {'status': 'PASSED', 'checked_at': checked_at.isoformat(),
                            'module_results': {'image': {'status': 'PASSED', 'evidence':
                                {'kind': 'image', 'bytes': 32, 'sha256': 'a' * 64}}}}}
    records = [{'node_id': 'local-worker', 'status': 'READY'}]
    if fault == 'http_only': worker['self_test']['module_results']['image']['evidence'] = {}
    if fault == 'revoked': records[0]['revoked_at'] = stamp.isoformat()
    if fault == 'missing_registration': records = []
    if fault == 'unrelated_node': worker['node_name'] = 'another-worker'
    monkeypatch.setenv('NODE_NAME', 'local-worker')
    monkeypatch.setenv('NODE_MTLS_REQUIRED', 'true')
    monkeypatch.setattr(store, 'load_workers', lambda: [worker])
    monkeypatch.setattr(node_registry, 'registered_nodes', lambda: records)
    assert hc.check_gpu_worker()[0] is (fault == 'none')


def _gpu_plan(root, monkeypatch, *other_modules):
    from core.deployment_plan import create_modular_plan, deployment_services
    plan = create_modular_plan(deployment_services(), 'core', '0.0.3.57', ['image', *other_modules])
    (root / 'deployment-plan.json').write_text(json.dumps(plan), encoding='utf-8')
    monkeypatch.setenv('NODE_CONFIG_PATH', str(root / 'node-credentials.json'))


def test_core_gpu_self_test_executes_gpu_workflow_not_just_http(monkeypatch, tmp_path):
    from worker import service
    _gpu_plan(tmp_path, monkeypatch)
    monkeypatch.setenv('DEMO_MODE', 'false')
    monkeypatch.setattr(service.httpx, 'get', lambda *a, **k: SimpleNamespace(raise_for_status=lambda: None))
    monkeypatch.setattr(service, 'verify_gpu_runtime_inventory', lambda: None)
    class Compute:
        def __init__(self): self.calls = 0
        def generate_output(self, *args):
            self.calls += 1
            return b'a' * 32, 'image/png', 'image'
    compute = Compute()
    result = service.worker_self_test({'gpu_available': True}, compute)
    assert result['status'] == 'PASSED' and compute.calls == 1
    assert result['module_results']['image']['evidence']['bytes'] == 32
    failed = service.worker_self_test({'gpu_available': False}, compute)
    assert failed['status'] == 'PASSED'
    assert failed['module_results']['image'] == {'status': 'NOT_READY', 'reason': 'gpu_unavailable'}


def test_core_without_an_image_model_keeps_its_other_modules_ready(monkeypatch, tmp_path):
    """Owner decision 01.12.2026: a clean install has no image model yet; only the GPU
    functions wait for it, the CORE host’s other modules stay dispatchable."""
    from worker import service
    from core import node_registry
    _gpu_plan(tmp_path, monkeypatch, 'text')
    monkeypatch.setattr(service, 'providers', SimpleNamespace(
        llm=lambda: SimpleNamespace(complete=lambda *a, **k: 'OK')))
    monkeypatch.setenv('DEMO_MODE', 'false')
    monkeypatch.setattr(service.httpx, 'get', lambda *a, **k: SimpleNamespace(raise_for_status=lambda: None))
    monkeypatch.setattr(service, 'verify_gpu_runtime_inventory', lambda: None)
    class Compute:
        def missing_model(self, name):
            return name == 'model.safetensors'
        def generate_output(self, *args):
            raise AssertionError('no generation without a model')
    result = service.worker_self_test({'gpu_available': True}, Compute())
    assert result['status'] == 'PASSED'
    assert result['module_results']['image']['status'] == 'NOT_READY'
    assert result['module_results']['image']['reason'] == 'image_model_missing'
    assert result['module_results']['text']['status'] == 'PASSED'
    # A standalone GPU node without a model is simply not ready, with the same reason.
    from core.deployment_plan import create_modular_plan, deployment_services
    plan = create_modular_plan(deployment_services(), 'worker', '0.0.3.57', ['image'])
    gpu = service.worker_self_test({'gpu_available': True}, Compute(), plan=plan)
    assert gpu['status'] == 'PASSED'
    assert gpu['module_results']['image']['reason'] == 'image_model_missing'
    # CORE keeps the capabilities other local modules provide (video_assembly is also Text's).
    monkeypatch.setenv('CONFIG_ROOT', str(tmp_path))
    gpu_only = node_registry.gpu_only_capabilities()
    assert 'image_generation' in gpu_only and 'video_assembly' not in gpu_only


def test_comfyui_adapter_reads_its_checkpoint_list(monkeypatch):
    from adapters import comfyui
    from adapters.providers import DefaultComputeProvider
    listed = {'CheckpointLoaderSimple': {'input': {'required': {'ckpt_name': [['sdxl.safetensors']]}}}}
    monkeypatch.setenv('DEMO_MODE', 'false')
    monkeypatch.setattr(comfyui.httpx, 'get', lambda url, **k: SimpleNamespace(
        raise_for_status=lambda: None, json=lambda: listed) if url.endswith('/object_info/CheckpointLoaderSimple') else None)
    provider = DefaultComputeProvider(comfyui.ComfyUIAdapter())
    assert provider.missing_model('model.safetensors') is True
    assert provider.missing_model('sdxl.safetensors') is False


def test_health_names_a_missing_image_model(monkeypatch):
    from datetime import datetime, timezone
    from core import health_checks as hc, node_registry
    from core.state import store
    from core.version import WORKER_API, application_version
    stamp = datetime.now(timezone.utc).isoformat()
    worker = {'node_name': 'local-worker', 'status': 'READY', 'worker_api': WORKER_API,
              'version': application_version(), 'last_seen': stamp,
              'self_test': {'status': 'PASSED', 'checked_at': stamp, 'module_results':
                            {'image': {'status': 'NOT_READY', 'reason': 'image_model_missing'}}}}
    monkeypatch.setenv('NODE_NAME', 'local-worker')
    monkeypatch.setattr(store, 'load_workers', lambda: [worker])
    monkeypatch.setattr(node_registry, 'registered_nodes', lambda: [{'node_id': 'local-worker'}])
    assert hc.check_gpu_worker() == (False, 'health_gpu_model_missing')
    # Waiting for a model does not block readiness, so an update neither fails nor rolls back.
    checks = {'required': ['postgres', 'gpu_worker'], 'postgres': (True, 'ok'),
              'gpu_worker': (False, 'health_gpu_model_missing')}
    assert hc.health_status(checks) == 'HEALTHY'
    checks['gpu_worker'] = (False, 'health_worker_not_ready')
    assert hc.health_status(checks) == 'UNHEALTHY'

    worker["status"] = "OFFLINE"
    assert hc.check_gpu_worker() == (False, "health_worker_not_ready")


@pytest.mark.parametrize('failure', ['manager', 'daemon', 'compose', 'version'])
def test_bootstrap_capability_gate_refuses_before_mutations(tmp_path, failure):
    bash = shutil.which('bash') or str(Path('C:/Program Files/Git/bin/bash.exe'))
    if not Path(bash).is_file():
        pytest.skip('Bash unavailable')
    source = (ROOT / 'bootstrap.sh').read_text(encoding='utf-8')
    gate = source[source.index('service_manager=${'):source.index('. /etc/os-release')]
    # Run the actual preflight with controlled executable boundaries. The
    # executable exists in every case; a failed manager/daemon is not presence.
    stubs = '''
set -eu
fail(){ echo "REFUSED: $*"; exit 17; }
systemctl(){ echo "CALL systemctl $*" >&2; [[ "$FAULT" != manager ]]; }
docker(){
  echo "CALL docker $*" >&2
  if [[ "$1" == info ]]; then [[ "$FAULT" != daemon ]];
  elif [[ "$1" == compose ]]; then [[ "$FAULT" != compose ]] && echo v2.29.6;
  elif [[ "$1" == version ]]; then [[ "$FAULT" == version ]] && echo 23.0.0 || echo 27.3.1;
  else echo MUTATION >&2; return 99; fi
}
'''
    import os
    process = subprocess.run([bash, '-c', stubs + gate], env={**os.environ, 'FAULT': failure},
                             capture_output=True, text=True, timeout=10)
    assert process.returncode == 17 and 'REFUSED:' in process.stdout
    assert 'MUTATION' not in process.stderr
    assert 'systemctl stop' not in process.stderr and 'restart' not in process.stderr
    assert source.index('service_manager=${') < source.index('systemctl stop')


def test_signed_bundle_contains_complete_observer_contract(tmp_path):
    import hashlib
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from core.release_contract import validate_release_contract
    import yaml
    builder = load_script('build-runtime-bundle.py')
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = tmp_path / 'private.pem'
    public = tmp_path / 'public.pem'
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    public.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    from core.deployment_plan import deployment_services, execution_profiles
    roles = execution_profiles(deployment_services(ROOT / 'config/deployment-services.json'))
    services = {item for definition in roles.values() if isinstance(definition, dict) for item in definition.get('services', [])}
    lock = tmp_path / 'images.json'
    lock.write_text(json.dumps({name: {'reference': f'ghcr.io/fylypovych/vertep/{name}',
                  'digest': 'sha256:' + 'a' * 64, 'platforms': ['linux/amd64']} for name in services}))
    version = (ROOT / 'VERSION').read_text().strip()
    bundle = builder.build(ROOT, tmp_path / 'bundle', version, 1000, lock, private, 'a' * 40)
    manifest = json.loads((bundle / 'manifest.json').read_text())
    validate_release_contract(manifest, bundle, public)
    for name in ('scripts/host-health.py', 'core/health_observation.py',
                 'vertep-host-health.service', 'vertep-host-health.timer', 'docs/runtime-readiness.md'):
        assert hashlib.sha256((bundle / name).read_bytes()).hexdigest() == manifest['files'][name]['sha256']
    compose = yaml.safe_load((bundle / 'docker-compose.yml').read_text())
    core = compose['services']['core']
    assert core['healthcheck']['test'][-1].endswith('/api/health/control')
    assert any('host-health:/data/config/host-health:ro' in mount for mount in core['volumes'])
    assert not any('docker.sock' in mount for mount in core['volumes'])
    # The host guard publishes every signed scripts/ file, the probe included (#681).
    assert 'host-launcher.py" --sync' in (bundle / 'scripts/vertep').read_text(encoding='utf-8')
    # Tampering with the actual shipped probe must fail signature/file validation.
    probe = bundle / 'scripts/host-health.py'
    altered = bytearray(probe.read_bytes())
    altered[0] ^= 1
    probe.write_bytes(altered)
    with pytest.raises(RuntimeError, match='digest mismatch'):
        validate_release_contract(manifest, bundle, public)


def test_explicit_text_module_not_dropped_after_managed_text_selection(client):
    """Previously staged managed_text must not strip an explicitly chosen Text module."""
    api, root, _ = client
    assert api.post('/api/setup/selection', json={'setup_action': 'install_core', 'ai_backend': 'ollama'}).status_code == 200
    assert json.loads((root / 'setup-selection.json').read_text())['managed_text'] is True

    resp = api.post('/api/setup/selection', json={
        'setup_action': 'install_core',
        'ai_backend': 'skip',
        'selected_modules': ['audio', 'backup', 'publisher', 'text'],
    })
    assert resp.status_code == 200
    saved = json.loads((root / 'setup-selection.json').read_text())
    assert saved['selected_modules'] == ['audio', 'backup', 'publisher', 'text']
    req = json.loads((root / 'deployment-request.json').read_text())
    assert req['selected_modules'] == ['audio', 'backup', 'publisher', 'text']


def test_universal_worker_wizard_preflights_without_stopping_setup(client, monkeypatch):
    from core import deployment_plan

    api, root, _ = client
    inventory = json.loads((ROOT / "config/deployment-services.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(deployment_plan, "deployment_services", lambda: inventory)
    assert set(api.get("/api/setup").json()["setup_actions"]) == {"install_core", "join_worker"}
    selection = {"setup_action": "join_worker", "ai_backend": "skip", "core_url": "https://core.example"}
    assert api.post("/api/setup/selection", json={**selection, "selected_modules": ["text"]}).status_code == 422
    assert api.post("/api/setup/selection", json={**selection, "selected_modules": []}).status_code == 200
    assert not (root / "deployment-request.json").exists()
    response = api.get("/api/setup/health", params={"setup_action": "join_worker", "selected_modules": ""})
    assert response.status_code == 200
    assert response.json()["required"] == ["docker"]


def test_universal_worker_wizard_saves_credentials_before_deployment(client, monkeypatch):
    import asyncio

    from core import deployment_plan, first_run
    from core.api import setup

    api, root, _ = client
    inventory = json.loads((ROOT / "config/deployment-services.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(deployment_plan, "deployment_services", lambda: inventory)
    monkeypatch.setattr(first_run, "deployment_services", lambda: inventory)
    monkeypatch.setattr(first_run, "ensure_secret_store", lambda: {})
    monkeypatch.setattr(setup, "create_node_csr", lambda _: "csr")
    monkeypatch.setattr(setup, "_ensure_enrollment_id", lambda _: "onboarding-0123456789abcdef")
    (root / "pki").mkdir()
    tls = object()
    monkeypatch.setattr(setup.ssl, "create_default_context", lambda *, cadata: tls)
    certificate = "-----BEGIN CERTIFICATE-----\nPEM fixture\n-----END CERTIFICATE-----"
    credentials = {"worker_id": "node-01-0123456789abcdef", "jwt": "enrolled-token",
                   "certificate": certificate, "core_certificate": certificate}
    calls = []

    async def enroll(url, body, verify):
        calls.append(body)
        assert url == "https://core.example"
        assert verify is tls
        return setup.httpx.Response(200, json=credentials)

    monkeypatch.setattr(setup, "_enroll_with_retry", enroll)
    monkeypatch.setattr(setup, "_setup_completion_lock", asyncio.Lock())
    password = "T3mp0rary-Strong-Key!"
    payload = {"setup_action": "join_worker", "installation_name": "Node 01", "username": "operator",
               "password": password, "password_confirmation": password, "core_url": "https://core.example",
               "core_certificate": certificate, "registration_token": "one-time", "ai_backend": "skip"}
    assert api.post("/api/setup/complete", json={**payload, "password_confirmation": ""}).status_code == 422
    assert not calls
    assert not (root / "deployment-request.json").exists()

    async def submit_twice():
        transport = setup.httpx.ASGITransport(app=api.app)
        async with setup.httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await asyncio.gather(*(client.post("/api/setup/complete", json=payload) for _ in range(2)))

    responses = asyncio.run(submit_twice())
    assert sorted(response.status_code for response in responses) == [200, 409]
    response = next(response for response in responses if response.status_code == 200)
    assert {"role", "unassigned_only"}.isdisjoint(calls[0])
    assert calls[0]["capabilities"] == []
    assert json.loads((root / "node-credentials.json").read_text()) == credentials
    assert (root / "pki/node.crt").read_text() == certificate
    assert (root / "core-onboarding.crt").read_text() == certificate
    request = json.loads((root / "deployment-request.json").read_text())
    assert request["system_components"] == ["worker"]
    assert request["selected_modules"] == []
    assert {"role", "additional_roles"}.isdisjoint(request)
    assert request["plan_sha256"] == deployment_plan.create_modular_plan(inventory, "worker", request["version"], [])["sha256"]
    assert "enrolled-token" not in response.text
    assert len(calls) == 1


def test_local_comfyui_checkpoint_upload_only_publishes_a_complete_model(client, monkeypatch, tmp_path):
    import struct

    from core.api import system
    api, root, _ = client
    api.app.include_router(system.router)
    monkeypatch.setattr(system, "dispatch_allowed", lambda: True)
    checkpoint_dir = tmp_path / "checkpoints"
    checkpoint_dir.mkdir()
    monkeypatch.setenv("VERTEP_COMFYUI_CHECKPOINT_ROOT", str(checkpoint_dir))
    # setenv (not delenv) so the selection written into os.environ is undone after the test.
    monkeypatch.setenv("COMFYUI_CHECKPOINT", "model.safetensors")
    (root / "deployment-plan.json").write_text(json.dumps({
        "schema": 2, "system_components": ["core", "worker"], "selected_modules": ["image"],
    }))

    url = "/api/system/models/comfyui-checkpoint"
    assert api.get(url).json() == {"available": True, "filename": "model.safetensors", "installed": False,
                                   "models": []}
    header = json.dumps({"weight": {"dtype": "U8", "shape": [4], "data_offsets": [0, 4]}}).encode()
    checkpoint = struct.pack("<Q", len(header)) + header + b"\x00\x01\x02\x03"
    params = {"upload_id": "a" * 32, "offset": 0, "total": len(checkpoint)}
    main = checkpoint_dir / "model.safetensors"

    assert api.post(url, params={**params, "total": 3}, content=b"bad").status_code == 422
    assert not main.exists()
    partial = api.post(url, params=params, content=checkpoint[:10])
    assert partial.json() == {"received": 10, "installed": False}
    assert not main.exists()
    assert api.post(url, params={**params, "offset": 11}, content=checkpoint[11:]).status_code == 409
    finished = api.post(url, params={**params, "offset": 10}, content=checkpoint[10:])
    assert finished.json() == {"received": len(checkpoint), "installed": True}
    assert main.read_bytes() == checkpoint
    assert api.get(url).json()["installed"]
    assert api.post(url, params=params, content=checkpoint).status_code == 409
    assert main.read_bytes() == checkpoint

    # A file from the administrator's computer keeps its own name and becomes the active model;
    # the choice persists and reaches Workers as COMFYUI_CHECKPOINT.
    from core.provider_switch import provider_executor_config
    assert api.post(url, params={**params, "name": "../evil.safetensors"}, content=checkpoint).status_code == 422
    named = api.post(url, params={**params, "upload_id": "b" * 32, "name": "sdxl_base.safetensors"}, content=checkpoint)
    assert named.json() == {"received": len(checkpoint), "installed": True}
    assert api.get(url).json() == {"available": True, "filename": "sdxl_base.safetensors", "installed": True,
                                   "models": ["model.safetensors", "sdxl_base.safetensors"]}
    assert provider_executor_config()["COMFYUI_CHECKPOINT"] == "sdxl_base.safetensors"
    select = url + "/select"
    assert api.post(select, json={"name": "missing.safetensors"}).status_code == 404
    assert api.post(select, json={"name": "model.safetensors"}).json()["filename"] == "model.safetensors"
    assert api.get(url).json()["filename"] == "model.safetensors"
    assert provider_executor_config()["COMFYUI_CHECKPOINT"] == "model.safetensors"
