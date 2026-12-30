"""Task claim/result routes for the Vertep CORE web application.

Worker-facing task lifecycle endpoints (owning a task, renewing a lease,
cancellations, dead-letter queue and result submission). Extracted from
``core/app.py``.
"""
import threading
from .workflow_execution import router as workflow_execution_router
import hashlib
import re
from pathlib import Path

from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask
from fastapi import APIRouter, HTTPException, Query, Request, Response

from ..knowledge_context import (
    KnowledgeRightsBlocked, KnowledgeVerificationUnavailable, verify_job_publish_rights,
)
from ..models import (JobStatus, StageName, StageStatus, TaskClaim, TaskRenew,
                      TaskResult, utc_now)
from ..orchestration import start_scene, transition_stage
from ..security import _valid_worker_request
from ..state import logger, result_locks, store, task_queue
from ..version import worker_incompatibility
from .. import knowledge_dispatch, restart_hold, voice_dispatch, workflow_probe
from ..turns import may_claim_now, record_claim
from ..alert_store import get_alert_store
from ..system_state import dispatch_allowed, get_system_state
from .lab_lease import hold_gpu_for_laboratory
from .job_helpers import (
    _job_is_due,
    _redact_payload,
    _scene_for_task,
    _select_worker,
    with_workflow_input,
    _serialize_job_result,
    assembly_worker_mismatch,
    engine_release_hold)
from .media_operations import RESULT_TYPES, operation_delivery, operation_result
from .task_results import (
    _text_task_lease,
    assembly_result,
    image_storyboard_result,
    reject_cancelled_image_storyboard_result,
    publish_result,
    scene_result,
    script_result,
    storyboard_result,
    tts_result)

router = APIRouter()
router.include_router(workflow_execution_router)


def _report_gpu_outcome(job, result: TaskResult) -> None:
    """A failed GPU task asks the operator for a restart; nothing switches providers (#431)."""
    task = task_queue.find(result.task_id) or {}
    if not (result.task_id in job.image_storyboard_task_ids
            or task.get("task_type") in {"image", "video"} or task.get("kind") in {"image", "video"}):
        return
    identity = {"type": "GPU_PROVIDER_FAILED", "source": "gpu", "node_name": result.node_name}
    if result.success:
        get_alert_store().resolve(identity, "the node completed a GPU task")
    elif not getattr(result, "cancelled", False):
        error = str(result.error or "невідома помилка")[:300]
        named = re.match(r"(?:Allowed GPU providers exhausted: )?([\w.-]+): ", error)
        provider = named.group(1) if named else "ComfyUI"
        get_alert_store().record({**identity, "severity": "error", "details": {"provider": provider},
                                  "message": f"Збій GPU-провайдера {provider} на вузлі {result.node_name}: {error}. "
                                             "Автоматичного перемикання немає, потрібен перезапуск."})


@router.post("/api/tasks/claim")
def claim_task(payload: TaskClaim, request: Request):
    if not _valid_worker_request(payload.node_name, request):
        raise HTTPException(401, "Token is not valid for this worker")
    # Concurrent claims of one node would both pass the "no current_task" check.
    with _claim_locks.setdefault(payload.node_name, threading.Lock()):
        from .photo_posts import _posts
        from datetime import datetime, timezone

        if _posts().has_live_worker_claim(payload.node_name, datetime.now(timezone.utc)):
            return {"task": None, "worker_state": "BUSY"}
        if not may_claim_now(payload.node_name, store.workers):
            return {"task": None, "worker_state": "WAITING_FOR_TURN"}
        answer = _claim_task(payload)
        if answer and isinstance(answer.get("task"), dict):
            from ..module.routing import binding, task_kind
            routed = binding(task_kind(answer["task"]), payload.node_name)
            if isinstance(routed, dict):
                # Same task, same lease/fencing; executed through the managed module path.
                answer = {**answer, "task": {**answer["task"], **routed}}
        if answer and answer.get("task"):
            record_claim(payload.node_name, store.workers)
            store.save_worker(store.workers[payload.node_name])
        return answer


_claim_locks: dict[str, threading.Lock] = {}


def _claim_task(payload: TaskClaim):
    incompatibility = worker_incompatibility(store.workers.get(payload.node_name))
    if incompatibility:
        logger.warning("Incompatible worker refused", extra={"node_name": payload.node_name})
        return {"task": None, "reason": incompatibility}
    if not dispatch_allowed():
        return {"task": None, "system_state": get_system_state()["state"]}
    registered_worker = store.workers.get(payload.node_name)
    if not registered_worker:
        return {"task": None, "worker_state": "HEARTBEAT_REQUIRED"}
    if registered_worker.get("system_only"):
        return {"task": None}
    if hold_gpu_for_laboratory(registered_worker):
        return {"task": None, "worker_state": "WAITING_FOR_LAB_RELEASE"}
    worker_data = dict(registered_worker)
    claim_metrics = payload.model_dump(exclude={"node_name", "capabilities", "publish_channel_id_contract"}, exclude_unset=True)
    worker_data.update(claim_metrics)
    # A claim that does not restate the voice catalog must not erase the one
    # the heartbeat declared: ``None`` means "not stated by this claim".
    if payload.voice_catalog is None:
        worker_data["voice_catalog"] = registered_worker.get("voice_catalog")
    # T6: readiness/model routing — a Text Worker must be idle and not in a
    # transitional/desired state before it can accept a new text task (script,
    # storyboard, TTS).  A busy or draining/quarantined worker is skipped so the
    # dispatcher never over-subscribes a node that cannot actually claim.
    desired_state = worker_data.get("desired_state")
    if desired_state in {"DRAINING", "QUARANTINED", "UPDATING", "ROLLBACK",
                         "DISABLED", "RESTARTING", "REVOKED", "SELF_TESTING"} \
            or worker_data.get("current_task"):
        return {
            "task": None,
            "worker_state": desired_state or worker_data.get(
                "status",
                "BUSY")}
    held_tasks = []
    scan_limit = max(1, task_queue.depth())
    for _ in range(scan_limit):
        task = task_queue.claim(node_name=payload.node_name)
        if not task:
            break
        if restart_hold.held(task.get("job_id"), task["task_id"]):
            held_tasks.append(task["task_id"])
            continue
        if task.get("kind") == workflow_probe.KIND:
            if not workflow_probe.pending(task["task_id"]):
                task_queue.ack(task["task_id"])
                continue
            if not workflow_probe.worker_for([worker_data], task):
                held_tasks.append(task["task_id"])
                continue
            if not task_queue.inflight_active(task["task_id"], preview_owner=payload.node_name):
                continue
            if not workflow_probe.claimed(task["task_id"], payload.node_name):
                task_queue.ack(task["task_id"])
                continue
            for held_task_id in held_tasks:
                task_queue.release(held_task_id)
            store.workers[payload.node_name] = worker_data
            worker_data.update(status="BUSY", current_job=None, current_task=task["task_id"])
            store.save_worker(worker_data)
            return {"task": workflow_probe.delivery(task)}
        if voice_dispatch.is_preview_task(task):
            # Issue i.0.0.4.70: a job-less voice preview runs on a Voice Worker.
            if not voice_dispatch.is_pending(task["task_id"]):
                task_queue.ack(task["task_id"])
                continue
            if voice_dispatch.worker_for([worker_data], task) is None:
                held_tasks.append(task["task_id"])
                continue
            if not voice_dispatch.claimed(task["task_id"], payload.node_name):
                task_queue.ack(task["task_id"])
                continue
            for held_task_id in held_tasks:
                task_queue.release(held_task_id)
            held_tasks.clear()
            store.workers[payload.node_name] = worker_data
            store.workers[payload.node_name]["status"] = "BUSY"
            store.workers[payload.node_name]["current_job"] = None
            store.workers[payload.node_name]["current_task"] = task["task_id"]
            store.save_worker(store.workers[payload.node_name])
            return {"task": task}
        if knowledge_dispatch.is_extract_task(task):
            # #506 K2: a job-less document extraction runs on a ready Text Worker.
            if knowledge_dispatch.worker_for([worker_data]) is None:
                held_tasks.append(task["task_id"])
                continue
            for held_task_id in held_tasks:
                task_queue.release(held_task_id)
            held_tasks.clear()
            store.workers[payload.node_name] = worker_data
            worker_data.update(status="BUSY", current_job=None, current_task=task["task_id"])
            store.save_worker(worker_data)
            return {"task": task}
        job = store.jobs.get(task["job_id"])
        if job is None:
            # The Job was deleted: its task can never run and must not block the queue.
            task_queue.ack(task["task_id"])
            continue
        if task.get("task") in RESULT_TYPES:
            task_id = task["task_id"]
            operation = job.media_operations.get(task_id)
            if operation is None or operation["kind"] != task["task"] \
                    or operation["status"] not in {"QUEUED", "CLAIMED"}:
                task_queue.ack(task_id)
                continue
            if job.status == JobStatus.CANCELLED:
                operation["status"] = "CANCELLED"
                store.event(job, f"MEDIA OPERATION {task_id} CANCELLED")
                task_queue.ack(task_id)
                continue
            if job.status == JobStatus.PAUSED or not _select_worker(
                    [worker_data], job, task_type=task["task"], min_vram_mb=task.get("min_vram_mb")):
                held_tasks.append(task_id)
                continue
            try:
                delivery = operation_delivery(job, task, operation)
            except (OSError, ValueError, StopIteration) as error:
                operation.update(status="FAILED", error=str(error))
                store.event(job, f"MEDIA OPERATION {task_id} INPUT UNAVAILABLE")
                task_queue.ack(task_id)
                continue
            for held_task_id in held_tasks:
                task_queue.release(held_task_id)
            for previous in store.workers.values():
                if previous.get("node_name") != payload.node_name and previous.get("current_task") == task_id:
                    previous.update(status=previous.get("desired_state") or "READY",
                                    current_job=None, current_task=None)
                    store.save_worker(previous)
            worker_data.update(status="BUSY", current_job=job.job_id, current_task=task_id)
            store.workers[payload.node_name] = worker_data
            store.save_worker(worker_data)
            operation["status"] = "CLAIMED"
            store.event(job, f"MEDIA OPERATION {task_id} CLAIMED")
            store.repository.record_task(task, "CLAIMED", payload.node_name)
            return {"task": delivery}
        if task.get("kind") == "image_storyboard":
            sb_version = task.get("storyboard_version")
            worker = _select_worker(
                [worker_data],
                job,
                task_type="image",
                min_vram_mb=task.get("min_vram_mb"))
            # Claim and cancellation must serialize against the Job result
            # lock. Otherwise cancel can discard the task between the status
            # check and persisting the Worker binding, and miss that Worker.
            with result_locks[job.job_id]:
                if (store.jobs.get(job.job_id) is not job
                        or job.status not in {JobStatus.STORYBOARD_PENDING_APPROVAL,
                                              JobStatus.STORYBOARD_READY}
                        or job.active_storyboard_version != sb_version
                        or task["task_id"] not in job.image_storyboard_task_ids):
                    task_queue.ack(task["task_id"])
                    continue
                if not task_queue.inflight_active(task["task_id"], preview_owner=payload.node_name):
                    # A superseding claim owns the ID; don't ack its lease.
                    continue
                if not worker:
                    held_tasks.append(task["task_id"])
                    continue
                for held_task_id in held_tasks:
                    task_queue.release(held_task_id)
                held_tasks.clear()
                # A formerly retired Worker may claim this same ID after its
                # heartbeat/restart has cleared the previous execution. Its
                # old cancel must not cancel the fresh lease.
                retired = job.image_storyboard_cancelled_task_owners.get(task["task_id"], [])
                if payload.node_name in retired and not worker_data.get("current_task"):
                    task_queue.forget_cancellation(payload.node_name, task["task_id"])
                    retired.remove(payload.node_name)
                    if not retired:
                        job.image_storyboard_cancelled_task_owners.pop(task["task_id"], None)
                # The queue atomically identifies the new owner when it claims
                # an expired ID. Keep old Workers BUSY until those exact
                # executions return, and stop their upstream compute.
                for previous in list(store.workers.values()):
                    if (previous.get("node_name") != payload.node_name
                            and previous.get("current_job") == job.job_id
                            and previous.get("current_task") == task["task_id"]):
                        previous_node = previous["node_name"]
                        owners = job.image_storyboard_cancelled_task_owners.setdefault(task["task_id"], [])
                        if previous_node not in owners:
                            owners.append(previous_node)
                            task_queue.request_cancel(previous_node, task["task_id"])
                worker_data.update(status="BUSY", current_job=job.job_id,
                                   current_task=task["task_id"])
                store.save_worker(worker_data)
                store.event(job, f"{payload.node_name} IMAGE STORYBOARD CLAIMED {task.get('scene_id')}")
                store.repository.record_task(task, "CLAIMED", payload.node_name)
                return {"task": task}
        if task.get("task") == "storyboard":
            if job.status != JobStatus.STORYBOARD_QUEUED or job.storyboard_task_id != task.get(
                    "task_id"):
                task_queue.ack(task["task_id"])
                continue
            worker = _select_worker(
                [worker_data],
                job,
                task_type="text",
                min_vram_mb=0) if job else None
            if not worker:
                held_tasks.append(task["task_id"])
                continue
            for held_task_id in held_tasks:
                task_queue.release(held_task_id)
            held_tasks.clear()
            store.workers[payload.node_name] = worker_data
            store.workers[payload.node_name]["status"] = "BUSY"
            store.workers[payload.node_name]["current_job"] = job.job_id
            store.workers[payload.node_name]["current_task"] = task["task_id"]
            store.save_worker(store.workers[payload.node_name])
            # Issue #64 T1: claim must transition QUEUED -> GENERATING so the
            # repository record and the Job lifecycle agree.  Without this the
            # job stays in STORYBOARD_QUEUED while the worker is actively
            # generating, and a concurrent second claim sees a claimable task.
            job.assigned_worker = payload.node_name
            store.update(
                job,
                JobStatus.STORYBOARD_GENERATING,
                f"STORYBOARD TASK {task['task_id']} ASSIGNED TO {payload.node_name}")
            store.event(
                job, f"{payload.node_name} STORYBOARD CLAIMED {task['task_id']}")
            store.repository.record_task(task, "CLAIMED", payload.node_name)
            return {"task": task}
        if task.get("task") == "script":
            if job.status != JobStatus.SCRIPT_QUEUED or job.script_task_id != task.get(
                    "task_id"):
                task_queue.ack(task["task_id"])
                continue
            worker = _select_worker(
                [worker_data],
                job,
                task_type="text",
                min_vram_mb=0) if job else None
            if not worker:
                held_tasks.append(task["task_id"])
                continue
            for held_task_id in held_tasks:
                task_queue.release(held_task_id)
            held_tasks.clear()
            store.workers[payload.node_name] = worker_data
            store.workers[payload.node_name]["status"] = "BUSY"
            store.workers[payload.node_name]["current_job"] = job.job_id
            store.workers[payload.node_name]["current_task"] = task["task_id"]
            store.save_worker(store.workers[payload.node_name])
            store.event(
                job, f"{payload.node_name} SCRIPT CLAIMED {task['task_id']}")
            store.repository.record_task(task, "CLAIMED", payload.node_name)
            job.assigned_worker = payload.node_name
            store.update(
                job,
                JobStatus.SCRIPT_GENERATING,
                f"SCRIPT TASK {task['task_id']} ASSIGNED TO {payload.node_name}")
            return {"task": task}
        if task.get("task") == "publish":
            dispatch_key = (task.get("publish_intent") or {}).get("dispatch_key")
            channel = dispatch_key or task.get("channel")
            if job.status != JobStatus.PUBLISHING or job.publish_task_ids.get(
                    task.get("task_id")) != channel:
                task_queue.ack(task["task_id"])
                continue
            if dispatch_key and not payload.publish_channel_id_contract:
                # The worker must not attempt a real upload whose receipt and
                # idempotency ledger cannot identify the destination.
                held_tasks.append(task["task_id"])
                continue
            from ..shared_content import publication_allowed
            rights_error = None
            try:
                verify_job_publish_rights(job)
            except KnowledgeRightsBlocked as error:
                rights_error = str(error)
            except KnowledgeVerificationUnavailable:
                # Keep the pending send retryable during a verification outage.
                held_tasks.append(task["task_id"])
                continue
            # Worker selection may call Dispatcher over HTTP. Do it before
            # taking the lock shared with approval revocation.
            worker = _select_worker([worker_data], job, task_type="publish", min_vram_mb=0)
            with store.lock:
                if (store.jobs.get(job.job_id) is not job or job.status != JobStatus.PUBLISHING
                        or job.publish_task_ids.get(task["task_id"]) != channel):
                    task_queue.ack(task["task_id"])
                    continue
                allowed, reason = publication_allowed(job, store.root)
                if rights_error:
                    allowed, reason = False, rights_error
                if ":" in channel:
                    from ..publishing_targets import exact_brand_channel
                    intent = job.publish_intent.get(channel) or {}
                    destination = exact_brand_channel(job.brand_id, task["channel"], intent.get("channel_id"))
                    if destination is None or destination.target != intent.get("target"):
                        allowed, reason = False, "Publication destination no longer available"
                if not allowed:
                    # #500 AC6/AC7: revoked or changed before the send started.
                    task_queue.ack(task["task_id"])
                    job.publish_task_ids.pop(task["task_id"], None)
                    store.event(job, f"PUBLISH TASK {task['task_id']} FOR {channel} BLOCKED: {reason}")
                    if not job.publish_task_ids:
                        store.update(job, JobStatus.READY, f"PUBLISHING STOPPED: {reason}")
                    continue
                if not worker:
                    held_tasks.append(task["task_id"])
                    continue
                # Commit the send claim while the same lock still protects
                # the final approval check. Revocation can only precede both
                # or follow both, never fall between them.
                store.workers[payload.node_name] = worker_data
                store.workers[payload.node_name]["status"] = "BUSY"
                store.workers[payload.node_name]["current_job"] = job.job_id
                store.workers[payload.node_name]["current_task"] = task["task_id"]
                store.save_worker(store.workers[payload.node_name])
                store.event(job, f"{payload.node_name} PUBLISH CLAIMED {task['task_id']} for {channel}")
                store.repository.record_task(task, "CLAIMED", payload.node_name)
            for held_task_id in held_tasks:
                task_queue.release(held_task_id)
            held_tasks.clear()
            return {"task": task}
        if task.get("task") == "assembly":
            version = job.assembly_task_ids.get(
                task.get("task_id")) if job else None
            if (version is None or job.assembly_task_id != task.get("task_id")
                    or job.status not in {JobStatus.ASSEMBLY, JobStatus.VIDEO_GENERATION}):
                # The attempt was cancelled, superseded or already imported: the
                # task is dropped instead of being executed by some other node.
                # A superseded attempt is dropped too: it is still mapped to a version,
                # but its render would be refused on import, so no node may spend an
                # upstream render on it (Issue #122 P5/P6/P9).
                task_queue.ack(task["task_id"])
                continue
            if job.assembly_cancel_requested:
                task_queue.ack(task["task_id"])
                continue
            mismatch = assembly_worker_mismatch(
                payload.video_engine,
                task.get("engine_snapshot") or job.video_engine_snapshot)
            if mismatch:
                # The node cannot prove it runs the exact configuration this attempt was
                # dispatched with, so the task stays queued instead of being rendered by a
                # runtime nobody approved (Issue #122 P5/P7).
                store.event(
                    job, f"ASSEMBLY {task['task_id']} HELD: {payload.node_name} "
                    f"cannot run the dispatched engine ({mismatch})")
                held_tasks.append(task["task_id"])
                continue
            hold = engine_release_hold(
                task.get("engine_snapshot") or job.video_engine_snapshot)
            if hold:
                # A cancelled attempt on this very runtime was never proven released: the
                # pinned runtime keeps rendering until it observes the abort, so the lease
                # is not handed to another render on the strength of a logical cancel
                # (Issue #122 P6/§5).
                store.event(
                    job, f"ASSEMBLY {task['task_id']} HELD: the runtime of "
                    f"{hold.get('job_id')} has an unconfirmed release "
                    f"({hold.get('submit_key')}: {hold.get('reason')})")
                held_tasks.append(task["task_id"])
                continue
            worker = _select_worker(
                [worker_data],
                job,
                task_type="assembly",
                min_vram_mb=0)
            if not worker:
                held_tasks.append(task["task_id"])
                continue
            for held_task_id in held_tasks:
                task_queue.release(held_task_id)
            held_tasks.clear()
            # A requeued attempt (expired lease) is still bound to its previous node;
            # that binding is the fence, so it is dropped before the new owner takes the
            # attempt and a late renew/result of the old node is refused (#395 M3, §5).
            for previous in store.workers.values():
                if (previous.get("node_name") != payload.node_name
                        and previous.get("current_task") == task["task_id"]):
                    previous.update(current_task=None, current_job=None,
                                    status=previous.get("desired_state") or "READY")
                    store.save_worker(previous)
                    store.event(job, f"ASSEMBLY {task['task_id']} LEASE OF "
                                     f"{previous.get('node_name')} EXPIRED; REASSIGNED")
            store.workers[payload.node_name] = worker_data
            store.workers[payload.node_name]["status"] = "BUSY"
            store.workers[payload.node_name]["current_job"] = job.job_id
            store.workers[payload.node_name]["current_task"] = task["task_id"]
            store.save_worker(store.workers[payload.node_name])
            job.assigned_worker = payload.node_name
            store.event(
                job, f"{payload.node_name} ASSEMBLY CLAIMED {task['task_id']} FOR v{version}")
            store.repository.record_task(task, "CLAIMED", payload.node_name)
            return {"task": task}
        scene = _scene_for_task(job, task.get("task_id", ""))
        is_tts = job.status == JobStatus.TTS_GENERATING and task.get(
            "task") == "voice"
        effective_task_type = task.get("task") if is_tts else job.task_type
        effective_min_vram = task.get("min_vram_mb") if is_tts else None
        voice_requirements = None
        if is_tts:
            # Issue i.0.0.1.5: readiness must be reconciled end-to-end on the
            # full character voice config (voice/provider/model/language), not
            # just voice+model, so an unsupported combination is refused at
            # dispatch time instead of failing at synthesis time.
            voice_requirements = {
                "voice": task.get("voice"),
                "model": task.get("model"),
                "provider": task.get("provider"),
                "language": task.get("language"),
                "speed": task.get("speed"),
            }
        worker = _select_worker(
            [worker_data],
            job,
            task_type=effective_task_type,
            min_vram_mb=effective_min_vram,
            voice_requirements=voice_requirements) if job else None
        if job and worker:
            for held_task_id in held_tasks:
                task_queue.release(held_task_id)
            held_tasks.clear()
        else:
            held_tasks.append(task["task_id"])
            continue
        if not (
            (job.status == JobStatus.ASSET_GENERATION and scene) or (
                is_tts and scene)):
            task_queue.ack(task["task_id"])
            continue
        if is_tts:
            scene.assigned_worker = payload.node_name
            store.workers[payload.node_name] = worker_data
            store.workers[payload.node_name]["status"] = "BUSY"
            store.workers[payload.node_name]["current_job"] = job.job_id
            store.workers[payload.node_name]["current_task"] = task["task_id"]
            store.save_worker(store.workers[payload.node_name])
            store.event(
                job, f"{payload.node_name} TTS ASSIGNED TO {scene.scene_id}")
            store.repository.record_task(task, "CLAIMED", payload.node_name)
            return {"task": task}
        start_scene(scene, task["task_id"], payload.node_name)
        job.assigned_worker = payload.node_name
        store.workers[payload.node_name] = worker_data
        store.workers[payload.node_name]["status"] = "BUSY"
        store.workers[payload.node_name]["current_job"] = job.job_id
        store.workers[payload.node_name]["current_task"] = task["task_id"]
        store.save_worker(store.workers[payload.node_name])
        store.event(job, f"{payload.node_name} ASSIGNED TO {scene.scene_id}")
        store.repository.record_task(task, "CLAIMED", payload.node_name)
        return {"task": with_workflow_input(job, task)}
    for held_task_id in held_tasks:
        task_queue.release(held_task_id)
    return {"task": None}


@router.post("/api/tasks/renew")
def renew_task(payload: TaskRenew, request: Request):
    if not _valid_worker_request(payload.node_name, request):
        raise HTTPException(401, "Token is not valid for this worker")
    if payload.task_id.startswith("workflow-probe-"):
        if not workflow_probe.renew(payload.task_id, payload.node_name):
            raise HTTPException(409, "Task is no longer assigned to this worker")
        return {"renewed": True}
    if voice_dispatch.is_pending(payload.task_id):
        if voice_dispatch.owner(payload.task_id) != payload.node_name:
            raise HTTPException(
                409, "Task is no longer assigned to this worker")
        return {"renewed": task_queue.renew(payload.task_id)}
    # Preview lease/retired ownership must be checked before the generic
    # job-less extraction owner check, which also matches a Worker current_task.
    image_job = next((job for job in store.jobs.values()
                      if payload.task_id in job.image_storyboard_task_ids
                      or payload.task_id in job.image_storyboard_cancelled_task_owners), None)
    if image_job is not None:
        with result_locks[image_job.job_id]:
            worker = store.workers.get(payload.node_name)
            if (image_job.status in {JobStatus.CANCELLED, JobStatus.PAUSED}
                    or payload.task_id not in image_job.image_storyboard_task_ids
                    or not worker or worker.get("current_task") != payload.task_id
                    or worker.get("current_job") != image_job.job_id):
                raise HTTPException(409, "Task is no longer assigned to this worker")
            # A newly reissued lease becomes active before the new Worker
            # record is bound. The queue's atomic owner fence closes that gap.
            if not task_queue.renew(payload.task_id, active_only=True, preview_owner=payload.node_name):
                raise HTTPException(409, "Task is no longer assigned to this worker")
            return {"renewed": True}
    if knowledge_dispatch.owned_by(payload.task_id, payload.node_name):
        return {"renewed": task_queue.renew(payload.task_id)}
    text_job = next((job for job in store.jobs.values() if payload.task_id in job.media_operations
                     or payload.task_id in {
                    job.script_task_id, job.storyboard_task_id}), None)
    if text_job is not None:
        owned, _ = _text_task_lease(
            text_job, payload.task_id, payload.node_name)
        if not owned:
            raise HTTPException(
                409, "Task is no longer assigned to this worker")
        return {"renewed": task_queue.renew(payload.task_id)}
    job = next((job for job in store.jobs.values()
               if payload.task_id in job.active_task_ids), None)
    if job is not None and _scene_for_task(job, payload.task_id):
        scene = _scene_for_task(job, payload.task_id)
        if scene.assigned_worker != payload.node_name:
            raise HTTPException(
                409, "Task is no longer assigned to this worker")
        return {"renewed": task_queue.renew(payload.task_id)}
    publish_job = next((job for job in store.jobs.values()
                        if payload.task_id in job.publish_task_ids), None)
    if publish_job is not None:
        worker = store.workers.get(payload.node_name)
        if (publish_job.status != JobStatus.PUBLISHING or not worker
                or worker.get("current_task") != payload.task_id
                or worker.get("current_job") != publish_job.job_id):
            raise HTTPException(409, "Task is no longer assigned to this worker")
        return {"renewed": task_queue.renew(payload.task_id, active_only=True)}
    # Issue #122 P6: an assembly attempt is long-running, so its lease must be
    # renewable too. Ownership is fenced on the Job mapping and the worker
    # record.
    assembly_job = next((job for job in store.jobs.values()
                         if payload.task_id in job.assembly_task_ids), None)
    if assembly_job is not None:
        worker = store.workers.get(payload.node_name)
        if not worker or worker.get("current_task") != payload.task_id \
                or worker.get("current_job") != assembly_job.job_id:
            raise HTTPException(
                409, "Task is no longer assigned to this worker")
        return {"renewed": task_queue.renew(payload.task_id)}
    raise HTTPException(409, "Task is no longer assigned to this worker")


@router.get("/api/tasks/cancellations/{node_name}")
def task_cancellations(node_name: str, request: Request):
    if not _valid_worker_request(node_name, request):
        raise HTTPException(401, "Token is not valid for this worker")
    return task_queue.pop_cancellations(node_name)


def _approved_input_references(snapshot: dict) -> set[str]:
    """Every Job-relative input the attempt's snapshot approved."""
    references = set()
    for entry in snapshot.get("materials") or []:
        reference = str((entry or {}).get("reference") or "")
        if reference:
            references.add(reference)
    for entry in (snapshot.get("inputs") or {}).values():
        reference = str((entry or {}).get("reference") or "")
        if reference:
            references.add(reference)
    return references


@router.get("/api/tasks/publisher-readiness")
def publisher_readiness(request: Request):
    """Channel readiness for a Publisher Node; never carries secret values."""
    from adapters.providers import providers
    node_name = request.headers.get("x-vertep-node", "")
    if not node_name or not _valid_worker_request(node_name, request):
        raise HTTPException(401, "Token is not valid for this worker")
    from ..brand_store import BrandStoreError
    from ..module.gateway import module_registered
    from ..publishing_targets import all_targets
    try:
        targets = {"telegram": all_targets("telegram")}
    except BrandStoreError as error:
        if module_registered("brands"):
            raise HTTPException(error.status, error.detail) from error
        targets = {"telegram": []}  # never installed: no brand channels exist
    publisher = providers.publisher()
    channels = {name: publisher.readiness(name, targets.get(name))
                for name in publisher.available_channels()}
    # Targets are settings, not secrets: a node holding its own publisher-bot token
    # checks its right to post in exactly these brand channels (var.0.0.4.86).
    return {"channels": channels, "targets": targets}


def _publish_channel(task_id: str, request: Request):
    names, channel = _publish_secret_scope(task_id, request)
    worker = store.workers.get(request.headers.get("x-vertep-node", "")) or {}
    job = store.jobs.get(worker.get("current_job") or "")
    from ..publishing_targets import brand_channel, exact_brand_channel
    intent = (getattr(job, "publish_intent", None) or {}).get(channel) or {}
    from .job_helpers.publish import publish_platform
    brand_id = getattr(job, "brand_id", None) or "brand01"
    platform = publish_platform(channel)
    record = (exact_brand_channel(brand_id, platform, intent.get("channel_id")) if ":" in channel
              else brand_channel(brand_id, platform, intent.get("target"), intent.get("channel_id")))
    if ":" in channel and (record is None or record.target != intent.get("target")):
        raise HTTPException(409, "Publication destination no longer available")
    return names, record


def _publish_secret_scope(task_id: str, request: Request) -> tuple[set[str], str]:
    """Names this node may use: only the channel of the publish task it runs now."""
    from ..first_run import INTAKE_ONLY_SECRET_NAMES, INTEGRATION_SECRET_NAMES
    node_name = request.headers.get("x-vertep-node", "")
    if not node_name or not _valid_worker_request(node_name, request):
        raise HTTPException(401, "Token is not valid for this worker")
    worker = store.workers.get(node_name) or {}
    job = store.jobs.get(worker.get("current_job") or "")
    channel = job.publish_task_ids.get(task_id) if job else None
    if worker.get("current_task") != task_id or not channel:
        raise HTTPException(409, "Task is no longer owned by this worker")
    # var.0.0.4.86: the bot that takes user requests is not a publication credential.
    from .job_helpers.publish import publish_platform
    return {name for name in INTEGRATION_SECRET_NAMES
            if name.startswith(f"{publish_platform(channel)}_") and name not in INTAKE_ONLY_SECRET_NAMES}, channel


@router.get("/api/tasks/{task_id}/secrets")
def task_secrets(task_id: str, request: Request):
    """Only the secrets of this task's own channel (#502): never another channel's."""
    from ..channel_secrets import key as channel_key, mode, task_secrets as channel_task_secrets
    from ..first_run import ensure_secret_store
    names, record = _publish_channel(task_id, request)
    stored = ensure_secret_store()
    oauth = stored.get("publisher_oauth", {})
    own = mode(record, stored) == "own"
    return {"secrets": channel_task_secrets(record, names, stored),
            "oauth": {key.split(":")[-1]: value for key, value in oauth.items()
                      if own and key.split(":")[-1].lower() in names
                      and key == channel_key(record.channel_id, key.split(":")[-1])}}


@router.put("/api/tasks/{task_id}/secrets")
def save_task_secrets(task_id: str, payload: dict, request: Request):
    """Keep tokens a node refreshed during publication in the one store."""
    from ..first_run import _secret_lock, _write_encrypted_secrets, ensure_secret_store
    from ..channel_secrets import key as channel_key, mode, store_names
    names, record = _publish_channel(task_id, request)
    secrets, oauth = payload.get("secrets") or {}, payload.get("oauth") or {}
    if not set(secrets) <= names or not {key.lower() for key in oauth} <= names:
        raise HTTPException(403, "Secret is outside this task's channel")
    with _secret_lock:
        stored = ensure_secret_store()
        if mode(record, stored) == "missing":
            raise HTTPException(403, "Secret is outside this task's channel")
        targets = store_names(record, names, stored)
        for name, value in secrets.items():
            stored[targets[name]] = value
        for name, value in oauth.items():
            stored.setdefault("publisher_oauth", {})[channel_key(record.channel_id, name)] = value
        _write_encrypted_secrets(stored)
    return {"saved": True}


@router.get("/api/tasks/{task_id}/character-references/{filename}")
def task_character_reference(task_id: str, filename: str, request: Request):
    """Serve a character reference to the node currently running that character's task."""
    from ..character_references import job_reference_bytes
    node_name = request.headers.get("x-vertep-node", "")
    if not node_name or not _valid_worker_request(node_name, request):
        raise HTTPException(401, "Token is not valid for this worker")
    worker = store.workers.get(node_name) or {}
    job = store.jobs.get(worker.get("current_job") or "")
    if worker.get("current_task") != task_id or job is None:
        raise HTTPException(409, "Task is no longer owned by this worker")
    operation = job.media_operations.get(task_id)
    if operation is not None and (
            not task_queue.inflight_active(task_id)
            or not any(ref["filename"] == filename for ref in operation["references"])):
        raise HTTPException(403, "Reference is not approved for this attempt")
    data = job_reference_bytes(job, filename)
    if data is None:
        raise HTTPException(404, "Reference not found")
    return Response(data, media_type="application/octet-stream")


@router.get("/api/tasks/{task_id}/inputs/{reference:path}")
def task_input(task_id: str, reference: str, request: Request):
    """Serve one approved input of an assembly attempt to the node rendering it (P3).

    Issue #122 P3 asks for approved inputs to reach a Worker that does not share CORE's
    storage root. The dispatch carries Job-relative references only, so a node on another
    host pulls the approved bytes from here instead of reading a path of this filesystem.

    Access is the same worker authentication as claim/renew **plus** ownership of the
    attempt: only the node currently rendering it may read its inputs, and only the inputs
    its own approved snapshot pins — an arbitrary path, or another node's Job, is refused.
    """
    node_name = request.headers.get("x-vertep-node", "")
    if not node_name or not _valid_worker_request(node_name, request):
        raise HTTPException(401, "Token is not valid for this worker")
    book = task_queue.find(task_id)
    if knowledge_dispatch.is_extract_task(book) and book.get("pdf"):
        if not knowledge_dispatch.owned_by(task_id, node_name) or not task_queue.inflight_active(task_id):
            raise HTTPException(409, "Task is not owned by this worker")
        if reference != book["pdf"]["name"]:
            raise HTTPException(403, "Input is not approved for this attempt")
        from ..pdf_knowledge import open_source
        try:
            handle = open_source(reference)
        except OSError:
            raise HTTPException(404, "Input is not available for delivery") from None
        return StreamingResponse(iter(lambda: handle.read(1024 * 1024), b""), media_type="application/pdf",
                                 background=BackgroundTask(handle.close))
    job = next((item for item in store.jobs.values()
               if task_id in item.assembly_task_ids), None)
    publish_job = next((item for item in store.jobs.values()
                       if task_id in item.publish_task_ids), None)
    if publish_job is not None:
        worker = store.workers.get(node_name)
        if (not worker or worker.get("current_task") != task_id
                or worker.get("current_job") != publish_job.job_id
                or not task_queue.inflight_active(task_id)):
            raise HTTPException(
                409, "Publish input is no longer owned by this worker")
        channel = publish_job.publish_task_ids[task_id]
        intent = publish_job.publish_intent.get(channel) or {}
        version = next((v for v in publish_job.video_versions if v.version == intent.get(
            "video_version") and v.approved), None)
        if version is None or publish_job.active_video_version != version.version:
            raise HTTPException(
                409, "Published input version is no longer approved")
        source = Path(publish_job.output_path or "")
        if reference != source.name or not source.is_file():
            raise HTTPException(404, "Approved publish input is unavailable")
        data = source.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != version.sha256 or digest != intent.get("video_sha256") or len(
                data) != intent.get("video_size"):
            raise HTTPException(409, "Approved publish input is corrupt")
        return Response(
            data,
            media_type="video/mp4",
            headers={
                "x-vertep-sha256": digest})
    if job is None:
        raise HTTPException(404, "Task is not an assembly attempt")
    if job.assembly_task_id != task_id or job.assembly_cancel_requested:
        raise HTTPException(409, "Attempt is no longer running")
    worker = store.workers.get(node_name)
    if not worker or worker.get("current_task") != task_id or worker.get(
            "current_job") != job.job_id:
        raise HTTPException(409, "Task is not owned by this worker")
    snapshot = job.video_engine_snapshot or {}
    if not _approved_input_references(snapshot):
        raise HTTPException(409, "Attempt carries no approved inputs")
    if reference not in _approved_input_references(snapshot):
        raise HTTPException(403, "Input is not approved for this attempt")
    job_root = (Path(store.root) / job.job_id).resolve()
    candidate = (job_root / reference).resolve()
    if not candidate.is_relative_to(job_root):
        raise HTTPException(403, "Input escapes the Job directory")
    if not candidate.is_file():
        raise HTTPException(404, "Input is not available for delivery")
    data = candidate.read_bytes()
    return Response(
        content=data,
        media_type=_approved_input_media_type(candidate.suffix),
        headers={
            "content-length": str(len(data)),
            "x-vertep-sha256": hashlib.sha256(data).hexdigest(),
        },
    )


def _approved_input_media_type(suffix: str) -> str:
    return {
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
        ".mkv": "video/x-matroska",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".wav": "audio/wav",
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".srt": "application/x-subrip",
        ".vtt": "text/vtt",
        ".ass": "text/x-ssa",
    }.get(suffix.lower(), "application/octet-stream")


@router.get("/api/tasks/dead-letter")
def dead_letter_tasks():
    return task_queue.dead_letters()


@router.get("/api/tasks/queue")
def queue_tasks(
    limit: int = Query(
            default=50,
            ge=1,
            le=500),
        offset: int = Query(
            default=0,
            ge=0),
        include_dead_letter: bool = True,
        refresh: int | None = Query(
            default=None,
            ge=0)):
    def _summary(task: dict) -> dict:
        job = store.jobs.get(task.get("job_id"))
        return {
            "task_id": task.get("task_id", ""),
            "job_id": task.get("job_id", ""),
            "task": task.get("task", ""),
            "priority": task.get("priority", 5),
            "scene_id": task.get("scene_id", ""),
            "enqueued_at": task.get("enqueued_at"),
            "workflow": task.get("workflow", ""),
            # The Queue is an operational view of the Job lifecycle: each task
            # carries the owning Job's durable status so the UI never has to
            # reconcile a separate, contradictory queue model.
            "job_status": job.status.value if job else None,
            "kind": task.get("kind"),
            "error": _redact_payload(task.get("error")),
            "failed_at": task.get("failed_at"),
        }

    def _scheduled() -> list[dict]:
        rows = []
        for job in store.jobs.values():
            if job.status == JobStatus.NEW and job.scheduled_for and not _job_is_due(
                    job):
                rows.append({"job_id": job.job_id,
                             "topic": job.topic,
                             "job_status": job.status.value,
                             "task_type": job.task_type,
                             "priority": job.priority,
                             "scheduled_for": job.scheduled_for,
                             "required_tags": list(job.required_tags or [])})
        return sorted(
            rows,
            key=lambda row: (
                row["scheduled_for"],
                row["job_id"]))

    ready = [_summary(t) for t in task_queue.ready_tasks()]
    inflight = [_summary(t) for t in task_queue.inflight_tasks()]
    scheduled = _scheduled()
    dead_letter_all = [_summary(t) for t in task_queue.dead_letters()]
    dead_letter = dead_letter_all[offset:offset +
                                  limit] if include_dead_letter else []
    generation = task_queue.generation()
    return {
        "scheduled": scheduled,
        "ready": ready,
        "inflight": inflight,
        "dead_letter": dead_letter,
        "total": {
            "scheduled": len(scheduled),
            "ready": len(ready),
            "inflight": len(inflight),
            "dead_letter": len(dead_letter_all),
        },
        "pagination": {
            "offset": offset,
            "limit": limit,
            "dead_letter_total": len(dead_letter_all)},
        "generation": generation,
        "unchanged": refresh is not None and refresh == generation,
        "refreshed_at": utc_now(),
    }


@router.post("/api/tasks/dead-letter/{task_id}/retry")
def retry_dead_letter_task(task_id: str):
    # Retry conflict semantics: never re-enqueue a task that is still being
    # processed (inflight lease) or already present on the ready queue.
    if task_queue.has_task(task_id):
        raise HTTPException(409, "Task already queued or inflight")
    entry = next((item for item in task_queue.dead_letters()
                  if item.get("task_id") == task_id), None)
    if entry is None:
        raise HTTPException(404, "Dead-letter task not found")
    if not entry.get("scene_id") or entry.get("task") in {"script", "publish", "storyboard", "assembly"}:
        raise HTTPException(409, "Retry is only supported for scene tasks")
    job = store.jobs.get(entry.get("job_id"))
    scene = next((item for item in job.scenes if item.scene_id == entry["scene_id"]), None) if job else None
    if not job or not scene:
        raise HTTPException(409, "Job or scene no longer exists")
    queued = task_queue.requeue_dead_letter(task_id)
    if not queued:
        raise HTTPException(404, "Dead-letter task not found")
    scene.status = StageStatus.FAILED
    scene.task_id = queued["task_id"]
    job.active_task_ids[queued["task_id"]] = scene.scene_id
    job.active_task_id = queued["task_id"]
    if job.stages[StageName.ASSETS.value].status == StageStatus.FAILED:
        transition_stage(job, StageName.ASSETS, StageStatus.RUNNING)
    store.update(job, JobStatus.ASSET_GENERATION,
                 f"DEAD-LETTER TASK {task_id} REQUEUED")
    store.repository.record_task(queued, "QUEUED")
    return queued


@router.post("/api/tasks/result")
@_serialize_job_result
def task_result(result: TaskResult, request: Request):
    if not _valid_worker_request(result.node_name, request):
        raise HTTPException(401, "Token is not valid for this worker")
    if result.job_id == workflow_probe.JOB_ID:
        if not workflow_probe.complete(result):
            raise HTTPException(409, "Workflow probe no longer awaited")
        return {"accepted": True}
    if result.job_id == voice_dispatch.PREVIEW_JOB_ID:
        accepted = voice_dispatch.complete(
            result.task_id, result.node_name, success=result.success,
            artifacts=result.artifacts, error=result.error)
        task_queue.ack(result.task_id)
        voice_dispatch.release_worker(result.node_name, result.task_id)
        if not accepted:
            raise HTTPException(409, "Voice preview is no longer awaited")
        return {"accepted": True}
    if result.job_id == knowledge_dispatch.JOB_ID:
        done = knowledge_dispatch.finish(result.task_id, result.node_name, success=result.success,
                                         artifacts=result.artifacts)
        if done is None:
            raise HTTPException(409, "Knowledge extraction is no longer awaited")
        if done[0].get("pdf"):
            from ..pdf_knowledge import complete
            threading.Thread(target=complete, args=(result.task_id, *done), daemon=True).start()
        elif done[1] is None:
            logger.warning("Knowledge extraction failed: source_id=%s", done[0]["source_id"])
        else:  # ingest calls the module over HTTP: keep it out of the result lock
            from ..module.knowledge_extraction import ingest
            threading.Thread(target=ingest, args=done, daemon=True).start()
        return {"accepted": True}
    job = store.jobs.get(result.job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    if result.task_id in job.media_operations:
        return operation_result(job, result)
    retired = job.image_storyboard_cancelled_task_owners.get(result.task_id, [])
    if retired and (result.node_name in retired
                    or result.task_id not in job.image_storyboard_task_ids):
        return reject_cancelled_image_storyboard_result(job, result)
    if result.task_id in job.image_storyboard_task_ids:
        if (job.status not in {JobStatus.CANCELLED, JobStatus.PAUSED}
                and not result.cancelled
                and _text_task_lease(job, result.task_id, result.node_name)[0]
                and task_queue.inflight_active(result.task_id, preview_owner=result.node_name)):
            _report_gpu_outcome(job, result)
        return image_storyboard_result(job, result)
    _report_gpu_outcome(job, result)
    if job.storyboard_task_id == result.task_id:
        return storyboard_result(job, result)
    if job.script_task_id == result.task_id:
        return script_result(job, result)
    if result.task_id in job.assembly_task_ids:
        return assembly_result(job, result)
    if result.task_id in job.publish_task_ids:
        return publish_result(job, result)
    is_tts = result.task_id in job.tts_active_task_ids
    if is_tts:
        return tts_result(job, result)
    return scene_result(job, result)
