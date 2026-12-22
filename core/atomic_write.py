"""Single shared implementation of write-to-temp-then-replace file writes.

Every caller in this codebase wrote its own copy of this pattern with slightly
different flourishes (json vs bytes, chmod vs not, pid-suffixed tmp name vs
not). This module keeps exactly one implementation and lets callers opt into
the pieces they need.
"""

import json
import os
import secrets
import time
from pathlib import Path
from typing import Any


def atomic_write_bytes(path: Path, data: bytes, *, mode: int | None = None) -> None:
    """Write bytes to `path` without ever exposing a partially written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # O_EXCL makes the temporary pathname private to this operation, including
    # concurrent writers within the same process. Keep it beside the target so
    # replace cannot cross a filesystem boundary (or move config into a share).
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    while True:
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(16)}.tmp")
        try:
            fd = os.open(temporary, flags, 0o600 if mode is not None else 0o666)
            break
        except FileExistsError:
            continue
    replaced = False
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            if mode is not None:
                # The requested permissions must be durable with the data.
                os.chmod(temporary, mode)
            os.fsync(output.fileno())
        _replace(temporary, path)
        replaced = True
        if os.name == "posix":
            # A file fsync alone does not commit the directory's rename. If
            # this fails the new contents may be visible, but are not durable.
            directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if not replaced:
            temporary.unlink(missing_ok=True)


def _replace(temporary: Path, path: Path) -> None:
    """Swap the file in; on Windows retry briefly while another process holds the target.

    POSIX replaces an open file atomically. Windows refuses with PermissionError while a
    reader or an antivirus scan has the target open, so a concurrent read made a write
    fail (#439). The retry is bounded; a lasting refusal is raised as before.
    """
    for attempt in range(20 if os.name == "nt" else 1):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 19:
                raise
            time.sleep(0.05)


def atomic_write_text(path: Path, text: str, *, mode: int | None = None,
                      encoding: str = "utf-8") -> None:
    atomic_write_bytes(path, text.encode(encoding), mode=mode)


def atomic_write_json(path: Path, value: Any, *, mode: int | None = None,
                      indent: int | None = 2, ensure_ascii: bool = False) -> None:
    atomic_write_text(path, json.dumps(value, indent=indent, ensure_ascii=ensure_ascii), mode=mode)
