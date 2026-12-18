import base64
import json
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from core.module import first_run
from core.module.packages import verify_package
from core.module.trust import Publisher, TrustStore


@pytest.fixture
def signed_package(tmp_path, monkeypatch):
    key = Ed25519PrivateKey.generate()
    repository = "github.com/fylypovych/vertep"
    public_key = key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    trust = TrustStore({"vertep": Publisher("vertep", {"fixture": public_key}, [repository])})
    lifecycle = SimpleNamespace(verify=lambda package: verify_package(package, trust),
                                system_versions={"core_runtime": "0.0.5.79"})
    revision = "a" * 40
    package_path = tmp_path / "character_engine.json"
    monkeypatch.setattr(first_run, "CHARACTER_PACKAGE", package_path)
    manifest = {
        "schema_version": "2.0", "name": "character_engine", "module_id": "character_engine",
        "version": "0.0.5.79", "kind": "application", "capabilities": [],
        "publisher": "vertep", "provenance": {"repository": repository, "revision": revision},
        "container": {"image": "registry.example/vertep/engine@sha256:" + "1" * 64, "port": 8080},
    }

    def write(**overrides):
        content = {"manifest": {**manifest, **overrides}, "files": {}}
        canonical = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        package = {**content, "signer": "fixture",
                   "signature": base64.b64encode(key.sign(canonical)).decode()}
        package_path.write_text(json.dumps(package))
        return package

    return lifecycle, write, package_path


def test_only_a_verified_compatible_official_package_is_offered(signed_package):
    lifecycle, write, path = signed_package
    assert first_run._character_engine_package(lifecycle) is None
    package = write()
    assert first_run._character_engine_package(lifecycle)[2] == first_run._package_digest(package)
    package["manifest"]["version"] = "0.0.5.80"
    path.write_text(json.dumps(package))
    assert first_run._character_engine_package(lifecycle) is None
    for changes in ({"module_id": "other"}, {"core_compatibility": {"min": "0.0.5.80"}},
                    {"publisher": "acme"},
                    {"provenance": {**package["manifest"]["provenance"], "repository": "github.com/acme/x"}}):
        write(**changes)
        assert first_run._character_engine_package(lifecycle) is None
    # An independent module release has its own revision, not the CORE release commit.
    write(provenance={**package["manifest"]["provenance"], "revision": "b" * 40})
    assert first_run._character_engine_package(lifecycle) is not None


def test_reconcile_requires_opt_in_and_ready_dependencies_then_worker(signed_package, monkeypatch):
    from contextlib import nullcontext

    from core import health_checks, local_node, node_registry, system_state
    from core.module import catalog
    from core.workflow import runtime

    lifecycle, write_package, _ = signed_package
    package = write_package()
    engine = "character_engine"
    record, calls, ready = {}, [], set()
    db = {
        "installation.json": {"completed_at": "now", "installation_id": "first"},
        "deployment-plan.json": {"schema": 2, "system_components": ["core", "worker"]},
        "deployment-status.json": {"state": "SUCCEEDED", "runtime_set_verified": True, "request_id": "request"},
    }
    registry = SimpleNamespace(placement=SimpleNamespace(placement={}, approvals={}))
    registry.ready_instances = lambda name: [SimpleNamespace(node_id="local")] if name in ready else []
    registry.instances = lambda name: []
    registry.set_placement = lambda name, placement: registry.placement.placement.update({name: placement})
    registry.approve_permissions = lambda name, grants: registry.placement.approvals.update({name: grants})
    lifecycle.record = lambda name: record.get(name)
    lifecycle._lock = lambda name: nullcontext()
    lifecycle._tombstones = lambda: first_run.CHARACTER_PACKAGE.parent / "tombstones"
    def install(document):
        calls.append(document)
        record[engine] = {"state": "INSTALLED", "package": document}
    lifecycle.install = install
    lifecycle.activate = lambda name: pytest.fail("worker has not reported ready")
    monkeypatch.setattr(first_run, "_read", lambda name: db.get(name, {}))
    monkeypatch.setattr(first_run, "_write", lambda name, value: db.update({name: value}))
    monkeypatch.setattr(local_node, "local_node_id", lambda: "local")
    monkeypatch.setattr(local_node, "is_core_local_node", lambda ident: ident == "local")
    monkeypatch.setattr(node_registry, "registered_nodes", lambda: [{"node_id": "local"}])
    monkeypatch.setattr(health_checks, "check_local_worker", lambda: (True, None))
    monkeypatch.setattr(system_state, "dispatch_allowed", lambda: True)
    monkeypatch.setattr(runtime, "module_runtime", lambda: SimpleNamespace(lifecycle=lifecycle, modules=registry))
    monkeypatch.setattr(catalog, "check_placement", lambda *args: None)

    first_run.reconcile_initial_modules()
    assert not calls
    db["installation.json"]["initial_modules"] = {
        "deployment_request_id": "request",
        "permissions": {"text": [], "characters": [], engine: []},
        "signed_package_sha256": {engine: first_run._package_digest(package)},
    }
    db[first_run.PROGRESS_FILE] = {"installation_id": "first", "modules": {
        "text": {"state": "complete"}, "characters": {"state": "complete"},
    }}
    first_run.reconcile_initial_modules()
    assert not calls
    ready.update({"text", "characters"})
    first_run.reconcile_initial_modules()
    assert calls == [package]
    assert first_run.module_setup_progress()[engine]["state"] == "waiting"
    first_run.reconcile_initial_modules()
    assert calls == [package]


def test_wizard_exposes_only_verified_signed_engine_without_selecting_it(signed_package, monkeypatch):
    from core import deployment_plan
    from core.api import setup
    from core.workflow import runtime

    lifecycle, write_package, path = signed_package
    monkeypatch.setattr(runtime, "module_runtime", lambda: SimpleNamespace(lifecycle=lifecycle))
    monkeypatch.setattr(setup, "is_configured", lambda: False)
    monkeypatch.setattr(setup, "setup_status", lambda **kw: {"configured": False})
    monkeypatch.setattr(deployment_plan, "deployment_services", lambda: {"modules": {"text": []}, "worker": []})
    package = write_package()
    engine = first_run.CHARACTER_ENGINE
    visible = setup.first_run_status()
    assert engine in visible["deployment_modules"]
    assert engine not in visible["selected_modules"]
    assert visible["deployment_signed_package_sha256"][engine] == first_run._package_digest(package)
    package["manifest"]["version"] = "0.0.5.80"
    path.write_text(json.dumps(package))
    assert engine not in setup.first_run_status()["deployment_modules"]


def test_wizard_finish_rechecks_engine_selection_before_calling_provider(monkeypatch):
    import asyncio

    from fastapi import HTTPException

    import core.first_run as config
    from core.api import setup

    valid = "a" * 64
    key = first_run.CHARACTER_ENGINE
    monkeypatch.setattr(config, "_read", lambda _name: {"signed_package_sha256": {key: valid}})
    monkeypatch.setattr(setup, "_character_engine_offer", lambda: {"package_sha256": valid})
    monkeypatch.setattr(setup, "_validate_ai_backend", lambda *a: pytest.fail("must stop before calling provider"))
    with pytest.raises(HTTPException) as stale:
        asyncio.run(setup._complete_setup_request({"setup_action": "install_core", "ai_backend": "ollama", "signed_package_sha256": {key: "b" * 64}}, None))
    assert stale.value.status_code == 409
    with pytest.raises(HTTPException) as skipped:
        asyncio.run(setup._complete_setup_request({"setup_action": "install_core", "ai_backend": "skip", "signed_package_sha256": {key: valid}}, None))
    assert skipped.value.status_code == 422
