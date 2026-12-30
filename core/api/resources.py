"""Characters, Brands and Channels routes for the Vertep CORE web application."""
import base64
import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from PIL import Image
from starlette.concurrency import run_in_threadpool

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


def _character_dependencies(character_id: str, brands: set[str] | None = None) -> dict:
    """CORE owns the Job associations; Brands owns roster membership."""
    if not SAFE_ID.fullmatch(character_id):
        raise HTTPException(400, "Invalid character ID")

    dependent_jobs = [
        {"job_id": job.job_id, "topic": job.topic, "status": job.status.value, "created_at": job.created_at}
        for job in store.jobs.values()
        if job.character_id == character_id and (brands is None or job.brand_id in brands)
    ]

    from ..brand_store import list_brands
    dependent_brands = []
    for item in _brand_call(list_brands):
        if brands is not None and item["id"] not in brands:
            continue
        metadata = item.get("metadata") or {}
        roster = metadata.get("character_roster_ids")
        if (metadata.get("character_id") == character_id
                or (isinstance(roster, list) and character_id in roster)):
            dependent_brands.append({"brand_id": item["id"]})

    return {
        "character_id": character_id,
        "jobs": dependent_jobs,
        "brands": dependent_brands,
        "total_jobs": len(dependent_jobs),
        "total_brands": len(dependent_brands),
    }


@router.get("/api/characters/{character_id}/usage", dependencies=[require_module("characters")])
def character_usage(character_id: str, request: Request):
    """Legacy user route; never disclose other brands' Job or roster metadata."""
    from .characters import _call, _segment
    if not SAFE_ID.fullmatch(character_id):
        raise HTTPException(400, "Invalid character ID")
    identity = getattr(request.state, "vertep_identity", None)
    if not identity:
        raise HTTPException(401, "Authentication required")
    if identity[1] == "admin":
        return _character_dependencies(character_id)
    brands = getattr(request.state, "vertep_brands", set()) or set()
    profile = _call(request, "GET", f"/characters/{_segment(character_id)}")
    if not isinstance(profile, dict) or profile.get("owner_brand_id") not in brands:
        raise HTTPException(403, "Character owner access required")
    return _character_dependencies(character_id, brands)


@router.get("/api/modules/self/characters/{character_id}/usage")
def module_character_usage(character_id: str, request: Request):
    """Narrow token-verified callback for Characters, not a user-auth bypass.

    A delete must account for *all* references including foreign brands, while
    the module and its UI need only the totals, not other brands' Job data.
    """
    from ..module import gateway
    caller = gateway._caller_module(request, gateway._registry())
    if (caller is None or caller.module_id != "characters"
            or "characters.read" not in caller.manifest.permissions):
        gateway.audit("module.characters.usage", "denied", module=getattr(caller, "module_id", None))
        raise HTTPException(403, "Characters usage permission required")
    usage = _character_dependencies(character_id)
    gateway.audit("module.characters.usage", "allowed", module=caller.module_id, character=character_id)
    return {key: usage[key] for key in ("character_id", "total_jobs", "total_brands")}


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


def _save_brand_logo(brand_id: str, logo: str | None) -> dict:
    from ..brand_store import get_brand, update_brand
    if not SAFE_ID.fullmatch(brand_id):
        raise HTTPException(400, "Invalid brand ID")
    brand = _brand_call(get_brand, brand_id)
    if not brand:
        raise HTTPException(404, "Brand not found")
    metadata = {key: value for key, value in (brand.get("metadata") or {}).items() if key != "logo"}
    if logo:
        metadata["logo"] = logo
    return _brand_call(update_brand, brand_id, {"metadata": metadata})


@router.put("/api/brands/{brand_id}/logo", dependencies=[require_module("brands")])
async def put_brand_logo(brand_id: str, request: Request):
    """The picture is cleaned and reduced like a profile avatar; the Brands module owns it."""
    from .auth import _AVATAR_MAX_BYTES, _AVATAR_MIME_FORMATS, _normalize_avatar
    expected = _AVATAR_MIME_FORMATS.get(request.headers.get("content-type", "").split(";", 1)[0].strip().lower())
    if not expected:
        raise HTTPException(415, "Зображення бренду має бути PNG, JPEG або WebP")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > _AVATAR_MAX_BYTES:
            raise HTTPException(413, "Зображення бренду має бути не більше 2 МБ")
        data.extend(chunk)
    try:
        png = await run_in_threadpool(_normalize_avatar, bytes(data), expected)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise HTTPException(422, "Не вдалося прочитати зображення бренду") from error
    logo = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    return await run_in_threadpool(_save_brand_logo, brand_id, logo)


@router.delete("/api/brands/{brand_id}/logo", dependencies=[require_module("brands")])
def delete_brand_logo(brand_id: str):
    return _save_brand_logo(brand_id, None)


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
