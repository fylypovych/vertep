"""Real System API routes: update, recovery, modules, models, certificates,
operations and test (Issue #110 Phase C).

Extracted verbatim from ``core/app.py``: the same paths, methods and response
codes. The actual logic lives here; ``core/app.py`` only re-registers the
router and delegates its old symbols to these implementations.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import re
import uuid
import base64 as basic64
import binascii
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from ..certificates import list_certificates
from ._internal import _internal_api
from ..deployment_plan import (create_modular_plan, deployment_request_fields,
                               deployment_services, execution_profiles, plan_scope)
from ..first_run import config_root, installation
from ..models import (JobStatus, RollingUpdateRequest, CoordinatorUpdateRequest,
                      StageStatus, utc_now)
from ..node_registry import registered_nodes
from ..operations import audit_entry, record_update_operation
from ..pull_executor import PlacementError, cancel_pull, start_delete, start_pull
from ..rolling_update import (cancel_rollout, is_core_node, promote_rollout,
                              reconcile_rollout, rollback_ready_nodes,
                              rollout_status, start_rollout,
                              update_core_coordinator)
from ..runtime_identity import CORE_RUNTIME_INSTANCE_ID
from ..security import (_authenticate_user, _valid_session,
                        _valid_worker_request)
from ..state import store, task_queue
from ..system_state import (SystemState, dispatch_allowed, get_system_state,
                            set_system_state)
from ..update_manager import mark_request_failed, pending_request_ids, request_update, update_status
from ..version import application_version
from adapters.providers import provider_matrix

router = APIRouter()


def _read_optional_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


@router.get("/api/system/update")
def web_update_status():
    return {**update_status(), "system": get_system_state()}


@router.post("/api/system/recovery/normal")
def recover_normal_operation():
    from .status import system_status as _full_status
    status = _full_status()
    failed = [name for name in ("core", "postgres", "redis") if status.get(name) != "OK"]
    if failed:
        raise HTTPException(409, "Recovery health checks failed: " + ", ".join(failed))
    from ..first_run import default_update_state_dir
    from ..update_lease import local_update_lock
    marker = default_update_state_dir() / "apply-transaction.json"
    try:
        with local_update_lock(default_update_state_dir()):
            unfinished = _unfinished_update(marker)
            if not unfinished:
                # A crash may leave a terminal marker and its queued apply.
                # Consume the old intent before allowing a new operator request.
                try:
                    record = json.loads(marker.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    record = {}
                request_id = str(record.get("request_id") or "") if isinstance(record, dict) else ""
                if len(request_id) == 32 and all(ch in "0123456789abcdef" for ch in request_id):
                    from ..update_manager import consume_recovered_request
                    consume_recovered_request(marker.parent, request_id)
                    if record.get("rollback_failed"):
                        # Recovery may have recorded the failure just before a
                        # power cut, leaving its status and earlier queue stale.
                        mark_request_failed(request_id, "Rollback failed; administrator confirmed runtime")
                        for path in (marker.parent / "requests").glob("*.json"):
                            queued_id = path.stem
                            if len(queued_id) == 32 and all(ch in "0123456789abcdef" for ch in queued_id):
                                consume_recovered_request(marker.parent, queued_id)
                result = set_system_state(SystemState.NORMAL, "Administrator confirmed healthy runtime recovery")
                marker.unlink(missing_ok=True)  # a later agent start must not roll this release back
                return result
            # The rollback restores the database copy: nothing may be accepted before it ends.
            result = set_system_state(SystemState.RECOVERING, "Незавершене оновлення: повертаю попередню версію",
                                      unfinished["request_id"])
    except BlockingIOError as error:
        raise HTTPException(409, "Оновлення або відкат ще триває; дочекайтеся завершення") from error
    try:
        if not pending_request_ids():
            status = update_status()
            if status.get("state") in {"PENDING", "RUNNING"}:  # its agent is gone: the host lock was free
                mark_request_failed(status.get("request_id") or "", "Оновлення перервано")
            request_update("check")  # any request wakes the agent, which rolls back first
    except (RuntimeError, OSError) as error:
        raise HTTPException(503, f"Не вдалося запустити відкат: {error}") from error
    return result


def _unfinished_update(marker: Path) -> dict | None:
    """The interrupted update the agent still has to roll back, if any."""
    try:
        record = json.loads(marker.read_text(encoding="utf-8"))
        finished = record["target_version"] == application_version() or record.get("rollback_failed")
        return None if finished or not record["request_id"] else record
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


@router.get("/api/system/state")
def web_system_state():
    """Issue #168.2: the immutable API method/path contract for system state.

    GET returns the current state; POST sets it.  Both paths are pinned by an
    executable request so the route classification matrix cannot drift.
    """
    return get_system_state()


@router.post("/api/system/state")
def system_state(payload: dict, request: Request):
    """Set the system state (used by the Backup Node to enter EMERGENCY)."""
    reason = payload.get("reason", "manual update")
    target = payload.get("state", "EMERGENCY")
    if target not in {"EMERGENCY", "MAINTENANCE", "RECOVERING", "NORMAL"}:
        raise HTTPException(422, "Unsupported restore state")
    if target != "EMERGENCY":
        key = os.getenv("INTERNAL_API_KEY", "")
        if not key or not secrets.compare_digest(request.headers.get("x-vertep-internal-key", ""), key):
            raise HTTPException(403, "Restore state requires internal authentication")
    if target == "NORMAL":
        from ..health_checks import run_checks, health_status
        if health_status(run_checks("core")) != "HEALTHY":
            raise HTTPException(409, "Post-restore health checks failed")
    return set_system_state(SystemState(target), reason, payload.get("operation_id"))


@router.get("/api/system/installation-manifest")
def installation_manifest():
    """Public installation metadata; schema-2 plan is authoritative."""
    manifest_path = config_root() / "installation-manifest.json"
    try:
        data = (json.loads(manifest_path.read_text(encoding="utf-8"))
                if manifest_path.is_file() else installation())
        plan = _read_optional_json(config_root() / "deployment-plan.json")
        if not isinstance(data, dict):
            raise ValueError("Invalid installation manifest")
    except (OSError, ValueError) as error:
        raise HTTPException(503, "Installation manifest is unreadable") from error
    hidden = {"administrator", "node_role", "role", "additional_roles", "active_roles"}
    public = {key: item for key, item in data.items() if key not in hidden}
    if plan.get("schema") == 2:
        public.update(system_components=plan["system_components"], selected_modules=plan["selected_modules"])
    return public


@router.get("/api/system/modules")
def local_modules_status():
    plan = _read_optional_json(config_root() / "deployment-plan.json")
    definitions = execution_profiles(deployment_services()) or {}
    deployment = _read_optional_json(config_root() / "deployment-status.json")
    request_path = config_root() / "deployment-request.json"
    pending = _read_optional_json(request_path)
    from ..deployment_state import operation_state, stale_failure
    if not pending and stale_failure(deployment):
        deployment = {}
    deployment = operation_state(pending, deployment, request_path)
    active = plan_scope(plan)[1]
    if deployment.get("state") == "APPLYING":
        active = deployment.get("previous_selected_modules", [])
    from ..role_runtime import module_runtime_status
    runtime = {module_id: module_runtime_status(module_id) for module_id in definitions}
    return {
        "system_components": plan.get("system_components", []),
        "active_modules": active,
        "available_modules": [
            {"id": module_id, "label": definition.get("label", module_id),
             "services": [service for service in definition.get("services", [])
                          if service not in {"worker", "update-agent"}],
             "capabilities": definition.get("capabilities", []),
             "modules": definition.get("modules", []),
             "runtime_status": (runtime.get(module_id) or {}).get("runtime_status", "UNKNOWN"),
             "runtime_evidence": (runtime.get(module_id) or {}).get("evidence", {})}
            for module_id, definition in definitions.items()
            if isinstance(definition, dict)
        ],
        "module_status": {module_id: item["runtime_status"] for module_id, item in runtime.items()},
        "deployment": deployment,
        "queued": bool(pending),
        "requested_modules": plan_scope(pending)[1] if pending else None,
    }


def request_core_deployment(selected_modules: list[str], engine_runtimes: list[str] | None = None) -> dict:
    """Queue one native deployment plan; only the host applies it."""
    current = _read_optional_json(config_root() / "deployment-plan.json")
    runtimes = current.get("engine_runtimes", []) if engine_runtimes is None else engine_runtimes
    try:
        plan = create_modular_plan(deployment_services(), "core", application_version(), selected_modules, runtimes)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    path = config_root() / "deployment-request.json"
    pending = _read_optional_json(path)
    if pending:
        if pending.get("plan_sha256") == plan["sha256"]:
            return {"state": "QUEUED", "requested_modules": plan_scope(plan)[1],
                    "engine_runtimes": plan.get("engine_runtimes", []),
                    "message": "Зміни передано системному виконавцю"}
        raise HTTPException(409, "Попередня зміна модулів ще не завершена")
    update = update_status()
    if update.get("state") in {"PENDING", "RUNNING"} or update.get("pending"):
        raise HTTPException(409, "Триває оновлення системи; зміна модулів недоступна")
    if current.get("sha256") == plan["sha256"]:
        # An unchanged plan does not prove CORE still has its application
        # networks. Queue a lightweight host reconciliation (no redeploy).
        module_state = config_root() / "application-modules/state.json"
        if _read_optional_json(module_state).get("modules"):
            marker = module_state.with_name("reconcile-request.json")
            if not marker.parent.is_symlink():
                try:
                    descriptor = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    os.close(descriptor)
                except FileExistsError:
                    pass
        return {"state": "UNCHANGED", "active_modules": plan_scope(plan)[1],
                "engine_runtimes": plan.get("engine_runtimes", []),
                "message": "Вибрані модулі вже активні"}
    setup = installation()
    backend = setup.get("ai_backend", {})
    request_value = {
        **deployment_request_fields(plan), "request_id": uuid.uuid4().hex, "requested_at": utc_now(),
        "engine_runtimes": plan.get("engine_runtimes", []),
        "ai_backend": backend.get("type") or "ollama", "core_url": None,
        "ollama_model": backend.get("model") or os.getenv("OLLAMA_MODEL", "llama3.2"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{request_value['request_id']}.tmp")
    temporary.write_text(json.dumps(request_value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    try:
        # Atomic no-replace publication: simultaneous API replicas cannot overwrite intent.
        os.link(temporary, path)
    except FileExistsError:
        raise HTTPException(409, "Попередня зміна модулів ще не завершена")
    finally:
        temporary.unlink(missing_ok=True)
    return {"state": "QUEUED", "active_modules": plan_scope(current)[1],
            "requested_modules": plan_scope(plan)[1],
            "engine_runtimes": plan.get("engine_runtimes", []),
            "message": "Зміни передано системному виконавцю"}


@router.post("/api/system/modules")
def configure_local_modules(payload: dict):
    requested = payload.get("selected_modules")
    if not isinstance(requested, list) or any(not isinstance(item, str) for item in requested):
        raise HTTPException(422, "selected_modules must be a list of module identifiers")
    return request_core_deployment(requested)


@router.get("/api/system/update/readiness")
def update_readiness():
    persisted_jobs_by_id = {job.job_id: job for job in store.repository.load_jobs()}
    persisted_jobs_by_id.update(store.jobs)
    persisted_jobs = list(persisted_jobs_by_id.values())
    # Only work already running blocks the update: in-flight tasks and busy
    # workers are checked below, CORE's own preparation here. A Job whose task
    # waits in the paused queue, or that waits for an operator, cannot move
    # while dispatch is paused, so waiting for it would never end; it simply
    # continues after the update (AGENTS.md §15).
    from ..runtime import _preparing
    unfinished = [job.job_id for job in persisted_jobs if job.status not in {
        JobStatus.NEW, JobStatus.WAITING_FOR_SYSTEM, JobStatus.READY, JobStatus.PUBLISHED, JobStatus.FAILED,
        JobStatus.PAUSED, JobStatus.CANCELLED}]
    active = [job_id for job_id in unfinished if job_id in _preparing]
    waiting = [job_id for job_id in unfinished if job_id not in _preparing]
    persisted_workers_by_name = {worker["node_name"]: worker for worker in store.load_workers()}
    persisted_workers_by_name.update(store.workers)
    persisted_workers = list(persisted_workers_by_name.values())
    system = get_system_state()
    queue_paused = not dispatch_allowed()
    operation_id = system.get("operation_id") if queue_paused else None
    acknowledged = []
    unacknowledged = []
    known = {worker.get("node_id") or worker.get("node_name"): worker
             for worker in persisted_workers}
    registered = [node for node in registered_nodes() if not node.get("revoked_at")]
    required_nodes = {node.get("node_id") for node in registered if node.get("node_id")}
    if not required_nodes:
        required_nodes.update(known)
    from .photo_posts import _posts
    busy = sorted(_posts().live_claim_workers(datetime.now(timezone.utc)) | {
        node_id for node_id in required_nodes if known.get(node_id)
        and (known[node_id].get("status") == "BUSY" or known[node_id].get("current_task"))
    })
    if queue_paused:
        for node_id in sorted(required_nodes):
            worker = known.get(node_id)
            if worker is None:
                unacknowledged.append(node_id)
                continue
            worker_drain_op = worker.get("drain_operation_id")
            operation_matches = (
                not operation_id
                or worker_drain_op is None
                or worker_drain_op == operation_id
            )
            drained = (
                worker.get("status") == "DRAINING"
                and not worker.get("current_task")
                and operation_matches
            )
            (acknowledged if drained else unacknowledged).append(node_id)
    ready = (not active and not busy and task_queue.inflight_depth() == 0
             and not unacknowledged and queue_paused)
    return {"ready": ready,
            "active_jobs": active, "waiting_jobs": waiting, "busy_workers": busy,
            "queue_paused": queue_paused, "inflight": task_queue.inflight_depth(),
            "drain_operation_id": operation_id, "acknowledged_workers": acknowledged,
            "unacknowledged_workers": unacknowledged}


@router.get("/api/system/post-setup")
def post_setup_status():
    from ..post_setup import post_setup_state
    return post_setup_state()


@router.post("/api/system/post-setup/backup-key")
async def post_setup_backup_key(request: Request):
    from fastapi.responses import PlainTextResponse
    from ..first_run import is_configured
    from ..post_setup import _key_acknowledged, read_backup_key
    from ..security import _authenticate_user

    identity = getattr(getattr(request, "state", None), "vertep_identity", None)
    if is_configured() and (not identity or identity[1] != "admin"):
        raise HTTPException(403, "Administrator role required")
    actor = identity[0] if identity else "setup"
    if _key_acknowledged():
        try:
            payload = await request.json()
        except ValueError:
            payload = {}
        password = payload.get("password") if isinstance(payload, dict) else None
        if not identity or not isinstance(password, str) or _authenticate_user(identity[0], password) != "admin":
            _security_audit("backup_key_export_denied", actor)
            raise HTTPException(403, "Password confirmation failed")
    key = read_backup_key()
    if key is None:
        raise HTTPException(404, "Backup key is not available on this node")
    _security_audit("backup_key_exported", actor)
    try:
        from ..alert_store import get_alert_store
        get_alert_store().record({"severity": "warning", "type": "BACKUP_KEY_EXPORTED",
                                  "message": f"Ключ шифрування резервних копій завантажив {actor}",
                                  "details": {"actor": actor, "at": datetime.now(timezone.utc).isoformat()}})
    except Exception:  # noqa: BLE001 - the audit line above is the durable record
        pass
    return PlainTextResponse(key, headers={"Cache-Control": "no-store"})


@router.post("/api/system/backups/encryption-key")
async def backup_encryption_key(request: Request):
    """The backup encryption key again, for the administrator only (owner decision 20.11.2026).

    Before this the key could be saved only once, in the post-setup dialog; an installation
    that missed it could not restore its encrypted backups anywhere else. The administrator
    confirms the password; every export is audited and raises an alert.
    """
    from fastapi.responses import PlainTextResponse
    from ..post_setup import read_backup_key
    from ..security import _authenticate_user
    identity = getattr(request.state, "vertep_identity", None)
    if not identity or identity[1] != "admin":
        raise HTTPException(403, "Administrator role required")
    try:
        payload = await request.json()
    except ValueError:
        payload = {}
    password = payload.get("password") if isinstance(payload, dict) else None
    if not isinstance(password, str) or _authenticate_user(identity[0], password) != "admin":
        _security_audit("backup_key_export_denied", identity[0])
        raise HTTPException(403, "Password confirmation failed")
    key = read_backup_key()
    if key is None:
        raise HTTPException(404, "Backup key is not available on this node")
    _security_audit("backup_key_exported", identity[0])
    try:
        from ..alert_store import get_alert_store
        get_alert_store().record({"severity": "warning", "type": "BACKUP_KEY_EXPORTED",
                                  "message": f"Ключ шифрування резервних копій завантажив {identity[0]}",
                                  "details": {"actor": identity[0], "at": datetime.now(timezone.utc).isoformat()}})
    except Exception:  # noqa: BLE001 - the audit line above is the durable record
        pass
    return PlainTextResponse(key, headers={"Cache-Control": "no-store",
                                           "Content-Disposition": 'attachment; filename="vertep-backup-key.txt"'})


def _security_audit(event: str, actor: str) -> None:
    """Structured journal line (category SECURITY) that /api/logs shows; never the key itself."""
    from ..logging_config import secret_redact
    record = {"timestamp": datetime.now(timezone.utc).isoformat(), "level": "WARNING", "logger": "core",
              "message": f"SECURITY {event}", "category": "SECURITY", "actor": secret_redact(str(actor))}
    root = Path(os.getenv("LOG_ROOT", "logs"))
    try:
        root.mkdir(parents=True, exist_ok=True)
        with open(root / "security.jsonl", "a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


@router.post("/api/system/post-setup/backup-key/saved")
def post_setup_backup_key_saved():
    from ..post_setup import acknowledge_backup_key
    return acknowledge_backup_key()


@router.post("/api/system/update/drain")
def update_drain():
    """Ask every known worker to drain; progress is read from the readiness route."""
    workers = {worker["node_name"]: worker for worker in store.load_workers()}
    workers.update(store.workers)
    operation_id = get_system_state().get("operation_id")
    for worker in workers.values():
        previous_op = worker.get("drain_operation_id")
        if (worker.get("status") == "DRAINING"
                and operation_id and previous_op and previous_op != operation_id):
            worker["status"] = "READY"
        worker.update({"desired_state": "DRAINING", "drain_operation_id": operation_id})
        store.save_worker(worker)
    return {"draining": sorted(workers), "drain_operation_id": operation_id}


@router.post("/api/system/update/check")
def web_update_check():
    try:
        return request_update("check")
    except (RuntimeError, FileExistsError) as error:
        raise HTTPException(409, str(error)) from error
    except OSError as error:
        raise HTTPException(503, f"Update agent state directory is unavailable: {error}") from error


@router.post("/api/system/update/run")
def web_update_run():
    try:
        queued = request_update("update")
        record_update_operation(queued, requested_by="web-ui")
        return queued
    except (RuntimeError, FileExistsError) as error:
        raise HTTPException(409, str(error)) from error
    except OSError as error:
        raise HTTPException(503, f"Update agent state directory is unavailable: {error}") from error


@router.post("/api/system/update/restart")
def web_server_restart():
    try:
        queued = request_update("restart")
        record_update_operation(queued, requested_by="web-ui")
        return queued
    except (RuntimeError, FileExistsError) as error:
        raise HTTPException(409, str(error)) from error
    except OSError as error:
        raise HTTPException(503, f"Update agent state directory is unavailable: {error}") from error


@router.get("/api/system/update/rolling")
def rolling_update_status():
    return rollout_status()


@router.post("/api/system/update/rolling/cancel")
def cancel_rolling_update():
    return cancel_rollout()


@router.post("/api/system/update/rolling/rollback")
def rollback_canary():
    result = rollback_ready_nodes(store.workers)
    reconcile_rollout(store.workers)
    return result


@router.post("/api/system/update/rolling/promote")
def promote_canary():
    try:
        return promote_rollout()
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/api/system/update/rolling")
def begin_rolling_update(payload: RollingUpdateRequest):
    registered = {node["node_id"] for node in registered_nodes() if not node.get("revoked_at")}
    unknown = sorted(node for node in set(payload.node_ids) - registered
                     if not is_core_node(node))
    if unknown:
        raise HTTPException(422, f"Unknown or revoked nodes: {', '.join(unknown)}")
    try:
        rollout = start_rollout(payload.target_version, payload.node_ids, payload.order,
                                payload.update_timeout_seconds, payload.canary)
        reconcile_rollout(store.workers)
        return rollout
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/api/system/update/rolling/coordinator")
def rolling_update_coordinator(payload: CoordinatorUpdateRequest):
    try:
        return update_core_coordinator(payload.node_id, payload.updates)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from error


@router.get("/api/node/status/{node_name}")
def node_system_status(node_name: str, request: Request):
    if not _valid_worker_request(node_name, request):
        raise HTTPException(401, "Token is not valid for this worker")
    from .status import system_status as _full_status
    return _full_status()


@router.post("/api/system/restart")
async def system_restart(payload: dict | None = None):
    """Restart CORE services or a specific worker node.

    Telegram and Web UI both call this endpoint — no duplicated logic.
    """
    import asyncio
    import re as _re
    import subprocess
    import uuid
    from ..operations import audit_entry, record_update_operation
    body = payload or {}
    target = str(body.get("target", "core"))
    if target == "core":
        previous_instance_id = CORE_RUNTIME_INSTANCE_ID
        try:
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None,
                lambda: subprocess.run(["systemctl", "restart", "vertep-core.service"],
                                       capture_output=True, timeout=30),
            )
            if result.returncode != 0:
                stderr = result.stderr.decode(errors="replace").strip() if result.stderr else "no stderr"
                raise HTTPException(500, f"systemctl restart failed (exit {result.returncode}): {stderr}")
            set_system_state(SystemState.NORMAL, "CORE restart requested via Telegram", None)
            return {"target": "core", "status": "restart_requested",
                    "previous_runtime_instance_id": previous_instance_id,
                    "message": "vertep-core.service restart initiated"}
        except FileNotFoundError:
            raise HTTPException(503, "systemctl is unavailable; CORE restart was not initiated")
        except subprocess.TimeoutExpired:
            raise HTTPException(504, "CORE restart timed out")
        except HTTPException:
            raise
        except Exception as error:
            raise HTTPException(500, f"CORE restart failed: {error}") from error
    node_id = str(body.get("node_id", "")).strip()
    if not node_id or not _re.fullmatch(r"[a-z0-9-]+", node_id):
        raise HTTPException(422, "node_id is required for worker restart")
    worker = store.workers.get(node_id)
    if not worker:
        raise HTTPException(404, f"Worker {node_id} is not registered or offline")
    worker["desired_state"] = "RESTARTING"
    worker["status"] = "UPDATING"
    worker["restart_operation_id"] = uuid.uuid4().hex
    worker["restart_previous_instance_id"] = worker.get("runtime_instance_id")
    worker["state_reason"] = "restart via Telegram API"
    worker["state_changed_at"] = utc_now()
    store.save_worker(worker)
    audit_entry(worker["desired_state"], "restart", f"node={node_id}", f"telegram:{body.get('requested_by', 'telegram')}")
    return {"target": "node", "node_id": node_id, "status": "restart_requested",
            "restart_operation_id": worker["restart_operation_id"],
            "message": f"Worker {node_id} marked for restart"}


# ---------------------------------------------------------------------------
# System models (Ollama) routes
# ---------------------------------------------------------------------------


@router.get("/api/system/models")
async def system_models():
    """Local Ollama model list plus the per-node placement/readiness view.

    ``local_status`` tells an empty list apart from a list that could not be read
    (#461): ``ok`` (the list, possibly empty), ``not_configured`` (no local Ollama on
    CORE, e.g. an external Text Node serves the models) or ``unavailable`` with a
    sanitized ``local_error``. Per-node placement stays available in every case.
    """
    from ..pull_executor import model_placement

    result: dict = {"models": [], "local_status": "ok", "local_error": None}
    if not os.getenv("OLLAMA_URL", "").strip():
        result["local_status"] = "not_configured"
    else:
        try:
            local = await _internal_api("GET", "OLLAMA_URL", "/api/tags")
            models = local.get("models") if isinstance(local, dict) else None
            if not isinstance(models, list):
                raise ValueError("unreadable model list")
            result["models"] = [item for item in models if isinstance(item, dict) and item.get("name")]
        except HTTPException as error:
            result.update(local_status="unavailable", local_error=str(error.detail))
        except (ValueError, TypeError, AttributeError):
            result.update(local_status="unavailable", local_error="Ollama повернула некоректний список моделей")
        if result["local_status"] == "unavailable" and not _local_ollama_selected():
            # CORE without a Text module or Ollama backend has no local Ollama to fail:
            # its models live on Text nodes (placement below), not an error here.
            result.update(local_status="not_selected", local_error=None)
    result["nodes"] = model_placement()
    from ..provider_switch import provider_executor_config
    # The model text tasks use: the administrator's choice or the First Run Wizard model.
    result["active"] = provider_executor_config().get("OLLAMA_MODEL") or os.getenv("OLLAMA_MODEL") or None
    return result


@router.post("/api/system/models/active")
async def select_system_model(request: Request):
    """Make an installed Ollama model the one text tasks use; persisted and delivered to Workers."""
    name = str((await request.json()).get("name", ""))
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._:/+-]{0,127}", name):
        raise HTTPException(422, "Invalid model name")
    from ..provider_switch import set_executor_override
    await asyncio.to_thread(set_executor_override, "OLLAMA_MODEL", name, _actor_from_request(request)[0], "llm")
    return {"active": name}


def _local_ollama_selected() -> bool:
    """The same selection Health uses: a local Text module or the Ollama backend."""
    try:
        from ..health_checks import effective_health_component, health_selection
        _modules, required = health_selection(effective_health_component())
        return "ollama" in required
    except (ValueError, OSError):
        return True  # unknown selection: report the failure instead of hiding it


@router.get("/api/system/models/comfyui-checkpoint")
def comfyui_checkpoint_status():
    from ..comfyui_checkpoint import checkpoint_dir, installed_checkpoints, selected_checkpoint

    directory = checkpoint_dir()
    models = installed_checkpoints(directory) if directory else []
    selected = selected_checkpoint()
    return {"available": directory is not None, "filename": selected,
            "installed": selected in models, "models": models}


@router.post("/api/system/models/comfyui-checkpoint/select")
async def select_comfyui_checkpoint(request: Request):
    from ..comfyui_checkpoint import checkpoint_dir, installed_checkpoints, select_checkpoint

    name = str((await request.json()).get("name") or "")
    directory = checkpoint_dir()
    if directory is None:
        raise HTTPException(409, "Local ComfyUI checkpoint storage is unavailable")
    if name not in installed_checkpoints(directory):
        raise HTTPException(404, "Checkpoint is not installed")
    actor, _role = _actor_from_request(request)
    await asyncio.to_thread(select_checkpoint, name, actor)
    return {"filename": name, "installed": True}


@router.post("/api/system/models/comfyui-checkpoint")
async def upload_comfyui_checkpoint(request: Request, upload_id: str, offset: int, total: int,
                                    name: str | None = None):
    from ..comfyui_checkpoint import CHUNK_BYTES, checkpoint_target, select_checkpoint, upload_chunk

    if not dispatch_allowed():
        raise HTTPException(409, "System is not ready for checkpoint installation")
    if name is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.safetensors", name):
        raise HTTPException(422, "Invalid checkpoint file name")
    target = checkpoint_target(name)
    if target is None:
        raise HTTPException(409, "Local ComfyUI checkpoint storage is unavailable")
    if not re.fullmatch(r"[a-f0-9]{32}", upload_id) or not 0 <= offset < total:
        raise HTTPException(422, "Invalid checkpoint upload")
    chunk = bytearray()
    async for data in request.stream():
        if len(chunk) + len(data) > CHUNK_BYTES:
            raise HTTPException(413, "Checkpoint upload chunk is too large")
        chunk.extend(data)
    if not chunk or offset + len(chunk) > total:
        raise HTTPException(422, "Invalid checkpoint upload size")
    try:
        result = await asyncio.to_thread(upload_chunk, target, upload_id, offset, total, bytes(chunk))
        if result["installed"]:
            await asyncio.to_thread(select_checkpoint, target.name, _actor_from_request(request)[0])  # a new upload becomes active
        return result
    except FileExistsError as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, "Invalid or incomplete safetensors checkpoint") from error
    except OSError as error:
        raise HTTPException(503, "Checkpoint storage is unavailable") from error


@router.get("/api/system/models/catalog")
async def system_model_catalog():
    """Ollama library tags available for download; distinct from installed models (#454)."""
    from ..model_catalog import load_catalog
    try:
        return load_catalog()
    except (OSError, ValueError) as error:
        raise HTTPException(503, "Model catalog is unavailable") from error


@router.get("/api/system/models/nodes")
async def system_model_nodes():
    """Per-node model catalog placement, readiness and cache freshness."""
    from ..pull_executor import model_placement
    return {"nodes": model_placement()}


def _actor_from_request(request: Request) -> tuple[str, str]:
    """Return (actor, role) for the authenticated request, or ('unknown', '')."""
    identity = _valid_session(request.cookies.get("vertep_session", ""))
    if identity:
        return identity
    header = request.headers.get("authorization", "")
    try:
        scheme, encoded = header.split(" ", 1)
        user, supplied = basic64.b64decode(encoded).decode().split(":", 1)
        role = _authenticate_user(user, supplied) if scheme.lower() == "basic" else None
        if role:
            return user, role
    except (ValueError, UnicodeError, binascii.Error):
        pass
    return "unknown", ""


@router.post("/api/system/models/pull")
async def pull_system_model(request: Request):
    """Start an async model pull and return the durable operation record.

    The actual Ollama pull runs either locally (background thread) or on a
    placed Text node (heartbeat command channel); poll
    ``GET /api/operations/{operation_id}`` for progress.  Idempotent: a second
    request for the same ``(node, model)`` returns the existing operation.
    """
    payload = await request.json()
    name = str(payload.get("name", ""))
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._:/+-]{0,127}", name):
        raise HTTPException(422, "Invalid model name")
    node = str(payload.get("node") or "").strip() or None
    from ..pull_executor import PlacementError, start_pull
    actor, _role = _actor_from_request(request)
    try:
        return start_pull(name, requested_by=actor, node_name=node)
    except PlacementError as error:
        raise HTTPException(error.status_code, error.message) from error


@router.post("/api/system/models/pull/{operation_id}/cancel")
async def cancel_pull_model(operation_id: str):
    from ..pull_executor import cancel_pull
    operation = cancel_pull(operation_id, reason="cancelled via API")
    if operation is None:
        raise HTTPException(404, "Operation not found or already terminal")
    return operation


@router.delete("/api/system/models/{name:path}")
async def delete_system_model(name: str, request: Request, node: str | None = None):
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._:/+-]{0,127}", name):
        raise HTTPException(422, "Invalid model name")
    if node:
        from ..pull_executor import PlacementError, start_delete
        actor, _role = _actor_from_request(request)
        try:
            return start_delete(name, requested_by=actor, node_name=node)
        except PlacementError as error:
            raise HTTPException(error.status_code, error.message) from error
    try:
        return await _internal_api("DELETE", "OLLAMA_URL", "/api/delete", {"name": name},
                                   empty_success={"status": "deleted"})
    except HTTPException as exc:
        if exc.status_code == 502 and "HTTP 404" in str(exc.detail):
            raise HTTPException(status_code=404, detail=f"Model '{name}' not found") from exc
        raise


# ---------------------------------------------------------------------------
# System test route
# ---------------------------------------------------------------------------


_HASH_CHUNK_BYTES = 1024 * 1024


def _storage_probe(storage_root: Path) -> None:
    """Prove the storage executes a durable write: create, fsync and delete a probe file."""
    storage_root.mkdir(parents=True, exist_ok=True)
    probe = storage_root / f".self-test-{uuid.uuid4().hex}.tmp"
    with probe.open("wb") as handle:
        handle.write(b"vertep-storage-self-test")
        handle.flush()
        os.fsync(handle.fileno())
    probe.unlink()


def _stream_digest(path: Path) -> tuple[str, int]:
    """SHA256 and size of a file read in chunks, never the whole file in memory."""
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _verified_task_artifacts(store, recent_jobs: list) -> list[dict]:
    """Artifacts of recent jobs whose bytes still match their recorded identity.

    Runs in a worker thread (i.0.0.4.77). An artifact counts only when it stays
    inside its job directory, belongs to a task and has the recorded size and
    SHA256; a missing, outside-path or corrupt file is simply not verified.
    """
    verified = []
    for job in recent_jobs:
        base = (store.root / job.job_id).resolve()
        for artifact in job.artifacts:
            path = (base / artifact.path).resolve()
            if not path.is_relative_to(base) or not path.is_file() or not artifact.task_id:
                continue
            try:
                sha256, size = _stream_digest(path)
            except OSError:
                continue
            if size == artifact.size and sha256 == artifact.sha256:
                verified.append({"job_id": job.job_id, "task_id": artifact.task_id,
                                 "sha256": artifact.sha256, "bytes": size, "kind": artifact.kind})
    recent = {job.job_id: job for job in recent_jobs}
    for completed in store.repository.completed_tasks():
        job = recent.get(completed["job_id"])
        if completed.get("task_type") != "script" or not job or not job.script:
            continue
        path = store.root / job.job_id / "script.json"
        if path.is_file() and json.loads(path.read_text(encoding="utf-8")) == job.script:
            sha256, size = _stream_digest(path)
            verified.append({"job_id": job.job_id, "task_id": completed["task_id"],
                             "sha256": sha256, "bytes": size, "kind": "script"})
    return verified


@router.post("/api/system/test")
async def system_test(payload: dict | None = None):
    """Run system self-test (Quick or Full).

    Quick test covers CORE API, PostgreSQL, Redis, Dispatcher, storage.
    Full test additionally verifies Worker and selected module evidence, Backup, Monitoring,
    provider matrix, certificates, storage, task results.
    """
    body = payload or {}
    scope = str(body.get("scope", "quick")).lower()
    if scope not in {"quick", "full"}:
        raise HTTPException(422, "scope must be 'quick' or 'full'")
    from ..deployment_plan import deployed_node_kind
    from ..health_checks import health_status, run_checks
    checks = await asyncio.to_thread(run_checks, component=deployed_node_kind(config_root()) or "core")
    result = {"scope": scope, "result": health_status(checks), "checks": checks}
    if scope == "full":
        try:
            nodes = await asyncio.to_thread(registered_nodes)
            result["nodes"] = [{"node_id": n.get("node_id"), "status": n.get("status")} for n in nodes]
        except Exception as error:
            result["nodes_error"] = str(error)

        # Enhanced full self-test checks
        try:
            from adapters.providers import provider_matrix
            result["provider_matrix"] = provider_matrix()
            from ..dispatcher import current_tested_capabilities
            from .workers import workers as measured_workers
            result["runtime_probes"] = [{"node_id": worker.get("node_name"),
                "checked_at": worker["self_test"]["checked_at"], "evidence": worker["self_test"].get("evidence", {}),
                "modules": worker["self_test"].get("module_results", {})}
                for worker in measured_workers() if worker.get("status") in {"READY", "FREE", "BUSY"}
                and current_tested_capabilities(worker)
                and ((worker.get("self_test") or {}).get("module_results") or (worker.get("self_test") or {}).get("evidence"))]
        except Exception as error:
            result["provider_matrix_error"] = str(error)

        try:
            from ..certificates import list_certificates
            certs = await asyncio.to_thread(list_certificates)
            result["certificates"] = {
                "total": len(certs),
                "expiring_soon": sum(1 for c in certs if c.get("expires_in_days", 999) < 30),
                "expired": sum(1 for c in certs if c.get("expires_in_days", 999) < 0)
            }
            from ..certificates import certificate_execution_probes
            result["certificates"]["execution_probes"] = await asyncio.to_thread(certificate_execution_probes)
        except Exception as error:
            result["certificates_error"] = str(error)

        try:
            from ..first_run import default_storage_root
            storage_root = default_storage_root()
            # audit-1511 В3: the write/fsync/delete probe runs off the event loop.
            await asyncio.to_thread(_storage_probe, storage_root)
            result["storage"] = {
                "writable": True,
                "execution_probe": "write-fsync-delete",
                "path": str(storage_root)
            }
        except Exception as error:
            result["storage_error"] = str(error)

        try:
            from core.queue import TaskQueue
            task_queue = TaskQueue()
            from core.state import store
            recent_jobs = list(store.jobs.values())[-50:] if store.jobs else []
            task_stats = {"completed": 0, "failed": 0, "pending": 0}
            for job in recent_jobs:
                scenes = job.scenes if hasattr(job, "scenes") else []
                for scene in scenes:
                    status = scene.status.value if scene.status else ""
                    if status == StageStatus.READY.value:
                        task_stats["completed"] += 1
                    elif status == StageStatus.FAILED.value:
                        task_stats["failed"] += 1
                    elif status in {StageStatus.PENDING.value, StageStatus.RUNNING.value,
                                    StageStatus.PAUSED.value}:
                        task_stats["pending"] += 1
            # i.0.0.4.77: reading and hashing artifacts never blocks the event loop.
            verified = await asyncio.to_thread(_verified_task_artifacts, store, recent_jobs)
            task_stats["completed"] = max(task_stats["completed"], len({item["task_id"] for item in verified}))
            result["task_results"] = {**task_stats, "verified_artifacts": verified}
        except Exception as error:
            result["task_results_error"] = str(error)

        # Align final result with actual provider/certificate/storage/task failures:
        # inventory zeros (0 providers/certs), errors, unwritable storage,
        # and task result failures all downgrade the result to UNHEALTHY.
        full_failures = []
        if "provider_matrix_error" in result:
            full_failures.append("provider_matrix")
        elif isinstance(result.get("provider_matrix"), dict):
            pm = result["provider_matrix"]
            if isinstance(pm, dict) and len(pm) == 0:
                full_failures.append("provider_matrix(empty)")
            else:
                probe_modules = {module_id for probe in result.get("runtime_probes", [])
                                 for module_id, check in probe["modules"].items()
                                 if isinstance(check, dict) and check.get("status") == "PASSED"}
                provider_modules = {
                    "tts": {"audio"}, "stt": {"audio"}, "llm": {"text"},
                    "compute": {"image"}, "image": {"image"}, "video": {"image"},
                    "lipsync": {"image"}, "publisher": {"publisher"},
                }
                unavailable = [name for name, provider in pm.items()
                               if isinstance(provider, dict) and provider.get("configured") is False
                               and not (provider_modules.get(name, set()) & probe_modules)]
                if unavailable:
                    full_failures.append("providers(unavailable: " + ", ".join(unavailable) + ")")
        if not result.get("runtime_probes"):
            full_failures.append("runtime_probes(no_execution_evidence)")
        if "certificates_error" in result:
            full_failures.append("certificates")
        elif isinstance(result.get("certificates"), dict):
            certs = result["certificates"]
            if isinstance(certs, dict) and (certs.get("total", 0) == 0):
                full_failures.append("certificates(zero)")
            elif isinstance(certs, dict) and certs.get("expired", 0) > 0:
                full_failures.append(f"certificates({certs['expired']} expired)")
            probes = certs.get("execution_probes") or []
            if not probes or any(not probe.get("signature_verified") for probe in probes):
                full_failures.append("certificates(signature_not_verified)")
        if "storage_error" in result:
            full_failures.append("storage")
        elif isinstance(result.get("storage"), dict) and not result["storage"].get("writable", False):
            full_failures.append("storage(unwritable)")
        if "task_results_error" in result:
            full_failures.append("task_results")
        elif isinstance(result.get("task_results"), dict):
            ts = result["task_results"]
            if isinstance(ts, dict) and ts.get("failed", 0) > 0:
                full_failures.append(f"task_results({ts['failed']} failed)")
            if not ts.get("verified_artifacts"):
                full_failures.append("task_results(no_verified_artifacts)")
        if full_failures:
            result["result"] = "UNHEALTHY"
            result["full_test_failures"] = full_failures

    return result

