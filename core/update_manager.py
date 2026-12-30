import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .atomic_write import atomic_write_json
from .version import application_version

_lock = threading.Lock()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def state_root() -> Path:
    from .first_run import default_update_state_dir
    return default_update_state_dir()


def _read_json(path: Path, default: dict) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else default
    except (OSError, ValueError):
        return default


def _version_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in str(value).split(".") if part.isdigit())


def update_status() -> dict:
    root = state_root()
    status = _read_json(root / "status.json", {
        "state": "IDLE", "phase": "NORMAL", "action": None, "message": "Оновлення ще не запускалося",
        "updated_at": None, "current_version": None, "available_version": None,
        "update_available": None, "request_id": None, "progress": 0, "log": [],
    })
    status["enabled"] = os.getenv("WEB_UPDATE_ENABLED", "false").lower() == "true"
    status["pending"] = len(list((root / "requests").glob("*.json"))) if (root / "requests").is_dir() else 0
    # status.json describes the last attempt; a later install may have moved on.
    status["current_version"] = application_version()
    if status.get("available_version"):
        status["update_available"] = _version_tuple(status["available_version"]) > _version_tuple(status["current_version"])
        if status["update_available"] and status.get("action") == "update" and status.get("state") == "SUCCEEDED":
            status.update({"state": "FAILED", "progress": 0,
                           "message": "The requested release is not running. Check for updates and try again."})
        if not status["update_available"]:
            # A check from before the last install offered what now runs (or older): there is
            # nothing newer to show until the next check says so.
            status["available_version"] = status["current_version"]
    return status


def pending_request_ids() -> set[str]:
    """Identifiers of update requests still waiting for the host agent.

    A request file is removed by the host agent once it starts processing the
    request, so an identifier that is neither queued nor reported by the
    durable status belongs to a request the host no longer knows about.
    """
    root = state_root()
    requests = root / "requests"
    if not requests.is_dir():
        return set()
    return {path.stem for path in requests.glob("*.json") if path.is_file()}


def consume_recovered_request(state_dir: Path, request_id: str) -> None:
    """Remove a completed recovery's original apply under the host update lock."""
    import re
    if not re.fullmatch(r"[a-f0-9]{32}", request_id):
        raise ValueError("Invalid recovered update request id")
    requests = state_dir / "requests"
    (requests / f"{request_id}.json").unlink(missing_ok=True)
    if hasattr(os, "O_DIRECTORY") and requests.is_dir():
        directory = os.open(requests, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def mark_request_failed(request_id: str, message: str) -> dict:
    """Move the durable update status of a lost request to a terminal state.

    The host agent writes ``status.json`` while it works on a request.  If it
    dies the status stays ``PENDING``/``RUNNING`` forever and every later
    request is refused as "already pending or running" (Issue #174.3).  The
    CORE marks such a request as failed so the failure path is terminal and
    a retry becomes possible.
    """
    root = state_root()
    with _lock:
        status = _read_json(root / "status.json", {})
        if not status:
            status = update_status()
        if request_id and status.get("request_id") and status["request_id"] != request_id:
            return status  # a newer request owns the status
        if str(status.get("state", "")).upper() in {"SUCCEEDED", "FAILED", "ROLLED_BACK"}:
            return status
        failed = {**status,
                  "state": "FAILED",
                  "phase": "RECOVERING",
                  "request_id": request_id or status.get("request_id"),
                  "message": message,
                  "updated_at": utc_now()}
        atomic_write_json(root / "status.json", failed)
        return failed


def request_update(action: str, target_version: str | None = None) -> dict:
    """Queue an agent request. ``target_version`` pins the exact release an approved plan
    coordinates (#512): the agent installs that version, not whatever ``latest`` is now."""
    if os.getenv("WEB_UPDATE_ENABLED", "false").lower() != "true":
        raise RuntimeError("Web updates are disabled on this node")
    if action not in {"check", "update", "restart"}:
        raise ValueError("Unsupported update action")
    if target_version is not None:
        import re
        if action != "update" or not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", str(target_version)):
            raise ValueError("A target version is a release version of an update request")
    root = state_root()
    requests = root / "requests"
    with _lock:
        requests.mkdir(parents=True, exist_ok=True)
        status = update_status()
        if status.get("state") in {"PENDING", "RUNNING"} or status.get("pending", 0):
            raise FileExistsError("An update operation is already pending or running")
        request_id = uuid.uuid4().hex
        payload = {"request_id": request_id, "action": action, "requested_at": utc_now()}
        if target_version is not None:
            payload["target_version"] = str(target_version)
        temporary = requests / f".{request_id}.tmp"
        destination = requests / f"{request_id}.json"
        temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        phase = "RESTARTING" if action == "restart" else "CHECKING"
        pending = {**status, "state": "PENDING", "phase": phase, "action": action,
                   "request_id": request_id, "progress": 1,
                   "message": f"Запит {action} поставлено в чергу", "updated_at": utc_now(), "pending": 1}
        atomic_write_json(root / "status.json", pending)
        # Publish the request only after PENDING is durable; the systemd path unit may react immediately.
        temporary.replace(destination)
        return pending
