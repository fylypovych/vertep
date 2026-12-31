#!/usr/bin/env python3
"""Privileged, crash-recoverable agent for signed Vertep updates."""

import argparse
import base64
import html
import json
import os
import re
import ssl
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.logging_config import secret_redact  # noqa: E402
from core.update_drain_readiness import legacy_drained_health_ready, read_status  # noqa: E402


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def assert_mutation_allowed(state_dir: Path, lease) -> None:
    """Fence host mutation behind a live lease and an un-cancelled rollout.

    A lost or superseded distributed lease means another agent now owns the
    update, and a cancel fence written by the node-local worker means CORE
    already cancelled this rollout; either condition must stop the mutation
    before the first privileged command runs.
    """
    lease.assert_current()
    fence_path = state_dir / "cancel-fence.json"
    if not fence_path.exists():
        return
    try:
        fence = json.loads(fence_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RuntimeError("Mutation blocked: cancel fence state is unreadable") from error
    raise RuntimeError(
        "Mutation blocked: rollout operation "
        f"{fence.get('operation_id')} was cancelled and this agent must not "
        "continue the host apply")


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8") as output:
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.flush()
        os.fsync(output.fileno())
    temporary.replace(path)
    if hasattr(os, "O_DIRECTORY"):
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def append_audit(state_dir: Path, event: dict) -> None:
    """Append a tamper-evident update event and durably chain it to the previous event."""
    import hashlib
    audit_path = state_dir / "audit.jsonl"
    previous_hash = "0" * 64
    try:
        for line in audit_path.read_text(encoding="utf-8").splitlines():
            previous = json.loads(line)
            event_hash = previous.pop("event_hash")
            if previous.get("previous_hash") != previous_hash:
                raise RuntimeError("Update audit log hash chain is invalid")
            canonical_previous = json.dumps(
                previous, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            if hashlib.sha256(canonical_previous.encode()).hexdigest() != event_hash:
                raise RuntimeError("Update audit log hash chain is invalid")
            previous_hash = event_hash
    except (FileNotFoundError, IndexError):
        pass
    except (OSError, ValueError, KeyError) as error:
        raise RuntimeError("Update audit log is unreadable") from error
    record = {**event, "timestamp": now(), "previous_hash": previous_hash}
    for field in ("message", "detail", "error"):
        if isinstance(record.get(field), str):
            record[field] = secret_redact(record[field])
    canonical = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    record["event_hash"] = hashlib.sha256(canonical.encode()).hexdigest()
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    with audit_path.open("a", encoding="utf-8") as output:
        output.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        output.flush()
        os.fsync(output.fileno())


def _spawn(command: list[str], root: Path, extra_env: dict[str, str] | None = None):
    """Start a privileged command as its own process group/tree.

    A dedicated group is required so the fence watchdog can terminate the
    command *and its children* — a real update apply runs a shell process that
    itself starts docker/DB work (i.0.0.1.45).
    """
    if os.name == "nt":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
        start_new_session = False
    else:
        creationflags = 0
        start_new_session = True
    return subprocess.Popen(
        command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={**os.environ, **(extra_env or {})}, start_new_session=start_new_session,
        creationflags=creationflags)


def _terminate_process(process) -> None:
    """Kill a running privileged mutation tree and confirm it has exited.

    Raising in the caller alone is not enough: the host apply would keep running
    and its delayed filesystem/DB side effects would still land after the fence
    was lost.  Kill the whole process group/tree and wait for it to die so a
    later ack/recovery never races an unfenced old apply (i.0.0.1.45).
    """
    if process is None or process.poll() is not None:
        return
    timeout = float(os.getenv("UPDATE_FENCE_KILL_TIMEOUT", "10"))
    pid = process.pid
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, text=True, timeout=timeout)
        else:
            import signal
            pgid = os.getpgid(pid)
            # Use kill command to terminate the entire process group - more reliable in containers
            _kill_process_group(pgid, signal.SIGTERM)
            # Wait for ALL processes in the group to exit
            _wait_for_group_exit(pgid, timeout)
    except Exception:
        # Last resort - try to kill the parent at least
        try:
            process.kill()
            process.wait(timeout=5)
        except Exception:
            pass


def _kill_process_group(pgid: int, sig: int) -> None:
    """Signal exactly one process group: the spawned privileged command tree.

    Only ``os.killpg`` is used. The external ``kill -SIG -PGID`` of procps-ng
    4.0.4 (Ubuntu 24.04) signalled every process of the user instead of the
    group, so a cancelled update could kill the whole host; ``pkill -g`` was
    a redundant second path. A group id that is not a dedicated child group
    (``<= 1`` or our own) is refused.
    """
    if pgid <= 1 or pgid == os.getpgid(0):
        return
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _wait_for_group_exit(pgid: int, timeout: float) -> None:
    """Wait for all processes in a process group to exit.

    SIGTERM is repeated while members are alive: a signal that reaches a child
    between fork and exec can be lost (observed under qemu-user on the arm64 CI),
    and a member that is still starting must not outlive the fence until the
    SIGKILL deadline and land its delayed side effect.
    """
    import signal
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        # Check if any process in the group is still alive
        alive = _get_group_pids(pgid)
        if not alive:
            return
        time.sleep(0.1)
        _kill_process_group(pgid, signal.SIGTERM)
    # Force kill with SIGKILL if still alive
    _kill_process_group(pgid, 9)  # SIGKILL
    # Wait a bit more
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        alive = _get_group_pids(pgid)
        if not alive:
            return
        time.sleep(0.1)


def _get_group_pids(pgid: int) -> list[int]:
    """Running PIDs of a process group, read from /proc.

    A zombie has already exited and can no longer act, so it does not keep the
    group "alive" (a reparented, unreaped orphan would otherwise hold the wait
    until the SIGKILL deadline).
    """
    pids = []
    try:
        # Read all PIDs from /proc
        for entry in os.listdir("/proc"):
            if entry.isdigit():
                pid = int(entry)
                try:
                    if os.getpgid(pid) != pgid:
                        continue
                    stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
                    if stat[stat.rindex(")") + 2:].startswith("Z"):
                        continue
                    pids.append(pid)
                except (ProcessLookupError, PermissionError, OSError, ValueError):
                    pass
    except (OSError, IOError):
        pass
    return pids


_NETWORK_ERRORS = ("TLS handshake timeout", "i/o timeout", "connection refused", "connection reset", "connection timed out",
                   "no such host", "network is unreachable", "Client.Timeout", "context deadline exceeded")


def readable_failure(output: str) -> str:
    """The failure an operator can read: docker's JSON progress stream reduced to its errors.

    `docker compose pull --progress json` reports every layer as a JSON line; the
    raw tail is unreadable in the Update Center, so only error messages and plain
    text lines are kept (the full stream still goes to the log).
    """
    errors, plain = [], []
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            plain.append(line)
            continue
        if isinstance(event, dict) and (event.get("error") or event.get("errorDetail")):
            message = str(event.get("message") or event.get("errorDetail") or event.get("error"))
            errors.append(f"{event['parent_id']}: {message}" if event.get("parent_id") else message)
    detail = "; ".join(dict.fromkeys(errors)) or "\n".join(plain)
    detail = detail[-1500:]
    if any(marker.lower() in detail.lower() for marker in _NETWORK_ERRORS):
        return ("Не вдалося завантажити образи оновлення: немає стабільного з'єднання з реєстром "
                f"образів. Перевірте мережу й запустіть оновлення ще раз. Деталі: {detail}")
    return detail


def _collect(process, timeout: float) -> str:
    """Drain a spawned command, enforcing the update timeout and exit status."""
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as error:
        _terminate_process(process)
        raise RuntimeError(f"Command timed out after {timeout} seconds") from error
    if process.returncode != 0:
        detail = readable_failure(html.unescape((stdout or "") + (stderr or "")))
        raise RuntimeError(detail or f"Command failed with exit code {process.returncode}")
    return ((stdout or "") + (stderr or "")).strip()


def run(command: list[str], root: Path, extra_env: dict[str, str] | None = None) -> str:
    process = _spawn(command, root, extra_env=extra_env)
    return _collect(process, float(os.getenv("UPDATE_TIMEOUT_SECONDS", "3600")))


def host_command(root: Path, action: str, *arguments: str) -> list[str]:
    """Build the privileged host-consumer command for ``action``.

    The appliance runs the bash ``scripts/vertep`` consumer; development hosts
    without bash execute the same consumer contract with the current
    interpreter so a disposable deployment can be exercised on every platform.
    """
    script = root / "scripts" / "vertep"
    if os.name == "nt":
        return [sys.executable, str(script), action, *arguments]
    return ["/bin/bash", str(script), action, *arguments]


def run_fenced(command: list[str], root: Path, state_dir: Path, lease,
               extra_env: dict[str, str] | None = None, *, timeout: float | None = None) -> str:
    """Run a host mutation that is actually stopped when the fence is lost.

    The mutation runs as a child process tree; while it is alive a watchdog
    re-checks the lease and cancel fence and, at the first violation, kills the
    process tree (children included) and waits for it to exit before the caller
    sees the failure.  A caller-side exception that left the privileged command
    running would let its delayed side effects land after cancel/lease loss
    (i.0.0.1.45).
    """
    # Pre-mutation guard: never even start the privileged command if the fence
    # is already gone (persisted fence kept).
    assert_mutation_allowed(state_dir, lease)
    if getattr(lease, "distributed", False):
        # Tells the host script that this agent confirms the fence after a PostgreSQL change.
        extra_env = {**(extra_env or {}), "VERTEP_UPDATE_HANDOVER_FILE": str(lease.handover_path)}
    process = _spawn(command, root, extra_env=extra_env)
    collected: dict = {}

    def drain() -> None:
        try:
            command_timeout = timeout if timeout is not None else float(os.getenv("UPDATE_TIMEOUT_SECONDS", "3600"))
            collected["output"] = _collect(process, command_timeout)
        except BaseException as error:  # noqa: BLE001 - surfaced to the caller below
            collected["error"] = error

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    interval = max(0.01, float(os.getenv("UPDATE_FENCE_CHECK_SECONDS", "5")))
    try:
        while reader.is_alive():
            reader.join(interval)
            if reader.is_alive():
                assert_mutation_allowed(state_dir, lease)
    except BaseException:
        # Stop the privileged mutation and its children before propagating, so
        # the "cancelled" ack means the mutation is genuinely no longer running.
        _terminate_process(process)
        reader.join(timeout=float(os.getenv("UPDATE_FENCE_KILL_TIMEOUT", "10")) + 5)
        raise
    if "error" in collected:
        raise collected["error"]
    return collected["output"]


def _installation_value(*names: str) -> str:
    """Process environment first, then the installation .env that scripts/vertep sources."""
    for name in names:
        if os.getenv(name):
            return os.environ[name]
    try:
        lines = (Path(os.getenv("VERTEP_ROOT", "")) / ".env").read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    values = dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
    return next((values[name].strip() for name in names if values.get(name, "").strip()), "")


def _core_url() -> str:
    """The host reaches CORE through its HTTPS proxy.

    CORE_ADDRESS is deliberately ignored: it is the address inside the Docker network.
    """
    value = _installation_value("VERTEP_CORE_URL", "CORE_URL") or "https://127.0.0.1:8443"
    return value if value.startswith(("http://", "https://")) else f"http://{value}"


def core_json(path: str, method: str = "GET") -> dict:
    url = _core_url().rstrip("/") + path
    request = Request(url, method=method)
    internal_key = os.getenv("INTERNAL_API_KEY")
    password = os.getenv("ADMIN_PASSWORD")
    if internal_key:
        request.add_header("X-Vertep-Internal-Key", internal_key)
    elif password:
        credentials = f"{os.getenv('ADMIN_USER', 'admin')}:{password}"
        request.add_header("Authorization", "Basic " + base64.b64encode(credentials.encode()).decode())
    options = {"timeout": 10}
    parsed = urlparse(url)
    if parsed.scheme == "https" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}:
        # The appliance proxy intentionally uses its private self-signed certificate on
        # loopback. This exception never applies to a remote CORE address.
        local_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        local_context.check_hostname = False
        local_context.verify_mode = ssl.CERT_NONE
        options["context"] = local_context
    with urlopen(request, **options) as response:
        return json.load(response)


def _record_lifecycle_operation(state_dir: Path, state: dict) -> None:
    """Persist non-check host update actions into core/operations.json (best-effort)."""
    if state.get("action") not in {"update", "restart", "rollback"}:
        return
    try:
        from core.operations import record_update_operation
        record_update_operation(state, requested_by="system:update-agent", state_dir=state_dir)
    except Exception as error:  # noqa: BLE001 - never mask the host update outcome
        state.setdefault("log", []).append(f"{now()} operation record not updated: {error}")


def transition(state_dir: Path, state: dict, phase: str, message: str,
               progress: int | None = None) -> None:
    from core.system_state import SystemState, set_system_state
    state.update({"phase": phase, "message": message, "updated_at": now()})
    if progress is not None:
        state["progress"] = max(0, min(100, int(progress)))
    state.setdefault("log", []).append(f"{now()} {message}")
    state["log"] = state["log"][-500:]
    atomic_json(state_dir / "status.json", state)
    append_audit(state_dir, {"operation_id": state.get("request_id"), "phase": phase,
                             "message": message, "action": state.get("action")})
    if phase == "RECOVERING":
        # The rollback may be what brings the database back; its absence must not stop it.
        _record_system_state(state, SystemState.RECOVERING, message, state.get("request_id"), state_dir)
    elif phase in SystemState.__members__:
        set_system_state(SystemState[phase], message, state.get("request_id"), state_dir)
    _record_lifecycle_operation(state_dir, state)


def merge_runtime_progress(state_dir: Path, state: dict) -> None:
    """Keep progress and log entries written by the privileged shell workflow."""
    try:
        runtime_state = json.loads((state_dir / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if runtime_state.get("request_id") == state.get("request_id"):
        state.update(runtime_state)


def wait_for_drain(state_dir: Path, state: dict, lease) -> None:
    deadline = time.monotonic() + int(os.getenv("UPDATE_DRAIN_TIMEOUT_SECONDS", "86400"))
    transition(state_dir, state, "MAINTENANCE", "Maintenance mode; waiting for active jobs", 22)
    while time.monotonic() < deadline:
        assert_mutation_allowed(state_dir, lease)
        try:
            core_json("/api/system/update/drain", method="POST")
        except (OSError, ValueError, RuntimeError):
            pass  # readiness stays false, so the next poll retries
        try:
            readiness = core_json("/api/system/update/readiness")
        except HTTPError as error:
            if error.code < 500:
                raise
            readiness = {}  # the proxy answers 5xx while CORE restarts
        except (URLError, TimeoutError):
            readiness = {}
        if readiness.get("ready"):
            state["readiness"] = readiness
            transition(state_dir, state, "MAINTENANCE", "Workers drained and queue paused", 30)
            return
        time.sleep(float(os.getenv("UPDATE_DRAIN_POLL_SECONDS", "5")))
    raise RuntimeError("Timed out waiting for jobs and workers to drain")


def _record_system_state(state: dict, system_state, message: str, request_id: str,
                         state_dir: Path) -> None:
    """Publish the global state while a failure is handled, without masking it.

    The failure path itself may hit the same storage fault (an I/O error on the durable
    write); the operation's correlated outcome must still be returned and recorded, so
    the secondary error goes to the operation log instead of escaping (#401 F2).
    """
    from core.system_state import set_system_state
    try:
        set_system_state(system_state, message, request_id, state_dir)
    except Exception as error:  # noqa: BLE001 - the outcome is recorded either way
        state.setdefault("log", []).append(f"{now()} system state not updated: {error}")


def _apply_transaction(state_dir: Path) -> dict | None:
    marker = state_dir / "apply-transaction.json"
    try:
        if marker.is_symlink():
            return None
        record = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("phase") not in {"APPLY", "ROLLBACK_FAILED"}:
        return None
    if record.get("phase") == "ROLLBACK_FAILED" and not record.get("rollback_failed"):
        return None
    if not re.fullmatch(r"[a-f0-9]{32}", str(record.get("request_id", ""))):
        return None
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,3}", str(record.get("target_version", ""))):
        return None
    return record


def _verify_apply_snapshot(root: Path, state_dir: Path, lease, record: dict) -> None:
    if _apply_transaction(state_dir) != record:
        raise RuntimeError("Update recovery evidence changed")
    # The host independently verifies the current active release plus transaction
    # ID, target version and checksums from inside the sealed last-good snapshot.
    run_fenced(host_command(root, "verify-update-recovery", record["request_id"],
                            record["target_version"]), root, state_dir, lease)


def _durable_unlink(path: Path) -> None:
    """Consume a queue entry durably before the corresponding proof is cleared."""
    path.unlink(missing_ok=True)
    if hasattr(os, "O_DIRECTORY") and path.parent.is_dir():
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def _consume_recovered_apply(state_dir: Path, request_id: str) -> None:
    # A process killed during apply never reaches process_request's cleanup.
    # Consume its queue entry before clearing the proof, otherwise startup can
    # immediately apply the very release it just rolled back.
    _durable_unlink(state_dir / "requests" / f"{request_id}.json")
    _durable_unlink(state_dir / "apply-transaction.json")


def _rollback_unavailable(state_dir: Path, state: dict, record: dict, error: Exception) -> None:
    """Record a terminal failed rollback; a queued request is not permission to reapply."""
    from core.system_state import SystemState
    request_id = record["request_id"]
    message = secret_redact(str(error))[:500] or type(error).__name__
    state.update({"state": "FAILED", "phase": "EMERGENCY", "action": "update",
                  "request_id": request_id, "target_version": record["target_version"],
                  "message": f"Rollback failed: {message}", "updated_at": now()})
    state.setdefault("log", []).append(f"{now()} {state['message']}")
    # A restored or unavailable database may still show the pre-apply UPDATING
    # state. Keep a durable host record for boot-time reconciliation as well.
    atomic_json(state_dir / "system-state.json", {
        "state": "EMERGENCY", "reason": state["message"], "operation_id": request_id,
        "updated_at": now()})
    # A rollback may have installed an older host executor which only
    # recognizes phase APPLY. Publish the terminal phase it will not retry,
    # after the local EMERGENCY record and before updating status. The
    # original request was already consumed before the host rollback.
    atomic_json(state_dir / "apply-transaction.json",
                {**record, "phase": "ROLLBACK_FAILED", "rollback_failed": message})
    _record_system_state(state, SystemState.EMERGENCY, state["message"], request_id, state_dir)
    atomic_json(state_dir / "status.json", state)
    _record_lifecycle_operation(state_dir, state)
    try:
        append_audit(state_dir, {"operation_id": request_id, "phase": "OUTCOME",
                                "state": "FAILED", "action": "update",
                                "target_version": record["target_version"], "message": state["message"]})
    except (OSError, RuntimeError) as audit_error:
        print(f"{now()} rollback outcome not journaled: {secret_redact(str(audit_error))}", file=sys.stderr)
    _durable_unlink(state_dir / "requests" / f"{request_id}.json")
    _discard_blocked_requests(state_dir)


def _blocked_recovery(state_dir: Path) -> bool:
    record = _apply_transaction(state_dir)
    return bool(record and record.get("rollback_failed"))


def _discard_blocked_requests(state_dir: Path) -> None:
    """A failed recovery requires administrator intervention, not queued retries.

    These requests arrived before the administrator acknowledged EMERGENCY.
    Consume them without replacing the correlated recovery diagnostic. After
    explicit recovery/normal clears the marker, a new request can be accepted.
    """
    if not _blocked_recovery(state_dir):
        return
    for path in (state_dir / "requests").glob("*.json"):
        try:
            request = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(request, dict):
                append_audit(state_dir, {"operation_id": request.get("request_id"),
                                        "action": request.get("action"), "phase": "OUTCOME",
                                        "state": "FAILED",
                                        "message": "Request discarded: rollback requires administrator confirmation"})
        except (OSError, ValueError, RuntimeError) as error:
            print(f"{now()} blocked request not journaled: {secret_redact(str(error))}", file=sys.stderr)
        _durable_unlink(path)


def recover_if_interrupted(root: Path, state_dir: Path) -> bool:
    """Discover recovery from an apply transaction, never from audit or queue history."""
    record = _apply_transaction(state_dir)
    if record is None:
        return False
    request_id = record["request_id"]
    with _wait_for_lease(state_dir, request_id, None) as lease:
        assert_mutation_allowed(state_dir, lease)
        # Another executor can have completed recovery while we awaited its
        # lease. Never use the stale transaction record to perform a rollback.
        record = _apply_transaction(state_dir)
        if record is None or record["request_id"] != request_id:
            return False
        try:
            state = json.loads((state_dir / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = None
        if not isinstance(state, dict) or state.get("request_id") != request_id:
            state = {"state": "RUNNING", "request_id": request_id, "action": "update", "log": []}
        if record.get("rollback_failed"):
            # A crash can happen after the terminal marker but before the
            # matching diagnostic/status and queue cleanup become durable.
            if (state.get("state") != "FAILED" or state.get("phase") != "EMERGENCY"
                    or record.get("phase") != "ROLLBACK_FAILED"):
                _rollback_unavailable(state_dir, state, record, RuntimeError(record["rollback_failed"]))
            else:
                _discard_blocked_requests(state_dir)
            return False
        elif state.get("state") == "ROLLED_BACK":
            # A second interruption may leave the terminal result but not
            # complete its queue cleanup. No host mutation should be repeated.
            _consume_recovered_apply(state_dir, request_id)
            return True
        elif state.get("state") == "SUCCEEDED":
            _consume_recovered_apply(state_dir, request_id)
            return False
        try:
            _verify_apply_snapshot(root, state_dir, lease, record)
        except (OSError, RuntimeError) as error:
            _rollback_unavailable(state_dir, state, record, error)
            try:
                append_audit(state_dir, {"operation_id": request_id, "phase": "RECOVERY_REFUSED",
                                        "action": "update", "message": str(error)})
            except (OSError, RuntimeError):
                pass  # the correlated terminal diagnostic is already durable
            return False
        state.setdefault("log", [])
        state["target_version"] = record["target_version"]
        transition(state_dir, state, "RECOVERING", "Interrupted apply confirmed; restoring last good release")
        # A previous release can contain an older agent that does not
        # understand terminal recovery markers. Consume the apply intent
        # *before* host rollback; the sealed transaction remains the only
        # recovery evidence if power fails during rollback.
        _durable_unlink(state_dir / "requests" / f"{request_id}.json")
        try:
            _attempt_rollback(root, state_dir, state, lease)
        except Exception as error:
            _rollback_unavailable(state_dir, state, record, error)
            raise
        if state.get("state") != "ROLLED_BACK":
            _rollback_unavailable(state_dir, state, record,
                                  RuntimeError(state.get("message") or "Rollback health check failed"))
            return False
        _consume_recovered_apply(state_dir, request_id)
        return True


def rollback_safe_flag(manifest: dict) -> str:
    """Only an explicit promise keeps live data on rollback; anything else restores the copy."""
    database = manifest.get("database")
    return "true" if isinstance(database, dict) and database.get("rollback_safe") is True else "false"


def drain_is_coordinated_elsewhere() -> bool:
    """CORE drains a worker before asking it to update; only a CORE node waits here."""
    from core.deployment_plan import deployed_node_kind

    root = Path(os.getenv("VERTEP_ROOT", Path(__file__).resolve().parents[1]))
    return deployed_node_kind(root / "config") == "worker"


def verify_restored_release() -> None:
    """A rollback ends in NORMAL only after CORE answers its health check again.

    A worker node proves itself through the rollout self-test: a CORE outage says
    nothing about its restored release and must not put it into EMERGENCY.
    """
    if drain_is_coordinated_elsewhere():
        return
    deadline = time.monotonic() + float(os.getenv("UPDATE_ROLLBACK_HEALTH_TIMEOUT_SECONDS", "300"))
    while True:
        try:
            core_json("/api/health/ready")
            return
        except (OSError, ValueError) as error:  # URLError and HTTPError are OSError
            # A restored release may predate #679. Its 503 is admissible only
            # when the actual local worker proves a healthy, idle matched drain
            # and every other required health check passed.
            if isinstance(error, HTTPError) and error.code == 503:
                try:
                    from core.version import application_version
                    root = Path(os.getenv("VERTEP_ROOT", Path(__file__).resolve().parents[1]))
                    status = read_status(root / "config" / "update" / "status.json")
                    if legacy_drained_health_ready(json.load(error), core_json, status, application_version()):
                        return
                except (OSError, ValueError):
                    pass
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Restored release is not healthy: {error}") from error
        time.sleep(float(os.getenv("UPDATE_ROLLBACK_HEALTH_POLL_SECONDS", "5")))


def _attempt_rollback(root: Path, state_dir: Path, state: dict, lease) -> None:
    """Shared rollback logic for interrupted update recovery."""
    output = run_fenced(host_command(root, "rollback"), root, state_dir, lease,
                       {"VERTEP_UPDATE_STATUS_FILE": str(state_dir / "status.json")})
    state["log"].extend(output.splitlines()[-100:])
    try:
        verify_restored_release()
    except RuntimeError as error:
        from core.system_state import SystemState
        state.update({"state": "FAILED", "phase": "EMERGENCY", "message": str(error),
                      "updated_at": now()})
        _record_system_state(state, SystemState.EMERGENCY, "Rolled back release is not healthy",
                             state.get("request_id"), state_dir)
        atomic_json(state_dir / "status.json", state)
        return
    state.update({"state": "ROLLED_BACK", "phase": "NORMAL", "message": "Rollback completed",
                  "updated_at": now()})
    atomic_json(state_dir / "status.json", state)
    append_audit(state_dir, {"operation_id": state.get("request_id"), "phase": "RECOVERING",
                             "message": "Previous release restored",
                             "action": state.get("action")})
    from core.system_state import SystemState, set_system_state
    set_system_state(SystemState.NORMAL, "Previous release restored", state.get("request_id"), state_dir)


class _Held:
    """An already acquired lease used in ``with``: released on exit, never acquired twice."""

    def __init__(self, lease):
        self.lease = lease

    def __enter__(self):
        return self.lease

    def __exit__(self, *details):
        return self.lease.__exit__(*details)


def _wait_for_lease(state_dir: Path, request_id: str, state: dict | None):
    """Wait for an active executor and PostgreSQL recovery without bypassing fencing."""
    from core.update_lease import UpdateDatabaseUnavailable, UpdateLease, UpdateLeaseBusy
    deadline = time.monotonic() + float(os.getenv("UPDATE_LEASE_WAIT_SECONDS", "1800"))
    database_deadline = None
    waiting = False
    while True:
        lease = UpdateLease(state_dir, request_id)
        try:
            lease.__enter__()
            return _Held(lease)
        except UpdateLeaseBusy:
            if time.monotonic() >= deadline:
                raise
        except UpdateDatabaseUnavailable:
            if database_deadline is None:
                database_deadline = time.monotonic() + float(os.getenv("UPDATE_DATABASE_WAIT_SECONDS", "300"))
            if time.monotonic() >= min(deadline, database_deadline):
                raise
        # A concurrent recovery owns the status. Do not write to it from the
        # waiting recovery process; the ordinary request UI keeps its old
        # waiting message for deployment-operation contention.
        if not waiting and state is not None:
            waiting = True
            state.update({"message": "Waiting for another update operation to finish", "updated_at": now()})
            state.setdefault("log", []).append(f"{now()} {state['message']}")
            atomic_json(state_dir / "status.json", state)
        time.sleep(float(os.getenv("UPDATE_LEASE_POLL_SECONDS", "5")))


def process_request(root: Path, state_dir: Path, request_path: Path,
                    skip_drain: bool = False) -> bool:
    from core.system_state import SystemState, set_system_state
    from core.update_protocol import (download_package, fetch_manifest, validate_manifest,
                                      validate_replay_state, version_tuple)
    from core.update_lease import UpdateLease
    from core.update_trust import authorize_release_key, validate_root_metadata
    from core.version import application_version

    request = json.loads(request_path.read_text(encoding="utf-8"))
    request_id, action = str(request.get("request_id", "")), request.get("action")
    if not re.fullmatch(r"[0-9a-f]{32}", request_id) or action not in {
            "check", "update", "restart", "rollback"}:
        raise RuntimeError("Invalid update request")
    initial_phase = ({"restart": "RESTARTING", "rollback": "RECOVERING"}.get(
        action, "CHECKING"))
    initial_message = ({
        "restart": "Restarting Vertep services",
        "rollback": "Restoring the previous Vertep release",
    }.get(action, "Checking signed release manifest"))
    state = {"state": "RUNNING", "phase": initial_phase, "action": action,
             "request_id": request_id, "message": initial_message, "progress": 5,
             "created_at": now(), "updated_at": now(), "log": []}
    if request.get("target_version"):
        state["target_version"] = request.get("target_version")
    atomic_json(state_dir / "status.json", state)
    _record_lifecycle_operation(state_dir, state)
    with _wait_for_lease(state_dir, request_id, state) as lease:
        state["fence_epoch"] = lease.fence_epoch
        atomic_json(state_dir / "status.json", state)
        try:
            if action == "restart":
                transition(state_dir, state, "RESTARTING", "Restarting active Vertep services", 70)
                assert_mutation_allowed(state_dir, lease)
                output = run_fenced(host_command(root, "restart-runtime"), root, state_dir, lease,
                                    {"VERTEP_UPDATE_STATUS_FILE": str(state_dir / "status.json")})
                merge_runtime_progress(state_dir, state)
                state["log"].extend(output.splitlines()[-100:])
                state.update({"state": "SUCCEEDED", "phase": "NORMAL", "progress": 100,
                              "message": "Server restart completed", "updated_at": now()})
                set_system_state(SystemState.NORMAL, state["message"], request_id, state_dir)
                return True
            if action == "rollback":
                transition(state_dir, state, "RECOVERING", "Restoring the previous release", 40)
                assert_mutation_allowed(state_dir, lease)
                output = run_fenced(host_command(root, "rollback"), root, state_dir, lease,
                                    {"VERTEP_UPDATE_STATUS_FILE": str(state_dir / "status.json")})
                state["log"].extend(output.splitlines()[-100:])
                verify_restored_release()
                state.update({"state": "ROLLED_BACK", "phase": "NORMAL", "progress": 100,
                              "message": "Previous release restored", "updated_at": now()})
                set_system_state(SystemState.NORMAL, state["message"], request_id, state_dir)
                return True
            requested_version = request.get("target_version")
            # #512: an approved plan names its release; fetch exactly that one, not latest.
            channel_name = os.getenv("UPDATE_CHANNEL", "stable")
            manifest = (fetch_manifest(channel_name, requested_version) if requested_version
                        else fetch_manifest(channel_name))
            if requested_version and manifest.get("version") != requested_version:
                raise RuntimeError("Update server did not return the coordinated target version")
            public_key = Path(os.getenv(
                "UPDATE_PUBLIC_KEY", str(root / "installer" / "update-public.pem")))
            channel = os.getenv("UPDATE_CHANNEL", "stable")
            root_metadata_path = os.getenv("UPDATE_ROOT_METADATA")
            root_keys_path = os.getenv("UPDATE_ROOT_KEYS")
            if root_metadata_path or root_keys_path:
                if not root_metadata_path or not root_keys_path or not public_key.is_dir():
                    raise RuntimeError(
                        "Root metadata, root keys and release keyring must be configured together")
                metadata_document = json.loads(
                    Path(root_metadata_path).read_text(encoding="utf-8"))
                trusted_metadata_path = state_dir / "trusted-root.json"
                try:
                    trusted_metadata = json.loads(
                        trusted_metadata_path.read_text(encoding="utf-8"))
                    trusted_version = int(trusted_metadata["version"])
                    trusted_sha256 = str(trusted_metadata["metadata_sha256"])
                except FileNotFoundError:
                    trusted_version = 0
                    trusted_sha256 = None
                except (OSError, ValueError, KeyError, TypeError) as error:
                    raise RuntimeError("Stored root metadata state is unreadable") from error
                validated_metadata = validate_root_metadata(
                    metadata_document, Path(root_keys_path), trusted_version=trusted_version,
                    trusted_sha256=trusted_sha256)
                authorize_release_key(manifest, validated_metadata, public_key, channel)
                atomic_json(trusted_metadata_path, validated_metadata)
            elif os.getenv("REQUIRE_OFFLINE_ROOT", "false").lower() == "true":
                raise RuntimeError("Offline-root-signed update metadata is required")
            managed_runtime = (root / ".env").is_file() and any(
                (layout / "manifest.json").is_file() for layout in (root / "current", root))
            current = (run(host_command(root, "runtime-version"), root).strip()
                       if managed_runtime else application_version())
            validate_manifest(manifest, public_key, current=current, expected_channel=channel)
            if version_tuple(manifest["version"]) < version_tuple(current):
                raise RuntimeError("Update server attempted to offer a downgrade")
            replay_path = state_dir / "trusted-release.json"
            try:
                trusted_release = json.loads(replay_path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                trusted_release = None
            except (OSError, ValueError) as error:
                raise RuntimeError("Stored update replay state is unreadable") from error
            next_trusted_release = validate_replay_state(manifest, trusted_release)
            if action == "update":
                # Once the signed manifest was accepted, retries of this request
                # must never resolve a different latest release. Publish the
                # target before any further side effect or status transition.
                if not requested_version:
                    request["target_version"] = manifest["version"]
                    atomic_json(request_path, request)
                state["target_version"] = manifest["version"]
            if next_trusted_release and next_trusted_release != trusted_release:
                atomic_json(replay_path, next_trusted_release)
            state.update({"current_version": current, "available_version": manifest["version"],
                          "required": bool(manifest.get("required", False)),
                          "update_available": version_tuple(manifest["version"]) > version_tuple(current)})
            transition(state_dir, state, "CHECKING", "Signed release manifest verified", 15)
            force_apply = action == "update" and (root / "fail-apply").exists()
            apply_requested = action == "update" and (state["update_available"] or force_apply)
            if apply_requested:
                # Download and verify while the system still serves jobs: maintenance
                # must only cover the drain, the backup and the apply, never the network.
                transition(state_dir, state, "DOWNLOADING", "Downloading and verifying update package", 18)
                package = download_package(
                    manifest, state_dir / "packages" / f"vertep-{manifest['version']}.tar.gz")
                if managed_runtime:
                    transition(state_dir, state, "DOWNLOADING", "Downloading runtime images", 20)
                    run_fenced(host_command(root, "prefetch-update", str(package), manifest["version"]),
                               root, state_dir, lease,
                               {"VERTEP_UPDATE_STATUS_FILE": str(state_dir / "status.json")},
                               timeout=float(os.getenv("UPDATE_IMAGE_PULL_TIMEOUT_SECONDS", "14400")))
                    state.pop("activity", None)
                    transition(state_dir, state, "DOWNLOADING", "Runtime images ready", 21)
                if not skip_drain:
                    wait_for_drain(state_dir, state, lease)
                transition(state_dir, state, "UPDATING", "Backup and package installation started", 50)
                assert_mutation_allowed(state_dir, lease)
                record = {"phase": "APPLY", "request_id": request_id,
                          "target_version": manifest["version"]}
                atomic_json(state_dir / "apply-transaction.json", record)
                output = run_fenced(host_command(root, "apply-update",
                                                str(package), manifest["version"]),
                                    root, state_dir, lease,
                                    {"VERTEP_UPDATE_STATUS_FILE": str(state_dir / "status.json"),
                                     "VERTEP_ROLLBACK_SAFE": rollback_safe_flag(manifest),
                                     "VERTEP_UPDATE_TRANSACTION_ID": request_id})
                if managed_runtime:
                    installed = run(host_command(root, "runtime-version"), root).strip()
                    if installed != manifest["version"]:
                        raise RuntimeError(f"Running runtime is {installed}; expected {manifest['version']}")
                # Runtime version and apply health are confirmed; apply is no longer
                # recoverable even if later best-effort retention fails.
                (state_dir / "apply-transaction.json").unlink(missing_ok=True)
                merge_runtime_progress(state_dir, state)
                state.update({"current_version": manifest["version"], "update_available": False})
                state["log"].extend(output.splitlines()[-200:])
                retention = os.getenv("UPDATE_RELEASE_RETENTION", "3")
                try:
                    prune_output = run([sys.executable, str(root / "scripts" / "release-layout.py"),
                                        "prune", str(root), retention], root)
                    state["log"].append(f"Immutable release retention: {prune_output}")
                except (OSError, RuntimeError) as error:
                    state["log"].append(f"Immutable release retention warning: {error}")
            completed = "Update completed" if apply_requested else "Requested release is already running"
            state.update({"state": "SUCCEEDED", "phase": "NORMAL", "progress": 100,
                          "message": completed if action == "update" else "Update check completed",
                          "updated_at": now()})
            # A read-only check never owns the global operating mode.
            if action != "check":
                set_system_state(SystemState.NORMAL, state["message"], request_id, state_dir)
            return True
        except Exception as error:
            state.setdefault("log", []).append(f"{now()} {error}")
            record = _apply_transaction(state_dir)
            if (state.get("phase") == "UPDATING" and record
                    and record["request_id"] == request_id):
                try:
                    assert_mutation_allowed(state_dir, lease)
                    _verify_apply_snapshot(root, state_dir, lease, record)
                    transition(state_dir, state, "RECOVERING", "Health check failed; rolling back")
                    _durable_unlink(state_dir / "requests" / f"{request_id}.json")
                    state["log"].extend(run_fenced(
                        host_command(root, "rollback"), root, state_dir, lease,
                        {"VERTEP_UPDATE_STATUS_FILE": str(state_dir / "status.json")}
                    ).splitlines()[-100:])
                    verify_restored_release()
                    if managed_runtime and run(host_command(root, "runtime-version"), root).strip() != current:
                        raise RuntimeError(f"Rollback did not restore the running release {current}")
                    state.update({"state": "ROLLED_BACK", "phase": "NORMAL", "progress": 100,
                                  "message": "Попередню версію відновлено автоматично"})
                    set_system_state(SystemState.NORMAL, "Automatic rollback completed", request_id, state_dir)
                    (state_dir / "apply-transaction.json").unlink(missing_ok=True)
                except Exception as rollback_error:
                    state.update({"state": "FAILED", "phase": "EMERGENCY"})
                    state["log"].append(f"{now()} rollback failed: {rollback_error}")
                    _rollback_unavailable(state_dir, state, record, rollback_error)
            elif state.get("phase") == "RECOVERING":
                # A requested rollback failed or did not prove health: never report NORMAL.
                state.update({"state": "FAILED", "phase": "EMERGENCY"})
                _record_system_state(state, SystemState.EMERGENCY, "Rollback failed",
                                     request_id, state_dir)
            else:
                state.update({"state": "FAILED", "phase": "NORMAL"})
                if action != "check":
                    _record_system_state(state, SystemState.NORMAL, "Update stopped before installation",
                                         request_id, state_dir)
            message = state.get("message") if state.get("phase") == "EMERGENCY" and _blocked_recovery(state_dir) else str(error)
            if state.get("phase") == "NORMAL" and state.get("state") == "FAILED" and action != "check":
                message = f"Оновлення зупинено до встановлення, система працює на попередній версії. {message}"
            state.update({"message": message, "updated_at": now()})
            return False
        finally:
            # The terminal outcome joins the tamper-evident journal: status.json is
            # overwritten by the next operation, the journal keeps every result (#401 F2).
            try:
                outcome_event = {"operation_id": request_id, "phase": "OUTCOME",
                                 "state": state.get("state"), "action": action,
                                 "message": state.get("message")}
                for version_field in ("current_version", "available_version", "target_version"):
                    if state.get(version_field):
                        outcome_event[version_field] = state[version_field]
                append_audit(state_dir, outcome_event)
            except Exception as audit_error:  # noqa: BLE001 - never mask the outcome
                state.setdefault("log", []).append(f"{now()} outcome not journaled: {audit_error}")
            state["log"] = state.get("log", [])[-500:]
            atomic_json(state_dir / "status.json", state)
            _record_lifecycle_operation(state_dir, state)
            request_path.unlink(missing_ok=True)
            if state.get("state") == "FAILED":
                marker = state_dir / "worker-update-target"
                try:
                    marker_value = marker.read_text(encoding="utf-8").strip()
                    target = request.get("target_version") or "current"
                    expected = target if action == "update" else f"{action}:{target}"
                    if marker_value in {expected, f"{expected}:{request_id}"}:
                        marker.unlink(missing_ok=True)
                except OSError:
                    pass


def reset_replay_state(state_dir: Path, reason: str) -> None:
    """Operator escape hatch: forget the accepted release sequence.

    The replay guard refuses any manifest older than one already seen, so a withdrawn
    release cannot simply be replaced by the previous one. When that is really what the
    operator intends, this removes the stored sequence under the update lease and records
    the operator's reason in the tamper-evident audit log. It is never run automatically.
    """
    from core.update_lease import UpdateLease
    replay_path = state_dir / "trusted-release.json"
    with UpdateLease(state_dir, "reset-replay-state") as lease:
        lease.assert_current()
        try:
            previous = json.loads(replay_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
        replay_path.unlink(missing_ok=True)
        append_audit(state_dir, {
            "operation_id": None, "phase": "OPERATOR", "action": "reset-replay-state",
            "message": f"Update replay state reset by operator: {reason}; previous={previous}"})


def self_test(root: Path, state_dir: Path) -> int:
    """Readiness of this agent copy from local facts only (#514).

    The modules it needs import from this copy, the update trust key is readable and the
    state directory is usable. CORE, the network and the CORE package cache are not
    consulted, so an unreachable CORE never rejects a working agent.
    """
    import importlib
    problems = []
    for name in ("core.logging_config", "core.system_state", "core.update_lease", "core.update_protocol",
                 "core.update_trust", "core.version"):
        try:
            importlib.import_module(name)
        except Exception as error:  # noqa: BLE001 - every import problem is a readiness failure
            problems.append(f"{name}: {error}")
    if not problems:
        # From a slot copy the version must still be the installation's (a slot has no VERSION):
        # 0.0.0.0 here made every update check fail as "older than the supported upgrade path".
        from core.version import application_version
        if application_version() != ((root / "VERSION").read_text(encoding="utf-8").strip()
                                     if (root / "VERSION").is_file() else application_version()):
            problems.append(f"installation version is not read from {root}")
    key = root / "installer" / "update-public.pem"
    if not key.is_file() or not os.access(key, os.R_OK):
        problems.append(f"update trust key is not readable: {key}")
    usable = state_dir if state_dir.exists() else state_dir.parent
    if not os.access(usable, os.W_OK):
        problems.append(f"update state directory is not writable: {usable}")
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Process signed Vertep update requests")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--skip-drain", action="store_true", help="Skip drain wait for worker nodes")
    parser.add_argument("--reset-replay-state", action="store_true",
                        help="Forget the accepted release sequence (audited operator action)")
    parser.add_argument("--reason", default="",
                        help="Why the replay state is reset (required with --reset-replay-state)")
    parser.add_argument("--self-test", action="store_true",
                        help="Local readiness of this agent copy (#514); never contacts CORE")
    args = parser.parse_args()
    root = args.root.resolve()
    state_dir = args.state_dir.absolute()  # a planted link must reach open_lock, which refuses it
    # The agent may run from an A/B slot copy (#514): the installation version, .env and the
    # runtime layout always belong to --root, never to the directory this script lives in.
    os.environ["VERTEP_ROOT"] = str(root)
    if args.self_test:
        raise SystemExit(self_test(root, state_dir))
    sys.path.insert(0, str(root))
    if not (root / "scripts" / "vertep").is_file():
        raise SystemExit("Invalid Vertep installation root")
    if args.reset_replay_state:
        if len(args.reason.strip()) < 10:
            raise SystemExit("--reset-replay-state requires --reason with at least 10 characters")
        reset_replay_state(state_dir, args.reason.strip())
        print("Update replay state was reset and the action was recorded in the audit log.")
        return
    from core.update_lease import UpdateRunnerBusy, update_runner_lock
    try:
        with update_runner_lock(state_dir):
            _run_queue(root, state_dir, args.skip_drain)
    except UpdateRunnerBusy:
        # The startup runner is still in charge; leave queued requests for
        # the path unit to wake this consumer again instead of failing them.
        print(f"{now()} update queue deferred to active startup recovery runner", file=sys.stderr)


def _run_queue(root: Path, state_dir: Path, skip_drain: bool) -> None:
    requests = state_dir / "requests"
    requests.mkdir(parents=True, exist_ok=True)
    # Recovery consumes blocked requests under its lease. Do not remove any
    # intents on a transient database/lease failure or outside the lease.
    recover_if_interrupted(root, state_dir)
    if _blocked_recovery(state_dir):
        raise SystemExit(1)
    failed = False
    for request_path in sorted(requests.glob("*.json")):
        try:
            if not process_request(root, state_dir, request_path, skip_drain=skip_drain or drain_is_coordinated_elsewhere()):
                failed = True
        except Exception as error:
            failed = True
            if not _blocked_recovery(state_dir):
                atomic_json(state_dir / "status.json", {"state": "FAILED", "phase": "NORMAL",
                            "action": None, "request_id": None, "message": str(error),
                            "updated_at": now(), "log": [f"{now()} {error}"]})
                _durable_unlink(request_path)
        if _blocked_recovery(state_dir):
            break
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
