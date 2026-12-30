"""Brand-scoped import and schedule management for Publisher photo posts (#636)."""

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from io import BytesIO
from typing import Annotated
from zipfile import ZipFile

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool

from publishers.photo_contract import MAX_PHOTO_DESTINATIONS

from .. import brand_store
from ..configuration import SAFE_ID
from ..module.navigation import require_module
from modules.publisher.photo_post_store import process_import
from modules.publisher.photo_post_import import (
    ARCHIVE_LIMIT, DOCUMENT_LIMIT, IMAGE_LIMIT, MAX_ROWS, PhotoImportError, photo_name, single_post, verify_jpeg,
)
from ..photo_post_policy import destination_plan, verified_destinations
from ..photo_post_queue import Destination, PhotoSchedule, PhotoScheduleError
from ..state import store

router = APIRouter(prefix="/api/publisher/photo-posts", dependencies=[require_module("publisher")])


def _posts() -> PhotoSchedule:
    return PhotoSchedule(store.root / ".publisher-photo-posts.sqlite3")


def _brand(request: Request, brand_id: str) -> None:
    if getattr(request.state, "vertep_identity", None) is None:
        raise HTTPException(401, "Authentication required")
    brands = getattr(request.state, "vertep_brands", set())
    if not SAFE_ID.fullmatch(brand_id) or (brands is not None and brand_id not in brands):
        raise HTTPException(403, "Brand access required")
    try:
        brand = brand_store.get_brand(brand_id)
    except brand_store.BrandStoreError as error:
        raise HTTPException(error.status, error.detail) from error
    if not brand or not brand.get("enabled", True):
        raise HTTPException(404, "Active brand not found")


async def _read(upload: UploadFile, limit: int) -> bytes:
    if upload.size is not None and upload.size > limit:
        raise HTTPException(413, "Upload exceeds the import limit")
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, "Upload exceeds the import limit")
    return data


async def _photos(images: UploadFile | None, image_files: list[UploadFile] | None) -> bytes:
    if (images is None) == (not image_files):
        raise HTTPException(422, "Send exactly one of a photo archive or a photo folder")
    if images is not None:
        return await _read(images, ARCHIVE_LIMIT)
    if len(image_files) > MAX_ROWS:
        raise HTTPException(413, "Too many photos")
    total = 0
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for i, photo in enumerate(image_files):
            data = await _read(photo, IMAGE_LIMIT)
            total += len(data)
            if total > ARCHIVE_LIMIT:
                raise HTTPException(413, "Photo folder exceeds the import limit")
            filename = (photo.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
            if not filename:
                raise HTTPException(422, "A photo in the folder has no filename")
            archive.writestr(f"{i}/{filename}", data)
    return buffer.getvalue()


def _process(brand_id: str, document: bytes, images: bytes, save: bool) -> dict:
    try:
        return process_import(_posts(), brand_id, document, images, save)
    except PhotoImportError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/import/preview")
async def preview(request: Request, brand_id: Annotated[str, Form()],
                  document: Annotated[UploadFile, File()], images: Annotated[UploadFile | None, File()] = None,
                  image_files: Annotated[list[UploadFile] | None, File()] = None):
    await run_in_threadpool(_brand, request, brand_id)
    return await run_in_threadpool(_process, brand_id, await _read(document, DOCUMENT_LIMIT),
                                   await _photos(images, image_files), False)


@router.post("/import/commit")
async def commit(request: Request, brand_id: Annotated[str, Form()],
                 document: Annotated[UploadFile, File()], images: Annotated[UploadFile | None, File()] = None,
                 image_files: Annotated[list[UploadFile] | None, File()] = None):
    await run_in_threadpool(_brand, request, brand_id)
    return await run_in_threadpool(_process, brand_id, await _read(document, DOCUMENT_LIMIT),
                                   await _photos(images, image_files), True)


@router.get("")
def drafts(request: Request, brand_id: str):
    _brand(request, brand_id)
    return {"items": _posts().list(brand_id), "scheduling_available": _delivery_readiness() is not None}


@router.get("/{draft_id}/photo")
def draft_photo(request: Request, draft_id: str, brand_id: str):
    _brand(request, brand_id)
    photo = _posts().photo(brand_id, draft_id)
    if photo is None:
        raise HTTPException(404, "Photo draft not found")
    return Response(content=photo, media_type="image/jpeg", headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })


DraftID = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
ChannelID = Annotated[str, Field(min_length=1, max_length=64)]


@router.post("")
async def create(request: Request, brand_id: Annotated[str, Form()], text: Annotated[str, Form()],
                 photo: Annotated[UploadFile, File()]):
    """A post typed in the panel becomes the same draft as an imported one."""
    await run_in_threadpool(_brand, request, brand_id)
    data = await _read(photo, IMAGE_LIMIT)
    try:
        row = await run_in_threadpool(single_post, text, photo.filename or "", data)
    except PhotoImportError as error:
        raise HTTPException(422, str(error)) from error
    return {"id": await run_in_threadpool(_posts().add, brand_id, row)}


@router.post("/{draft_id}/photo")
async def replace_photo(request: Request, draft_id: DraftID, brand_id: Annotated[str, Form()],
                        photo: Annotated[UploadFile, File()]):
    await run_in_threadpool(_brand, request, brand_id)
    data = await _read(photo, IMAGE_LIMIT)
    try:
        await run_in_threadpool(verify_jpeg, data)
        new_id = await run_in_threadpool(_posts().replace_photo, brand_id, draft_id,
                                         photo_name(photo.filename or ""), data)
    except PhotoImportError as error:
        raise HTTPException(422, str(error)) from error
    except PhotoScheduleError as error:
        raise _schedule_error(error) from error
    return {"id": new_id}


class BrandChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    brand_id: str = Field(max_length=64)


class DraftSet(BrandChange):
    ids: list[DraftID] = Field(min_length=1, max_length=MAX_ROWS)


class ScheduleChange(DraftSet):
    channel_ids: list[ChannelID] = Field(min_length=1, max_length=MAX_PHOTO_DESTINATIONS)
    scheduled_at: AwareDatetime

    @field_validator("scheduled_at", mode="before")
    @classmethod
    def validate_iso_datetime(cls, value):
        if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?(Z|[+-]\d{2}:\d{2})", value
        ):
            raise ValueError("scheduled_at must be an ISO 8601 timestamp with an explicit UTC offset")
        return value


class RetryChange(BrandChange):
    channel_id: ChannelID


@dataclass(frozen=True)
class DeliveryReadiness:
    """Transport readiness. Runtime authorization is checked on the exact requested channel."""
    targets: frozenset[Destination] | None
    instagram_media_ready: bool


def _delivery_readiness() -> DeliveryReadiness | None:
    from ..photo_post_media import photo_media_config
    from ..photo_post_runtime import photo_transport_ready

    if not photo_transport_ready():
        return None
    return DeliveryReadiness(targets=None, instagram_media_ready=photo_media_config() is not None)


def _destinations(brand_id: str, channel_ids: list[str]) -> tuple[list[Destination], bool]:
    ready = _delivery_readiness()
    if ready is None:
        raise HTTPException(503, "photo_post_delivery_unavailable")
    if ready.targets is None:
        choices, approval_required, _ = verified_destinations(
            brand_id, channel_ids, instagram_media_ready=ready.instagram_media_ready,
        )
        return choices, approval_required
    choices, approval_required = destination_plan(
        brand_id, channel_ids, instagram_media_ready=ready.instagram_media_ready,
    )
    if any(item not in ready.targets for item in choices):
        raise HTTPException(409, "channel_permissions_not_verified")
    return choices, approval_required


def _schedule_error(error: PhotoScheduleError | brand_store.BrandStoreError) -> HTTPException:
    if isinstance(error, brand_store.BrandStoreError):
        return HTTPException(error.status, error.detail)
    code = str(error)
    http_status = 404 if code == "draft_not_found" else 503 if code == "publication_policy_unavailable" else 409
    return HTTPException(http_status, code)


@router.post("/approve")
def approve(request: Request, body: DraftSet):
    _brand(request, body.brand_id)
    try:
        _posts().approve(body.brand_id, body.ids, request.state.vertep_identity[0], datetime.now(timezone.utc))
    except PhotoScheduleError as error:
        raise _schedule_error(error) from error
    return {"approved_ids": body.ids}


@router.post("/schedule")
def schedule(request: Request, body: ScheduleChange):
    _brand(request, body.brand_id)
    try:
        destinations, approval_required = _destinations(body.brand_id, body.channel_ids)
        _posts().schedule(
            body.brand_id, body.ids, destinations, body.scheduled_at, datetime.now(timezone.utc),
            approval_required=approval_required,
        )
    except (PhotoScheduleError, brand_store.BrandStoreError) as error:
        raise _schedule_error(error) from error
    return {"scheduled_ids": body.ids, "scheduled_at": body.scheduled_at.isoformat()}


@router.post("/{draft_id}/cancel")
def cancel(request: Request, draft_id: DraftID, body: BrandChange):
    _brand(request, body.brand_id)
    try:
        _posts().cancel(body.brand_id, draft_id)
    except PhotoScheduleError as error:
        raise _schedule_error(error) from error
    return {"id": draft_id, "state": "cancelled"}


@router.post("/{draft_id}/retry")
def retry(request: Request, draft_id: DraftID, body: RetryChange):
    _brand(request, body.brand_id)
    try:
        destinations, approval_required = _destinations(body.brand_id, [body.channel_id])
        _posts().retry_failed(
            body.brand_id, draft_id, body.channel_id, expected=destinations[0],
            approval_required=approval_required,
        )
    except (PhotoScheduleError, brand_store.BrandStoreError) as error:
        raise _schedule_error(error) from error
    return {"id": draft_id, "channel_id": body.channel_id, "status": "pending"}
