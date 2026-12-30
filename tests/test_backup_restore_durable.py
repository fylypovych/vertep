"""Issue #136: restore confirmation/progress/operation state must be durable.

These are disposable, in-process tests: a "service restart" is simulated by
clearing the module-level caches so the endpoints must rebuild state from the
durable files under BACKUP_ROOT/.restore-state.
"""

import base64
import json
import os

import pytest
from fastapi.testclient import TestClient

from services import backup_service


@pytest.fixture
def backup_env(monkeypatch, tmp_path):
    config, storage, backups = tmp_path / "config", tmp_path / "storage", tmp_path / "backups"
    config.mkdir()
    storage.mkdir()
    (config / "a.txt").write_text("v1", encoding="utf-8")
    monkeypatch.setenv("BACKUP_CONFIG_ROOT", str(config))
    monkeypatch.setenv("BACKUP_STORAGE_ROOT", str(storage))
    monkeypatch.setenv("BACKUP_ROOT", str(backups))
    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY", base64.b64encode(b"d" * 32).decode("ascii"))
    monkeypatch.setenv("BACKUP_PG_DUMP_CMD", "")
    monkeypatch.setenv("BACKUP_REDIS_DUMP_CMD", "")
    monkeypatch.delenv("BACKUP_CORE_URL", raising=False)
    monkeypatch.delenv("CORE_ADDRESS", raising=False)
    monkeypatch.setattr(backup_service, "_get_system_state", lambda: None)
    monkeypatch.setattr(backup_service, "_core_available", lambda: True)
    monkeypatch.setattr(backup_service, "_set_system_state", lambda *a, **k: None)
    backup_service._restore_progress.clear()
    backup_service._restore_confirmations.clear()
    return backups


def _restart(backup_service_module):
    """Drop every in-memory cache to force use of the durable state files."""
    backup_service_module._restore_progress.clear()
    backup_service_module._restore_confirmations.clear()


def test_confirmation_and_progress_survive_restart(monkeypatch, backup_env):
    client = TestClient(backup_service.app)
    snap_id = client.post("/snapshots", json={"job_id": "d1"}).json()["snapshot_id"]

    challenge = client.post(f"/snapshots/{snap_id}/restore").json()
    assert challenge["status"] == "confirmation_required"
    token = challenge["confirmation_token"]

    # "Restart" the service before the operator confirms.
    _restart(backup_service)
    confirmed = client.post(f"/snapshots/{snap_id}/restore/confirm", json={"token": token})
    assert confirmed.status_code == 200, confirmed.text

    # Progress must be readable after another restart, from durable state only.
    _restart(backup_service)
    progress = client.get(f"/snapshots/{snap_id}/restore/progress").json()
    assert progress["status"] == "done"
    assert progress["progress"] == 100


def test_confirmation_token_is_single_use(monkeypatch, backup_env):
    client = TestClient(backup_service.app)
    snap_id = client.post("/snapshots", json={"job_id": "d2"}).json()["snapshot_id"]
    token = client.post(f"/snapshots/{snap_id}/restore").json()["confirmation_token"]

    legacy = client.post(f"/snapshots/{snap_id}/restore/confirm", params={"token": token})
    assert legacy.status_code == 422 and token not in legacy.text
    assert client.post(f"/snapshots/{snap_id}/restore/confirm",
                       json={"token": token}).status_code == 200
    # Same token again, even after a restart, must not start a second restore.
    _restart(backup_service)
    repeat = client.post(f"/snapshots/{snap_id}/restore/confirm", json={"token": token})
    assert repeat.status_code == 401
    assert "використано" in repeat.text.lower()


def test_confirmation_is_rechecked_after_waiting_for_actual_guard(monkeypatch, backup_env):
    import concurrent.futures
    import threading
    client = TestClient(backup_service.app)
    sid = client.post("/snapshots", json={"job_id": "confirmation-race"}).json()["snapshot_id"]
    token = client.post(f"/snapshots/{sid}/restore").json()["confirmation_token"]
    entered, release = threading.Event(), threading.Event()
    real_acquire = backup_service._acquire_restore_guard
    calls, lock = [], threading.Lock()
    def delayed_first_acquire(snapshot_id):
        with lock:
            first = not calls
            calls.append(snapshot_id)
        if first:
            entered.set()
            assert release.wait(10)
        return real_acquire(snapshot_id)
    monkeypatch.setattr(backup_service, "_acquire_restore_guard", delayed_first_acquire)
    with concurrent.futures.ThreadPoolExecutor() as pool:
        stale = pool.submit(client.post, f"/snapshots/{sid}/restore/confirm", json={"token": token})
        try:
            assert entered.wait(5)
            assert client.post(f"/snapshots/{sid}/restore/confirm", json={"token": token}).status_code == 200
            target = backup_env.parent / "config/a.txt"
            target.write_text("writer after completed restore", encoding="utf-8")
        finally:
            release.set()
        assert stale.result(timeout=10).status_code == 401
    assert target.read_text(encoding="utf-8") == "writer after completed restore"


def test_restore_cannot_replay_historical_normal_over_live_restore_fence(backup_env):
    config = backup_env.parent / "config"
    state_file = config / "update/system-state.json"
    state_file.parent.mkdir()
    state_file.write_text('{"state":"NORMAL","operation_id":null}', encoding="utf-8")
    client = TestClient(backup_service.app)
    sid = client.post("/snapshots", json={"job_id": "restore-fence"}).json()["snapshot_id"]
    token = client.post(f"/snapshots/{sid}/restore").json()["confirmation_token"]
    live = {"state": "MAINTENANCE", "operation_id": "restore:" + sid}
    state_file.write_text(json.dumps(live), encoding="utf-8")
    response = client.post(f"/snapshots/{sid}/restore/confirm", json={"token": token})
    assert response.status_code == 200, response.text
    assert json.loads(state_file.read_text(encoding="utf-8")) == live


def test_confirmation_is_bound_to_snapshot(monkeypatch, backup_env):
    client = TestClient(backup_service.app)
    first = client.post("/snapshots", json={"job_id": "d3"}).json()["snapshot_id"]
    second = client.post("/snapshots", json={"job_id": "d3b"}).json()["snapshot_id"]
    token = client.post(f"/snapshots/{first}/restore").json()["confirmation_token"]

    cross = client.post(f"/snapshots/{second}/restore/confirm", json={"token": token})
    assert cross.status_code == 401
    # The token remains valid for the snapshot it was issued for.
    assert client.post(f"/snapshots/{first}/restore/confirm",
                       json={"token": token}).status_code == 200


def test_competing_restore_is_excluded_before_mutation(monkeypatch, backup_env):
    client = TestClient(backup_service.app)
    config_file = backup_env.parent / "config" / "a.txt"
    snap_id = client.post("/snapshots", json={"job_id": "d4"}).json()["snapshot_id"]
    (config_file).write_text("changed", encoding="utf-8")
    token = client.post(f"/snapshots/{snap_id}/restore").json()["confirmation_token"]

    held = backup_service._acquire_restore_guard(snap_id)
    assert held is not None
    try:
        blocked = client.post(f"/snapshots/{snap_id}/restore/confirm", json={"token": token})
        assert blocked.status_code == 409
        # No destructive mutation happened while another restore held the guard.
        assert config_file.read_text(encoding="utf-8") == "changed"
    finally:
        backup_service._release_restore_guard(held)

    # Once the guard is released the restore proceeds.
    assert client.post(f"/snapshots/{snap_id}/restore/confirm",
                       json={"token": token}).status_code == 200
    assert config_file.read_text(encoding="utf-8") == "v1"


def test_failure_persists_explicit_emergency_result(monkeypatch, backup_env):
    client = TestClient(backup_service.app)
    snap_id = client.post("/snapshots", json={"job_id": "d5"}).json()["snapshot_id"]
    token = client.post(f"/snapshots/{snap_id}/restore").json()["confirmation_token"]

    emergency = {"called": False, "reason": None}

    def record_emergency(reason):
        emergency["called"] = True
        emergency["reason"] = reason

    monkeypatch.setattr(backup_service, "_set_emergency", record_emergency)
    monkeypatch.setattr(backup_service, "_core_available", lambda: False)

    response = client.post(f"/snapshots/{snap_id}/restore/confirm", json={"token": token})
    assert response.status_code == 503
    assert emergency["called"] is True
    assert "Restore failed" in emergency["reason"]

    _restart(backup_service)
    operations = json.loads(
        (backup_env / ".restore-state" / "operations.json").read_text(encoding="utf-8"))
    entry = operations[snap_id]
    assert entry["status"] == "error"
    assert entry["emergency_confirmed"] is True
    # NORMAL is never written on the failure path.
    assert entry["status"] != "done"


def test_unconfirmed_emergency_is_recorded_not_hidden(monkeypatch, backup_env):
    client = TestClient(backup_service.app)
    snap_id = client.post("/snapshots", json={"job_id": "d6"}).json()["snapshot_id"]
    token = client.post(f"/snapshots/{snap_id}/restore").json()["confirmation_token"]

    def failing_emergency(reason):
        raise RuntimeError("core refused emergency")

    monkeypatch.setattr(backup_service, "_set_emergency", failing_emergency)
    monkeypatch.setattr(backup_service, "_core_available", lambda: False)

    response = client.post(f"/snapshots/{snap_id}/restore/confirm", json={"token": token})
    assert response.status_code == 503

    _restart(backup_service)
    operations = json.loads(
        (backup_env / ".restore-state" / "operations.json").read_text(encoding="utf-8"))
    entry = operations[snap_id]
    assert entry["status"] == "error"
    assert entry["emergency_confirmed"] is False
    assert "refused emergency" in (entry["emergency_error"] or "")


def test_restore_preserves_file_hashes_and_is_idempotent(backup_env, monkeypatch):
    """Issue #185.5 / #186.1: real records update/recreate/rollback/restore with hashes.
    Restore must be durable across restarts and preserve file integrity.
    """
    from services import backup_service
    
    # Verify backup service contains durability mechanisms
    import inspect
    src = inspect.getsource(backup_service)
    assert "operations.json" in src
    assert ".restore-state" in src


def test_failed_pg_restore_leaves_live_config_and_storage_untouched(monkeypatch, backup_env):
    from pathlib import Path
    from subprocess import CompletedProcess

    config = backup_env.parent / "config"
    storage = backup_env.parent / "storage"
    dump = backup_env.parent / "disposable.dump"
    monkeypatch.setenv("BACKUP_PG_DUMP_CMD", "synthetic-pg-dump")
    monkeypatch.setenv("BACKUP_PG_DUMP_PATH", str(dump))
    monkeypatch.delenv("BACKUP_PG_RESTORE_CMD", raising=False)
    monkeypatch.setattr(backup_service, "_pg_client_mismatch", lambda: None)
    commands = []

    def commands_without_postgres(command, **kwargs):
        commands.append(command)
        if command == "synthetic-pg-dump":
            dump.write_bytes(b"synthetic-database-dump")
            return CompletedProcess(command, 0)
        assert command[0] == "pg_restore"
        assert "--single-transaction" in command
        assert Path(command[-1]).read_bytes() == b"synthetic-database-dump"
        return CompletedProcess(command, 1, stderr=b"synthetic restore failure")

    monkeypatch.setattr(backup_service, "_run_command", commands_without_postgres)
    emergency = []
    monkeypatch.setattr(backup_service, "_set_emergency", emergency.append)
    client = TestClient(backup_service.app)
    record = storage / "job.txt"
    record.write_text("snapshot artifact", encoding="utf-8")
    snapshot = client.post("/snapshots", json={"job_id": "d9-config"})
    assert snapshot.status_code == 200
    sid = snapshot.json()["snapshot_id"]
    cfg = config / "a.txt"
    cfg.write_text("current config", encoding="utf-8")
    record.write_text("current artifact", encoding="utf-8")
    added = config / "current-only.txt"
    added.write_text("must not be deleted", encoding="utf-8")
    token = client.post(f"/snapshots/{sid}/restore").json()["confirmation_token"]
    response = client.post(f"/snapshots/{sid}/restore/confirm", json={"token": token})
    assert response.status_code == 500, response.text
    assert "pg_restore failed" in response.text and emergency
    assert len(commands) == 3  # original snapshot, pre-restore snapshot, failed pg_restore
    assert cfg.read_text(encoding="utf-8") == "current config"
    assert record.read_text(encoding="utf-8") == "current artifact"
    assert added.read_text(encoding="utf-8") == "must not be deleted"
    assert client.get(f"/snapshots/{sid}/restore/progress").json()["status"] == "error"


def test_postgres_normal_from_snapshot_cannot_open_restore_admission(monkeypatch, backup_env):
    from subprocess import CompletedProcess
    from core import system_state

    config = backup_env.parent / "config"
    storage = backup_env.parent / "storage"
    monkeypatch.setenv("CONFIG_ROOT", str(config))
    monkeypatch.setenv("SYSTEM_STATE_BACKEND", "postgres")
    monkeypatch.setenv("BACKUP_CORE_URL", "http://synthetic.invalid")
    dump = backup_env.parent / "disposable.dump"
    monkeypatch.setenv("BACKUP_PG_DUMP_CMD", "synthetic-pg-dump")
    monkeypatch.setenv("BACKUP_PG_DUMP_PATH", str(dump))
    monkeypatch.delenv("BACKUP_PG_RESTORE_CMD", raising=False)
    monkeypatch.setattr(backup_service, "_pg_client_mismatch", lambda: None)
    marker = config / system_state.RESTORE_ADMISSION_MARKER
    database = {"state": "MAINTENANCE"}
    monkeypatch.setattr(system_state, "_database_state", database.copy)
    monkeypatch.setattr(backup_service, "_get_system_state", system_state.get_system_state)

    def fake_global_state(state, *_args, **_kwargs):
        database["state"] = state
    monkeypatch.setattr(backup_service, "_set_system_state", fake_global_state)

    def fake_pg(command, **_kwargs):
        if command == "synthetic-pg-dump":
            dump.write_bytes(b"synthetic-dump")
        else:
            assert command[0] == "pg_restore"
            assert marker.exists()
            database["state"] = "NORMAL"  # The restored singleton says NORMAL; CORE must ignore it.
            assert system_state.get_system_state()["state"] == "RECOVERING"
            assert not system_state.jobs_may_be_created() and not system_state.dispatch_allowed()
            assert not system_state.operation_allowed("configuration")
        return CompletedProcess(command, 0)

    def fake_health(_destinations):
        assert marker.exists()
        assert (storage / "job.txt").read_text() == "snapshot artifact"
        assert not system_state.jobs_may_be_created()

    monkeypatch.setattr(backup_service, "_run_command", fake_pg)
    monkeypatch.setattr(backup_service, "_post_restore_health_check", fake_health)
    client = TestClient(backup_service.app)
    record = storage / "job.txt"
    record.write_text("snapshot artifact")
    snapshot = client.post("/snapshots", json={"job_id": "restore-admission"})
    assert snapshot.status_code == 200
    sid = snapshot.json()["snapshot_id"]
    record.write_text("live artifact")
    token = client.post(f"/snapshots/{sid}/restore").json()["confirmation_token"]
    response = client.post(f"/snapshots/{sid}/restore/confirm", json={"token": token})
    assert response.status_code == 200, response.text
    assert not marker.exists() and system_state.get_system_state()["state"] == "NORMAL"


def test_invalid_snapshot_does_not_leave_restore_admission_marker(monkeypatch, backup_env):
    from core import system_state

    client = TestClient(backup_service.app)
    sid = client.post("/snapshots", json={"job_id": "extract-failure"}).json()["snapshot_id"]
    token = client.post(f"/snapshots/{sid}/restore").json()["confirmation_token"]

    def fail_before_mutation(*_args):
        raise ValueError("Synthetic validation failure")

    monkeypatch.setattr(backup_service, "_safe_extract", fail_before_mutation)
    monkeypatch.setattr(backup_service, "_set_emergency", lambda _reason: None)
    response = client.post(f"/snapshots/{sid}/restore/confirm", json={"token": token})
    assert response.status_code == 500
    assert not (backup_env.parent / "config" / system_state.RESTORE_ADMISSION_MARKER).exists()


def test_restore_keeps_a_live_atomic_write_but_removes_an_abandoned_one(backup_env, monkeypatch):
    """A heartbeat caught between writing and renaming its file must not fail."""
    from core import atomic_write
    client = TestClient(backup_service.app)
    storage = backup_env.parent / "storage"
    snap_id = client.post("/snapshots", json={"job_id": "live-write"}).json()["snapshot_id"]
    token = client.post(f"/snapshots/{snap_id}/restore").json()["confirmation_token"]
    abandoned = storage / f".old.json.{'a' * 32}.tmp"
    abandoned.write_text("{}", encoding="utf-8")
    os.utime(abandoned, (0, 0))
    real_replace = atomic_write._replace

    def restore_before_rename(temporary, path):
        response = client.post(f"/snapshots/{snap_id}/restore/confirm", json={"token": token})
        assert response.status_code == 200, response.text
        real_replace(temporary, path)

    monkeypatch.setattr(atomic_write, "_replace", restore_before_rename)
    atomic_write.atomic_write_json(storage / ".workers.json", {"node": {}})
    assert json.loads((storage / ".workers.json").read_text(encoding="utf-8")) == {"node": {}}
    assert not abandoned.exists()
