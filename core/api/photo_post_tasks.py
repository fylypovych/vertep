"""Authenticated node-only claim and receipt protocol for the durable photo queue."""

from base64 import b64encode
from datetime import datetime, timezone
import re
import threading
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from publishers.photo_contract import MAX_PHOTO_BYTES

from .. import brand_store
from ..module.navigation import module_ready
from ..node_registry import verify_node_token
from ..photo_post_media import PhotoMediaScope, build_photo_media_url, photo_media_config
from ..photo_post_policy import verified_destinations
from ..photo_post_queue import PhotoScheduleError
from ..photo_post_runtime import photo_delivery_enabled, photo_worker_eligible
from ..security import _valid_worker_request
from ..state import store
from ..system_state import dispatch_allowed
from .photo_posts import _posts
from .tasks import _claim_locks

router = APIRouter()
_LEASE_SECONDS = 900
_NO_STORE = {"Cache-Control": "private, no-store"}
SafeID = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,63}$")]
_STATUS_ERRORS = {"channel_rejected", "delivery_outcome_unknown", "receipt_incomplete",
                  "meta_acknowledgement_unknown", "photo_batch_invalid"}
_SCAN_LOCK = threading.Lock()
_scan_after: tuple[float, str, str] | None = None


class PhotoClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node_name: SafeID


class PhotoResult(PhotoClaim):
    brand_id: SafeID
    post_id: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    channel_id: SafeID
    attempt: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    status: Literal["published", "failed", "unknown"]
    external_id: str | None = Field(default=None, max_length=128)
    url: str | None = Field(default=None, max_length=2048)
    error: str | None = Field(default=None, max_length=128)


def _authorize(node: str, request: Request) -> None:
    identity = request.headers.get("x-vertep-token", "")
    # The shared legacy Worker token is not sufficient to receive channel secrets.
    if not identity or not verify_node_token(identity, node) or not _valid_worker_request(node, request):
        raise HTTPException(401, "Token is not valid for this worker")


def _worker(node: str) -> dict:
    return next((worker for worker in store.load_workers() if worker.get("node_name") == node), {})


def _next_candidate(queue, now):
    global _scan_after
    # Bound one poll to a single plan's authorization checks. Advance past
    # revoked or unavailable plans on the next poll rather than starving the queue.
    with _SCAN_LOCK:
        rows = queue.due_for_worker(now, limit=1, after=_scan_after)
        if not rows and _scan_after is not None:
            rows = queue.due_for_worker(now, limit=1)
        if not rows:
            _scan_after = None
            return None
        row = rows[0]
        _scan_after = (row.scheduled_at, row.brand_id, row.post_id)
        return row


def _reset_scan(candidate):
    global _scan_after
    with _SCAN_LOCK:
        if _scan_after == (candidate.scheduled_at, candidate.brand_id, candidate.post_id):
            _scan_after = None


def _claim_payload(deliveries, tokens: dict[str, str], media, claimed_at: datetime) -> dict:
    first = deliveries[0]
    output = {"brand_id": first.brand_id, "post_id": first.post_id, "caption": first.caption,
              "deliveries": []}
    if any(item.platform == "facebook" for item in deliveries):
        if not first.photo or len(first.photo) > MAX_PHOTO_BYTES:
            raise ValueError("Invalid claimed photo")
        output["jpeg_base64"] = b64encode(first.photo).decode("ascii")
    for item in deliveries:
        data = {"channel_id": item.channel_id, "platform": item.platform, "target": item.target,
                "attempt": item.attempt, "task_token": tokens[item.channel_id]}
        if item.platform == "instagram":
            if media is None:
                raise ValueError("Instagram media is not configured")
            now = int(claimed_at.timestamp())
            data.update(media_origin=media.origin, image_url=build_photo_media_url(
                origin=media.origin, key=media.key, now=now, lease_expires_at=now + _LEASE_SECONDS,
                scope=PhotoMediaScope(item.brand_id, item.post_id, item.channel_id, item.attempt),
            ))
        output["deliveries"].append(data)
    return output


@router.post("/api/tasks/claim/photo-post", include_in_schema=False)
def claim_photo_post(body: PhotoClaim, request: Request) -> JSONResponse:
    _authorize(body.node_name, request)
    nothing = JSONResponse({"photo_batch": None}, headers=_NO_STORE)
    if not photo_delivery_enabled() or not dispatch_allowed() or not module_ready("publisher"):
        return nothing
    if not photo_worker_eligible(_worker(body.node_name), idle=True):
        return nothing
    queue = _posts()
    if queue.has_live_worker_claim(body.node_name, datetime.now(timezone.utc)):
        return nothing
    media = photo_media_config()
    candidate = _next_candidate(queue, datetime.now(timezone.utc))
    if candidate is not None:
        # External verification never holds the queue transaction or the node's claim lock.
        try:
            destinations, approval_required, tokens = verified_destinations(
                candidate.brand_id, [item.channel_id for item in candidate.destinations],
                instagram_media_ready=media is not None,
            )
        except (PhotoScheduleError, brand_store.BrandStoreError):
            return nothing
        if set(destinations) != set(candidate.destinations):
            return nothing
        with _claim_locks.setdefault(body.node_name, threading.Lock()):
            _authorize(body.node_name, request)
            if (not photo_delivery_enabled() or not dispatch_allowed() or not module_ready("publisher")
                    or not photo_worker_eligible(_worker(body.node_name), idle=True)):
                return nothing
            now = datetime.now(timezone.utc)
            deliveries = queue.claim_for_worker(body.node_name, candidate, now,
                                                lease_seconds=_LEASE_SECONDS,
                                                approval_required=approval_required)
            if not deliveries:
                return nothing
            try:
                payload = _claim_payload(deliveries, tokens, media, now)
            except ValueError:
                # No payload reached the worker, so these failures are safe to retry.
                for item in deliveries:
                    queue.finish_for_worker(body.node_name, item.brand_id, item.post_id,
                                            item.channel_id, item.attempt, "failed", error="photo_batch_invalid")
                return nothing
            worker = _worker(body.node_name)
            worker["status"] = "BUSY"
            store.workers[body.node_name] = worker
            store.save_worker(worker)
            _reset_scan(candidate)
            return JSONResponse({"photo_batch": payload}, headers=_NO_STORE)
    return nothing


def _safe_url(value: str | None) -> str | None:
    try:
        url = urlsplit(value or "")
        port = url.port
    except ValueError:
        return None
    if (url.scheme == "https" and url.hostname in {"facebook.com", "www.facebook.com", "instagram.com", "www.instagram.com"}
            and port in (None, 443) and url.username is None and url.password is None and not url.fragment):
        return value
    return None


@router.post("/api/tasks/result/photo-post", include_in_schema=False)
def finish_photo_post(body: PhotoResult, request: Request) -> JSONResponse:
    _authorize(body.node_name, request)
    # Existing leases may be acknowledged during a drain or after the module is disabled.
    error = body.error if body.error in _STATUS_ERRORS else None
    if body.status == "published" and not re.fullmatch(r"[0-9]+(?:_[0-9]+)?", body.external_id or ""):
        raise HTTPException(422, "Invalid photo publication receipt")
    if not _posts().finish_for_worker(
        body.node_name, body.brand_id, body.post_id, body.channel_id, body.attempt, body.status,
        external_id=body.external_id if body.status == "published" else None,
        url=_safe_url(body.url) if body.status == "published" else None,
        error=error if body.status != "published" else None,
    ):
        raise HTTPException(409, "Photo delivery attempt does not match")
    return JSONResponse({"accepted": True}, headers=_NO_STORE)
