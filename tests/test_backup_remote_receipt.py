"""OPS-02: encrypted split snapshot and receipt round-trip through a confined local sink."""

import base64
import json
from pathlib import Path
import shutil
import subprocess
import tarfile

import pytest
from fastapi.testclient import TestClient

from services import backup_service as backup


@pytest.fixture
def replica(monkeypatch, tmp_path):
    config, storage, local, sink, restore = (
        tmp_path / name for name in ("config", "storage", "local", "remote", "restore-copy"))
    for directory in (config, storage, local, sink, restore):
        directory.mkdir()
    key_file = config / "vault" / "custom.key"
    key_file.parent.mkdir()
    key_file.write_bytes(base64.b64encode(b"R" * 32))
    (config / "settings.txt").write_text("approved config", encoding="utf-8")
    (storage / "fixture.bin").write_bytes(b"approved material")
    db = {"pg": b"approved SQL dump", "redis": b"approved Redis logical dump"}
    dump_path = tmp_path / "source.dump"
    for name in ("BACKUP_SOURCES", "BACKUP_CORE_URL", "CORE_ADDRESS", "BACKUP_ENCRYPTION_KEY",
                 "BACKUP_PG_DUMP_CMD", "BACKUP_PG_RESTORE_CMD", "BACKUP_REDIS_DUMP_CMD"):
        monkeypatch.delenv(name, raising=False)
    for name, value in {
        "BACKUP_CONFIG_ROOT": config, "BACKUP_STORAGE_ROOT": storage, "BACKUP_ROOT": local,
        "BACKUP_ENCRYPTION_KEY_FILE": key_file, "BACKUP_PART_SIZE_BYTES": 80,
        "BACKUP_PG_DUMP_PATH": dump_path, "BACKUP_REDIS_DUMP_PATH": tmp_path / "redis.dump",
        "BACKUP_REDIS_DUMP_CMD": "", "BACKUP_REDIS_LOGICAL": "true", "BACKUP_REMOTE_CMD": "fixture",
    }.items():
        monkeypatch.setenv(name, str(value))
    def fake_pg(command, **_):
        if command[0] == "pg_dump":
            Path(command[-1]).write_bytes(db["pg"])
        elif command[0] == "pg_restore":
            assert "--single-transaction" in command
            db["pg"] = Path(command[-1]).read_bytes()
        else:
            pytest.fail(f"unexpected command: {command}")
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")
    monkeypatch.setattr(backup, "_run_command", fake_pg)
    monkeypatch.setattr(backup, "_pg_client_mismatch", lambda: None)
    monkeypatch.setattr(backup, "_redis_export", lambda path: path.write_bytes(db["redis"]))
    monkeypatch.setattr(backup, "_redis_import", lambda path: db.update(redis=path.read_bytes()))
    return config, storage, local, sink, restore, key_file, db


def test_remote_snapshot_has_parts_and_receipt_and_restores_without_local_copy(replica, monkeypatch, tmp_path):
    config, storage, local, sink, restore, key_file, db = replica
    remote_calls = []

    def copy_to_local_sink(path):
        remote_calls.append(path.name)
        if path.suffix == ".json":
            staged = json.loads(path.read_text(encoding="utf-8"))
            assert staged["remote_copy"] is True
            assert set(p.name for p in sink.iterdir()) == set(staged["parts"])
        elif len(remote_calls) == 1:
            (receipt,) = local.glob("*/*.json")
            provisional = json.loads(receipt.read_text(encoding="utf-8"))
            assert provisional["file"] == path.name and provisional["remote_copy"] is False
        assert path != key_file
        shutil.copy2(path, sink / path.name)
        return True

    monkeypatch.setattr(backup, "_remote_copy", copy_to_local_sink)
    client = TestClient(backup.app)
    response = client.post("/snapshots", json={"job_id": "ops-02"})
    assert response.status_code == 200, response.text
    receipt = response.json()
    sid = receipt["snapshot_id"]
    assert len(receipt["parts"]) > 1
    assert remote_calls == [*receipt["parts"], f"{sid}.json"]
    assert (sink / f"{sid}.json").read_bytes() == (local / f"{sid}.json").read_bytes()

    encrypted = tmp_path / "encrypted"
    encrypted.write_bytes(b"".join((sink / name).read_bytes() for name in receipt["parts"]))
    archive_path = tmp_path / "archive.tar.gz"
    backup._decrypt(encrypted, archive_path, b"R" * 32)
    with tarfile.open(archive_path) as archive:
        assert "config/vault/custom.key" not in archive.getnames()
        assert "db/postgres.dump" in archive.getnames()
        assert "db/redis.keys.jsonl" in archive.getnames()

    shutil.rmtree(local)
    for name in (*receipt["parts"], f"{sid}.json"):
        shutil.copy2(sink / name, restore / name)
    monkeypatch.setenv("BACKUP_ROOT", str(restore))
    monkeypatch.delenv("BACKUP_REMOTE_CMD")  # restore uses only the re-imported replica
    (config / "settings.txt").write_text("changed", encoding="utf-8")
    (storage / "fixture.bin").write_bytes(b"changed")
    db.update(pg=b"changed", redis=b"changed")
    challenge = client.post(f"/snapshots/{sid}/restore")
    assert challenge.status_code == 200, challenge.text
    restored = client.post(f"/snapshots/{sid}/restore/confirm",
                           params={"token": challenge.json()["confirmation_token"]})
    assert restored.status_code == 200, restored.text
    assert restored.json()["status"] == "done"
    assert (config / "settings.txt").read_text(encoding="utf-8") == "approved config"
    assert (storage / "fixture.bin").read_bytes() == b"approved material"
    assert key_file.read_bytes() == base64.b64encode(b"R" * 32)
    assert db == {"pg": b"approved SQL dump", "redis": b"approved Redis logical dump"}


@pytest.mark.parametrize("fail_at_receipt", [False, True])
def test_failed_transfer_has_no_successful_receipt(replica, monkeypatch, fail_at_receipt):
    _, _, local, sink, _, _, _ = replica
    def fail_copy(path):
        if (path.suffix == ".json") == fail_at_receipt:
            raise RuntimeError("offline fixture rejects file")
        shutil.copy2(path, sink / path.name)
        return True
    monkeypatch.setattr(backup, "_remote_copy", fail_copy)
    with pytest.raises(RuntimeError, match="offline fixture"):
        backup._create_snapshot("failure-case")
    assert list(local.iterdir()) == []
    assert list(sink.glob("*.json")) == []
    assert bool(list(sink.iterdir())) is fail_at_receipt
