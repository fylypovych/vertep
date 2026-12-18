"""Control-plane checks for photo scheduling. No credentials leave CORE here."""

from __future__ import annotations

from urllib.parse import quote

import httpx

from . import brand_store, channel_secrets
from .auto_publish import effective_policy
from .first_run import ensure_secret_store
from .module.gateway import call_module
from .photo_post_queue import Destination, PhotoScheduleError


def _policy(brand: dict, brand_id: str, channel) -> str:
    if brand_store.module_active():
        # A READY module is authoritative. Do not silently fall back to metadata or an old
        # cached brand policy when the module cannot answer.
        try:
            answer = call_module(
                "brands", "GET",
                f"/brands/{quote(brand_id, safe='')}/channels/{quote(channel.channel_id, safe='')}/policy",
            )
        except (ValueError, RuntimeError, httpx.HTTPError) as error:
            raise PhotoScheduleError("publication_policy_unavailable") from error
        if not answer or answer[0] != 200 or not isinstance(answer[1], dict):
            raise PhotoScheduleError("publication_policy_unavailable")
        policy = answer[1].get("policy")
    else:
        policy = effective_policy(brand, channel)
    if policy not in {"approval_required", "automatic"}:
        raise PhotoScheduleError("publication_policy_unavailable")
    return policy


def destination_plan(brand_id: str, channel_ids: list[str], *,
                     instagram_media_ready: bool) -> tuple[list[Destination], bool]:
    """Resolve enabled exact channels, prerequisites and approval; no network upload.

    Only the credential configuration can be established here. An OAuth scope check and
    a re-check at Worker claim are still required before enabling live scheduling.
    """
    if not channel_ids or len(set(channel_ids)) != len(channel_ids):
        raise PhotoScheduleError("invalid_channels")
    brand = brand_store.get_brand(brand_id)
    if not brand or not brand.get("enabled", True):
        raise PhotoScheduleError("inactive_brand")
    channels = {channel.channel_id: channel for channel in brand_store.list_channels(brand_id) if channel.enabled}
    stored = ensure_secret_store()
    output = []
    approval_required = False
    for channel_id in channel_ids:
        channel = channels.get(channel_id)
        if channel is None or channel.channel_type not in {"facebook", "instagram"}:
            raise PhotoScheduleError("unsupported_or_missing_channel")
        platform = channel.channel_type
        target = channel.target
        if not target.isascii() or not target.isdecimal():
            raise PhotoScheduleError("missing_numeric_target")
        if not stored.get(channel_secrets.key(channel_id, f"{platform}_access_token")):
            raise PhotoScheduleError("channel_credentials_missing")
        if platform == "instagram" and not instagram_media_ready:
            raise PhotoScheduleError("instagram_photo_host_unavailable")
        approval_required |= _policy(brand, brand_id, channel) == "approval_required"
        output.append(Destination(channel_id, platform, target))
    return output, approval_required
