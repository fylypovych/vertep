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
from ..node_registry import node_roles, registered_nodes, record_self_test
from ..provider_switch import provider_executor_config, provider_config_revision, _PROVIDER_EXECUTOR_ENV_ALLOWLIST
from ..provider_switch import reconcile_provider_activation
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


@router.post("/api/workers/heartbeat")
def heartbeat(payload: WorkerHeartbeat, request: Request):
    if not _valid_worker_request(payload.node_name, request):
        raise HTTPException(401, "Token is not valid for this worker")
    from core.protocol.task import compatible_protocol
    if not compatible_protocol(payload.protocol_version):
        raise HTTPException(409, "Incompatible worker protocol")
    data = payload.model_dump()
    if data["status"] in {"ONLINE", "FREE"}:
        data["status"] = "READY"
    from ..dispatcher import TASK_REQUIRED_CAPABILITY
    from ..node_registry import (OPTIONAL_MEDIA_CAPABILITIES, UNASSIGNED_NODE_ROLE,
                                 _node_record, registration_capabilities)
    record = _node_record(payload.node_name)
    registered_role = record.get("role")
    detected = sorted({item for item in (data.get("detected_capabilities") or data.get("capabilities") or [])
                       if isinstance(item, str) and item.strip()})
    data["detected_capabilities"] = detected
    allowed_for_node: set[str] | None = None
    system_only = False
    if registered_role == UNASSIGNED_NODE_ROLE:
        allowed_for_node = set(record.get("capabilities") or [])
        from core.workflow.runtime import module_runtime
        mod_runtime = module_runtime()
        if mod_runtime is not None:
            allowed_for_node.update(mod_runtime.modules.node_capabilities(payload.node_name))
        system_only = not bool(allowed_for_node)
    elif registered_role == "core":
        from ..deployment_plan import is_core_system_worker
        from ..first_run import _read
        from ..local_node import local_node_id

        plan = _read("deployment-plan.json")
        if plan.get("schema") == 2 and (_read("hardware.json").get("gpu") or {}).get("vendor") == "none":
            plan = {**plan, "selected_modules": [module for module in plan.get("selected_modules", []) if module != "image"]}
        system_only = payload.node_name == local_node_id() and is_core_system_worker(plan)
    if record and registered_role != UNASSIGNED_NODE_ROLE and record.get("capabilities_managed"):
        allowed_for_node = set(record.get("capabilities") or [])
    if system_only and data["role"] != registered_role:
        raise HTTPException(422, "Node identity does not match the enrollment")
    data["system_only"] = system_only
    if system_only:
        # A registered but unconfigured node cannot acquire dispatch rights by
        # advertising a list of tasks without a capability.
        data["supported_tasks"] = []
        data["capabilities"] = []
        allowed_for_node = set()
    if allowed_for_node is not None:
        data["allowed_capabilities"] = sorted(allowed_for_node)
        declared = set(detected) & allowed_for_node
        if registered_role == UNASSIGNED_NODE_ROLE and declared and not data.get("supported_tasks"):
            cap_tasks: dict[str, set[str]] = {}
            for task_name, cap_name in TASK_REQUIRED_CAPABILITY.items():
                cap_tasks.setdefault(cap_name, set()).add(task_name)
            cap_tasks.setdefault("text_generation", set()).update({"script", "storyboard"})
            data["supported_tasks"] = sorted({task for cap in declared for task in cap_tasks.get(cap, set())})
    else:
        declared = set(data.get("capabilities", [])) & registration_capabilities(data["role"])
    self_test = data.get("self_test") or {}
    data["capabilities"] = sorted(declared)
    evidence = self_test.get("evidence") or {}
    optional_ready = set(evidence.get("media_capabilities") or []) if isinstance(evidence, dict) else set()
    tested = (declared - OPTIONAL_MEDIA_CAPABILITIES) | (declared & optional_ready)
    # The worker's own backend (its executor config / self-test), never CORE's environment.
    tts_backend = str((data.get("executor_config") or {}).get("TTS_PROVIDER") or "").strip().lower()
    if tts_backend in {"none", "disabled", "off"} or (
        isinstance(evidence, dict) and evidence.get("voice_disabled")
    ):
        tested.discard("speech_synthesis")
    gpu = evidence.get("gpu") if isinstance(evidence, dict) else None
    if data["role"] == "core" and isinstance(gpu, dict) and gpu.get("status") == "NOT_READY":
        # Only the GPU functions wait for their image model; the other local roles stay ready.
        from ..node_registry import gpu_only_capabilities
        tested -= gpu_only_capabilities()
    data["tested_capabilities"] = (sorted(tested) if self_test.get("status") == "PASSED"
                                    and self_test.get("role") == data["role"] else [])
    data["runtime_status"] = ("ONLINE" if self_test.get("status") == "PASSED"
                              and self_test.get("role") == data["role"] else "PENDING_SELF_TEST")
    if (os.getenv("REQUIRE_WORKER_SELF_TEST", "false").lower() == "true"
            and data["status"] == "READY" and not data["tested_capabilities"]
            and not (system_only and data["runtime_status"] == "ONLINE")):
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
            data["status"] = "READY"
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
                        and not data.get("current_task") and previous_status in {"OFFLINE", "ERROR"})
    if previous and not recovering_drain and not worker_transition_allowed(previous_status, data["status"]):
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
    if self_test.get("status") in {"PASSED", "FAILED"}:
        registered = next((node for node in registered_nodes() if node["node_id"] == payload.node_name), None)
        if registered and not registered.get("revoked_at"):
            from ..dispatcher import current_tested_capabilities
            attested = current_tested_capabilities(data)
            passed = bool(attested) or (system_only and data["runtime_status"] == "ONLINE")
            runtime_status = "ONLINE" if passed else "OFFLINE"
            if (registered.get("runtime_status") != runtime_status or
                    (previous or {}).get("self_test", {}).get("checked_at") != self_test.get("checked_at")):
                record_self_test(payload.node_name, "passed" if passed else "failed", sorted(attested))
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
                "allowed_capabilities": sorted(allowed_for_node) if allowed_for_node is not None else sorted(declared),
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
               "capabilities", "supported_tasks", "hardware", "version", "role"}
    for key, value in payload.items():
        if key in allowed:
            worker[key] = value
    store.save_worker(worker)
    return {"ok": True, "node_name": node_name}


@router.get("/api/workers")
def workers(role: str | None = None, status: str | None = None, capability: str | None = None):
    _recover_stale_workers()
    now = datetime.now(timezone.utc)
    timeout = int(os.getenv("HEARTBEAT_TIMEOUT", "45"))
    registry = {node["node_id"]: node for node in registered_nodes()}
    result = []
    for worker in store.load_workers(role=role, status=status, capability=capability):
        item = dict(worker)
        try:
            last_seen = datetime.fromisoformat(str(worker["last_seen"]))
        except (KeyError, TypeError, ValueError):
            last_seen = None
        if last_seen is None or (now - last_seen).total_seconds() > timeout:
            item["status"] = "OFFLINE"
        node_id = item.get("node_id") or item.get("node_name")
        item["node_id"] = node_id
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
            from ..dispatcher import current_tested_capabilities
            if not current_tested_capabilities(item) and not (
                item.get("system_only") and item.get("runtime_status") == "ONLINE"
            ):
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
        if role and record.get("role") != role:
            continue
        if status and status != "OFFLINE":
            continue
        if capability and capability not in (record.get("capabilities") or []):
            continue
        definition = node_roles().get(record.get("role", ""), {})
        result.append({
            **record,
            "node_name": node_id,
            "status": "OFFLINE",
            "modules": definition.get("modules", []),
            "services": definition.get("services", []),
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
        role = worker.get("role", "unknown")
        checks = {"status": "OFFLINE" if (now - last_seen).total_seconds() > timeout else worker.get("status", "UNKNOWN"),
                  "role": role, "last_seen": worker["last_seen"],
                  "gpu_name": worker.get("gpu_name"), "vram_mb": worker.get("vram_mb"),
                  "cuda_version": worker.get("cuda_version"), "capabilities": worker.get("capabilities", [])}
        if role == "gpu":
            checks["gpu_available"] = worker.get("gpu_available", False)
            checks["free_vram_mb"] = worker.get("free_vram_mb")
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
