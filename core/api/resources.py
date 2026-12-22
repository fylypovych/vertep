"""Characters, Brands and Channels routes for the Vertep CORE web application."""
import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from ..configuration import BrandConfig, SAFE_ID
from ..module.navigation import require_module
from ..models import Channel, ChannelCreate, ChannelUpdate, CHANNEL_TYPES
from ..state import store

router = APIRouter()


@router.get("/api/characters/{character_id}/references/{filename}", dependencies=[require_module("characters")])
def character_reference_file(request: Request, character_id: str, filename: str, brand_id: str | None = None):
    from .characters import _call, _segment, _brand_params
    from ..character_references import _safe_reference
    if not SAFE_ID.fullmatch(character_id) or not _safe_reference(filename):
        raise HTTPException(404, "Reference not found")
    data = _call(request, "GET", f"/characters/{_segment(character_id)}/references/{_segment(filename)}",
                 params=_brand_params(brand_id), raw=True)
    return Response(data, media_type="image/png" if data.startswith(b"\x89PNG") else
                    "image/jpeg" if data.startswith(b"\xff\xd8") else "image/webp")


@router.get("/api/characters/{character_id}/usage", dependencies=[require_module("characters")])
def character_usage(character_id: str):
    if not SAFE_ID.fullmatch(character_id):
        raise HTTPException(400, "Invalid character ID")

    dependent_jobs = [
        {"job_id": job.job_id, "topic": job.topic, "status": job.status.value, "created_at": job.created_at}
        for job in store.jobs.values()
        if job.character_id == character_id
    ]

    from ..brand_store import list_brands
    dependent_brands = [{"brand_id": item["id"]} for item in _brand_call(list_brands)
                        if (item.get("metadata") or {}).get("character_id") == character_id]

    return {
        "character_id": character_id,
        "jobs": dependent_jobs,
        "brands": dependent_brands,
        "total_jobs": len(dependent_jobs),
        "total_brands": len(dependent_brands),
    }


def _brand_call(operation, *args):
    """Translate module errors into HTTP errors."""
    from ..brand_store import BrandStoreError
    try:
        return operation(*args)
    except BrandStoreError as error:
        raise HTTPException(error.status, error.detail) from error


@router.post("/api/brands", dependencies=[require_module("brands")])
def create_brand(config: BrandConfig):
    from ..brand_store import create_brand as store_create
    if not config.id:
        raise HTTPException(400, "Brand ID is required")
    if not SAFE_ID.fullmatch(config.id):
        raise HTTPException(400, "Invalid brand ID")
    return _brand_call(store_create, config.model_dump())


@router.get("/api/brands", dependencies=[require_module("brands")])
def brands(request: Request):
    from ..brand_store import list_brands
    records = _brand_call(list_brands)
    identity = getattr(request.state, "vertep_identity", None)
    if identity and identity[1] == "admin":
        return records
    allowed = getattr(request.state, "vertep_brands", None) or set()
    return [record for record in records if record.get("id") in allowed]


@router.post("/api/brands/migrate-to-module", dependencies=[require_module("brands")])
def migrate_brands_to_module():
    """Administrator: copy legacy brands/channels into the running Brands module."""
    from ..brand_store import migrate_to_module
    return _brand_call(migrate_to_module)


@router.put("/api/brands/{brand_id}", dependencies=[require_module("brands")])
def put_brand(brand_id: str, config: BrandConfig):
    from ..brand_store import update_brand
    if brand_id != config.id:
        raise HTTPException(400, "Brand ID cannot be changed")
    return _brand_call(update_brand, brand_id, config.model_dump())


@router.delete("/api/brands/{brand_id}", dependencies=[require_module("brands")])
def delete_brand(brand_id: str):
    from ..brand_store import delete_brand as store_delete, require_no_characters
    if any(job.brand_id == brand_id for job in store.jobs.values()):
        raise HTTPException(409, "Бренд використовується у завданнях")
    if not SAFE_ID.fullmatch(brand_id):
        raise HTTPException(400, "Invalid brand ID")
    _brand_call(require_no_characters, brand_id)
    _brand_call(store_delete, brand_id)
    return {"deleted": brand_id}


@router.get("/api/channels/types", dependencies=[require_module("brands")])
def channel_types():
    return sorted(CHANNEL_TYPES)


@router.get("/api/brands/{brand_id}/channels", dependencies=[require_module("brands")])
def list_brand_channels(brand_id: str):
    if not SAFE_ID.fullmatch(brand_id):
        raise HTTPException(400, "Invalid brand ID")
    from ..brand_store import list_channels
    return [ch.model_dump() for ch in _brand_call(list_channels, brand_id)]


@router.get("/api/channels/{channel_id}", dependencies=[require_module("brands")])
def get_channel(channel_id: str):
    from ..brand_store import get_channel as store_get
    channel = _brand_call(store_get, channel_id)
    if not channel:
        raise HTTPException(404, "Channel not found")
    return channel.model_dump()


def _check_channel_target(channel_type: str, target: str) -> None:
    """A brand's Telegram channel is published by the publisher bot (var.0.0.4.86)."""
    from ..publishing_settings import valid_telegram_channel
    if channel_type == "telegram" and not valid_telegram_channel(target):
        raise HTTPException(400, "Канал Telegram: @назва або числовий ідентифікатор")


@router.post("/api/brands/{brand_id}/channels", dependencies=[require_module("brands")])
def create_channel(brand_id: str, config: ChannelCreate):
    if not SAFE_ID.fullmatch(brand_id):
        raise HTTPException(400, "Invalid brand ID")
    if config.brand_id != brand_id:
        raise HTTPException(400, "Brand ID mismatch")
    if config.channel_type not in CHANNEL_TYPES:
        raise HTTPException(400, f"Invalid channel type. Allowed: {', '.join(sorted(CHANNEL_TYPES))}")
    _check_channel_target(config.channel_type, config.target)
    channel = Channel(channel_id=f"ch-{uuid.uuid4().hex[:12]}", brand_id=config.brand_id,
                      channel_type=config.channel_type, target=config.target,
                      enabled=config.enabled, metadata=config.metadata)
    from ..brand_store import create_channel as store_create_channel
    return _brand_call(store_create_channel, channel).model_dump()


@router.put("/api/channels/{channel_id}", dependencies=[require_module("brands")])
def update_channel(channel_id: str, config: ChannelUpdate):
    from ..brand_store import get_channel as store_get, update_channel as store_update
    existing = _brand_call(store_get, channel_id)
    if not existing:
        raise HTTPException(404, "Channel not found")
    if config.target is not None:
        _check_channel_target(existing.channel_type, config.target)
        existing.target = config.target
    if config.enabled is not None:
        existing.enabled = config.enabled
    if config.metadata is not None:
        existing.metadata = config.metadata
    return _brand_call(store_update, existing).model_dump()


@router.delete("/api/channels/{channel_id}", dependencies=[require_module("brands")])
def delete_channel(channel_id: str):
    from ..brand_store import delete_channel as store_delete_channel, get_channel as store_get
    existing = _brand_call(store_get, channel_id)
    if not existing:
        raise HTTPException(404, "Channel not found")
    _brand_call(store_delete_channel, channel_id)
    return {"deleted": channel_id}



@router.get("/api/channels/{channel_id}/credentials", dependencies=[require_module("brands")])
def channel_credentials(channel_id: str):
    """Which credentials a channel publishes with (values are never returned)."""
    from ..brand_store import get_channel as store_get
    from ..channel_secrets import describe
    channel = _brand_call(store_get, channel_id)
    if not channel:
        raise HTTPException(404, "Channel not found")
    return describe(channel)


@router.put("/api/channels/{channel_id}/credentials", dependencies=[require_module("brands")])
def put_channel_credentials(channel_id: str, payload: dict, request: Request):
    """Administrator: the channel's own secrets (channels belong to brands only)."""
    from ..brand_store import get_channel as store_get
    from ..channel_secrets import describe, save
    from ..module.gateway import audit
    identity = getattr(request.state, "vertep_identity", None)
    if not identity or identity[1] != "admin":
        raise HTTPException(403, "Administrator role required")
    channel = _brand_call(store_get, channel_id)
    if not channel:
        raise HTTPException(404, "Channel not found")
    if "secrets" in payload:
        try:
            names = save(channel, payload["secrets"])
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        audit("channel.credentials", "stored", channel=channel_id, names=names, actor=identity[0])
    return describe(channel)
