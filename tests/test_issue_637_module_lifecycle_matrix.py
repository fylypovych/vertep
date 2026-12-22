"""#637: module-specific data across the signed package lifecycle.

The package, migrations, database and archive are real, but signature trust
uses an ephemeral test key and no production container is started. Supply
VERTEP_637_PREVIOUS_SOURCE to exercise exact historical source packages.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.components import build_package
from core.module.data import ModuleDatabase
from core.module.instances import ModuleInstanceRegistry, PlacementStore
from core.module.lifecycle import ModuleLifecycle
from core.module.packages import verify_package
from core.module.trust import Publisher, TrustStore
from core.photo_post_queue import Destination, PhotoSchedule
from modules.publisher.photo_post_import import ImportRow
from tests.module_postgres import module_postgres  # noqa: F401
from tests.test_backup_restore_durable import backup_env  # noqa: F401
from tests.test_module_trust_isolation import pem, sign


DB_RECORDS = {
    "characters": (
        ("INSERT INTO characters (id,name,owner_brand_id) VALUES ('hero','Hero','studio')",
         "INSERT INTO character_profiles (character_id,system_prompt) VALUES ('hero','original profile')",
         "INSERT INTO character_references (character_id,filename,sha256,size) "
         "VALUES ('hero','reference.png',repeat('a',64),5)"),
        "SELECT c.owner_brand_id,p.system_prompt,r.filename FROM characters c "
        "JOIN character_profiles p ON p.character_id=c.id JOIN character_references r ON r.character_id=c.id",
        ("studio", "original profile", "reference.png"),
        "UPDATE character_profiles SET system_prompt='new profile'",
        "files/characters/hero/references/reference.png",
    ),
    "brands": (
        ("INSERT INTO brands (id,name) VALUES ('studio','Studio')",
         "INSERT INTO channels (id,channel_type,target) VALUES ('video','youtube','channel-original')",
         "INSERT INTO brand_channels (brand_id,channel_id) VALUES ('studio','video')"),
        "SELECT b.brand_id,c.target FROM brand_channels b JOIN channels c ON c.id=b.channel_id",
        ("studio", "channel-original"),
        "UPDATE channels SET target='new-channel'",
        "files/asset.txt",
    ),
    "monitoring": (
        ("INSERT INTO system_logs (level,component,message,timestamp) "
         "VALUES ('warning','CORE','archived alert',NOW())",),
        "SELECT component,message FROM system_logs",
        ("CORE", "archived alert"),
        "UPDATE system_logs SET message='wrong alert'",
        "files/asset.txt",
    ),
}


def _sign(key, package):
    return sign(key, package["manifest"], package["files"])


def _previous(name, current):
    root = os.getenv("VERTEP_637_PREVIOUS_SOURCE")
    if root:
        return build_package(name, root=Path(root) / name)
    # Portable CI fixture: an older version of the same real module package.
    # This proves archive/data behavior, not compatibility with a historical image.
    old = current["manifest"]["version"].split(".")
    assert int(old[-1]) > 0
    return {**current, "manifest": {**current["manifest"],
            "version": ".".join([*old[:-1], str(int(old[-1]) - 1)])}}


def _sql(dsn, name, statement):
    names = {"characters": "mod_characters", "brands": "mod_brands", "monitoring": "mod_monitoring"}
    with psycopg.connect(dsn) as db:
        db.execute(f"SET LOCAL search_path TO {names[name]}")
        cursor = db.execute(statement)
        return cursor.fetchone() if cursor.description else None


@pytest.mark.parametrize("name", ["characters", "brands", "monitoring", "publisher"])
def test_signed_component_cycle_preserves_module_data(name, tmp_path, module_postgres):
    key = Ed25519PrivateKey.generate()
    trust = TrustStore({"vertep": Publisher("vertep", {"acme-k1": pem(key)}, ["github.com/fylypovych/vertep"])})
    versions = {"core_runtime": Path("VERSION").read_text().strip()}
    registry = ModuleInstanceRegistry(versions, PlacementStore(tmp_path / "placement.json"))
    lifecycle = ModuleLifecycle(tmp_path / "lifecycle", lambda package: verify_package(package, trust),
                                database=ModuleDatabase(module_postgres), registry=registry,
                                system_versions=versions, drain_timeout=1)
    current = build_package(name)
    old = _previous(name, current)
    old_version = old["manifest"]["version"]
    current_version = current["manifest"]["version"]
    assert old_version != current_version
    lifecycle.install(_sign(key, old))
    registry.approve_permissions(name, sorted(set(old["manifest"].get("permissions") or ())
                                               | set(current["manifest"].get("permissions") or ())))

    def status(version, state):
        row = lifecycle.record(name)
        assert (row["version"], row["state"]) == (version, state)

    status(old_version, "INSTALLED")
    lifecycle.activate(name)
    status(old_version, "ACTIVE")
    module_dir = lifecycle.data_dir(name)

    if name in DB_RECORDS:
        seed, query, expected, mutate, reference = DB_RECORDS[name]
        for statement in seed:
            _sql(module_postgres, name, statement)
        asset = module_dir / reference
        asset.parent.mkdir(parents=True, exist_ok=True)
        asset.write_bytes(b"asset")

        def preserved():
            assert _sql(module_postgres, name, query) == expected
            assert asset.read_bytes() == b"asset"

        def mutate_after_upgrade():
            _sql(module_postgres, name, mutate)
            asset.write_bytes(b"new")
    else:
        # The drafts and CORE schedule share a database outside the module
        # lifecycle directory. The lifecycle must not erase the shared queue.
        photo_db = tmp_path / "core-photo-posts.sqlite"
        start = datetime(2030, 1, 1, tzinfo=timezone.utc)
        due = start + timedelta(days=1)
        photo = ImportRow("photo-1", "caption", "photo.jpg", "ready", photo=b"jpeg-fixture")
        queue = PhotoSchedule(photo_db)
        assert queue.save("studio", [photo]) == {"photo-1"}
        queue.approve("studio", ["photo-1"], "editor", start)
        queue.schedule("studio", ["photo-1"], [Destination("channel", "facebook", "page")], due, start)
        asset = module_dir / "files/probe"
        asset.write_text("before")

        def preserved():
            reopened = PhotoSchedule(photo_db)
            assert reopened.photo("studio", "photo-1") == b"jpeg-fixture"
            assert reopened.photo("other", "photo-1") is None
            assert reopened.save("studio", [photo]) == set()
            pending = reopened.due_for_worker(due)
            assert [(p.post_id, p.destinations[0].channel_id) for p in pending] == [("photo-1", "channel")]
            assert asset.read_text() == "before"

        def mutate_after_upgrade():
            asset.write_text("after")

    lifecycle.deactivate(name)
    status(old_version, "INACTIVE")
    preserved()
    lifecycle.activate(name)
    status(old_version, "ACTIVE")
    lifecycle.update(_sign(key, current), confirmed=True)
    status(current_version, "ACTIVE")
    preserved()
    mutate_after_upgrade()
    lifecycle.rollback(name)
    status(old_version, "ACTIVE")
    preserved()
    removed = lifecycle.uninstall(name, confirmed=True)
    assert lifecycle.record(name) is None
    assert not asset.exists()
    lifecycle.restore_archive(lifecycle.root / "archives" / removed["archive"])
    status(old_version, "INSTALLED")
    lifecycle.activate(name)
    status(old_version, "ACTIVE")
    preserved()


def test_real_tests_history_survives_module_cycle_and_full_backup(tmp_path, monkeypatch, backup_env):
    from fastapi.testclient import TestClient

    from modules.real_tests import storage
    from services import backup_service

    config = tmp_path / "config"
    monkeypatch.setenv("CONFIG_ROOT", str(config))
    monkeypatch.setenv("BACKUP_SOURCES", f"config:{config}")
    monkeypatch.delenv("REAL_TESTS_STORAGE_DIR", raising=False)
    lifecycle = ModuleLifecycle(tmp_path / "lifecycle", lambda package: None,
                                system_versions={"core_runtime": "0.0.6.26"})
    lifecycle.install_bundled("real_tests")
    lifecycle.activate("real_tests")
    run = storage.create_test_run("rt-fixture", None, "tester", "0.0.6.26",
                                  "a" * 40, {}, {}, None, [])
    audit = storage.audit_entry(run.test_run_id, "finalized", "test audit", "tester")
    expected = storage.get_test_run(run.test_run_id)
    assert [entry["phase"] for entry in expected.audit] == ["created", "finalized"]
    assert expected.audit[-1] == audit
    audit_file = config / "real-tests" / f"{run.test_run_id}.audit.jsonl"
    before = audit_file.read_bytes()

    lifecycle.deactivate("real_tests")
    assert lifecycle.record("real_tests")["state"] == "INACTIVE"
    assert storage.get_test_run(run.test_run_id) == expected
    lifecycle.activate("real_tests")
    removed = lifecycle.uninstall("real_tests", confirmed=True)
    lifecycle.restore_archive(lifecycle.root / "archives" / removed["archive"])
    lifecycle.activate("real_tests")
    assert storage.get_test_run(run.test_run_id) == expected

    client = TestClient(backup_service.app)
    snap = client.post("/snapshots", json={"job_id": "issue-637-real-tests"})
    assert snap.status_code == 200, snap.text
    snapshot_id = snap.json()["snapshot_id"]
    assert storage.delete_test_run(run.test_run_id)
    assert not audit_file.exists()
    assert storage.get_test_run(run.test_run_id) is None
    token = client.post(f"/snapshots/{snapshot_id}/restore").json()["confirmation_token"]
    restored = client.post(f"/snapshots/{snapshot_id}/restore/confirm", params={"token": token})
    assert restored.status_code == 200, restored.text
    assert storage.get_test_run(run.test_run_id) == expected
    assert audit_file.read_bytes() == before
