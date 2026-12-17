"""Workflow execution API; Worker messages retain per-node authentication."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from core.security import _valid_worker_request
from core.state import store
from core.workflow.access import can_access
from core.workflow.runtime import workflow_runtime

router = APIRouter()


def runtime():
    instance = workflow_runtime()
    if instance is None:
        raise HTTPException(409, "Workflow templates are not configured")
    return instance


class WorkerMessage(BaseModel):
    node_name: str
    protocol_version: str = "1.0.0"
    task_id: str = ""
    lease_id: str = ""
    result: list | dict | str | None = None
    error: str | None = None
    progress_percent: float | None = Field(default=None, ge=0, le=100)


def authenticated_workflow_worker(payload, request):
    from core.protocol.task import compatible_protocol
    if not _valid_worker_request(payload.node_name, request):
        raise HTTPException(401, "Token is not valid for this worker")
    if not compatible_protocol(payload.protocol_version):
        raise HTTPException(409, "Incompatible workflow protocol")
    worker = store.workers.get(payload.node_name)
    if worker is None or worker.get("desired_state") == "REVOKED":
        raise HTTPException(409, "Worker registration required")
    return worker


def worker_transport(instance, worker, *, existing=False):
    node_name = worker["node_name"]
    if existing and node_name in instance.transports:
        return instance.transports[node_name]
    try:
        transport = instance.register(worker)
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(409, str(exc)) from exc
    if transport is None:
        raise HTTPException(409, "Worker cannot execute workflows")
    return transport


def release_worker_slot(worker, task_id):
    if worker.get("current_task") == task_id:
        worker.update(status="READY", current_task=None, current_job=None)
        store.save_worker(worker)


@router.post("/api/tasks/claim/workflow")
def claim_workflow(payload: WorkerMessage, request: Request):
    from core.system_state import dispatch_allowed
    worker = authenticated_workflow_worker(payload, request)
    if worker.get("system_only"):
        return {"task": None}
    instance = runtime()
    transport = worker_transport(instance, worker)
    if not dispatch_allowed() or (worker.get("current_task") and not transport.active):
        return {"task": None}
    instance.tick()
    # The delivery callback persists under the engine lock. Acquire it
    # before the transport lock, just as task dispatch/result collection do.
    with instance._lock, instance.engine._lock:
        active = transport.active
        if (active and active["request"].payload.get("private_character_text") is True
                and worker.get("private_character_text") is not True):
            instance.dispatcher.revoke_task(active["lease"]["task_id"])
        try:
            task = transport.poll(before_delivery=instance.engine.mark_delivered)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    if task is not None:
        worker.update(status="BUSY", current_task=task["task_id"], current_job=task["job_id"])
        store.save_worker(worker)
    return {"task": task}


@router.post("/api/tasks/renew/workflow")
def renew_workflow(payload: WorkerMessage, request: Request):
    worker = authenticated_workflow_worker(payload, request)
    instance = runtime()
    if instance.engine.has_recovery_lease(payload.task_id, payload.node_name, payload.lease_id):
        return {"renewed": True, "cancelled": False}
    transport = worker_transport(instance, worker, existing=True)
    valid = instance.dispatcher.renew_lease(payload.task_id, payload.node_name, payload.lease_id)
    if valid and payload.progress_percent is not None:
        instance.engine.record_progress(payload.task_id, payload.node_name, payload.lease_id, payload.progress_percent)
    return {"renewed": valid, "cancelled": not valid or bool(transport.active and transport.active["cancelled"])}


@router.post("/api/tasks/result/workflow")
def result_workflow(payload: WorkerMessage, request: Request):
    worker = authenticated_workflow_worker(payload, request)
    instance = runtime()
    with instance._lock, instance.engine._lock:
        accepted = instance.engine.finish_recovered_attempt(
            payload.task_id, payload.node_name, payload.lease_id, payload.result, payload.error is not None)
        if accepted:
            release_worker_slot(worker, payload.task_id)
            instance.tick()
            return {"accepted": True}
        transport = worker_transport(instance, worker, existing=True)
        active = transport.active
        if not active or active["lease"]["task_id"] != payload.task_id:
            raise HTTPException(409, "Stale workflow result")
        valid = instance.dispatcher.owns_lease(payload.task_id, payload.node_name, payload.lease_id)
        if active["request"].payload.get("private_character_text") is True:
            job = active["request"].payload["workflow_job_id"]
            if active["lease"]["lease_id"] != payload.lease_id:
                raise HTTPException(409, "Stale workflow lease")
            accepted = valid and instance.private_text.finish(
                job, node=payload.node_name, task=payload.task_id, lease=payload.lease_id,
                output=payload.result, failed=payload.error is not None)
            transport.result(payload.lease_id, None)
            release_worker_slot(worker, payload.task_id)
            if not accepted:
                raise HTTPException(409, "Stale workflow result")
            return {"accepted": True}
        if not transport.result(payload.lease_id, payload.result, payload.error):
            raise HTTPException(409, "Stale workflow lease")
        release_worker_slot(worker, payload.task_id)
        instance.tick()
        if not valid:
            raise HTTPException(409, "Revoked or expired workflow result rejected")
        if not payload.error and not any(task.get("dispatch_id") == payload.task_id and task["status"] == "COMPLETED"
                                         for job in instance.engine._jobs.values() for task in job["tasks"].values()):
            raise HTTPException(409, "Workflow result failed validation or task deadline")
        return {"accepted": True}


@router.get("/api/workflow-execution/templates")
def workflow_templates():
    return [{"id": name, "name": definition["name"]} for name, definition in runtime().definitions().items()]


def require_workflow_access(engine, job_id, request):
    actor, role = getattr(request.state, "vertep_identity", None) or (None, None)
    brands = getattr(request.state, "vertep_brands", ())
    job = engine._jobs.get(job_id)
    legacy_brand = None
    if job is not None and job.get("execution_mode") == "legacy":
        owner_job = store.jobs.get(job["params"].get("legacy_job_id"))
        if owner_job is not None and owner_job.workflow_execution_id == job_id:
            legacy_brand = owner_job.brand_id
    if not can_access(job, principal=role, actor=actor, brands=brands, legacy_brand=legacy_brand):
        raise HTTPException(404, "Workflow not found")
    return job


@router.get("/api/workflow-execution/{job_id}")
def workflow_status(job_id: str, request: Request):
    instance = runtime()
    require_workflow_access(instance.engine, job_id, request)
    instance.tick()
    return instance.engine.get_job_status(job_id)


class WorkflowAction(BaseModel):
    action: str
    task_id: str = ""
    expected_revision: int = Field(default=1, ge=1)
    input: dict = Field(default_factory=dict)


@router.post("/api/workflow-execution/{job_id}/action")
def workflow_action(job_id: str, payload: WorkflowAction, request: Request):
    instance = runtime()
    engine = instance.engine
    job = require_workflow_access(engine, job_id, request)
    if getattr(request.state, "vertep_identity", (None, None))[1] != "admin":
        raise HTTPException(403, "Administrator role required")
    if job.get("execution_mode") == "legacy":
        raise HTTPException(409, "Use the existing job actions for legacy generation")
    try:
        if payload.action in {"pause", "resume", "cancel"}:
            if payload.action == "resume":
                from core.system_state import dispatch_allowed
                return engine.resume_job(job_id, allow_dispatch=dispatch_allowed())
            return getattr(engine, payload.action + "_job")(job_id)
        if payload.action in {"approve", "reject"}:
            engine.approve_task(job_id, payload.task_id, payload.action == "approve", payload.expected_revision)
            instance.tick()
            return engine.get_job_status(job_id)
        if payload.action == "reconcile_fail":
            instance.tick()
            return engine.close_interrupted_task(job_id, payload.task_id, payload.expected_revision)
        if payload.action == "revise":
            engine.revise_task(job_id, payload.task_id, payload.input, payload.expected_revision)
            return engine.get_job_status(job_id)
    except (ValueError, KeyError) as exc:
        raise HTTPException(409, str(exc)) from exc
    raise HTTPException(422, "Unknown workflow action")
