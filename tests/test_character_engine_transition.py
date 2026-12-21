"""Lifecycle-level proof of a staged Engine upgrade, not image qualification."""
import base64
import hashlib
from pathlib import Path

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import HTTPException, Request

from core.api import nodes
from core.module.data import ModuleDatabase
from core.module.instances import ModuleInstanceRegistry, PlacementStore
from core.module.lifecycle import ModuleLifecycle
from core.module.packages import verify_package
from core.module.trust import Publisher, TrustStore
from core.module.update_manager import PlanError, UpdateManager
from modules.character_engine.packaging import bundle_source as ce
from tests.module_postgres import module_postgres  # noqa: F401
from tests.test_module_trust_isolation import CONTAINER, pem, sign

SOURCE = Path(__file__).resolve().parents[1] / "modules/character_engine"
PERMISSIONS = [ce.CHARACTER_PERMISSION, ce.PRIVATE_TEXT_PERMISSION, ce.BOT_PERMISSION, ce.MEMORY_PERMISSION]


def _package(key, name, version, minimum, maximum, **fields):
    files = fields.pop("files", {})
    manifest = {
        "schema_version": "2.0", "name": name, "version": version,
        "kind": "application", "publisher": "acme", "container": CONTAINER,
        "provenance": {"repository": "github.com/acme/notes"},
        "core_compatibility": {"min": minimum, "max": maximum}, **fields,
    }
    return sign(key, manifest, {name: base64.b64encode(data).decode() for name, data in files.items()})


def _engine(key, version, minimum, maximum):
    migrations = sorted((SOURCE / "migrations").glob("*.sql"))
    files = {f"migrations/{p.name}": p.read_bytes() for p in migrations}
    files["index.html"] = f"<html><body>Fixture Engine {version}</body></html>".encode()
    return _package(
        key, "character_engine", version, minimum, maximum,
        permissions=PERMISSIONS, requires=[ce.TEXT_REQUIREMENT, ce.MEMORY_REQUIREMENT],
        migrations=[{"id": p.stem, "version": version} for p in migrations],
        ui={"entry": "index.html", "files": {"index.html": hashlib.sha256(files["index.html"]).hexdigest()}},
        files=files,
    )


@pytest.fixture
def transition(tmp_path, module_postgres, monkeypatch):
    core = {"version": "0.0.5.95"}
    key = Ed25519PrivateKey.generate()
    trust = TrustStore({"acme": Publisher("acme", {"acme-k1": pem(key)}, ["github.com/acme/notes"])})
    registry = ModuleInstanceRegistry({"core_runtime": core["version"]}, PlacementStore(tmp_path / "placement.json"))
    allowed = {"self_test": True}

    def self_test(manifest):
        return manifest.core_compatible(core["version"]) and (
            manifest.version != "0.0.0.2" or allowed["self_test"]
        )

    lifecycle = ModuleLifecycle(
        tmp_path / "lc", lambda p: verify_package(p, trust), registry=registry,
        database=ModuleDatabase(module_postgres), system_versions={"core_runtime": core["version"]},
        self_test=self_test, drain_timeout=0.1,
    )
    packages = {}
    for dep, provide in (
        ("text", {**ce.TEXT_REQUIREMENT, "version": "1.0"}),
        ("characters", {**ce.MEMORY_REQUIREMENT, "version": "1.0"}),
    ):
        provide = {name: provide[name] for name in ("type", "name", "version")}
        lifecycle.install(_package(key, dep, "1.0.0", "0.0.5.95", "0.0.5.97", provides=[provide]))
        lifecycle.activate(dep)
    original = _engine(key, "0.0.0.1", "0.0.5.95", "0.0.5.95")
    lifecycle.install(original)
    registry.placement.set_approval("character_engine", PERMISSIONS)
    registry.placement.set_placement("character_engine", ["lab-node"])
    lifecycle.activate("character_engine")
    monkeypatch.setattr(nodes, "_lifecycle", lambda: lifecycle)
    monkeypatch.setattr("core.module.gateway.audit", lambda *_a, **_kw: None)

    def request_update(package, role="admin", confirm=True):
        request = Request({"type": "http"})
        request.state.vertep_identity = ("fixture-admin", role)
        return nodes.module_lifecycle_action("update", request, {
            "module_id": "character_engine", "package": package, "confirm": confirm,
        })

    def set_core(version):
        # A simulated read-back of the installed CORE, not a host runtime update.
        core["version"] = version
        lifecycle.system_versions["core_runtime"] = version

    requested = []
    manager = UpdateManager(
        lifecycle.root, lifecycle, placement=lambda _: ["lab-node"],
        package_for=lambda module_id, version: packages[(module_id, version)],
        core_version=lambda: core["version"], request_core_update=requested.append,
        health=lambda *_: {"container": True, "api": True, "database": True, "dependencies": True},
        node_online=lambda _: True, poll=0.01,
    )
    return lifecycle, registry, manager, request_update, set_core, key, module_postgres, allowed, requested


def _seed(dsn):
    with psycopg.connect(dsn) as db:
        db.execute(
            "INSERT INTO mod_character_engine.ce6_conversation_scope(scope_digest, next_sequence) VALUES (%s, 2)",
            ("a" * 64,),
        )
        db.execute(
            "INSERT INTO mod_character_engine.ce6_conversation_message VALUES (%s, 1, 'interlocutor', 'turn-1', 'kept')",
            ("a" * 64,),
        )
        db.execute(
            "INSERT INTO mod_character_engine.ce6_character_mode(brand_id,character_id,mode) VALUES ('brand','character','simple')"
        )


def _kept(dsn):
    with psycopg.connect(dsn) as db:
        assert db.execute("SELECT body FROM mod_character_engine.ce6_conversation_message").fetchall() == [("kept",)]
        assert db.execute("SELECT mode FROM mod_character_engine.ce6_character_mode").fetchall() == [("simple",)]
        assert db.execute("SELECT count(*) FROM mod_character_engine._vertep_migrations").fetchone() == (14,)
        assert db.execute("SELECT to_regclass('mod_character_engine.ce1_protected_approval') IS NOT NULL").fetchone() == (True,)


def test_staged_bridge_keeps_engine_and_data_eligible_on_core_update_and_rollback(transition):
    lifecycle, registry, manager, update, set_core, key, dsn, _, requested = transition
    _seed(dsn)
    with pytest.raises(PlanError, match="Not compatible.*character_engine"):
        manager.plan({}, core_target="0.0.5.97")
    # This is a fixture declaration, not a claim that the published image is qualified.
    bridge = _engine(key, "0.0.0.2", "0.0.5.95", "0.0.5.97")
    for role, confirm, expected in (("operator", True, 403), ("admin", False, 409)):
        with pytest.raises(HTTPException) as denied:
            update(bridge, role=role, confirm=confirm)
        assert denied.value.status_code == expected
    assert update(bridge)["state"] == "ACTIVE"
    for version in ("0.0.5.95", "0.0.5.96", "0.0.5.97"):
        set_core(version)
        lifecycle._active_registry()
        _kept(dsn)
    set_core("0.0.5.95")
    plan = manager.plan({}, core_target="0.0.5.97")
    manager.approve(plan["id"], "fixture-admin")
    assert manager.execute(plan["id"])["status"] == "WAITING_CORE"
    assert requested == ["0.0.5.97"]
    set_core("0.0.5.97")
    assert manager.execute(plan["id"])["status"] == "DONE"
    lifecycle._active_registry()
    # Read-back after an independent CORE rollback; do not roll back Engine data.
    set_core("0.0.5.95")
    lifecycle._active_registry()
    _kept(dsn)
    assert lifecycle.record("character_engine")["version"] == "0.0.0.2"
    assert registry.placement.approvals["character_engine"] == sorted(PERMISSIONS)
    assert registry.placement.placement["character_engine"] == ["lab-node"]


def test_incompatible_or_unready_module_update_preserves_active_previous_version(transition):
    lifecycle, registry, _, update, _, key, dsn, allowed, _ = transition
    _seed(dsn)
    exact97 = _engine(key, "0.0.0.2", "0.0.5.97", "0.0.5.97")
    with pytest.raises(HTTPException, match="CORE compatibility") as error:
        update(exact97)
    assert error.value.status_code == 409
    allowed["self_test"] = False
    bridge = _engine(key, "0.0.0.2", "0.0.5.95", "0.0.5.97")
    with pytest.raises(HTTPException, match="self-test") as error:
        update(bridge)
    assert error.value.status_code == 409
    record = lifecycle.record("character_engine")
    assert (record["version"], record["state"]) == ("0.0.0.1", "ACTIVE")
    assert registry.placement.approvals["character_engine"] == sorted(PERMISSIONS)
    _kept(dsn)
