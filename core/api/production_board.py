"""Read-only projection of Production Jobs for #616, using CORE state and brand RBAC."""

from collections import defaultdict
import hashlib
import json
from datetime import datetime, timezone
from time import time
import os

from fastapi import APIRouter, HTTPException, Query, Request, Response

from ..logging_config import secret_redact
from ..models import JobStatus, StageStatus
from ..node_registry import registered_nodes
from ..orchestration import restart_task_ids
from ..state import store, task_queue

router = APIRouter()

LANE_STATES = {
    "planned": ("NEW", "WAITING_FOR_SYSTEM", "SCRIPT_QUEUED", "STORYBOARD_QUEUED",
                "SCRIPT_READY", "ASSETS_READY", "TTS_READY", "VIDEO_READY", "PAUSED"),
    "active": ("SCRIPTING", "SCRIPT_GENERATING", "STORYBOARD_GENERATING", "ASSET_GENERATION",
               "TTS_GENERATING", "VIDEO_GENERATION", "ASSEMBLY", "PUBLISHING",
               "SCRIPT_APPROVED", "STORYBOARD_APPROVED", "VIDEO_APPROVED", "READY"),
    "decision": ("SCRIPT_PENDING_APPROVAL", "STORYBOARD_PENDING_APPROVAL", "STORYBOARD_READY",
                 "VIDEO_PENDING_APPROVAL", "PENDING_APPROVAL", "SCRIPT_REVISION_REQUESTED",
                 "STORYBOARD_REVISION_REQUESTED", "VIDEO_REVISION_REQUESTED", "STORYBOARD_REJECTED"),
    "terminal": ("PUBLISHED", "CANCELLED"),
    "failed": ("SCRIPT_FAILED", "STORYBOARD_FAILED", "VIDEO_FAILED", "FAILED"),
}
STATUS_LANE = {status: lane for lane, states in LANE_STATES.items() for status in states}


def board_action_revision(job):
    """Opaque precondition tied to the observed Job in the CORE store."""
    event = job.event_log[-1].timestamp if job.event_log else job.created_at
    state = (job.job_id, job.brand_id, job.status, job.version, job.retries,
             len(job.event_log), event)
    return '"' + hashlib.sha256(json.dumps(state).encode()).hexdigest() + '"'


def _stamp(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
    except (TypeError, ValueError):
        return None


def _current_task_ids(job):
    # The orchestration dictionaries are keyed by TASK ID; their values are
    # scene/channel/version labels. Share the canonical reference traversal.
    return set(restart_task_ids(job)).difference(job.completed_task_ids)


def _progress(job):
    running = [stage for stage in job.stages.values() if stage.status == StageStatus.RUNNING]
    value = {}
    if len(running) == 1:
        stage = running[0]
        value["stage"] = stage.name.value
        if stage.attempts and stage.attempts[-1].status == "RUNNING":
            value["attempt"] = stage.attempts[-1].attempt
    if job.scenes:
        value["ready_scenes"] = sum(scene.status == StageStatus.READY for scene in job.scenes)
        value["total_scenes"] = len(job.scenes)
    return value


def _failure(job, status):
    # Do not parse the legacy event message. The last structured transition
    # separates this failure from earlier attempts of the same job.
    event = next((item for item in reversed(job.event_log) if item.type == "status"), None)
    if event is None or event.state != status:
        return None
    value = {"status": status, "at": event.timestamp}
    if event.attempt is not None:
        value["attempt"] = event.attempt
    if event.error:
        summary = " ".join(secret_redact(event.error).split())[:180]
        if summary:
            value["summary"] = summary
    return value


def _preview(job):
    """The first frame of the active storyboard, else the newest generated image."""
    active = next((item for item in job.storyboards if item.version == job.active_storyboard_version), None)
    frame = next((scene.image_artifact_id for scene in active.scenes if scene.image_artifact_id), None) if active else None
    return frame or next((item.artifact_id for item in reversed(job.artifacts) if item.kind != "input"
                          and item.mime_type in {"image/png", "image/jpeg", "image/webp"}), None)


def _snapshot(allowed, brand_id, status_filter, q, *, studio=False):
    # Apply brand authorization before counting, worker matching, pagination or
    # exposing brand choices. Keep only the handful of promised projection fields.
    buckets = {lane: [] for lane in (*LANE_STATES, "unknown")}
    brands = set()
    with store.lock:
        for job in store.jobs.values():
            if allowed is not None and job.brand_id not in allowed:
                continue
            brands.add(job.brand_id)
            value = job.status.value if isinstance(job.status, JobStatus) else str(job.status)
            if (brand_id and job.brand_id != brand_id) or (status_filter and status_filter != value):
                continue
            if q and q not in job.job_id.casefold() and q not in job.topic.casefold():
                continue
            lane = STATUS_LANE.get(value, "unknown")
            stamp = (job.event_log[-1].timestamp if job.event_log else job.created_at)
            card = {"job_id": job.job_id, "topic": job.topic, "brand_id": job.brand_id,
                    "status": value, "updated_at": stamp, "worker": None,
                    "action_revision": board_action_revision(job)}
            preview = None if studio else _preview(job)
            if preview:
                card["preview_artifact_id"] = preview
            if studio:
                card.update(lane=lane, character_ids=_character_ids(job),
                            tasks=_studio_task_rows(job),
                            channels=[{"channel": key, "status": receipt.get("status", "UNKNOWN"),
                                       "version": receipt.get("video_version")}
                                      for key, receipt in sorted(job.publication_results.items())])
            if lane == "active":
                progress = _progress(job)
                if progress:
                    card["progress"] = progress
            elif lane == "failed":
                failure = _failure(job, value)
                if failure:
                    card["failure"] = failure
            buckets[lane].append((card, _current_task_ids(job) if lane == "active" else set()))
    return buckets, sorted(brands)


def _worker_matches(active, now, limit=6):
    if not active:
        return {}
    timeout = int(os.getenv("HEARTBEAT_TIMEOUT", "45"))
    revoked = {row["node_id"] for row in registered_nodes()
               if row.get("revoked_at") or row.get("status") == "REVOKED"}
    matches = defaultdict(lambda: defaultdict(set))
    for worker in store.load_workers():
        job_id, task_id = worker.get("current_job"), worker.get("current_task")
        if job_id not in active or task_id not in active[job_id]:
            continue
        name = worker.get("node_name")
        if not name or (worker.get("node_id") or name) in revoked or worker.get("status") != "BUSY":
            continue
        stamp = _stamp(worker.get("last_seen"))
        if stamp is None or not 0 <= (now - stamp).total_seconds() <= timeout:
            continue
        matches[job_id][task_id].add((worker.get("node_id") or name, name))
    result = {}
    for job_id, tasks in matches.items():
        # A conflicting heartbeat for one task is not assignment evidence.
        confirmed = [(task_id, next(iter(names))) for task_id, names in sorted(tasks.items()) if len(names) == 1]
        workers = {worker for _, worker in confirmed}
        result[job_id] = (
            [{"task_id": task_id, "node_name": worker[1]} for task_id, worker in confirmed[:limit]],
            {"node_name": next(iter(workers))[1]} if len(workers) == 1 and len(confirmed) == len(tasks) else None,
        )
    return result


@router.get("/api/production/task-board")
def production_task_board(
    request: Request,
    response: Response,
    brand_id: str | None = Query(None, max_length=64),
    status: str | None = Query(None, max_length=64),
    q: str | None = Query(None, max_length=200),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    _, allowed = _production_scope(request, brand_id)

    response.headers["Cache-Control"] = "private, no-store"
    now = datetime.now(timezone.utc)
    buckets, brands = _snapshot(allowed, brand_id, status, (q or "").strip().casefold())
    # Operations such as retry/cancel and stale-worker recovery belong to the
    # existing write paths. This route never changes Jobs, workers, or queues.
    def page(items):
        minimum = datetime.min.replace(tzinfo=timezone.utc)
        ordered = sorted(items, key=lambda row: (_stamp(row[0]["updated_at"]) or minimum, row[0]["job_id"]),
                         reverse=True)
        return ordered[offset:offset + limit]

    pages = {lane: page(items) for lane, items in buckets.items()}
    active = {card["job_id"]: ids for card, ids in pages["active"] if ids}
    matches = _worker_matches(active, now)
    for card, _ in pages["active"]:
        assignments, worker = matches.get(card["job_id"], ([], None))
        card["worker"] = worker
        if assignments:
            card["assignments"] = assignments

    return {
        "lanes": [{"id": lane, "total": len(buckets[lane]), "cards": [card for card, _ in pages[lane]]}
                  for lane in LANE_STATES],
        "unknown": {"total": len(buckets["unknown"]), "cards": [card for card, _ in pages["unknown"]]},
        "brand_ids": brands,
        "statuses": list(STATUS_LANE),
        "observed_at": now.isoformat(),
        "limit": limit,
        "offset": offset,
    }


def _production_scope(request, brand_id):
    identity = getattr(request.state, "vertep_identity", None)
    if not identity or identity[1] not in {"admin", "moderator"}:
        raise HTTPException(401, "Authentication required")
    if identity[1] == "admin":
        allowed = None
    else:
        scope = getattr(request.state, "vertep_brands", None)
        allowed = scope if isinstance(scope, set) else set()
    if brand_id and allowed is not None and brand_id not in allowed:
        raise HTTPException(403, "Brand not allowed")

    return identity, allowed


def _character_ids(job):
    ids = [job.character_id]
    active = next((b for b in job.storyboards if b.version == job.active_storyboard_version), None)
    if active and active.approved_script is not None:
        script = active.approved_script
    else:
        script = job.script or {}
    for scene in script.get("scenes", []):
        if not isinstance(scene, dict) or not isinstance(scene.get("characters"), list):
            continue
        ids.extend(cid for cid in scene["characters"] if isinstance(cid, str) and cid)
    return list(dict.fromkeys(cid for cid in ids if cid))


def _studio_task_rows(job):
    refs = {task: {} for task in sorted(_current_task_ids(job))}
    for task, stage, attempt, version in (
        (job.script_task_id, "script", job.script_attempt, job.version),
        (job.storyboard_task_id, "storyboard", job.storyboard_attempt, job.active_storyboard_version),
    ):
        if task in refs:
            refs[task].update(stage=stage, attempt=attempt, version=version)
    for task, version in job.assembly_task_ids.items():
        if task in refs:
            refs[task].update(stage="assembly", attempt=job.assembly_attempt, version=version)
    for task, channel in job.publish_task_ids.items():
        if task in refs:
            refs[task].update(stage="publish", channel=channel, version=job.active_video_version)
    for task, scene_id in job.tts_active_task_ids.items():
        if task in refs:
            refs[task].update(stage="tts", scene_id=scene_id, attempt=job.tts_attempts.get(scene_id))
    for task, versions in job.image_storyboard_task_versions.items():
        if task in refs:
            refs[task].update(stage="image", version=versions.get("image_version"))
    for scene in job.scenes:
        if scene.task_id in refs:
            current = scene.attempts[-1] if scene.attempts else None
            refs[scene.task_id].update(scene_id=scene.scene_id,
                                       attempt=current.attempt if current else None)
    return [{"task_id": task, "stage": None, "status": "UNKNOWN", "scene_id": None,
             "attempt": None, "version": None, "worker": None, **details}
            for task, details in refs.items()]


def _studio_workflows(identity, allowed, brand_id):
    from ..workflow.access import can_access
    from ..workflow.runtime import workflow_runtime

    instance = workflow_runtime()
    if instance is None:
        return []
    engine = instance.engine
    actor, role = identity
    result = []
    # Observe the engine under its lock; never tick or dispatch from a view.
    with engine._lock:
        for job_id, job in sorted(engine._jobs.items()):
            if job.get("execution_mode") == "legacy":
                continue
            params = job.get("params") or {}
            brand = params.get("brand_id")
            if not isinstance(brand, str) or (brand_id and brand_id != brand):
                continue
            if (allowed is not None and brand not in allowed) or not can_access(
                job, principal=role, actor=actor, brands=allowed,
            ):
                continue
            ids = params.get("character_ids") or []
            if not isinstance(ids, list):
                ids = []
            ids = [cid for cid in [params.get("character_id"), *ids] if isinstance(cid, str) and cid]
            tasks = []
            for key, row in job.get("tasks", {}).items():
                state = row.get("status", "UNKNOWN")
                worker = None
                if state == "RUNNING":
                    dispatch_id, worker_id, lease_id = (row.get(k) for k in ("dispatch_id", "worker_id", "lease_id"))
                    if (row.get("delivery_started") is True
                            and (row.get("deadline") or 0) > time()
                            and all((dispatch_id, worker_id, lease_id))
                            and engine.dispatcher.owns_lease(dispatch_id, worker_id, lease_id)):
                        worker = worker_id
                    else:
                        state = "UNKNOWN"
                elif row.get("approval") == "PENDING" and row.get("status") in {"COMPLETED", "WAITING_APPROVAL"}:
                    state = "WAITING_APPROVAL"
                tasks.append({"task_id": key, "stage": row.get("type"), "status": state,
                              "attempt": row.get("attempts"), "version": row.get("revision"),
                              "dependencies": list(row.get("dependencies", [])),
                              "scene_id": None, "worker": worker})
            status = job.get("status", "UNKNOWN")
            result.append({"job_id": job_id, "brand_id": brand, "source": "workflow",
                           "topic": str(params.get("topic") or job.get("definition", {}).get("name") or job_id),
                           "lane": {"NEW": "planned", "IN_PROGRESS": "active", "RUNNING": "active", "COMPLETED": "terminal",
                                    "CANCELLED": "terminal", "FAILED": "failed",
                                    "PAUSED": "decision"}.get(status, "unknown"),
                           "status": status, "character_ids": list(dict.fromkeys(ids)),
                           "tasks": tasks, "channels": []})
    return result


@router.get("/api/production/virtual-studio")
def virtual_studio(request: Request, response: Response,
                   brand_id: str | None = Query(None, max_length=64)):
    identity, allowed = _production_scope(request, brand_id)
    response.headers["Cache-Control"] = "private, no-store"
    now = datetime.now(timezone.utc)
    buckets, _ = _snapshot(allowed, brand_id, None, "", studio=True)
    jobs = [card for items in buckets.values() for card, _ in items]
    active = {card["job_id"]: {task["task_id"] for task in card["tasks"]}
              for card in jobs if card["lane"] == "active" and card["tasks"]}
    matches = _worker_matches(active, now, limit=None)
    # Index only task IDs already authorized by the shared projection.
    visible_ids = {t["task_id"] for c in jobs for t in c["tasks"]}
    queued = {(t.get("job_id"), t.get("task_id")): t for t in task_queue.ready_tasks()
              if t.get("task_id") in visible_ids} if visible_ids else {}
    inflight = {(t.get("job_id"), t.get("task_id")): t for t in task_queue.inflight_tasks()
                if t.get("task_id") in visible_ids} if visible_ids else {}
    for card in jobs:
        assignments, _ = matches.get(card["job_id"], ([], None))
        workers = {item["task_id"]: item["node_name"] for item in assignments}
        for task in card["tasks"]:
            tid = task["task_id"]
            if tid in workers:
                task.update(status="RUNNING", worker=workers[tid])
            elif (card["job_id"], tid) in queued:
                task["status"] = "QUEUED"
            identity_key = card["job_id"], tid
            payload = inflight.get(identity_key) or queued.get(identity_key, {})
            for field in ("scene_id", "attempt", "version"):
                if task[field] is None:
                    task[field] = payload.get(field)
            if not task["stage"]:
                task["stage"] = payload.get("task") or payload.get("task_type")
        if card["lane"] == "active" and not any(task["status"] == "RUNNING" for task in card["tasks"]):
            if not card["tasks"] or any(task["status"] == "UNKNOWN" for task in card["tasks"]):
                card["lane"] = "unknown"
        # This view never exposes write preconditions or task payloads.
        card.pop("action_revision", None)
        card.pop("failure", None)
        card.pop("worker", None)
    return {"observed_at": now.isoformat(),
            "jobs": jobs + _studio_workflows(identity, allowed, brand_id)}
