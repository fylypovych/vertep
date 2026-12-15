"""Read-only projection of Production Jobs for #616, using CORE state and brand RBAC."""

from collections import defaultdict
from datetime import datetime, timezone
import os

from fastapi import APIRouter, HTTPException, Query, Request, Response

from ..models import JobStatus
from ..node_registry import registered_nodes
from ..state import store

router = APIRouter()

LANE_STATES = {
    "planned": ("NEW", "WAITING_FOR_SYSTEM", "SCRIPT_QUEUED", "STORYBOARD_QUEUED",
                "SCRIPT_READY", "SCRIPT_APPROVED", "STORYBOARD_APPROVED", "ASSETS_READY",
                "TTS_READY", "VIDEO_READY", "VIDEO_APPROVED", "READY"),
    "active": ("SCRIPTING", "SCRIPT_GENERATING", "STORYBOARD_GENERATING", "ASSET_GENERATION",
               "TTS_GENERATING", "VIDEO_GENERATION", "ASSEMBLY", "PUBLISHING"),
    "decision": ("SCRIPT_PENDING_APPROVAL", "STORYBOARD_PENDING_APPROVAL", "STORYBOARD_READY",
                 "VIDEO_PENDING_APPROVAL", "PENDING_APPROVAL", "SCRIPT_REVISION_REQUESTED",
                 "STORYBOARD_REVISION_REQUESTED", "VIDEO_REVISION_REQUESTED", "STORYBOARD_REJECTED", "PAUSED"),
    "terminal": ("PUBLISHED", "CANCELLED"),
    "failed": ("SCRIPT_FAILED", "STORYBOARD_FAILED", "VIDEO_FAILED", "FAILED"),
}
STATUS_LANE = {status: lane for lane, states in LANE_STATES.items() for status in states}


def _stamp(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
    except (TypeError, ValueError):
        return None


def _current_task_ids(job):
    ids = {job.active_task_id, job.script_task_id, job.storyboard_task_id, job.assembly_task_id}
    for mapping in (job.active_task_ids, job.tts_active_task_ids, job.image_storyboard_task_ids,
                    job.publish_task_ids):
        ids.update(mapping.values())
    ids.update(job.assembly_task_ids)
    ids.update(scene.task_id for scene in job.scenes)
    return (ids - {None, ""}).difference(job.completed_task_ids)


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
                    "status": value, "updated_at": stamp, "worker": None}
            buckets[lane].append((card, _current_task_ids(job) if lane == "active" else set()))
    return buckets, sorted(brands)


def _worker_matches(active, now):
    if not active:
        return {}
    timeout = int(os.getenv("HEARTBEAT_TIMEOUT", "45"))
    revoked = {row["node_id"] for row in registered_nodes()
               if row.get("revoked_at") or row.get("status") == "REVOKED"}
    matches = defaultdict(set)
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
        matches[job_id].add(name)
    return {job_id: {"node_name": next(iter(names))} for job_id, names in matches.items() if len(names) == 1}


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
        card["worker"] = matches.get(card["job_id"])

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
