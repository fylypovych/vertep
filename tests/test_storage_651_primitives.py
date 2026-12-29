import io
import os

import pytest

from core import file_store as fs
from core.storage_migration import copy_verified, move_models


def test_file_operations(tmp_path):
    root, stage = tmp_path / "share", tmp_path / "tmp"
    root.mkdir()
    stage.mkdir()
    fs.mkdir(root, ("folder",))
    result = fs.upload(root, ("folder", "doc.txt"), io.BytesIO(b"abc"), stage, 100)
    assert result["size"] == 3
    # A brand moderator reads these over SMB as an ordinary account.
    assert (root / "folder").stat().st_mode & 0o777 == 0o755
    assert (root / "folder/doc.txt").stat().st_mode & 0o777 == 0o644
    assert result["sha256"] == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    with fs.open_download(root, ("folder", "doc.txt")) as handle:
        assert handle.read() == b"abc"
    fs.rename(root, ("folder", "doc.txt"), "new.txt")
    assert [r["name"] for r in fs.list_entries(root, ("folder",))] == ["new.txt"]
    fs.remove(root, ("folder", "new.txt"))
    fs.remove(root, ("folder",))
    assert not list(root.iterdir())


@pytest.mark.parametrize("value", ["/etc/passwd", "a/../b", ".", "a//b", "a\\b", "a/\x00b"])
def test_bad_path(value):
    with pytest.raises(ValueError):
        fs.parts(value)


def test_no_symlink_or_hardlink(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    private = tmp_path / "private"
    private.mkdir()
    secret = private / "secret"
    secret.write_bytes(b"secret")
    (root / "link").symlink_to(private)
    os.link(secret, root / "hardlink")
    assert fs.list_entries(root, ()) == []
    with pytest.raises(OSError):
        fs.open_download(root, ("link", "secret"))
    with pytest.raises(PermissionError):
        fs.open_download(root, ("hardlink",))
    with pytest.raises(OSError):
        fs.remove(root, ("link",))


def test_upload_limit_preserves_old_file(tmp_path):
    target = tmp_path / "doc"
    target.write_bytes(b"old")
    with pytest.raises(OverflowError):
        fs.upload(tmp_path, ("doc",), io.BytesIO(b"new data"), tmp_path, limit=3)
    assert target.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [target]


def test_rename_does_not_replace(tmp_path):
    (tmp_path / "a").write_bytes(b"a")
    (tmp_path / "b").write_bytes(b"b")
    with pytest.raises(FileExistsError):
        fs.rename(tmp_path, ("a",), "b")
    assert (tmp_path / "b").read_bytes() == b"b"


def test_copy_verified_idempotent_and_collision(tmp_path):
    source, dest = tmp_path / "old", tmp_path / "new"
    source.mkdir()
    (source / "file").write_bytes(b"abc")
    first = copy_verified(source, dest)
    assert copy_verified(source, dest) == first
    (dest / "file").write_bytes(b"different")
    with pytest.raises(FileExistsError):
        copy_verified(source, dest)
    assert (source / "file").read_bytes() == b"abc"


@pytest.mark.parametrize("target", ["/etc/passwd", "../secret", "folder/file", ".."])
def test_copy_rejects_symlink_leaving_its_folder(tmp_path, target):
    source = tmp_path / "old"
    source.mkdir()
    (source / "link").symlink_to(target)
    with pytest.raises(ValueError):
        copy_verified(source, tmp_path / "new")
    assert not (tmp_path / "new").exists()


def test_copy_keeps_link_to_a_neighbour_file(tmp_path):
    source = tmp_path / "old"
    source.mkdir()
    (source / "video-v1.mp4").write_bytes(b"video")
    (source / "video.mp4").symlink_to("video-v1.mp4")
    copy_verified(source, tmp_path / "new")
    assert os.readlink(tmp_path / "new/video.mp4") == "video-v1.mp4"


def test_models_move_and_reverse(tmp_path):
    source, dest = tmp_path / "models", tmp_path / "ai" / "models"
    source.mkdir()
    (source / "model").write_bytes(b"model")
    inode = (source / "model").stat().st_ino
    move_models(source, dest)
    assert not source.exists()
    assert (dest / "model").stat().st_ino == inode
    move_models(dest, source)
    assert (source / "model").stat().st_ino == inode


def test_target_backup_matrix_and_excluded_roots(tmp_path, monkeypatch):
    import tarfile
    import yaml
    from services import backup_service
    compose = yaml.safe_load((__import__("pathlib").Path(__file__).parents[1] / "deploy/docker-compose.yml").read_text())
    raw = compose["services"]["backup-service"]["environment"]["BACKUP_SOURCES"]
    labels = raw.split(",")
    assert set(label.split(":")[0] for label in labels) == {
        "config", "storage", "library", "assets", "knowledge", "workflows", "system-sprites"}
    sources = []
    for item in labels:
        label, _ = item.split(":", 1)
        directory = tmp_path / label
        directory.mkdir()
        (directory / "sample").write_text(label)
        sources.append(f"{label}:{directory}")
    for excluded in ("backups", "logs", "models", "inbox", "tmp_work"):
        folder = tmp_path / excluded
        folder.mkdir()
        (folder / "sample").write_text("excluded")
    monkeypatch.setenv("BACKUP_SOURCES", ",".join(sources))
    monkeypatch.setenv("BACKUP_PG_DUMP_CMD", "")
    monkeypatch.setenv("BACKUP_REDIS_DUMP_CMD", "")
    monkeypatch.delenv("BACKUP_REDIS_LOGICAL", raising=False)
    archive_path = tmp_path / "snapshot.tar.gz"
    backup_service._archive(archive_path)
    with tarfile.open(archive_path) as archive:
        actual = set(archive.getnames())
    assert actual == {name for item in labels for name in (item.split(":")[0], item.split(":")[0] + "/sample")}


def test_upload_staging_parent_cannot_escape_through_symlink(tmp_path):
    root, outside = tmp_path / "share", tmp_path / "outside"
    root.mkdir()
    (outside / "tmp").mkdir(parents=True)
    (root / "tmp_work").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        fs.upload(root, ("target.txt",), io.BytesIO(b"data"), root / "tmp_work/tmp", 100)
    assert not (root / "target.txt").exists()
    assert not list((outside / "tmp").iterdir())
