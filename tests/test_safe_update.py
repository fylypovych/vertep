
import core.telegram.handlers as _owner_core_telegram_handlers
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from core.system_state import (SystemState, dispatch_allowed, get_system_state, jobs_may_be_created,
                               operation_allowed, set_system_state)
from core.update_protocol import (canonical_manifest, validate_manifest, validate_replay_state,
                                  version_tuple)


requires_openssl = pytest.mark.skipif(
    shutil.which("openssl") is None, reason="integration signature test requires openssl"
)


def test_global_state_is_durable_and_blocks_dispatch(monkeypatch, tmp_path):
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    assert dispatch_allowed()
    set_system_state(SystemState.MAINTENANCE, "draining", "operation-1")
    assert get_system_state()["operation_id"] == "operation-1"
    assert not dispatch_allowed()
    set_system_state(SystemState.NORMAL, "complete")
    assert dispatch_allowed()


def test_system_state_controls_job_admission(monkeypatch, tmp_path):
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    set_system_state(SystemState.MAINTENANCE, "draining")
    assert jobs_may_be_created()
    set_system_state(SystemState.READ_ONLY, "operator lock")
    assert not jobs_may_be_created()
    assert not operation_allowed("recovery")
    set_system_state(SystemState.EMERGENCY, "recovery only")
    assert not jobs_may_be_created()
    assert operation_allowed("recovery")
    assert not operation_allowed("update")


def test_central_state_policy_blocks_mutation_during_update(monkeypatch, tmp_path):
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    set_system_state(SystemState.UPDATING, "installing")
    assert operation_allowed("read")
    assert not operation_allowed("create_job")
    assert not operation_allowed("mutate_job")
    assert not operation_allowed("node_control")
    set_system_state(SystemState.NORMAL, "done")
    assert operation_allowed("configuration")
    set_system_state(SystemState.EMERGENCY, "recovery only")
    assert not jobs_may_be_created()


def test_fleet_readiness_requires_every_registered_worker_to_ack_drain(monkeypatch, tmp_path):
    from core.api.system import update_drain, update_readiness
    import core.api.system as system_module
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(system_module, "registered_nodes", lambda: [
        {"node_id": "gpu-1", "revoked_at": None}, {"node_id": "gpu-2", "revoked_at": None}])
    from core import app as core_app
    monkeypatch.setattr(_owner_core_telegram_handlers.store, "save_worker", lambda worker: None)
    monkeypatch.setattr(_owner_core_telegram_handlers.store, "load_workers", lambda **kwargs: [])
    monkeypatch.setattr(_owner_core_telegram_handlers.store.repository, "load_jobs", lambda: [])
    monkeypatch.setattr(_owner_core_telegram_handlers.store, "jobs", {})
    monkeypatch.setattr(_owner_core_telegram_handlers.store, "workers", {})
    monkeypatch.setattr(_owner_core_telegram_handlers.task_queue, "inflight_depth", lambda: 0)
    _owner_core_telegram_handlers.store.workers.update({
        "gpu-1": {"node_name": "gpu-1", "status": "READY", "current_task": None},
        "gpu-2": {"node_name": "gpu-2", "status": "BUSY", "current_task": "task-1"},
    })
    set_system_state(SystemState.MAINTENANCE, "fleet drain", "operation-1")
    readiness = update_readiness()
    assert not readiness["ready"]
    assert readiness["unacknowledged_workers"] == ["gpu-1", "gpu-2"]
    for worker in _owner_core_telegram_handlers.store.workers.values():
        worker.update({"status": "DRAINING", "current_task": None})
    readiness = update_readiness()
    assert readiness["ready"]
    assert readiness["acknowledged_workers"] == ["gpu-1", "gpu-2"]
    # Reading never changes a worker; only the explicit drain does.
    assert not any("desired_state" in worker for worker in _owner_core_telegram_handlers.store.workers.values())
    update_drain()
    assert all(worker["desired_state"] == "DRAINING" for worker in _owner_core_telegram_handlers.store.workers.values())


@requires_openssl
def test_signed_manifest_and_compatibility(tmp_path):
    private_key, public_key = tmp_path / "private.pem", tmp_path / "public.pem"
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
                    "-out", str(private_key)], check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", str(private_key), "-pubout", "-out", str(public_key)],
                   check=True, capture_output=True)
    manifest = {"version": "1.5.0", "min_version": "1.0.0", "max_version": "1.4.9",
                "required": False, "package": "v1/packages/vertep-1.5.0.tar.gz",
                "sha256": hashlib.sha256(b"package").hexdigest()}
    message, signature = tmp_path / "manifest", tmp_path / "signature"
    message.write_bytes(canonical_manifest(manifest))
    subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(private_key), "-out", str(signature),
                    str(message)], check=True, capture_output=True)
    manifest["signature"] = base64.b64encode(signature.read_bytes()).decode()
    assert validate_manifest(manifest, public_key, current="1.4.0")["version"] == "1.5.0"
    with pytest.raises(RuntimeError, match="newer"):
        validate_manifest(manifest, public_key, current="2.0.0")


def test_versions_are_strictly_numeric():
    assert version_tuple("0.0.0.12") == (0, 0, 0, 12)
    with pytest.raises(ValueError):
        version_tuple("1.2.3-rc1")


@requires_openssl
def test_manifest_keyring_channel_and_validity(tmp_path):
    private_key, keyring = tmp_path / "private.pem", tmp_path / "keys"
    keyring.mkdir()
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
                    "-out", str(private_key)], check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", str(private_key), "-pubout",
                    "-out", str(keyring / "release-2026.pem")], check=True, capture_output=True)
    manifest = {"version": "1.5.0", "package": "v1/packages/vertep-1.5.0.tar.gz",
                "sha256": hashlib.sha256(b"package").hexdigest(), "channel": "stable",
                "key_id": "release-2026", "issued_at": "2026-08-25T00:00:00Z",
                "expires_at": "2026-09-25T00:00:00Z", "release_sequence": 15}
    message, signature = tmp_path / "manifest", tmp_path / "signature"
    message.write_bytes(canonical_manifest(manifest))
    subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(private_key), "-out", str(signature),
                    str(message)], check=True, capture_output=True)
    manifest["signature"] = base64.b64encode(signature.read_bytes()).decode()
    now = datetime(2026, 8, 26, tzinfo=timezone.utc)
    assert validate_manifest(manifest, keyring, current="1.4.0", expected_channel="stable", now=now)
    with pytest.raises(RuntimeError, match="channel"):
        validate_manifest(manifest, keyring, current="1.4.0", expected_channel="beta", now=now)
    with pytest.raises(RuntimeError, match="expired"):
        validate_manifest(manifest, keyring, current="1.4.0", expected_channel="stable",
                          now=datetime(2026, 10, 1, tzinfo=timezone.utc))


def test_release_sequence_rejects_replay_and_equivocation():
    accepted = {"release_sequence": 15, "version": "1.5.0", "sha256": "a" * 64,
                "key_id": "release-2026"}
    assert validate_replay_state({**accepted, "signature": "ignored"}, accepted) == accepted
    with pytest.raises(RuntimeError, match="replayed"):
        validate_replay_state({**accepted, "release_sequence": 14}, accepted)
    with pytest.raises(RuntimeError, match="equivocates"):
        validate_replay_state({**accepted, "version": "1.5.1"}, accepted)
    newer = {**accepted, "release_sequence": 16, "version": "1.6.0", "sha256": "b" * 64}
    assert validate_replay_state(newer, accepted) == newer


@requires_openssl
def test_rolling_compatibility_rejects_contract_migrations(monkeypatch, tmp_path):
    private_key, public_key = tmp_path / "private.pem", tmp_path / "public.pem"
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
                    "-out", str(private_key)], check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", str(private_key), "-pubout", "-out", str(public_key)],
                   check=True, capture_output=True)
    manifest = {"version": "1.6.0", "package": "v1/packages/release.tar.gz",
                "sha256": hashlib.sha256(b"package").hexdigest(),
                "database": {"schema": 7, "strategy": "contract", "rollback_safe": False}}
    message, signature = tmp_path / "manifest", tmp_path / "signature"
    message.write_bytes(canonical_manifest(manifest))
    subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(private_key), "-out", str(signature),
                    str(message)], check=True, capture_output=True)
    manifest["signature"] = base64.b64encode(signature.read_bytes()).decode()
    monkeypatch.setenv("REQUIRE_ROLLING_COMPATIBILITY", "true")
    with pytest.raises(RuntimeError, match="Contract migrations"):
        validate_manifest(manifest, public_key, current="1.5.0")


def test_administrator_leaves_an_abandoned_recovery_but_not_an_active_one(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from core.app import app
    from core.update_lease import local_update_lock

    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    monkeypatch.setattr("core.api.status.system_status",
                        lambda: {"core": "OK", "postgres": "OK", "redis": "OK"})
    client = TestClient(app)
    set_system_state(SystemState.RECOVERING, "rollback", "a" * 32)
    with local_update_lock(tmp_path):
        assert client.post("/api/system/recovery/normal", json={}).status_code == 409
        assert get_system_state()["state"] == "RECOVERING"
    assert client.post("/api/system/recovery/normal", json={}).status_code == 200
    assert get_system_state()["state"] == "NORMAL"
    set_system_state(SystemState.RECOVERING, "restore", "restore:snap-1")
    assert client.post("/api/system/recovery/normal", json={}).status_code == 423
    assert get_system_state()["state"] == "RECOVERING"


@pytest.mark.parametrize("finished", [True, False])
def test_administrator_leaves_an_update_that_lost_its_database(monkeypatch, tmp_path, finished):
    from fastapi.testclient import TestClient
    from core.app import app
    from core.update_lease import local_update_lock
    from core.version import application_version

    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("WEB_UPDATE_ENABLED", "true")
    monkeypatch.setattr("core.api.status.system_status",
                        lambda: {"core": "OK", "postgres": "OK", "redis": "OK"})
    client = TestClient(app)
    set_system_state(SystemState.UPDATING, "installing", "a" * 32)
    marker = tmp_path / "apply-transaction.json"
    marker.write_text(json.dumps({"phase": "APPLY", "request_id": "a" * 32,
                                  "target_version": application_version() if finished else "9.9.9.9"}))
    with local_update_lock(tmp_path):
        assert client.post("/api/system/recovery/normal", json={}).status_code == 409
    assert marker.exists() and get_system_state()["state"] == "UPDATING"
    # The killed agent left RUNNING behind; it must not hide the rollback request.
    (tmp_path / "status.json").write_text(json.dumps({"state": "RUNNING", "request_id": "a" * 32}))
    response = client.post("/api/system/recovery/normal", json={})
    assert response.status_code == 200
    queued = list((tmp_path / "requests").glob("*.json"))
    if finished:
        assert get_system_state()["state"] == "NORMAL" and not marker.exists() and not queued
        return
    # Jobs stay refused until the agent has restored the previous release.
    assert response.json()["state"] == get_system_state()["state"] == "RECOVERING"
    assert not jobs_may_be_created() and marker.exists() and len(queued) == 1
    assert client.post("/api/system/recovery/normal", json={}).status_code == 200
    assert len(list((tmp_path / "requests").glob("*.json"))) == 1
    # The agent could not roll back: the administrator may accept the running release.
    marker.write_text(json.dumps({**json.loads(marker.read_text()), "rollback_failed": "no backup"}))
    old_request = tmp_path / "requests" / f"{'a' * 32}.json"
    old_request.write_text(json.dumps({"request_id": "a" * 32, "action": "update"}))
    assert client.post("/api/system/recovery/normal", json={}).json()["state"] == "NORMAL"
    assert not marker.exists()
    assert not old_request.exists()


def test_recovery_reports_that_the_rollback_could_not_be_started(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from core.app import app

    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("WEB_UPDATE_ENABLED", "false")
    monkeypatch.setattr("core.api.status.system_status",
                        lambda: {"core": "OK", "postgres": "OK", "redis": "OK"})
    set_system_state(SystemState.EMERGENCY, "Update and rollback failed")
    (tmp_path / "apply-transaction.json").write_text(json.dumps(
        {"phase": "APPLY", "request_id": "a" * 32, "target_version": "9.9.9.9"}))
    assert TestClient(app).post("/api/system/recovery/normal", json={}).status_code == 503
    assert get_system_state()["state"] == "RECOVERING"


@pytest.mark.skipif(os.name == "nt", reason="POSIX links")
@pytest.mark.parametrize("trap", ["symlink", "hardlink", "directory", "fifo"])
def test_host_locks_never_follow_links_planted_in_the_shared_state_directory(tmp_path, trap):
    from core.update_lease import UpdateLease, open_lock

    victim = tmp_path / "victim"
    victim.write_text("untouched", encoding="utf-8")
    state = tmp_path / "update"
    if trap == "directory":
        (tmp_path / "elsewhere").mkdir()
        state.symlink_to(tmp_path / "elsewhere")
    else:
        state.mkdir()
        lock = state / "update.lock"
        {"symlink": lambda: lock.symlink_to(victim), "hardlink": lambda: os.link(victim, lock),
         "fifo": lambda: os.mkfifo(lock)}[trap]()
    with pytest.raises(OSError):
        open_lock(state / "update.lock")
    with pytest.raises(OSError):
        UpdateLease(state, "operation").__enter__()
    assert victim.read_text(encoding="utf-8") == "untouched"
    assert not (tmp_path / "elsewhere/update.lock").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX links")
def test_update_agent_refuses_a_state_directory_replaced_by_a_link(tmp_path):
    root = Path(__file__).parents[1]
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "update").symlink_to(tmp_path / "elsewhere")
    result = subprocess.run([sys.executable, str(root / "scripts/update-agent.py"), "--root", str(root),
                             "--state-dir", str(tmp_path / "update")], capture_output=True, text=True, timeout=60)
    assert result.returncode != 0
    assert list((tmp_path / "elsewhere").iterdir()) == []
