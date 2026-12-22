"""Non-destructive #651 migration primitives.

The deployment coordinator must call these only under maintenance/drain, with
all source writers stopped. No production migration is triggered by import.
"""
from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

from core.shared_storage import sha256_file


def inventory(root: Path) -> dict[str, tuple[int, str]]:
    """Hash every regular file; reject symlinks and special files."""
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
        shutil.copytree(source, stage / "data", copy_function=shutil.copy2)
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
    if source.stat().st_dev != destination.parent.stat().st_dev:
        raise OSError("Models migration requires one filesystem")
    os.rename(source, destination)
