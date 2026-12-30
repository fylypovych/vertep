"""Зашифровані локальні snapshot для Backup Node."""

import base64
import filecmp
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import tarfile
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

import shlex
import subprocess
import time
import urllib.request
import urllib.error
from contextlib import asynccontextmanager

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from fastapi.responses import StreamingResponse
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from core.restore_contract import RESTORE_ADMISSION_MARKER
from core.restore_confirmation import (RESTORE_CONFIRMATION_BODY,
    protect_restore_confirmation_access_logs, read_restore_confirmation_token)


_PROJECT_ROOT = Path(__file__).resolve().parent.parent

@asynccontextmanager
async def _lifespan(_app):
    recover_interrupted_restore()
    yield


protect_restore_confirmation_access_logs()
app = FastAPI(title="Vertep Backup", version="1", lifespan=_lifespan)
_lock = threading.RLock()
MAGIC = b"VERTEP-BACKUP-v1\0"

# Issue #136: confirmations/progress/operation state must survive a service
# restart. The in-memory dicts remain as a fast cache, but the durable files
# under BACKUP_RESTORE_STATE_DIR are the source of truth.
_restore_progress: dict[str, dict] = {}
_restore_lock = threading.RLock()

_restore_confirmations: dict[str, dict] = {}
_confirm_lock = threading.RLock()

_RESTORE_GUARD_NAME = "restore.guard"
_RESTORE_GUARD_TTL = 3600
# Owner registry: only guards this process actually wrote may be refreshed or
# removed by it (Issue #186.2 — a competing restore must keep its exclusion).
_guard_owners: dict[str, str] = {}
_guard_lock = threading.Lock()
_RESTORE_OPERATIONS_NAME = "operations.json"
_RESTORE_CONFIRMATIONS_NAME = "confirmations.json"



class SnapshotRequest(BaseModel):
    job_id: str = Field(min_length=1, max_length=128)
    request: dict = Field(default_factory=dict)


def _backup_root() -> Path:
    return Path(os.getenv("BACKUP_ROOT", str(_PROJECT_ROOT / "backups")))


def _restore_state_dir() -> Path:
    override = os.getenv("BACKUP_RESTORE_STATE_DIR", "").strip()
    return Path(override) if override else _backup_root() / ".restore-state"


def _read_json_file(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _atomic_write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def _load_operations() -> dict[str, dict]:
    data = _read_json_file(_restore_state_dir() / _RESTORE_OPERATIONS_NAME, {})
    return data if isinstance(data, dict) else {}


def _load_confirmations() -> dict[str, dict]:
    data = _read_json_file(_restore_state_dir() / _RESTORE_CONFIRMATIONS_NAME, {})
    return data if isinstance(data, dict) else {}


def _write_operation(snapshot_id: str, entry: dict) -> None:
    with _restore_lock:
        operations = _load_operations()
        operations[snapshot_id] = entry
        _atomic_write_json(_restore_state_dir() / _RESTORE_OPERATIONS_NAME, operations)
        _restore_progress[snapshot_id] = entry


def _acquire_restore_guard(snapshot_id: str) -> str | None:
    """Cross-process exclusion of competing restores until the mutation ends."""
    path = _restore_state_dir() / _RESTORE_GUARD_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"snapshot_id": snapshot_id, "pid": os.getpid(),
                          "started_at": time.time()})
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        info = _read_json_file(path, {})
        import psutil
        owner = info.get("pid")
        operation = _load_operations().get(info.get("snapshot_id"), {})
        if ((isinstance(owner, int) and psutil.pid_exists(owner))
                or operation.get("status") in {"running", "error"}):
            # Elapsed TTL cannot steal an active or interrupted mutation.
            return None
        age = time.time() - float(info.get("started_at", 0) or 0)
        if age <= _RESTORE_GUARD_TTL:
            return None
        try:
            if _read_json_file(path, {}) != info:
                return None
            path.unlink()
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except OSError:
            return None
    except OSError:
        return None
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    with _guard_lock:
        _guard_owners[str(path)] = payload
    return str(path)


def _refresh_restore_guard() -> None:
    """Extend the TTL of a guard this process owns while the restore runs.

    A restore longer than the TTL must not become stealable mid-flight: the
    exclusion has to hold until the mutation ends (Issue #186.2).  A guard whose
    content no longer matches what this process wrote is left untouched.
    """
    with _guard_lock:
        owned = dict(_guard_owners)
    for guard, expected in owned.items():
        try:
            path = Path(guard)
            if path.read_text(encoding="utf-8") != expected:
                continue
            info = json.loads(expected)
            info["started_at"] = time.time()
            payload = json.dumps(info)
            temporary = path.with_name(f"{path.name}.refresh-{os.getpid()}")
            temporary.write_text(payload, encoding="utf-8")
            os.replace(temporary, path)
            with _guard_lock:
                _guard_owners[guard] = payload
        except (OSError, ValueError, TypeError):
            continue


def _release_restore_guard(guard: str | None) -> None:
    if not guard:
        return
    with _guard_lock:
        expected = _guard_owners.pop(guard, None)
    if expected is None:
        # Not a guard this process wrote (anymore): it belongs to a competing
        # restore and must survive, however stale it looks from here.
        return
    try:
        path = Path(guard)
        # Only remove the guard while its content is exactly what this restore
        # wrote. A takeover by a competing restore must not be undone here
        # (Issue #186.2).
        if path.read_text(encoding="utf-8") == expected:
            path.unlink()
    except OSError:
        pass


def _restore_marker() -> Path:
    override = os.getenv("BACKUP_ADMISSION_CONFIG_ROOT", "").strip()
    config = (Path(override) if override else
              dict(_sources()).get("config", Path(os.getenv("BACKUP_CONFIG_ROOT", "/data/config"))))
    return config / RESTORE_ADMISSION_MARKER


def _sync_marker_directory(path: Path) -> None:
    if hasattr(os, "O_DIRECTORY"):
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _begin_restore_admission(snapshot_id: str) -> None:
    """Install a complete, exclusive marker before modifying DB or files."""
    path = _restore_marker()
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        _atomic_write_json(temporary, {"snapshot_id": snapshot_id})
        os.link(temporary, path)  # Atomic create without overwriting any prior recovery fence.
        _sync_marker_directory(path)
    finally:
        temporary.unlink(missing_ok=True)


def _clear_restore_admission(snapshot_id: str) -> None:
    path = _restore_marker()
    current = _read_json_file(path, {}) if not path.is_symlink() else None
    if isinstance(current, dict) and current.get("snapshot_id") == snapshot_id:
        path.unlink()
        _sync_marker_directory(path)


def _finalize_restore_failure(snapshot_id: str, message: str, emergency_reason: str) -> None:
    """Persist an explicit failure result, recording whether EMERGENCY was confirmed."""
    emergency_confirmed = False
    emergency_error = None
    try:
        _set_emergency(emergency_reason)
        _clear_restore_admission(snapshot_id)
        emergency_confirmed = True
    except Exception as error:  # noqa: BLE001 - must not hide the original failure
        emergency_error = str(error)[:500]
    previous = _restore_progress.get(snapshot_id) or _load_operations().get(snapshot_id, {})
    _write_operation(snapshot_id, {
        "status": "error",
        "progress": 0,
        "message": message,
        "started_at": previous.get("started_at"),
        "finished_at": time.time(),
        "emergency_confirmed": emergency_confirmed,
        "emergency_error": emergency_error,
    })


def recover_interrupted_restore() -> None:
    """Persist a crashed owner's failure; retain its fence for safe recovery."""
    import psutil
    guard = _read_json_file(_restore_state_dir() / _RESTORE_GUARD_NAME, {})
    snapshot_id = guard.get("snapshot_id")
    pid = guard.get("pid")
    if isinstance(pid, int) and psutil.pid_exists(pid):
        return
    marker_data = _read_json_file(_restore_marker(), {})
    marker_owner = marker_data.get("snapshot_id") if isinstance(marker_data, dict) else None
    snapshot_id = marker_owner or snapshot_id
    if not snapshot_id:
        return
    operation = _load_operations().get(snapshot_id, {})
    if marker_owner or operation.get("status") == "running":
        _finalize_restore_failure(snapshot_id, "Restore process interrupted",
                                  "Restore owner exited before completion")


def _sources() -> list[tuple[str, Path]]:
    raw = os.getenv("BACKUP_SOURCES", "").strip()
    if raw:
        sources: list[tuple[str, Path]] = []
        for item in raw.split(","):
            item = item.strip()
            if not item or ":" not in item:
                continue
            label, path = item.split(":", 1)
            sources.append((label.strip(), Path(path.strip())))
        if sources:
            return sources
    return [("config", Path(os.getenv("BACKUP_CONFIG_ROOT", "/data/config"))),
            ("storage", Path(os.getenv("BACKUP_STORAGE_ROOT", "/data/storage")))]


def _merge_legacy_storage(extracted: Path, destinations: dict[str, Path]) -> None:
    """#651: combine the two historical storage labels into one restore source.

    Prior releases backed up `/data/storage` and `/vertep_share/system/storage`
    separately. Both now refer to the same target. Merge the *extracted staging
    directories*, never the live destination. Reject conflicting relative paths
    before touching PostgreSQL or live files rather than guessing which is newer.
    Configurations which still use both labels keep the original behaviour.
    """
    if "storage" not in destinations or "system-storage" in destinations:
        return
    legacy, canonical = extracted / "system-storage", extracted / "storage"
    if not legacy.is_dir():
        return
    if not canonical.exists():
        legacy.rename(canonical)
        return
    if not canonical.is_dir():
        raise ValueError("Conflicting historical storage roots")
    for item in sorted(legacy.rglob("*")):
        target = canonical / item.relative_to(legacy)
        if item.is_dir():
            if target.exists() and not target.is_dir():
                raise ValueError("Conflicting historical storage entries")
            target.mkdir(parents=True, exist_ok=True)
        elif target.exists():
            if not target.is_file() or not filecmp.cmp(item, target, shallow=False):
                raise ValueError("Conflicting historical storage entries")
        else:
            item.rename(target)


# The key cannot protect a copy of itself and must survive a restore untouched.
# The removal ownership inventory describes this host's resources, not user state (#524):
# an older copy must not make images pulled since then look like Vertep's own.
_SNAPSHOT_EXCLUDED = {"backup.key", "removal-ownership.json", RESTORE_ADMISSION_MARKER}


def _is_host_health_state(label: str, root: Path, path: Path) -> bool:
    """#676: host observations are runtime evidence, not restorable config.

    Protect the complete directory, including the observer's temporary file,
    even if the host timer creates/replaces it while restore is in progress.
    Other sources may legitimately contain files with the same names.
    """
    return label == "config" and path.is_relative_to(root / "host-health")


# Names produced by core/atomic_write.py (not shipped in this image).
_ATOMIC_TEMPORARY = re.compile(r"\..+\.[0-9a-f]{32}\.tmp")


def _is_write_in_progress(path: Path) -> bool:
    """A heartbeat may be between creating its temporary file and renaming it.

    Deleting that file would fail the live write; an abandoned one is old and is removed.
    """
    try:
        return bool(_ATOMIC_TEMPORARY.fullmatch(path.name)) and time.time() - path.stat().st_mtime < 60
    except FileNotFoundError:
        return False


def _backup_key_paths() -> frozenset[Path]:
    """The configured key's own path and its target, if it is a link."""
    raw = os.getenv("BACKUP_ENCRYPTION_KEY_FILE", "")
    if not raw:
        return frozenset()
    path = Path(os.path.abspath(raw))
    return frozenset((path, path.resolve()))


def _excluded_source_paths(root: Path) -> set[Path]:
    # Express both key paths through the source root, including a symlinked root.
    excluded = set()
    for key_path in _backup_key_paths():
        for source_root in (Path(os.path.abspath(root)), root.resolve()):
            if key_path.is_relative_to(source_root):
                excluded.add(root / key_path.relative_to(source_root))
    return excluded


def _part_size() -> int:
    return int(os.getenv("BACKUP_PART_SIZE_BYTES", str(512 * 1024 * 1024)))


def _snapshot_files(first: Path) -> list[Path]:
    """A snapshot is its ``.vtbackup`` file plus any ``.partNNNN`` continuations."""
    return [first, *sorted(first.parent.glob(first.name + ".part*"))]


def _unlink_snapshot(first: Path) -> None:
    for path in _snapshot_files(first):
        path.unlink(missing_ok=True)


def _split_parts(path: Path) -> None:
    """Keep the first part_size bytes in ``path``; move the rest to continuations."""
    size = _part_size()
    if path.stat().st_size <= size:
        return
    number = 1
    with path.open("r+b") as source:
        source.seek(size)
        while True:
            remaining = size
            target = None
            while remaining:
                chunk = source.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                if target is None:
                    target = path.with_name(f"{path.name}.part{number:04d}").open("wb")
                target.write(chunk)
                remaining -= len(chunk)
            if target is None:
                break
            target.flush()
            os.fsync(target.fileno())
            target.close()
            number += 1
        source.truncate(size)
        source.flush()
        os.fsync(source.fileno())


def _sha256_files(paths: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in paths:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def _redis_export(destination: Path) -> None:
    import redis
    client = redis.from_url(os.environ["REDIS_URL"])
    with destination.open("w", encoding="ascii") as output:
        for key in client.scan_iter(count=1000):
            value = client.dump(key)
            if value is None:  # expired during the scan
                continue
            output.write(json.dumps({"key": base64.b64encode(key).decode(),
                                     "ttl_ms": max(client.pttl(key), 0),
                                     "value": base64.b64encode(value).decode()}) + "\n")


def _redis_import(source: Path) -> None:
    import redis
    client = redis.from_url(os.environ["REDIS_URL"])
    client.flushdb()
    with source.open(encoding="ascii") as lines:
        for line in lines:
            item = json.loads(line)
            client.restore(base64.b64decode(item["key"]), item["ttl_ms"],
                           base64.b64decode(item["value"]), replace=True)


def _key() -> bytes:
    try:
        encoded = os.getenv("BACKUP_ENCRYPTION_KEY", "")
        key_file = os.getenv("BACKUP_ENCRYPTION_KEY_FILE", "")
        if key_file:
            encoded = Path(key_file).read_text(encoding="ascii").strip()
        value = (bytes.fromhex(encoded) if re.fullmatch(r"[0-9a-fA-F]{64}", encoded)
                 else base64.b64decode(encoded, validate=True))
    except (OSError, ValueError) as error:
        raise RuntimeError("BACKUP_ENCRYPTION_KEY відсутній або некоректний") from error
    if len(value) != 32:
        raise RuntimeError("BACKUP_ENCRYPTION_KEY має декодуватися у 32 байти")
    return value


def _get_system_state() -> dict | None:
    core_url = os.getenv("BACKUP_CORE_URL", os.getenv("CORE_ADDRESS", "")).rstrip("/")
    if not core_url:
        return None
    try:
        req = urllib.request.Request(f"{core_url}/api/system/state")
        token = os.getenv("INTERNAL_API_KEY", "")
        if token:
            req.add_header("x-vertep-internal-key", token)
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def _is_restore_allowed() -> tuple[bool, str]:
    state = _get_system_state()
    if state is None:
        # Issue #36/#16/#60: an unreachable CORE state API must NOT be treated as implicit
        # confirmation that a restore is safe. With no CORE configured this is a
        # standalone node (restore proceeds); with a configured CORE that is
        # unreachable the safe-restore confirmation cannot be proved, so we deny.
        core_url = os.getenv("BACKUP_CORE_URL", os.getenv("CORE_ADDRESS", "")).rstrip("/")
        if not core_url:
            return True, "standalone"
        return False, "CORE state API недоступний; безпечне відновлення не підтверджено"
    current = str(state.get("state", "NORMAL"))
    # Issue #60: restore is only safe in MAINTENANCE or RECOVERING states.
    # NORMAL and UPDATING indicate active system usage — restoring there risks
    # data corruption and concurrent-write conflicts.
    _ALLOWED_STATES = {"MAINTENANCE", "RECOVERING"}
    if current not in _ALLOWED_STATES:
        return False, (
            f"Відновлення заборонено в стані {current}. "
            f"Дозволено лише в станах: {', '.join(sorted(_ALLOWED_STATES))}"
        )
    return True, current


def _retention_days() -> int | None:
    raw = os.getenv("BACKUP_RETENTION_DAYS", "").strip()
    if not raw:
        return None
    try:
        v = int(raw)
        return v if v > 0 else None
    except ValueError:
        return None


def _max_snapshots() -> int | None:
    raw = os.getenv("BACKUP_MAX_SNAPSHOTS", "").strip()
    if not raw:
        return None
    try:
        v = int(raw)
        return v if v > 0 else None
    except ValueError:
        return None


def _apply_retention(root: Path) -> None:
    snapshots = []
    for path in root.glob("*.vtbackup"):
        receipt_path = path.with_suffix(".json")
        if not receipt_path.exists():
            continue
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            created = receipt.get("created_at", "")
            try:
                dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
            except Exception:
                dt = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
            snapshots.append((dt, path, receipt_path))
        except (OSError, ValueError):
            continue
    snapshots.sort(key=lambda x: x[0])
    days = _retention_days()
    if days is not None:
        cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
        for dt, path, receipt_path in list(snapshots):
            if dt.timestamp() < cutoff:
                _unlink_snapshot(path)
                receipt_path.unlink(missing_ok=True)
                snapshots.remove((dt, path, receipt_path))
    max_snap = _max_snapshots()
    if max_snap is not None and len(snapshots) > max_snap:
        to_remove = len(snapshots) - max_snap
        for dt, path, receipt_path in snapshots[:to_remove]:
            _unlink_snapshot(path)
            receipt_path.unlink(missing_ok=True)


def _remote_copy(destination: Path) -> bool:
    """Copy a snapshot to a remote policy store, returning whether it happened.

    Issue #36/#16: the previous implementation ignored the exit code and swallowed
    exceptions, so a failed remote copy still produced a receipt claiming success.
    Now a configured remote copy that fails raises a hard error (surfacing the remote
    storage policy failure) instead of being silently reported as done.
    """
    cmd = os.getenv("BACKUP_REMOTE_CMD", "").strip()
    if not cmd:
        return False
    # i.0.0.4.88: the operator's command is a shell string under the operator's
    # responsibility; the snapshot path is substituted shell-quoted, never raw.
    quoted = shlex.quote(str(destination))
    expanded = cmd.replace("{file}", quoted).replace("{path}", quoted)
    try:
        result = _run_command(expanded, timeout=300)
    except Exception as error:
        raise RuntimeError(f"BACKUP_REMOTE_CMD failed to run: {error}") from error
    if result.returncode != 0:
        stderr = (result.stderr or b"").decode(errors="replace").strip()
        raise RuntimeError(
            f"BACKUP_REMOTE_CMD failed (exit {result.returncode}): {stderr or 'no stderr'}"
        )
    return True


def _pg_dump_path() -> str:
    """Target of the PostgreSQL dump. The appliance writes to /tmp; on Windows
    that path resolves to the drive root, so the dump stays in the project."""
    override = os.getenv("BACKUP_PG_DUMP_PATH", "").strip()
    if override:
        return override
    if os.name == "nt":
        return str(_PROJECT_ROOT / "var" / "tmp" / "vertep.dump")
    return "/tmp/vertep.dump"


def _postgres_connection() -> list[str]:
    """Connection arguments of the built-in PostgreSQL commands.

    The password is never an argument: pg_dump/pg_restore read ``PGPASSWORD`` from
    the environment the backup service already runs with.
    """
    return ["-h", os.getenv("POSTGRES_HOST") or "postgres", "-p", os.getenv("POSTGRES_PORT") or "5432",
            "-U", os.getenv("POSTGRES_USER") or "vertep", "-d", os.getenv("POSTGRES_DB") or "vertep"]


def _pg_dump_default() -> list[str]:
    return ["pg_dump", *_postgres_connection(), "-Fc", "-f", _pg_dump_path()]


def _pg_restore_default(dump: Path) -> list[str]:
    # One transaction (#442): any error rolls the whole restore back, the database stays as it was.
    return ["pg_restore", *_postgres_connection(), "-c", "--if-exists", "--single-transaction", str(dump)]


def _major(text: str) -> int | None:
    import re
    match = re.search(r"(\d+)(?:\.\d+)*", text or "")
    return int(match.group(1)) if match else None


def _pg_client_mismatch() -> str | None:
    """#442: pg_restore newer than the server writes settings the server rejects.

    Checked before anything is changed; None when versions match or cannot be read
    (an overridden restore command or a test environment without the tools).
    """
    if os.getenv("BACKUP_PG_RESTORE_CMD") is not None or not _command_exists("pg_restore") \
            or not _command_exists("psql"):
        return None
    try:
        client = _major(_run_command(["pg_restore", "--version"], timeout=30).stdout.decode())
        server_num = _run_command(["psql", *_postgres_connection(), "-tAc", "SHOW server_version_num"],
                                  timeout=30).stdout.decode().strip()
        server = int(server_num) // 10000 if server_num.isdigit() else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if client and server and client != server:
        return f"pg_restore {client} does not match PostgreSQL server {server}"
    return None


def _redis_dump_default() -> tuple[list[str], dict[str, str]]:
    """``redis-cli BGSAVE`` as arguments plus the environment carrying the password.

    i.0.0.4.88: the password from ``REDIS_URL`` goes through ``REDISCLI_AUTH``, so
    it is not visible in the process list and its characters are never parsed by a shell.
    """
    from urllib.parse import unquote, urlsplit
    url = urlsplit(os.getenv("REDIS_URL") or "redis://redis:6379/0")
    database = (url.path or "/0").lstrip("/") or "0"
    argv = ["redis-cli", "-h", url.hostname or "redis", "-p", str(url.port or 6379), "-n", database]
    if url.scheme == "rediss":
        argv.append("--tls")
    if url.username:
        argv.extend(["--user", unquote(url.username)])
    argv.append("BGSAVE")
    password = unquote(url.password) if url.password else os.getenv("REDIS_PASSWORD", "")
    return argv, ({"REDISCLI_AUTH": password} if password else {})


def _run_command(command: str | list[str], *, timeout: int, env: dict[str, str] | None = None):
    """Run a backup command: a list without a shell, an operator override string with one."""
    environment = {**os.environ, **env} if env else None
    if isinstance(command, list):
        return subprocess.run(command, timeout=timeout, capture_output=True, env=environment)
    return subprocess.run(command, shell=True, timeout=timeout, capture_output=True, env=environment)


def _redis_dump_path() -> str:
    override = os.getenv("BACKUP_REDIS_DUMP_PATH", "").strip()
    if override:
        return override
    if os.name == "nt":
        return str(_PROJECT_ROOT / "var" / "lib" / "redis" / "dump.rdb")
    return "/var/lib/redis/dump.rdb"


def _command_exists(command: str) -> bool:
    import shutil
    return shutil.which(command.split()[0]) is not None


def _archive(destination: Path, include_files: bool = True) -> None:
    with tarfile.open(destination, "w:gz") as archive:
        # #524: a database-only copy carries no file sources, so its restore leaves the storage as is.
        for label, root in (_sources() if include_files else []):
            excluded = _excluded_source_paths(root)
            if not root.exists() or root in excluded or root.name in _SNAPSHOT_EXCLUDED:
                continue
            # Issue #60: preserve empty directories explicitly so they survive round-trip.
            # tarfile.add(recursive=False) only adds the exact path; rglob("*") skips dirs
            # that contain no files, so we add them as explicit TarInfo entries.
            # #573: an empty source (fresh library/) still marks its label as present.
            archive.add(root, arcname=label, recursive=False)
            seen_dirs: set[str] = {label}
            for path in sorted(root.rglob("*")):
                if (path in excluded or path.name in _SNAPSHOT_EXCLUDED
                        or _is_host_health_state(label, root, path)):
                    continue
                arcname_base = (Path(label) / path.relative_to(root)).as_posix()
                if path.is_dir() and not path.is_symlink():
                    if arcname_base not in seen_dirs:
                        info = tarfile.TarInfo(name=arcname_base)
                        info.type = tarfile.DIRTYPE
                        info.mode = 0o755
                        archive.addfile(info)
                        seen_dirs.add(arcname_base)
                elif path.is_file() and not path.is_symlink():
                    archive.add(path, arcname=arcname_base, recursive=False)
            # Issue #92: if a source root is completely empty, add an empty directory
            # entry so the snapshot preserves the exact structure.
            if not seen_dirs:
                info = tarfile.TarInfo(name=f"{label}/")
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                archive.addfile(info)
        # Issue #60: pg_dump and redis-cli failures must be hard errors — a backup that
        # claims to include database state but silently skipped the dump is misleading.
        override = os.getenv("BACKUP_PG_DUMP_CMD")
        pg_cmd = _pg_dump_default() if override is None else override.strip()
        if pg_cmd:
            try:
                result = _run_command(pg_cmd, timeout=120)
            except Exception as exc:
                raise RuntimeError(f"pg_dump failed to run: {exc}") from exc
            if result.returncode != 0:
                stderr = (result.stderr or b"").decode(errors="replace").strip()
                raise RuntimeError(
                    f"pg_dump exited {result.returncode}: {stderr or 'no stderr'}"
                )
            dump_path = Path(_pg_dump_path())
            if not dump_path.exists():
                raise RuntimeError("pg_dump succeeded but dump file was not created")
            archive.add(str(dump_path), arcname="db/postgres.dump", recursive=False)
            dump_path.unlink(missing_ok=True)
        override = os.getenv("BACKUP_REDIS_DUMP_CMD")
        redis_cmd, redis_env = (_redis_dump_default() if override is None else (override.strip(), None))
        if redis_cmd:
            try:
                result = _run_command(redis_cmd, timeout=60, env=redis_env)
            except Exception as exc:
                raise RuntimeError(f"redis-cli BGSAVE failed to run: {exc}") from exc
            if result.returncode != 0:
                stderr = (result.stderr or b"").decode(errors="replace").strip()
                raise RuntimeError(
                    f"redis-cli BGSAVE exited {result.returncode}: {stderr or 'no stderr'}"
                )
            rdb_path = Path(_redis_dump_path())
            if not rdb_path.exists():
                raise RuntimeError("redis-cli BGSAVE succeeded but RDB file was not created")
            archive.add(str(rdb_path), arcname="db/redis.rdb", recursive=False)
        if os.getenv("BACKUP_REDIS_LOGICAL", "").lower() == "true":
            export = Path(_redis_dump_path())
            try:
                _redis_export(export)
                archive.add(str(export), arcname="db/redis.keys.jsonl", recursive=False)
            finally:
                export.unlink(missing_ok=True)


def _encrypt(source: Path, destination: Path, key: bytes) -> str:
    nonce = secrets.token_bytes(12)
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    digest = hashlib.sha256()
    with source.open("rb") as input_file, destination.open("wb") as output:
        output.write(MAGIC + nonce)
        digest.update(MAGIC + nonce)
        for chunk in iter(lambda: input_file.read(1024 * 1024), b""):
            encrypted = encryptor.update(chunk)
            output.write(encrypted)
            digest.update(encrypted)
        final = encryptor.finalize()
        output.write(final + encryptor.tag)
        digest.update(final + encryptor.tag)
        output.flush()
        os.fsync(output.fileno())
    return digest.hexdigest()


@app.get("/health")
def health() -> dict:
    _key()
    root = _backup_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=root) as probe:
            probe.write(b"backup-health\n")
            probe.flush()
    except OSError as error:
        raise HTTPException(503, "Каталог резервних копій недоступний для запису") from error
    return {"status": "HEALTHY", "encryption": "AES-256-GCM"}


@app.post("/snapshots")
def snapshot(request: SnapshotRequest) -> dict:
    return _create_snapshot(request.job_id)


def _create_snapshot(job_id: str, apply_retention: bool = True, scope: str = "full") -> dict:
    if scope not in ("full", "db"):
        raise ValueError("Невідомий склад копії")
    key = _key()
    root = _backup_root()
    root.mkdir(parents=True, exist_ok=True)
    snapshot_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + secrets.token_hex(6)
    destination = root / f"{snapshot_id}.vtbackup"
    receipt_path = root / f"{snapshot_id}.json"
    with _lock, tempfile.TemporaryDirectory(dir=root) as temporary:
        archive = Path(temporary) / "snapshot.tar.gz"
        encrypted = Path(temporary) / "snapshot.vtbackup"
        _archive(archive, include_files=scope == "full")
        digest = _encrypt(archive, encrypted, key)
        archive.unlink()
        total_size = encrypted.stat().st_size
        _split_parts(encrypted)
        for part in _snapshot_files(encrypted)[1:]:
            part.replace(root / part.name.replace(encrypted.name, destination.name, 1))
        encrypted.replace(destination)
        inventory = [{"label": label, "path": str(path)} for label, path in _sources()] if scope == "full" else []
        files = _snapshot_files(destination)
        # Stage a receipt before any transfer. The .json is the last file
        # published remotely: files without it cannot be restored as a complete
        # set. Publish the local receipt only after the configured sink succeeds.
        staged_receipt = Path(temporary) / receipt_path.name
        try:
            receipt = {"snapshot_id": snapshot_id, "job_id": job_id,
                       "created_at": datetime.now(timezone.utc).isoformat(),
                       "format": "VERTEP-BACKUP-v1", "encryption": "AES-256-GCM", "scope": scope,
                       "sha256": digest, "size": total_size,
                       "size_bytes": total_size,
                       "file": destination.name,
                       "parts": [path.name for path in files],
                       "inventory": inventory,
                       "retention_days": _retention_days(),
                       "max_snapshots": _max_snapshots(),
                       "remote_copy": False}
            _atomic_write_json(staged_receipt, receipt)
            if os.getenv("BACKUP_REMOTE_CMD", "").strip():
                for path in files:
                    if not _remote_copy(path):
                        raise RuntimeError("BACKUP_REMOTE_CMD disabled before encrypted transfer completed")
                receipt["remote_copy"] = True
                _atomic_write_json(staged_receipt, receipt)
                if not _remote_copy(staged_receipt):
                    raise RuntimeError("BACKUP_REMOTE_CMD disabled before receipt transfer completed")
            staged_receipt.replace(receipt_path)
        except Exception:
            for path in files:
                path.unlink(missing_ok=True)
            receipt_path.unlink(missing_ok=True)
            raise
    if apply_retention:
        _apply_retention(root)
    return receipt


@app.get("/snapshots")
def list_snapshots() -> dict:
    root = _backup_root()
    root.mkdir(parents=True, exist_ok=True)
    snapshots = []
    for path in sorted(root.glob("*.vtbackup")):
        receipt_path = path.with_suffix(".json")
        if receipt_path.exists():
            try:
                receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                if "size_bytes" not in receipt:
                    try:
                        receipt["size_bytes"] = path.stat().st_size
                    except OSError:
                        pass
                if "inventory" not in receipt:
                    receipt["inventory"] = [{"label": label, "path": str(p)} for label, p in _sources()]
                snapshots.append(receipt)
            except (OSError, ValueError):
                continue
    snapshots.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return {"snapshots": snapshots}


@app.get("/snapshots/{snapshot_id}/download")
def download_snapshot(snapshot_id: str):
    """Stream the encrypted snapshot; the key is never part of it."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", snapshot_id):
        raise HTTPException(400, "Invalid snapshot id")
    first = _backup_root() / f"{snapshot_id}.vtbackup"
    if not first.is_file():
        raise HTTPException(404, "Snapshot not found")
    files = _snapshot_files(first)

    def chunks():
        for path in files:
            with path.open("rb") as source:
                while chunk := source.read(1024 * 1024):
                    yield chunk

    return StreamingResponse(chunks(), media_type="application/octet-stream", headers={
        "Content-Disposition": f'attachment; filename="{first.name}"',
        "Content-Length": str(sum(path.stat().st_size for path in files))})


@app.get("/system/status")
def system_status() -> dict:
    state = _get_system_state()
    if state is None:
        return {"state": "UNKNOWN", "reachable": False}
    return {**state, "reachable": True}


@app.get("/snapshots/{snapshot_id}/restore/progress")
def get_restore_progress(snapshot_id: str) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", snapshot_id):
        raise HTTPException(422, "Некоректний ідентифікатор snapshot")
    entry = _restore_progress.get(snapshot_id)
    if entry is None:
        entry = _load_operations().get(snapshot_id)
    if entry is None:
        return {"status": "unknown", "progress": 0, "message": ""}
    return {"status": entry.get("status", "unknown"), "progress": entry.get("progress", 0), "message": entry.get("message", "")}


@app.post("/snapshots/{snapshot_id}/restore")
def restore_snapshot(snapshot_id: str) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", snapshot_id):
        raise HTTPException(422, "Некоректний ідентифікатор snapshot")
    
    allowed, reason = _is_restore_allowed()
    if not allowed:
        raise HTTPException(409, reason)
        
    source = _backup_root() / f"{snapshot_id}.vtbackup"
    if not source.exists():
        raise HTTPException(404, "Snapshot не знайдено")
    
    token = secrets.token_hex(16)
    now = time.time()
    with _confirm_lock:
        # Prune expired/consumed tokens so the durable store does not grow forever.
        confirmations = {t: entry for t, entry in _load_confirmations().items()
                         if entry.get("status") == "pending" and entry.get("expires_at", 0) > now}
        confirmations[token] = {"snapshot_id": snapshot_id, "created_at": now,
                                "expires_at": now + 300, "status": "pending"}
        _atomic_write_json(_restore_state_dir() / _RESTORE_CONFIRMATIONS_NAME, confirmations)
        _restore_confirmations[token] = confirmations[token]

    return {
        "status": "confirmation_required",
        "confirmation_token": token,
        "message": "Відновлення потребує підтвердження. Використайте /confirm endpoint."
    }


@app.post("/snapshots/{snapshot_id}/restore/confirm", openapi_extra=RESTORE_CONFIRMATION_BODY)
def confirm_restore(snapshot_id: str, token: str = Depends(read_restore_confirmation_token)) -> dict:
    now = time.time()
    with _confirm_lock:
        confirmations = _load_confirmations()
        conf = confirmations.get(token) or _restore_confirmations.get(token)
        if not conf or conf.get("snapshot_id") != snapshot_id or now > conf.get("expires_at", 0):
            raise HTTPException(401, "Токен підтвердження застарів або не відповідає snapshot")
        if conf.get("status") != "pending":
            # Issue #136: single-use token; a repeat must not start a second restore.
            raise HTTPException(401, "Токен підтвердження вже використано")

    return _execute_restore(snapshot_id, token)


def _consume_confirmation(token: str | None, snapshot_id: str) -> bool:
    """Durably mark a confirmation token used, once a restore is actually starting."""
    if not token:
        return True
    with _confirm_lock:
        confirmations = _load_confirmations()
        conf = confirmations.get(token)
        if (not conf or conf.get("status") != "pending" or conf.get("snapshot_id") != snapshot_id
                or time.time() > conf.get("expires_at", 0)):
            return False
        conf = {**conf, "status": "consumed", "consumed_at": time.time()}
        confirmations[token] = conf
        _atomic_write_json(_restore_state_dir() / _RESTORE_CONFIRMATIONS_NAME, confirmations)
        _restore_confirmations[token] = conf
        return True

def _execute_restore(snapshot_id: str, token: str | None = None) -> dict:
    key = _key()
    root = _backup_root()
    source = root / f"{snapshot_id}.vtbackup"
    receipt_path = source.with_suffix(".json")
    
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise HTTPException(409, "Receipt snapshot відсутній або пошкоджений") from error
        
    source_files = _snapshot_files(source)
    encrypted_digest = _sha256_files(source_files)
    if not secrets.compare_digest(encrypted_digest, str(receipt.get("sha256", ""))):
        raise HTTPException(409, "Checksum snapshot не збігається")

    # Issue #137: the receipt must describe this exact snapshot (format,
    # identity, integrity size) before any restore work starts.
    if str(receipt.get("format", "")) != "VERTEP-BACKUP-v1":
        raise HTTPException(409, "Формат snapshot не підтримується")
    if receipt.get("snapshot_id") != snapshot_id:
        raise HTTPException(409, "Receipt належить іншому snapshot")
    if receipt.get("file") not in (None, source.name):
        raise HTTPException(409, "Receipt описує інший файл snapshot")
    if receipt.get("encryption") not in (None, "AES-256-GCM"):
        raise HTTPException(409, "Receipt містить невідомий алгоритм шифрування")
    declared_size = receipt.get("size_bytes", receipt.get("size"))
    if declared_size is not None:
        try:
            declared = int(declared_size)
        except (TypeError, ValueError) as error:
            raise HTTPException(409, "Receipt містить некоректний розмір snapshot") from error
        if declared != sum(path.stat().st_size for path in source_files):
            raise HTTPException(409, "Розмір snapshot не збігається з receipt")

    # Issue #136: the safe-state gate is re-checked at confirm time, so a state
    # change between the challenge and the confirmation cannot start a restore;
    # the token is not consumed here and the operator may retry.
    allowed, reason = _is_restore_allowed()
    if not allowed:
        raise HTTPException(409, reason)

    # Issue #136: exclude a competing restore (process or thread) before any mutation.
    guard = _acquire_restore_guard(snapshot_id)
    if guard is None:
        raise HTTPException(409, "Відновлення вже виконується іншим процесом")
    # Issue #136: consume the single-use token only once the restore really starts.
    if not _consume_confirmation(token, snapshot_id):
        _release_restore_guard(guard)
        raise HTTPException(401, "Токен підтвердження вже використано або застарів")

    # A copy of the current data, kept out of retention so it cannot remove the source.
    try:
        pre_restore = _create_snapshot(f"pre-restore:{snapshot_id}", apply_retention=False)
    except Exception as error:
        _release_restore_guard(guard)
        raise HTTPException(409, f"Не вдалося створити копію перед відновленням: {error}") from error
    started_at = time.time()
    _write_operation(snapshot_id, {"status": "running", "progress": 5,
                                   "message": "Перевірка цілісності...",
                                   "started_at": started_at,
                                   "operation_id": secrets.token_hex(8),
                                   "snapshot_id": snapshot_id})
        
    try:
        # Issue #60: System must be in MAINTENANCE/RECOVERING during restore
        _set_system_state("MAINTENANCE", f"System restore initiated for {snapshot_id}",
                          operation_id=f"restore:{snapshot_id}")
        
        if not _core_available():
            raise HTTPException(503, "CORE недоступний, відновлення заборонено")
        mismatch = _pg_client_mismatch()
        if mismatch:
            # Nothing has been changed yet: the system returns to NORMAL, not EMERGENCY.
            _set_system_state("NORMAL", f"Restore refused before changes: {mismatch}")
            _write_operation(snapshot_id, {"status": "failed", "progress": 0, "message": mismatch,
                                           "snapshot_id": snapshot_id})
            raise _RefusedBeforeChanges(mismatch)
            
        _set_restore_progress(snapshot_id, 10, "Розшифрування...")
        restore_root = root / "restore"
        restore_root.mkdir(parents=True, exist_ok=True)
        
        with tempfile.TemporaryDirectory(dir=restore_root) as temporary:
            encrypted = Path(temporary) / "snapshot.vtbackup"
            decrypted = Path(temporary) / "snapshot.tar.gz"
            extracted = Path(temporary) / "extracted"
            
            with encrypted.open("wb") as joined:
                for part in source_files:
                    with part.open("rb") as handle:
                        shutil.copyfileobj(handle, joined, 1024 * 1024)
            _decrypt(encrypted, decrypted, key)
            
            _set_restore_progress(snapshot_id, 40, "Розпакування...")
            with tarfile.open(decrypted, "r:gz") as tar:
                _safe_extract(tar, extracted)
                
            destinations = dict(_sources())
            try:
                _merge_legacy_storage(extracted, destinations)
            except ValueError as error:
                message = str(error)
                _set_system_state("NORMAL", f"Restore refused before changes: {message}")
                _set_restore_progress(snapshot_id, 0, message, status="failed")
                raise _RefusedBeforeChanges(message) from error

            # The snapshot can overwrite the PostgreSQL-backed global state.
            # CORE must acknowledge the shared filesystem fence before mutations.
            try:
                _begin_restore_admission(snapshot_id)
            except FileExistsError as error:
                message = "A previous restore still owns the CORE admission fence"
                _set_restore_progress(snapshot_id, 0, message, status="failed")
                raise _RefusedBeforeChanges(message) from error
            if os.getenv("BACKUP_CORE_URL", os.getenv("CORE_ADDRESS", "")).rstrip("/"):
                visible = _get_system_state() or {}
                if visible.get("operation_id") != "restore:active":
                    _clear_restore_admission(snapshot_id)
                    raise RuntimeError("CORE did not acknowledge the restore admission fence")

            # Apply the transactional PostgreSQL restore before replacing live files. A
            # failed pg_restore must not leave new config beside the previous database.
            db_root = extracted / "db"
            if db_root.is_dir():
                _set_restore_progress(snapshot_id, 55, "Відновлення PostgreSQL...")
                pg_dump = db_root / "postgres.dump"
                if pg_dump.exists():
                    override = os.getenv("BACKUP_PG_RESTORE_CMD")
                    pg_restore = _pg_restore_default(pg_dump) if override is None else override
                    result = _run_command(pg_restore, timeout=300)
                    if result.returncode != 0:
                        raise RuntimeError(f"pg_restore failed: {result.stderr.decode()}")
            _set_restore_progress(snapshot_id, 60, "Очищення старих файлів...")
            for label, destination in destinations.items():
                source_root = extracted / label
                if not source_root.is_dir():
                    continue
                destination.mkdir(parents=True, exist_ok=True)
                # A snapshot may contain an older global state. Never replace
                # the live restore fence with that historical NORMAL state.
                protected = {path for path in destination.rglob("system-state.json")
                             if _read_json_file(path, {}).get("operation_id") == f"restore:{snapshot_id}"}
                protected |= {destination / name for name in _SNAPSHOT_EXCLUDED}
                protected |= _excluded_source_paths(destination)
                snapshot_files = set(protected)
                for item in sorted(source_root.rglob("*")):
                    relative = item.relative_to(source_root)
                    target = destination / relative
                    if target in protected or _is_host_health_state(label, destination, target):
                        continue
                    if item.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                        snapshot_files.add(target)
                    elif item.is_file() and not item.is_symlink():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        temporary_target = target.with_name(f".{target.name}.restore-{os.getpid()}")
                        shutil.copy2(item, temporary_target)
                        temporary_target.replace(target)
                        snapshot_files.add(target)
                for existing in sorted(destination.rglob("*")):
                    if (existing in snapshot_files or _is_host_health_state(label, destination, existing)
                            or _is_write_in_progress(existing)):
                        continue
                    if existing.is_file() or (existing.is_symlink() and not existing.is_dir()):
                        existing.unlink(missing_ok=True)
                # #442: a directory absent from the snapshot (a deleted brand) must not survive
                # empty; stores treat the directory itself as the record. Deepest first.
                for existing in sorted(destination.rglob("*"), key=lambda path: len(path.parts), reverse=True):
                    if (existing not in snapshot_files
                            and not _is_host_health_state(label, destination, existing)
                            and existing.is_dir() and not existing.is_symlink()):
                        try:
                            existing.rmdir()
                        except OSError:
                            pass  # still holds protected files: keep it

            _set_restore_progress(snapshot_id, 70, "Відновлення бази даних...")
            if db_root.is_dir():
                redis_rdb = db_root / "redis.rdb"
                if redis_rdb.exists():
                    redis_data = Path(os.getenv("REDIS_DATA_DIR", str(_redis_dump_path()))).parent
                    redis_data.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(redis_rdb, redis_data / "dump.rdb")
                redis_keys = db_root / "redis.keys.jsonl"
                if redis_keys.exists():
                    _redis_import(redis_keys)
            
            _set_restore_progress(snapshot_id, 85, "Перевірка після відновлення...")
            _set_system_state("RECOVERING", f"Post-restore readiness verification for {snapshot_id}",
                              operation_id=f"restore:{snapshot_id}")
            _post_restore_health_check(destinations)

        # Issue #136: NORMAL is restored only after health verification passed.
        _set_system_state("NORMAL", f"System restored from {snapshot_id}")
        _clear_restore_admission(snapshot_id)
        _set_restore_progress(snapshot_id, 100, "Відновлення завершено", status="done")
        return {"snapshot_id": snapshot_id, "restored": [], "sha256": encrypted_digest, "status": "done",
                "pre_restore_snapshot": pre_restore["snapshot_id"]}
        
    except _RefusedBeforeChanges as refused:
        raise HTTPException(409, f"Відновлення відхилено до змін: {refused}") from refused
    except HTTPException:
        _finalize_restore_failure(snapshot_id, "Помилка відновлення", "Restore failed")
        raise
    except Exception as error:
        _finalize_restore_failure(snapshot_id, str(error)[:500], f"Restore failed: {error}")
        raise HTTPException(500, f"Restore failed: {error}") from error
    finally:
        _release_restore_guard(guard)


class _RefusedBeforeChanges(RuntimeError):
    """The restore stopped before any data was touched."""


def _set_restore_progress(snapshot_id: str, progress: int, message: str, status: str = "running") -> None:
    with _restore_lock:
        entry = dict(_restore_progress.get(snapshot_id) or _load_operations().get(snapshot_id, {}))
        entry.update({"status": status, "progress": progress, "message": message})
        if status in ("done", "error"):
            entry["finished_at"] = time.time()
        operations = _load_operations()
        operations[snapshot_id] = entry
        _atomic_write_json(_restore_state_dir() / _RESTORE_OPERATIONS_NAME, operations)
        _restore_progress[snapshot_id] = entry


_WORKER_HEALTH_CHECKS = frozenset({"local_worker", "gpu_worker"})
_HOST_OBSERVATION_CHECKS = frozenset({"docker", "gpu", "cuda"})
_PENDING_HOST_OBSERVATION = frozenset({"health_observation_expired", "health_observation_unavailable"})


def _post_restore_health_timeout() -> float:
    raw = os.getenv("BACKUP_POST_RESTORE_HEALTH_TIMEOUT", "45").strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 45.0


def _post_restore_health_poll_interval() -> float:
    raw = os.getenv("BACKUP_POST_RESTORE_HEALTH_POLL_INTERVAL", "1").strip()
    try:
        return max(0.01, float(raw))
    except ValueError:
        return 1.0


def _failing_health_checks(health: dict) -> dict[str, str]:
    """Return failing required checks from CORE's /api/health payload."""
    checks = health.get("checks")
    if not isinstance(checks, dict):
        return {}
    required = checks.get("required")
    if isinstance(required, list):
        failing: dict[str, str] = {}
        for name in required:
            value = checks.get(name)
            if isinstance(value, (list, tuple)) and len(value) == 2:
                if value[0] is not True:
                    failing[str(name)] = str(value[1])
            else:
                failing[str(name)] = repr(value)
        return failing
    return {
        str(name): str(value[1])
        for name, value in checks.items()
        if isinstance(value, (list, tuple)) and len(value) == 2 and value[0] is False
    }


def _only_readiness_evidence_pending(failing: dict[str, str]) -> bool:
    # A missing/expired host observation is not a negative probe result. Wait
    # for the independently supervised host timer, just as for fresh Worker
    # heartbeats. Do not retry actual Docker/GPU failures or other outages.
    return bool(failing) and all(
        name in _WORKER_HEALTH_CHECKS
        or (name in _HOST_OBSERVATION_CHECKS and reason in _PENDING_HOST_OBSERVATION)
        for name, reason in failing.items()
    )


def _post_restore_health_check(destinations: dict[str, Path]) -> None:
    """Issue #60 / #555 / #676: confirm actual CORE readiness after restore.

    Poll up to BACKUP_POST_RESTORE_HEALTH_TIMEOUT when only Worker readiness
    or fresh host observations are pending. A real negative host probe,
    other infrastructure failure, or timeout fails closed into EMERGENCY.
    """
    for label, destination in destinations.items():
        if not destination.exists():
            raise RuntimeError(f"Post-restore check failed: {label} missing at {destination}")
        if not os.access(destination, os.W_OK):
            raise RuntimeError(f"Post-restore check failed: {label} not writable")
    core_url = os.getenv("BACKUP_CORE_URL", os.getenv("CORE_ADDRESS", "")).rstrip("/")
    if not core_url:
        return
    timeout = _post_restore_health_timeout()
    poll_interval = _post_restore_health_poll_interval()
    started = time.monotonic()
    deadline = started + timeout
    attempts = 0
    while True:
        attempts += 1
        health = _core_health_check()
        elapsed = time.monotonic() - started
        if health is None:
            if attempts == 1:
                raise RuntimeError(
                    "Post-restore health check failed: CORE is unreachable after restore"
                )
            raise RuntimeError(
                f"Post-restore health check failed: CORE became unreachable after {elapsed:.1f}s"
            )
        status = health.get("status", "")
        if status in ("HEALTHY", "OK"):
            return
        failing = _failing_health_checks(health)
        details = ", ".join(f"{name}={reason}" for name, reason in sorted(failing.items()))
        if not _only_readiness_evidence_pending(failing):
            suffix = f" (failed checks: {details})" if details else ""
            raise RuntimeError(
                f"Post-restore health check failed: CORE reported status={status!r}{suffix}"
            )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(
                f"Post-restore health check failed: timed out after {elapsed:.1f}s waiting for "
                f"fresh host observation/worker readiness (status={status!r}; failed checks: {details})"
            )
        _refresh_restore_guard()
        time.sleep(min(poll_interval, remaining))


def _core_available() -> bool:
    core_url = os.getenv("BACKUP_CORE_URL", os.getenv("CORE_ADDRESS", "")).rstrip("/")
    if not core_url:
        return True
    try:
        req = urllib.request.Request(f"{core_url}/api/health")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _set_system_state(state: str, reason: str, operation_id: str | None = None) -> None:
    """Set the GLOBAL system state on CORE."""
    core_url = os.getenv("BACKUP_CORE_URL", os.getenv("CORE_ADDRESS", "")).rstrip("/")
    if not core_url:
        return
    headers = {"Content-Type": "application/json"}
    token = os.getenv("INTERNAL_API_KEY", "")
    if token:
        headers["x-vertep-internal-key"] = token
    try:
        payload = json.dumps({"state": state, "reason": reason, "operation_id": operation_id}).encode("utf-8")
        req = urllib.request.Request(f"{core_url}/api/system/state", data=payload,
                                      headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            resp.read()
    except Exception as error:
        raise RuntimeError(f"Failed to set system state {state} via core API: {error}") from error


def _set_emergency(reason: str) -> None:
    core_url = os.getenv("BACKUP_CORE_URL", os.getenv("CORE_ADDRESS", "")).rstrip("/")
    if not core_url:
        raise RuntimeError("CORE is not configured; EMERGENCY cannot be confirmed")
    headers = {"Content-Type": "application/json"}
    token = os.getenv("INTERNAL_API_KEY", "")
    if token:
        headers["x-vertep-internal-key"] = token
    try:
        # Issue #36/#16: CORE did not expose a mutating state endpoint, so this POST
        # previously hit a GET-only route (405). The route now durably sets EMERGENCY.
        payload = json.dumps({"reason": reason, "operation_id": None}).encode("utf-8")
        req = urllib.request.Request(f"{core_url}/api/system/state", data=payload,
                                     headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            committed = json.loads(resp.read().decode("utf-8"))
    except Exception as error:
        raise RuntimeError(f"Failed to set EMERGENCY via core API: {error}") from error
    # Verify the ACTUAL CORE state changed rather than trusting that the call succeeded.
    # While the admission marker is present, GET deliberately hides the
    # historical database state. The authenticated POST in this case returns
    # the state that CORE just persisted; do not remove the marker beforehand.
    state = committed if _restore_marker().exists() else _get_system_state()
    if not isinstance(state, dict) or state.get("state") != "EMERGENCY":
        raise RuntimeError("EMERGENCY state was not confirmed on CORE after restore failure")


def _core_health_check() -> dict | None:
    core_url = os.getenv("BACKUP_CORE_URL", os.getenv("CORE_ADDRESS", "")).rstrip("/")
    if not core_url:
        return None
    try:
        req = urllib.request.Request(f"{core_url}/api/health")
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def _safe_extract(archive: tarfile.TarFile, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    for member in archive.getmembers():
        name = Path(member.name)
        target = (destination / name).resolve()
        if (name.is_absolute() or ".." in name.parts or target != root and root not in target.parents
                or member.issym() or member.islnk() or member.isdev()):
            raise RuntimeError(f"Unsafe backup member: {member.name}")
    if sys.version_info >= (3, 12):
        archive.extractall(destination, filter="data")
    else:
        archive.extractall(destination)


def _decrypt(source: Path, destination: Path, key: bytes) -> str:
    digest = _sha256_files([source])
    with source.open("rb") as input_file:
        magic = input_file.read(len(MAGIC))
        if magic != MAGIC:
            raise RuntimeError("Invalid backup magic")
        nonce = input_file.read(12)
        ciphertext_size = source.stat().st_size - len(MAGIC) - len(nonce) - 16
        if ciphertext_size < 0:
            raise RuntimeError("Backup payload is truncated")
        input_file.seek(-16, os.SEEK_END)
        tag = input_file.read(16)
        input_file.seek(len(MAGIC) + len(nonce))
        decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
        with destination.open("wb") as output:
            remaining = ciphertext_size
            while remaining:
                chunk = input_file.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise RuntimeError("Backup ciphertext is truncated")
                remaining -= len(chunk)
                decrypted = decryptor.update(chunk)
                output.write(decrypted)
            final = decryptor.finalize()
            output.write(final)
            output.flush()
            os.fsync(output.fileno())
    return digest


def verify_snapshot(snapshot_id: str, scope: str) -> dict:
    """#524 read-back: checksum, decryption and the expected content of one snapshot."""
    root = _backup_root()
    source = root / f"{snapshot_id}.vtbackup"
    receipt = json.loads(source.with_suffix(".json").read_text(encoding="utf-8"))
    files = _snapshot_files(source)
    if receipt.get("scope", "full") != scope or receipt.get("snapshot_id") != snapshot_id:
        raise RuntimeError("Receipt не відповідає вибраній копії")
    if not secrets.compare_digest(_sha256_files(files), str(receipt.get("sha256", ""))):
        raise RuntimeError("Checksum копії не збігається")
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        joined, decrypted = Path(temporary) / "snapshot.vtbackup", Path(temporary) / "snapshot.tar.gz"
        with joined.open("wb") as output:
            for part in files:
                with part.open("rb") as handle:
                    shutil.copyfileobj(handle, output, 1024 * 1024)
        _decrypt(joined, decrypted, _key())
        with tarfile.open(decrypted, "r:gz") as archive:
            names = archive.getnames()
    if "db/postgres.dump" not in names:
        raise RuntimeError("У копії немає дампу PostgreSQL")
    labels = {name.split("/", 1)[0] for name in names}
    if scope == "full":
        missing = [label for label, path in _sources() if path.exists() and label not in labels]
        if missing:
            raise RuntimeError("У повній копії бракує файлів: " + ", ".join(missing))
    elif labels - {"db"}:
        raise RuntimeError("Копія «лише БД» містить файли")
    return {**receipt, "verified": True}


def _removal_snapshot(argv: list[str]) -> int:
    """Called by `vertep remove` inside this container: create and verify one copy, print its receipt."""
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["removal-snapshot"])
    parser.add_argument("--scope", choices=["full", "db"], required=True)
    args = parser.parse_args(argv)
    receipt = _create_snapshot("pre-remove", apply_retention=False, scope=args.scope)
    print(json.dumps(verify_snapshot(receipt["snapshot_id"], args.scope), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(_removal_snapshot(sys.argv[1:]))
