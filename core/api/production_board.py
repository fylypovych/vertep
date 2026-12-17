"""Read-only projection of Production Jobs for #616, using CORE state and brand RBAC."""

from collections import defaultdict
import hashlib
import json
from datetime import datetime, timezone
import os

from fastapi import APIRouter, HTTPException, Query, Request, Response

from ..logging_config import secret_redact
from ..models import JobStatus, StageStatus
from ..node_registry import registered_nodes
from ..orchestration import restart_task_ids
from ..state import store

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


def _snapshot(allowed, brand_id, status_filter, q):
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


def _worker_matches(active, now):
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
            [{"task_id": task_id, "node_name": worker[1]} for task_id, worker in confirmed[:6]],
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
