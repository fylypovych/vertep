"""Brands owns profiles and channels. Legacy data is read only for migration."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

import httpx

from .configuration import SAFE_ID, BrandConfig, read_json
from .models import Channel


class BrandStoreError(RuntimeError):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _root() -> Path:
    from .persistent_data import persistent_brands_root
    return persistent_brands_root()


def _module(method: str, route: str, *, params: dict | None = None, body: object | None = None):
    from .module.gateway import call_module
    try:
        answer = call_module("brands", method, route, params, body)
    except (httpx.HTTPError, ValueError) as error:
        raise BrandStoreError(503, "Brands module is unavailable") from error
    if answer is None:
        raise BrandStoreError(503, "Brands module is unavailable")
    status, data = answer
    if status >= 400:
        detail = data.get("error") if isinstance(data, dict) else None
        raise BrandStoreError(status, str(detail or f"Brands module answered {status}"))
    return data


def module_active() -> bool:
    from .module.gateway import _ready_instance
    from .workflow.runtime import module_runtime
    runtime = module_runtime()
    return bool(runtime and _ready_instance(runtime.modules, "brands"))


# -- brands ----------------------------------------------------------------------------
def list_brands() -> list[dict]:
    data = _module("GET", "/brands")
    return list(data)


def get_brand(brand_id: str) -> dict | None:
    if not SAFE_ID.fullmatch(str(brand_id)):
        return None
    try:
        data = _module("GET", f"/brands/{quote(brand_id, safe='')}")
    except BrandStoreError as error:
        if error.status == 404:
            return None
        raise
    return dict(data)


def brand_exists(brand_id: str) -> bool:
    return get_brand(brand_id) is not None


def require_known_brands(brand_ids) -> None:
    """A character's owner must be a real brand; without the Brands module there is nothing to check against."""
    from .module.gateway import module_registered
    wanted = {str(item).strip() for item in brand_ids if item} - {""}
    if not wanted or not module_registered("brands"):
        return
    for brand_id in sorted(wanted):
        if not brand_exists(brand_id):
            raise BrandStoreError(422, f"Бренд «{brand_id}» не існує")


def require_no_characters(brand_id: str) -> None:
    """Deleting a brand must not leave its characters without a real owner."""
    from .module.gateway import call_module, module_registered
    if not module_registered("characters"):
        return
    try:
        answer = call_module("characters", "GET", "/characters", {"brand_id": brand_id})
    except (httpx.HTTPError, ValueError) as error:
        raise BrandStoreError(503, "Characters module is unavailable") from error
    if answer is None or answer[0] != 200 or not isinstance(answer[1], list):
        raise BrandStoreError(503, "Characters module is unavailable")
    owned = [str(item.get("name") or item.get("id")) for item in answer[1] if item.get("owner_brand_id") == brand_id]
    if owned:
        raise BrandStoreError(409, f"Бренд має персонажів: {', '.join(owned)}. Спершу видаліть їх")


def create_brand(config: dict) -> dict:
    data = _module("POST", "/brands", body=config)
    return dict(data)


def update_brand(brand_id: str, config: dict) -> dict:
    data = _module("PUT", f"/brands/{quote(brand_id, safe='')}", body=config)
    return dict(data)


def delete_brand(brand_id: str) -> None:
    _module("DELETE", f"/brands/{quote(brand_id, safe='')}")


# -- channels --------------------------------------------------------------------------
def _channel(item: dict) -> Channel:
    return Channel(channel_id=item["channel_id"], brand_id=item["brand_id"], channel_type=item["channel_type"],
                   target=item["target"], enabled=bool(item.get("enabled", True)),
                   metadata=item.get("metadata") or {}, created_at=item.get("created_at") or Channel.model_fields["created_at"].default_factory())


def list_channels(brand_id: str | None = None) -> list[Channel]:
    data = _module("GET", "/channels", params={"brand_id": brand_id} if brand_id else None)
    return [_channel(item) for item in data]


def get_channel(channel_id: str) -> Channel | None:
    try:
        data = _module("GET", f"/channels/{quote(channel_id, safe='')}")
    except BrandStoreError as error:
        if error.status == 404:
            return None
        raise
    return _channel(data)


def create_channel(channel: Channel) -> Channel:
    body = {"channel_type": channel.channel_type, "target": channel.target, "enabled": channel.enabled,
            "metadata": channel.metadata}
    data = _module("POST", f"/brands/{quote(channel.brand_id, safe='')}/channels", body=body)
    return _channel(data)


def update_channel(channel: Channel) -> Channel:
    body = {"target": channel.target, "enabled": channel.enabled, "metadata": channel.metadata}
    data = _module("PUT", f"/channels/{quote(channel.channel_id, safe='')}", body=body)
    return _channel(data)


def delete_channel(channel_id: str) -> None:
    _module("DELETE", f"/channels/{quote(channel_id, safe='')}")


# -- migration into the module -----------------------------------------------------------
def migrate_to_module() -> dict:
    """Copy the legacy brands/channels into the running Brands module (idempotent,
    IDs kept). The legacy files stay untouched; the module is authoritative from now."""
    if not module_active():
        raise BrandStoreError(409, "Brands module is not active")
    from .state import store
    brands = []
    skipped = []
    for path in sorted(_root().glob("*/brand.json")):
        try:
            brands.append(BrandConfig.model_validate(read_json(path)).model_dump())
        except (ValueError, OSError) as error:
            skipped.append({"brand": path.parent.name, "reason": type(error).__name__})
    channels = [channel.model_dump() for channel in store.repository.list_channels()]
    result = _module("POST", "/migrate", body={"brands": brands, "channels": channels})
    if not isinstance(result, dict):
        raise BrandStoreError(503, "Brands migration returned no result")
    result.setdefault("skipped", []).extend(skipped)
    return result
