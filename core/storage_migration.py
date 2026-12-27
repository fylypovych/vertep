"""Non-destructive #651 migration primitives.

The deployment coordinator must call these only under maintenance/drain, with
all source writers stopped. No production migration is triggered by import.
"""
from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

from core.shared_storage import has_space, sha256_file


def inventory(root: Path) -> dict[str, tuple[int, str]]:
    """Hash every regular file; reject special files and links that leave their folder.

    CORE keeps ``final/video.mp4`` as a link to the active ``video-v<N>.mp4`` beside it.
    """
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Migration source must be a real directory")
    result = {}
    for folder, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = Path(folder) / name
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                result[path.relative_to(root).as_posix()] = (-1, "directory")
                continue
            if stat.S_ISLNK(info.st_mode):
                link = os.readlink(path)
                if "/" not in link and link not in {".", ".."}:
                    result[path.relative_to(root).as_posix()] = (-2, link)
                    continue
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("Migration contains unsupported filesystem entry")
            result[path.relative_to(root).as_posix()] = (info.st_size, sha256_file(path))
    return result


def copy_verified(source: Path, destination: Path) -> dict[str, tuple[int, str]]:
    """Idempotent verified copy. Keep source intact and reject conflicting data."""
    before = inventory(source)
    if destination.exists() or destination.is_symlink():
        current = inventory(destination)
        if current == before:
            return before
        # A precreated empty target is safe; never overwrite actual files.
        if current or any(destination.iterdir()):
            raise FileExistsError("Migration destination differs")
        destination.rmdir()
    destination.parent.mkdir(parents=True, exist_ok=True)
    import tempfile
    stage = Path(tempfile.mkdtemp(prefix=".migration-", dir=destination.parent))
    try:
        shutil.copytree(source, stage / "data", symlinks=True, copy_function=shutil.copy2)
        copied = stage / "data"
        if inventory(copied) != before or inventory(source) != before:
            raise RuntimeError("Migration verification failed")
        os.rename(copied, destination)
        return before
    finally:
        shutil.rmtree(stage)


def move_models(source: Path, destination: Path) -> None:
    """Same-filesystem move without copying model bytes; reverse arguments to rollback."""
    if source.is_symlink() or not source.is_dir() or destination.is_symlink():
        raise ValueError("Invalid models migration")
    if destination.exists():
        if not destination.is_dir() or any(destination.iterdir()):
            raise FileExistsError("Models destination is not empty")
        destination.rmdir()
    destination.parent.mkdir(parents=True, exist_ok=True)
    origin = source.stat()
    if origin.st_dev != destination.parent.stat().st_dev:
        raise OSError("Models migration requires one filesystem")
    os.rename(source, destination)
    moved = destination.stat()
    if (moved.st_dev, moved.st_ino) != (origin.st_dev, origin.st_ino):
        raise RuntimeError("Models directory identity changed during rename")


def merge_verified(source: Path, destination: Path) -> None:
    """Copy missing files into existing target roots without clobbering any data.

    Existing targets with the same size/hash are an idempotent retry, while any
    conflicting entry aborts the cutover. Old bytes remain available to rollback.
    """
    import tempfile

    before = inventory(source)
    destination.mkdir(parents=True, exist_ok=True)
    current = inventory(destination)
    if any(current[name] != data for name, data in before.items() if name in current):
        raise FileExistsError("Migration destination differs")
    for name, info in sorted(before.items(), key=lambda item: (item[0].count("/"), item[0])):
        path = destination / name
        if name in current:
            continue
        if info == (-1, "directory"):
            path.mkdir()
            shutil.copystat(source / name, path)
            continue
        if info[0] == -2:
            path.symlink_to(info[1])  # fails if the name appeared concurrently
            continue
        fd, temporary = tempfile.mkstemp(prefix=".migration-", dir=path.parent)
        os.close(fd)
        staged = Path(temporary)
        try:
            shutil.copy2(source / name, staged)
            if (staged.stat().st_size, sha256_file(staged)) != info:
                raise RuntimeError("Migration verification failed")
            os.link(staged, path)  # fail rather than overwrite any concurrent file
        finally:
            staged.unlink(missing_ok=True)
    after = inventory(destination)
    if inventory(source) != before or any(after.get(name) != item for name, item in before.items()):
        raise RuntimeError("Migration verification failed")


def _empty_directories(root: Path) -> None:
    """Only remove an empty directory tree created by layout initialization."""
    if not root.exists():
        return
    if any(value != (-1, "directory") for value in inventory(root).values()):
        raise FileExistsError("Models destination is not empty")
    for folder, dirs, _ in os.walk(root, topdown=False):
        for name in dirs:
            (Path(folder) / name).rmdir()
    root.rmdir()


def _copy_backups(source: Path, destination: Path) -> None:
    """Only Backup Service's own files, all top-level and immutable by name.

    ``update-*`` and ``bootstrap-*`` belong to the host updater, which keeps using the
    installation root; they also hold plaintext configuration that must not enter the share.
    """
    if source.is_symlink() or not source.is_dir():
        raise ValueError("Migration source must be a real directory")
    destination.mkdir(parents=True, exist_ok=True)
    for path in sorted(item for item in source.iterdir() if not item.is_dir() or item.is_symlink()):
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Migration contains unsupported filesystem entry")
        target, digest = destination / path.name, sha256_file(path)
        if target.exists() or target.is_symlink():
            if target.is_symlink() or not target.is_file() or sha256_file(target) != digest:
                raise FileExistsError("Migration destination differs")
            continue
        staged = destination / f".migration-{path.name}"
        try:
            shutil.copy2(path, staged)
            if sha256_file(staged) != digest:
                raise RuntimeError("Migration verification failed")
            os.rename(staged, target)
        finally:
            staged.unlink(missing_ok=True)


def _set_aside_rolled_back(source: Path, target: Path) -> None:
    """After a rollback the old tree was live again, so the earlier copy is stale.

    Merging into it would mix two histories (a new SQLite file with an old WAL). Keep the
    copy under another name: it may hold data written while the new release was running.
    """
    import time

    if target.is_dir() and not target.is_symlink() and inventory(target) != inventory(source):
        os.rename(target, target.with_name(f"{target.name}.rolled-back-{time.time_ns()}"))


def _write_state(path: Path, state: dict) -> None:
    import json
    import tempfile

    fd, temporary = tempfile.mkstemp(prefix=".storage-migration-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(state, file, sort_keys=True)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        Path(temporary).unlink(missing_ok=True)


def migrate_host_layout(root: Path, share: Path, *, source_version: str,
                        target_version: str, quiesce) -> None:
    """One-time host cutover after drain, before any new runtime containers.

    The caller must stop all Compose writers. A persisted migration marker
    makes an interrupted model rename recoverable before old Compose restarts.
    """
    import json

    state_path = root / "config" / "storage-layout-651.json"
    if any(path.is_symlink() for path in
           (root, root / "config", state_path, share, *(share / name for name in
             ("ai", "tmp_work", "system", "assets", "work")))):
        raise ValueError("Shared layout migration must not traverse symlinks")
    previous = json.loads(state_path.read_text()) if state_path.exists() else {}
    if previous.get("phase") == "verified":
        return
    if previous.get("phase") == "copying" and previous.get("target") != target_version:
        raise RuntimeError("Unfinished storage migration must be rolled back")
    copies = (
        (root / "storage", share / "system/storage"),
        (root / "logs", share / "system/logs"),
        (share / "work/jobs", share / "tmp_work/jobs"),
        (share / "assets/workflows", share / "ai/workflows"),
    )
    old_backups, backups = root / "backups", share / "system/backups"
    # Refuse before anything stops: filling the system disk would also break the rollback.
    needed = sum(path.lstat().st_size for source, _ in copies for path in source.rglob("*")
                 if not path.is_dir()) + sum(
        path.lstat().st_size for path in old_backups.glob("*") if not path.is_dir())
    if not has_space(needed, share):
        raise OSError("Not enough free space for the shared storage migration")
    quiesce()
    old_models, models = share / "models", share / "ai/models"
    state = previous if previous.get("phase") == "copying" else {
        "phase": "copying", "source": source_version, "target": target_version,
        "had_models": old_models.exists(),
    }
    _write_state(state_path, state)
    if old_backups.exists() or old_backups.is_symlink():
        _copy_backups(old_backups, backups)
    for source, target in copies:
        if source.exists() or source.is_symlink():
            if previous.get("phase") == "rolled_back":
                _set_aside_rolled_back(source, target)
            merge_verified(source, target)
        else:
            target.mkdir(parents=True, exist_ok=True)
    if state["had_models"]:
        if old_models.exists():
            _empty_directories(models)
            state["model_rename_started"] = True
            _write_state(state_path, state)
            move_models(old_models, models)
        elif not state.get("model_rename_started") or not models.is_dir() or models.is_symlink():
            raise RuntimeError("Unfinished models migration cannot be verified")
    for relative in (
        "library", "knowledge", "ai/workflows", "ai/models/ollama",
        "ai/models/comfyui", "ai/models/tts", "ai/models/stt",
        "ai/models/musetalk", "tmp_work/jobs", "tmp_work/tmp", "inbox",
        "system/storage", "system/backups", "system/logs", "system/sprites",
    ):
        (share / relative).mkdir(parents=True, exist_ok=True)
    # Explicit public traversal roots are required under restrictive host umask.
    for relative in (
        "library", "knowledge", "ai", "ai/models", "ai/workflows", "tmp_work",
        "tmp_work/jobs", "inbox", "ai/models/ollama", "ai/models/comfyui",
        "ai/models/tts", "ai/models/stt", "ai/models/musetalk",
    ):
        path = share / relative
        if path.is_symlink() or not path.is_dir():
            raise ValueError("Invalid shared layout traversal root")
        path.chmod(0o755)
    for name in ("checkpoints", "loras", "vae", "clip", "clip_vision", "unet",
                 "diffusion_models", "text_encoders", "controlnet", "upscale_models", "embeddings"):
        path = share / "ai/models/comfyui" / name
        path.mkdir(mode=0o755, exist_ok=True)
    (share / "tmp_work/tmp").chmod(0o700)
    _write_state(state_path, {**state, "phase": "verified"})


def rollback_host_layout(root: Path, share: Path, *, quiesce) -> None:
    """Reverse model rename before prior release may start. Retain all copies."""
    import json

    state_path = root / "config" / "storage-layout-651.json"
    if not state_path.exists():
        return
    state = json.loads(state_path.read_text())
    if state.get("phase") not in {"copying", "verified"}:
        return
    quiesce()
    old, new = share / "models", share / "ai/models"
    if state.get("model_rename_started") and new.is_dir():
        if old.exists():
            # No rename happened if old has its original data and new is empty.
            if any(info != (-1, "directory") for info in inventory(old).values()):
                if any(info != (-1, "directory") for info in inventory(new).values()):
                    raise RuntimeError("Both model trees contain data; refusing rollback overwrite")
            else:
                _empty_directories(old)
                move_models(new, old)
        else:
            move_models(new, old)
    _write_state(state_path, {**state, "phase": "rolled_back"})
