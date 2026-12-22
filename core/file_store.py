"""Descriptor-based operations for the #651 shared-file manager.

All paths are relative to an explicitly selected root. Never follow symlinks,
even if another process replaces a directory while a request is executing.
The caller owns authorization and coordination with the domain modules.
"""
from __future__ import annotations

import contextlib
import errno
import os
import secrets
import stat
from pathlib import Path
from typing import BinaryIO

MAX_FILE_BYTES = 100 * 1024 * 1024
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def parts(path: str) -> tuple[str, ...]:
    if not path:
        return ()
    result = tuple(path.split("/"))
    if any(not p or p in {".", ".."} or "\\" in p or len(p.encode()) > 255
           or any(ord(c) < 32 or ord(c) == 127 for c in p) for p in result):
        raise ValueError("Invalid relative path")
    return result


def _checked(names):
    if any(len(parts(name)) != 1 for name in names):
        raise ValueError("Invalid path component")


@contextlib.contextmanager
def directory(root: Path, names: tuple[str, ...] = ()):
    _checked(names)
    fd = os.open(root, _DIR_FLAGS)
    try:
        for name in names:
            child = os.open(name, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _entry(fd: int, name: str):
    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if stat.S_ISDIR(info.st_mode):
        return info
    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
        return info
    raise PermissionError("Unsupported file")


def list_entries(root: Path, names: tuple[str, ...]) -> list[dict]:
    entries = []
    with directory(root, names) as fd:
        for name in sorted(os.listdir(fd), key=str.casefold):
            try:
                parts(name)
                info = _entry(fd, name)
            except (OSError, ValueError):
                continue
            entries.append({"name": name, "directory": stat.S_ISDIR(info.st_mode),
                            "size": info.st_size, "modified": info.st_mtime})
    return entries


def open_download(root: Path, names: tuple[str, ...]) -> BinaryIO:
    _checked(names)
    if not names:
        raise ValueError("File required")
    with directory(root, names[:-1]) as fd:
        child = os.open(names[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            info = os.fstat(child)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise PermissionError("Unsupported file")
            return os.fdopen(child, "rb")
        except BaseException:
            os.close(child)
            raise


def mkdir(root: Path, names: tuple[str, ...]):
    _checked(names)
    if not names:
        raise ValueError("Directory name required")
    with directory(root, names[:-1]) as fd:
        os.mkdir(names[-1], mode=0o755, dir_fd=fd)


def remove(root: Path, names: tuple[str, ...]):
    _checked(names)
    if not names:
        raise ValueError("File required")
    with directory(root, names[:-1]) as fd:
        info = _entry(fd, names[-1])
        if stat.S_ISDIR(info.st_mode):
            # Deliberately only empty directories. Never remove an unseen subtree.
            os.rmdir(names[-1], dir_fd=fd)
        else:
            os.unlink(names[-1], dir_fd=fd)


def rename(root: Path, names: tuple[str, ...], new_name: str):
    _checked(names)
    if not names or len(parts(new_name)) != 1:
        raise ValueError("Invalid filename")
    with directory(root, names[:-1]) as fd:
        _entry(fd, names[-1])
        _rename_no_replace(fd, names[-1], fd, new_name)


def _rename_no_replace(src_fd: int, source: str, dest_fd: int, destination: str):
    # Linux renameat2(RENAME_NOREPLACE) is atomic even with concurrent SMB writers.
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = libc.renameat2
    renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                          ctypes.c_char_p, ctypes.c_uint]
    renameat2.restype = ctypes.c_int
    if renameat2(src_fd, os.fsencode(source), dest_fd, os.fsencode(destination), 1):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))



def upload(root: Path, names: tuple[str, ...], source: BinaryIO, tmp_root: Path,
           limit: int = MAX_FILE_BYTES, *, overwrite: bool = True) -> dict:
    _checked(names)
    if not names:
        raise ValueError("File required")
    import hashlib
    try:
        # Keep the staging parents descriptor-relative too; checking a parent
        # and reopening it by absolute path would allow a concurrent symlink swap.
        relative = tmp_root.relative_to(root)
    except ValueError:
        staging_dir = directory(tmp_root)  # explicitly configured external staging root
    else:
        staging_dir = directory(root, relative.parts)
    with directory(root, names[:-1]) as destination, staging_dir as staging:
        if os.fstat(destination).st_dev != os.fstat(staging).st_dev:
            raise OSError(errno.EXDEV, "Staging and target must be on the same filesystem")
        size = 0
        digest = hashlib.sha256()
        temporary = ".upload-" + secrets.token_hex(16)
        tmp_fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                         0o644, dir_fd=staging)  # brand moderators read library/ over SMB
        try:
            with os.fdopen(tmp_fd, "wb") as target:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    size += len(chunk)
                    if size > limit:
                        raise OverflowError("File exceeds upload limit")
                    vfs = os.fstatvfs(staging)
                    if len(chunk) > vfs.f_bavail * vfs.f_frsize:
                        raise OSError(errno.ENOSPC, "Not enough free space")
                    target.write(chunk)
                    digest.update(chunk)
                target.flush()
                os.fsync(target.fileno())
            try:
                info = _entry(destination, names[-1])
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISREG(info.st_mode):
                    raise IsADirectoryError(names[-1])
            if overwrite:
                os.replace(temporary, names[-1], src_dir_fd=staging, dst_dir_fd=destination)
            else:
                _rename_no_replace(staging, temporary, destination, names[-1])
            os.fsync(destination)
            return {"sha256": digest.hexdigest(), "size": size}
        finally:
            try:
                os.unlink(temporary, dir_fd=staging)
            except FileNotFoundError:
                pass
