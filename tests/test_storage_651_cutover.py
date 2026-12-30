import json
from pathlib import Path

import pytest

from core.storage_migration import migrate_host_layout, rollback_host_layout


def put(root, relative, data):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_cutover_and_rollback_preserve_copies_and_model_inode(tmp_path):
    root, share = tmp_path / "host", tmp_path / "share"
    (root / "config").mkdir(parents=True)
    old = put(root, "storage/job.sqlite", b"storage")
    put(root, "logs/runtime.log", b"logs")
    put(root, "backups/snapshot", b"backup")
    put(share, "assets/workflows/example.json", b"workflow")
    put(share, "work/jobs/task/file", b"job")
    model = put(share, "models/ollama/model", b"model")
    inode = model.stat().st_ino
    (share / "ai/models/comfyui").mkdir(parents=True)
    calls = []
    migrate_host_layout(root, share, source_version="0.0.6.46", target_version="0.0.6.47",
                        quiesce=lambda: calls.append("stopped"))
    assert calls == ["stopped"]
    assert old.read_bytes() == (share / "system/storage/job.sqlite").read_bytes()
    assert (share / "system/backups/snapshot").read_bytes() == b"backup"
    assert (share / "ai/workflows/example.json").read_bytes() == b"workflow"
    assert (share / "tmp_work/jobs/task/file").read_bytes() == b"job"
    assert not model.exists() and (share / "ai/models/ollama/model").stat().st_ino == inode
    migrate_host_layout(root, share, source_version="0.0.6.47", target_version="0.0.6.48",
                        quiesce=lambda: pytest.fail("unnecessary migration"))
    rollback_host_layout(root, share, quiesce=lambda: calls.append("stopped"))
    assert model.stat().st_ino == inode
    assert old.read_bytes() == b"storage"
    assert json.loads((root / "config/storage-layout-651.json").read_text())["phase"] == "rolled_back"


def test_cutover_can_be_repeated_after_a_rollback(tmp_path):
    root, share = tmp_path / "host", tmp_path / "share"
    (root / "config").mkdir(parents=True)
    share.mkdir()
    log = put(root, "logs/runtime.log", b"old")
    put(root, "storage/db.sqlite", b"old")
    put(root, "backups/one.vtbackup", b"one")
    versions = {"source_version": "0.0.6.46", "target_version": "0.0.6.47", "quiesce": lambda: None}
    migrate_host_layout(root, share, **versions)
    # The new release wrote its own data before it was rolled back.
    put(share, "system/storage/db.sqlite-wal", b"new release")
    put(share, "system/backups/two.vtbackup", b"two")
    rollback_host_layout(root, share, quiesce=lambda: None)
    log.write_bytes(b"old, and more after the rollback")
    migrate_host_layout(root, share, **versions)
    assert (share / "system/logs/runtime.log").read_bytes() == log.read_bytes()
    assert [path.name for path in (share / "system/storage").iterdir()] == ["db.sqlite"]
    kept, = share.glob("system/storage.rolled-back-*")
    assert (kept / "db.sqlite-wal").read_bytes() == b"new release"
    assert {path.name for path in (share / "system/backups").iterdir()} == {"one.vtbackup", "two.vtbackup"}


def test_cutover_keeps_the_active_video_link_and_can_be_repeated(tmp_path):
    root, share = tmp_path / "host", tmp_path / "share"
    (root / "config").mkdir(parents=True)
    final = put(share, "work/jobs/task/final/video-v1.mp4", b"one").parent
    (final / "video.mp4").symlink_to("video-v1.mp4")
    versions = {"source_version": "a", "target_version": "b", "quiesce": lambda: None}
    migrate_host_layout(root, share, **versions)
    moved = share / "tmp_work/jobs/task/final"
    assert (moved / "video.mp4").readlink() == Path("video-v1.mp4")
    rollback_host_layout(root, share, quiesce=lambda: None)
    # The old release rendered a second version before the next attempt.
    put(final, "video-v2.mp4", b"two")
    (final / "video.mp4").unlink()
    (final / "video.mp4").symlink_to("video-v2.mp4")
    migrate_host_layout(root, share, **versions)
    assert (moved / "video.mp4").read_bytes() == b"two"
    assert (final / "video.mp4").is_symlink()


def test_cutover_rejects_a_link_conflict(tmp_path):
    root, share = tmp_path / "host", tmp_path / "share"
    (root / "config").mkdir(parents=True)
    put(share, "work/jobs/task/video-v1.mp4", b"one")
    (share / "work/jobs/task/video.mp4").symlink_to("video-v1.mp4")
    kept = put(share, "tmp_work/jobs/task/video.mp4", b"one")
    with pytest.raises(FileExistsError):
        migrate_host_layout(root, share, source_version="a", target_version="b", quiesce=lambda: None)
    assert kept.read_bytes() == b"one" and not kept.is_symlink()


def test_cutover_leaves_updater_backups_with_configuration_in_the_installation(tmp_path):
    root, share = tmp_path / "host", tmp_path / "share"
    (root / "config").mkdir(parents=True)
    share.mkdir()
    put(root, "backups/one.vtbackup", b"one")
    put(root, "backups/bootstrap-1/config/secret", b"synthetic")
    put(root, "backups/update-1/backup.tar.enc", b"update")
    migrate_host_layout(root, share, source_version="a", target_version="b", quiesce=lambda: None)
    assert [path.name for path in (share / "system/backups").iterdir()] == ["one.vtbackup"]
    assert (root / "backups/update-1/backup.tar.enc").is_file()


def test_cutover_without_free_space_refuses_before_stopping_anything(tmp_path, monkeypatch):
    from core import storage_migration
    root, share = tmp_path / "host", tmp_path / "share"
    (root / "config").mkdir(parents=True)
    share.mkdir()
    put(root, "storage/db.sqlite", b"data")
    monkeypatch.setattr(storage_migration, "has_space", lambda needed, path: needed < 4)
    with pytest.raises(OSError, match="free space"):
        migrate_host_layout(root, share, source_version="a", target_version="b",
                            quiesce=lambda: pytest.fail("writers were stopped"))
    assert not (root / "config/storage-layout-651.json").exists()


def test_startup_recovery_may_reverse_the_model_rename():
    unit = (Path(__file__).parents[1] / "installer/vertep-startup-recovery.service").read_text()
    assert "ReadWritePaths=@VERTEP_ROOT@ /vertep_share" in unit


def test_cutover_conflict_fails_closed_before_model_move(tmp_path):
    root, share = tmp_path / "host", tmp_path / "share"
    (root / "config").mkdir(parents=True)
    put(root, "storage/job.sqlite", b"old")
    put(share, "system/storage/job.sqlite", b"unrelated")
    model = put(share, "models/ollama/model", b"model")
    with pytest.raises(FileExistsError):
        migrate_host_layout(root, share, source_version="old", target_version="new", quiesce=lambda: None)
    assert model.is_file()
    assert json.loads((root / "config/storage-layout-651.json").read_text())["phase"] == "copying"
    rollback_host_layout(root, share, quiesce=lambda: None)
    assert model.is_file()


def test_incoming_updater_bridges_legacy_rollback(tmp_path, monkeypatch):
    import importlib.util
    from types import SimpleNamespace
    spec = importlib.util.spec_from_file_location("update_runtime_env", Path(__file__).parents[1] / "scripts/update-runtime-env.py")
    updater = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(updater)
    root, share = tmp_path / "host", tmp_path / "share"
    (root / "config").mkdir(parents=True)
    (root / ".env").write_text("GPU_VENDOR=none\n")
    legacy, candidate = root / "releases/old", root / "releases/new"
    legacy.mkdir(parents=True)
    candidate.mkdir(parents=True)
    (legacy / "docker-compose.yml").write_text("name: vertep\n")
    (candidate / "docker-compose.yml").write_text("# vertep-storage-layout: 651\n")
    (root / ".activation.json").write_text(json.dumps({"previous": "releases/old"}))
    model = put(share, "models/ollama/model", b"model")
    put(root, "logs/runtime.log", b"logs")
    monkeypatch.setenv("VERTEP_SHARE_ROOT", str(share))
    calls = []

    def runner(args, **kwargs):
        calls.append(args)
        if "stop" in args:
            assert args[-2:] == ["core", "worker"]
            return SimpleNamespace(stdout="")
        return SimpleNamespace(stdout="core\nworker\npostgres\nredis\n" if len(calls) % 3 == 1 else "postgres\nredis\n")

    monkeypatch.setattr(updater.subprocess, "run", runner)
    updater.sync_host_storage_layout(root, candidate)
    assert str(legacy / "docker-compose.yml") in calls[0]
    assert not model.exists()
    # Rolling back between target-layout releases must not reverse the rename.
    updater.sync_host_storage_layout(root, candidate)
    assert len(calls) == 3
    updater.sync_host_storage_layout(root, legacy)
    assert str(candidate / "docker-compose.yml") in calls[3]
    assert model.read_bytes() == b"model"
    assert (share / "system/logs/runtime.log").read_bytes() == b"logs"


def test_character_lifecycle_migration_blocks_readiness_and_window_is_scoped(monkeypatch):
    from types import SimpleNamespace
    from core.module import gateway, service

    manifest = SimpleNamespace(module_id="characters", kind="application",
                               version="0.0.4.29", permissions=["characters.files"],
                               health={"self_test": "shared-storage-v1", "timeout_seconds": 1})
    candidate = SimpleNamespace(manifest=manifest, module_id="characters", endpoint="http://characters:8080",
                                node_id="host", reported_ready=True, reasons=["lifecycle_inactive"])
    registry = SimpleNamespace(instances=lambda _: [candidate])
    monkeypatch.setattr(gateway, "token_identity", lambda token: ("characters", "host") if token == "own-token" else None)
    monkeypatch.setattr(gateway, "issue_token", lambda *_: "own-token")
    req = SimpleNamespace(headers={"x-vertep-module-token": "own-token"})
    foreign = SimpleNamespace(headers={"x-vertep-module-token": "bad-token"})
    ready = service.ModuleReadiness(registry)
    assert gateway.character_migration_caller(req, registry) is None

    def post(url, **kwargs):
        assert url.endswith("/migration/shared-storage")
        assert kwargs["headers"]["x-vertep-caller"] == "core"
        assert gateway.character_migration_caller(req, registry) is candidate
        assert gateway.character_migration_caller(foreign, registry) is None
        return SimpleNamespace(status_code=200, json=lambda: {"verified": True})

    monkeypatch.setattr(gateway.httpx, "post", post)
    assert ready(manifest)
    assert gateway.character_migration_caller(req, registry) is None
    monkeypatch.setattr(gateway.httpx, "post", lambda *_a, **_kw: SimpleNamespace(status_code=503))
    assert not ready(manifest)
    assert "did not verify" in ready.reason
    assert gateway.character_migration_caller(req, registry) is None


def test_stt_cache_provisions_fresh_and_verified_layout_without_touching_siblings(tmp_path, monkeypatch):
    import importlib.util
    import os
    spec = importlib.util.spec_from_file_location("update_runtime_env", Path(__file__).parents[1] / "scripts/update-runtime-env.py")
    updater = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(updater)
    root, share, release = tmp_path / "host", tmp_path / "share", tmp_path / "release"
    (root / "config").mkdir(parents=True)
    release.mkdir()
    (release / "docker-compose.yml").write_text("# vertep-storage-layout: 651\n# vertep-stt-cache: 690\n")
    (root / "config/storage-layout-651.json").write_text('{"phase":"verified"}')
    neighbor = put(share, "ai/models/ollama/keep", b"unrelated")
    monkeypatch.setenv("VERTEP_SHARE_ROOT", str(share))
    changed = []
    def chown(fd, uid, gid):
        assert (uid, gid) == (10001, 10001)
        changed.append(Path(os.readlink(f"/proc/self/fd/{fd}")))
    monkeypatch.setattr(updater.os, "fchown", chown)
    updater.sync_host_storage_layout(root, release)
    cache = share / "ai/models/stt"
    assert cache.is_dir()
    assert changed == [cache]
    old_model = put(cache, "models--Systran--faster-whisper-small/blobs/model", b"model")
    old_model.chmod(0o400)
    (cache / "link").symlink_to(neighbor)
    os.link(neighbor, cache / "hardlink")
    changed.clear()
    updater.sync_host_storage_layout(root, release)
    assert old_model in changed
    assert neighbor not in changed
    assert cache / "hardlink" not in changed and cache / "link" not in changed
    assert neighbor.read_bytes() == b"unrelated"
    assert old_model.stat().st_mode & 0o600 == 0o600


def test_stt_cache_rejects_symlink_root(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("update_runtime_env", Path(__file__).parents[1] / "scripts/update-runtime-env.py")
    updater = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(updater)
    models = tmp_path / "share/ai/models"
    models.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (models / "stt").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        updater._prepare_stt_cache(tmp_path / "share")
