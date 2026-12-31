"""Worker heartbeat, registry-listing and health routes.

Extracted from ``core/app.py``: worker lifecycle status reflection for the Web
UI and the node registry.
"""
import json
import os
from pathlib import Path
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request

from ..first_run import config_root
from ..health_checks import health_status as _health_status
from ..models import ModelProgressReport, WorkerHeartbeat, worker_transition_allowed, utc_now
from ..node_registry import registered_nodes, record_self_test, record_worker_version
from ..provider_switch import provider_executor_config, provider_config_revision, _PROVIDER_EXECUTOR_ENV_ALLOWLIST
from ..provider_switch import reconcile_provider_activation
from ..version import USABLE_SELF_TEST
from ..pull_executor import ingest_model_progress, pending_model_command
from ..rolling_update import assert_not_fenced, reconcile_rollout, rollout_status
from ..security import _valid_worker_request
from ..state import store
from ..system_state import get_system_state
from .job_helpers import _recover_stale_workers

router = APIRouter()

# Fields CORE owns on a worker record; they are not part of the heartbeat
# payload and must survive every heartbeat overwrite.
_MODEL_LIFECYCLE_FIELDS = ("model_command", "model_command_ack",
                           "model_catalog", "model_catalog_at",
                           "cancel_fence_token", "cancelled_operation_id",
                           "cancel_fence_ack", "cancel_fence_ack_at")


def _is_core_local(node_id: str | None) -> bool:
    from ..local_node import is_core_local_node

    return is_core_local_node(node_id)


def _pending_self_test_transition(previous_status: str, data: dict) -> bool:
    """A task-free probe is a liveness signal, not a production BUSY state.

    This is restricted to pending receipts; authenticated administrative
    quarantine/revocation transitions remain unavailable to the Worker itself.
    """
    return (previous_status in {"READY", "BUSY", "DRAINING", "ONLINE", "FREE"}
            and data.get("status") == "SELF_TESTING"
            and (data.get("self_test") or {}).get("status") == "PENDING"
            and not data.get("current_task"))


@router.post("/api/workers/heartbeat")
def heartbeat(payload: WorkerHeartbeat, request: Request):
    if not _valid_worker_request(payload.node_name, request):
        raise HTTPException(401, "Token is not valid for this worker")
    from core.protocol.task import compatible_protocol
    if not compatible_protocol(payload.protocol_version):
        raise HTTPException(409, "Incompatible worker protocol")
    from ..version import worker_incompatibility

    data = payload.model_dump()
    if problem := worker_incompatibility(data):
        raise HTTPException(409, problem)
    if data["status"] in {"ONLINE", "FREE"}:
        data["status"] = "READY"
    from ..dispatcher import current_tested_capabilities, worker_self_test_fresh
    from ..node_registry import _node_record, grant_module_capabilities
    from core.workflow.runtime import module_runtime

    platform = module_runtime()
    placement = platform.modules.placement if platform else None
    # A nonproduction (LAB) node gets no production work on its own.
    if placement is None or placement.node_profile(payload.node_name)["environment"] == "production":
        grant_module_capabilities(
            payload.node_name, set(data.get("detected_capabilities") or []),
            {module for module, nodes in (placement.excluded if placement else {}).items() if payload.node_name in nodes},
            set((data.get("self_test") or {}).get("module_results") or {}))
    record = _node_record(payload.node_name)
    allowed_for_node = set(record.get("capabilities") or []) if record and not record.get("revoked_at") else set()
    detected = set(data.get("detected_capabilities") or [])
    data["detected_capabilities"] = sorted(detected)
    data["allowed_capabilities"] = sorted(allowed_for_node)
    data["is_core_local"] = _is_core_local(payload.node_name)
    data["system_only"] = not bool(allowed_for_node)
    data["capabilities"] = sorted(allowed_for_node & detected & set(data.get("capabilities") or []))
    self_test = data.get("self_test") or {}
    data["tested_capabilities"] = sorted(current_tested_capabilities(data))
    ready = worker_self_test_fresh(data)
    data["runtime_status"] = "ONLINE" if ready else "PENDING_SELF_TEST"
    if not data["capabilities"]:
        data["supported_tasks"] = []
    if data["status"] == "READY" and not ready:
        data["status"] = "ERROR"
    previous = next((worker for worker in store.load_workers()
                     if worker.get("node_name") == payload.node_name), None)
    if previous is None:
        previous = store.workers.get(payload.node_name)
    fence_rollout = rollout_status()
    fenced = dict(previous or {})
    if payload.cancel_fence_ack:
        fenced["cancel_fence_ack"] = payload.cancel_fence_ack
    try:
        assert_not_fenced(fenced, fence_rollout)
    except RuntimeError as error:
        raise HTTPException(409, {
            "message": str(error),
            "rollout_state": fence_rollout.get("state"),
            "rollout_operation_id": fence_rollout.get("operation_id"),
            "cancel_fence_token": fence_rollout.get("cancel_fence_token"),
        }) from error
    desired = (previous or {}).get("desired_state")
    drain_operation_id = (previous or {}).get("drain_operation_id")
    restart_operation_id = (previous or {}).get("restart_operation_id")
    previous_instance_id = (previous or {}).get("runtime_instance_id")
    if (previous_instance_id and data.get("runtime_instance_id")
            and previous_instance_id != data["runtime_instance_id"] and (previous or {}).get("current_task")):
        # A restarted Worker cannot finish the previous process's issued work.
        # Reconcile it before the fresh heartbeat replaces durable ownership.
        _recover_stale_workers(lost_nodes={payload.node_name})
    if desired == "DRAINING" and drain_operation_id and get_system_state()["state"] == "NORMAL":
        desired = None
        drain_operation_id = None
    if desired == "QUARANTINED":
        data["status"] = "QUARANTINED"
        data["desired_state"] = desired
    elif desired == "DRAINING":
        data["desired_state"] = desired
        data["drain_operation_id"] = drain_operation_id
        if data["status"] != "BUSY" and not data.get("current_task"):
            data["status"] = "DRAINING"
    elif desired == "RESTARTING":
        current_instance_id = data.get("runtime_instance_id")
        if (current_instance_id and previous_instance_id
                and current_instance_id != previous_instance_id):
            data["restart_ack"] = {
                "operation_id": restart_operation_id,
                "previous_instance_id": previous_instance_id,
                "runtime_instance_id": current_instance_id,
                "acknowledged_at": utc_now(),
            }
            # The operation id stays on the record: it is the durable link
            # between the acknowledged restart effect and the Fleet operation
            # that requested it (Issue #174.4).
            data["restart_operation_id"] = restart_operation_id
            data["status"] = ("READY" if ready else
                              "SELF_TESTING" if self_test.get("status") == "PENDING" else "ERROR")
        else:
            data["desired_state"] = desired
            data["restart_operation_id"] = restart_operation_id
            data["status"] = "UPDATING"
    elif desired in {"UPDATING", "ROLLBACK", "DISABLED", "REVOKED", "SELF_TESTING"}:
        data["desired_state"] = desired
    if previous and previous.get("self_test_requested_at"):
        checked_at = str((data.get("self_test") or {}).get("checked_at", ""))
        if checked_at > previous["self_test_requested_at"]:
            data["self_test_requested_at"] = None
        else:
            data["self_test_requested_at"] = previous["self_test_requested_at"]
    previous_status = (previous or {}).get("status", "OFFLINE")
    # An authenticated heartbeat from an idle Worker can acknowledge a pending
    # drain even if the last persisted heartbeat marked it offline or unhealthy.
    recovering_drain = (desired == "DRAINING" and data["status"] == "DRAINING"
                        and not data.get("current_task") and previous_status in {"OFFLINE", "ERROR", "SELF_TESTING"})
    if (previous and not recovering_drain and not _pending_self_test_transition(previous_status, data)
            and not worker_transition_allowed(previous_status, data["status"])):
        raise HTTPException(409, f"Illegal worker state transition: {previous_status} -> {data['status']}")
    if previous and previous.get("scheduler_last_claim_at"):
        data["scheduler_last_claim_at"] = previous["scheduler_last_claim_at"]
    for field in _MODEL_LIFECYCLE_FIELDS:
        if previous and previous.get(field) is not None:
            data[field] = previous[field]
    if payload.cancel_fence_ack:
        data["cancel_fence_ack"] = payload.cancel_fence_ack
        data["cancel_fence_ack_at"] = utc_now()
    reported_catalog = payload.model_catalog or {}
    if isinstance(reported_catalog.get("models"), list):
        data["model_catalog"] = [str(name) for name in reported_catalog["models"]]
        data["model_catalog_at"] = utc_now()
    # Issue i.0.0.1.70: the executor-observed provider selection the Worker
    # reports back is the CORE-side proof the switch reached the node that
    # actually runs the task.  Stamp when it was observed so a stale ack can be
    # told apart from a fresh one; an empty mapping means the node observes no
    # override.
    if isinstance(data.get("provider_config"), dict):
        data["provider_config"] = {str(key): str(value)
                                   for key, value in data["provider_config"].items()
                                   if key in _PROVIDER_EXECUTOR_ENV_ALLOWLIST}
        data["provider_config_at"] = utc_now()
    if data.get("desired_state") in {"DISABLED", "REVOKED"}:
        # Cache lifecycle: a disabled or revoked node keeps no model cache.
        for field in ("model_catalog", "model_catalog_at", "model_command"):
            data.pop(field, None)
        data.pop("model_command_ack", None)
    data["last_seen"] = utc_now()
    if self_test.get("status") in {*USABLE_SELF_TEST, "FAILED"}:
        registered = next((node for node in registered_nodes() if node["node_id"] == payload.node_name), None)
        if registered and not registered.get("revoked_at"):
            from ..dispatcher import current_tested_capabilities
            attested = current_tested_capabilities(data)
            passed = worker_self_test_fresh(data)
            runtime_status = "ONLINE" if passed else "OFFLINE"
            if (registered.get("runtime_status") != runtime_status or
                    (previous or {}).get("self_test", {}).get("checked_at") != self_test.get("checked_at")):
                record_self_test(payload.node_name, "passed" if passed else "failed", sorted(attested))
    # Enrollment records the initial release; only an accepted heartbeat can
    # tell CORE which release is running now. This is independent of test
    # freshness and therefore also works for a cold or failed runtime probe.
    if record and record.get("version") != payload.version:
        record_worker_version(payload.node_name, payload.version)
    store.workers[payload.node_name] = data
    store.save_worker(data)
    reconcile_provider_activation(payload.node_name, data)
    from core.workflow.runtime import module_runtime, workflow_runtime
    # Module instances a node reports reach the module registry in both workflow
    # modes; with dynamic workflows the same runtime also takes the node for dispatch.
    workflow = module_runtime()
    if workflow:
        try:
            workflow.register(data)
        except (ValueError, KeyError, TypeError):
            # Preserve legacy heartbeat while withholding an invalid module or
            # untested worker from the workflow dispatcher.
            workflow.dispatcher.unregister_node(payload.node_name)
    if (previous or {}).get("status") in {None, "OFFLINE"}:
        _resume_deferred_module_rollout(payload.node_name)
    rollout = reconcile_rollout(store.workers)
    data = store.workers[payload.node_name]
    store.save_worker(data)
    node_record = next((node for node in rollout.get("nodes", [])
                        if node.get("node_id") == payload.node_name), None)
    active_request = None
    if node_record and node_record.get("phase") in {"SELF_TESTING", "ROLLING_BACK"}:
        active_request = node_record.get("self_test_request")
    return {"accepted": True, "workers": len(store.workers),
            "workflow_execution_enabled": bool(workflow_runtime()),
            "desired_state": data.get("desired_state"),
            "self_test_requested_at": data.get("self_test_requested_at"),
            "self_test_request": active_request,
            "update_target_version": data.get("update_target_version"),
            "rollback_target_version": data.get("rollback_target_version"),
            "restart_operation_id": restart_operation_id,
            # Cancel delivery: cleanup stamps the token into this record, so the
            # worker learns the rollout is cancelled and can fence its own
            # pending host-apply request before the agent processes it.
            "rollout_state": rollout.get("state", "IDLE"),
            "rollout_operation_id": rollout.get("operation_id"),
            "cancel_fence_token": data.get("cancel_fence_token"),
            "model_command": pending_model_command(payload.node_name),
            # Issue i.0.0.1.17: the persisted provider selection travels on the
            # stock heartbeat response so the Worker executor that actually runs
            # text/voice/compute tasks observes the same non-secret config the
            # switch applied in CORE.  Secrets are never included.
            "provider_config": provider_executor_config(),
            "provider_config_revision": provider_config_revision(),
            "configuration": {
                "allowed_capabilities": sorted(allowed_for_node),
                "heartbeat_seconds": 15,
            }}


@router.post("/api/workers/model-progress")
def worker_model_progress(payload: ModelProgressReport, request: Request):
    """Worker-authenticated progress/cancel channel for node-local model work."""
    if not _valid_worker_request(payload.node_name, request):
        raise HTTPException(401, "Token is not valid for this worker")
    result = ingest_model_progress(payload.node_name, {
        "operation_id": payload.operation_id,
        "status": payload.status,
        "phase": payload.phase,
        "progress": payload.progress,
        "error": payload.error,
    })
    if result is None:
        raise HTTPException(404, "Unknown model operation")
    return {"accepted": True, "cancel_requested": result["cancel_requested"],
            "operation": result["operation"]}


@router.put("/api/workers")
def update_workers(payload: dict):
    """Issue #168.2: the immutable API method/path contract for workers.

    PUT accepts a worker update payload; the route is pinned by an executable
    request so the route classification matrix cannot drift.
    """
    if not isinstance(payload, dict):
        raise HTTPException(422, "payload must be an object")
    node_name = payload.get("node_name") or payload.get("node_id")
    if not node_name:
        raise HTTPException(422, "payload must include node_name")
    worker = store.workers.get(node_name)
    if worker is None:
        raise HTTPException(404, "Unknown worker")
    allowed = {"status", "desired_state", "current_job", "current_task", "last_seen",
               "hardware", "version"}
    for key, value in payload.items():
        if key in allowed:
            worker[key] = value
    store.save_worker(worker)
    return {"ok": True, "node_name": node_name}


@router.get("/api/workers")
def workers(status: str | None = None, capability: str | None = None):
    _recover_stale_workers()
    now = datetime.now(timezone.utc)
    timeout = int(os.getenv("HEARTBEAT_TIMEOUT", "45"))
    registry = {node["node_id"]: node for node in registered_nodes()}
    result = []
    for worker in store.load_workers(status=status, capability=capability):
        item = {key: value for key, value in worker.items() if key != "role"}
        try:
            last_seen = datetime.fromisoformat(str(worker["last_seen"]))
        except (KeyError, TypeError, ValueError):
            last_seen = None
        if last_seen is None or (now - last_seen).total_seconds() > timeout:
            item["status"] = "OFFLINE"
        node_id = item.get("node_id") or item.get("node_name")
        item["node_id"] = node_id
        if isinstance(item.get("self_test"), dict):
            item["self_test"] = {key: value for key, value in item["self_test"].items() if key != "role"}
        item["is_core_local"] = _is_core_local(node_id)
        record = registry.get(node_id, {})
        if record.get("revoked_at") or record.get("status") == "REVOKED":
            item["status"] = "REVOKED"
            item["runtime_status"] = "REVOKED"
            item["tested_capabilities"] = []
        item["certificate_serial"] = record.get("certificate_serial")
        item["certificate_expires_at"] = record.get("certificate_expires_at")
        item["credential_generation"] = record.get("credential_generation")
        item["registered_at"] = record.get("registered_at")
        item["revoked_at"] = record.get("revoked_at")
        # Durable self-test outcome is a registry contract, not a heartbeat
        # detail: a node that last reported PENDING_SELF_TEST / OFFLINE must
        # still carry that status in the listing even after its live record
        # goes offline, so dispatch never treats a stale record as ready.
        if record.get("runtime_status") and item.get("status") != "REVOKED":
            item["runtime_status"] = record["runtime_status"]
        else:
            item.setdefault("runtime_status", None)
        item["self_test_capabilities"] = record.get("self_test_capabilities") or []
        item["last_self_test_at"] = record.get("last_self_test_at")
        if record and item.get("status") not in {"REVOKED", "OFFLINE", "BUSY"}:
            from ..dispatcher import worker_self_test_fresh
            if not worker_self_test_fresh(item):
                if ((item.get("self_test") or {}).get("status") == "PENDING"
                        and item.get("status") not in {"QUARANTINED", "REVOKED"}):
                    item["runtime_status"] = "PENDING_SELF_TEST"
                else:
                    item["status"] = "ERROR"
                    item["runtime_status"] = "UNKNOWN"
        item["update_state"] = {
            "desired_state": item.pop("desired_state", None),
            "update_target_version": item.pop("update_target_version", None),
            "rollback_target_version": item.pop("rollback_target_version", None),
            "self_test_requested_at": item.pop("self_test_requested_at", None),
            "restart_operation_id": item.pop("restart_operation_id", None),
            "restart_ack": item.pop("restart_ack", None),
        }
        result.append(item)
    seen = {item.get("node_id") or item.get("node_name") for item in result}
    for node_id, record in registry.items():
        if node_id in seen or record.get("revoked_at"):
            continue
        if status and status != "OFFLINE":
            continue
        if capability and capability not in (record.get("capabilities") or []):
            continue
        result.append({
            **record,
            "node_name": node_id,
            "status": "OFFLINE",
            "is_core_local": _is_core_local(node_id),
            "update_state": {},
        })
    return result


@router.get("/api/workers/health")
def workers_health():
    _recover_stale_workers()
    now = datetime.now(timezone.utc)
    timeout = int(os.getenv("HEARTBEAT_TIMEOUT", "45"))
    result = []
    for worker in store.workers.values():
        last_seen = datetime.fromisoformat(worker["last_seen"])
        checks = {"status": "OFFLINE" if (now - last_seen).total_seconds() > timeout else worker.get("status", "UNKNOWN"),
                  "is_core_local": _is_core_local(worker.get("node_name")), "last_seen": worker["last_seen"],
                  "gpu_name": worker.get("gpu_name"), "vram_mb": worker.get("vram_mb"),
                  "cuda_version": worker.get("cuda_version"), "capabilities": worker.get("capabilities", []),
                  "gpu_available": worker.get("gpu_available", False), "free_vram_mb": worker.get("free_vram_mb"),
                  "module_results": (worker.get("self_test") or {}).get("module_results", {})}
        result.append({"node_id": worker.get("node_id"), "node_name": worker.get("node_name"), "checks": checks})
    return {"status": _health_status({item["node_name"]: tuple(item["checks"].values())[0] for item in result}), "workers": result}


def _resume_deferred_module_rollout(node_name: str) -> None:
    """#512: a node that reconnects continues the module rollouts deferred while it was offline."""
    import threading
    from core.workflow.runtime import module_runtime
    runtime = module_runtime()
    plans = Path(runtime.lifecycle.root) / "plans" if runtime is not None and runtime.lifecycle else None
    if plans is None or not plans.is_dir():
        return

    def resume() -> None:
        try:
            from core.api.nodes import _update_manager
            _update_manager().resume_node(node_name)
        except Exception:  # noqa: BLE001 - a rollout problem never breaks the heartbeat
            import logging
            logging.getLogger("vertep").warning("Deferred module rollout did not resume", exc_info=True)
    threading.Thread(target=resume, daemon=True).start()
