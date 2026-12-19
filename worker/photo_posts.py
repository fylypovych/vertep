"""Worker transport for CORE-leased photo deliveries (not production Jobs)."""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass, field
import logging
import re
from threading import Event

import httpx

from publishers.photo_contract import MAX_PHOTO_BYTES, MAX_PHOTO_DESTINATIONS
from publishers.photo_delivery import DeliveryOutcome, execute_claimed_photo, send_claimed_photo_channels


logger = logging.getLogger(__name__)
_DRAFT = re.compile(r"[0-9a-f]{64}")
_ATTEMPT = re.compile(r"[0-9a-f]{32}")
_TARGET = re.compile(r"[0-9]{1,64}")


class PhotoBatchProtocolError(ValueError):
    """The authenticated response failed the photo claim contract."""


@dataclass(frozen=True)
class PhotoDestination:
    channel_id: str
    platform: str
    target: str
    attempt: str
    task_token: str = field(repr=False)
    image_url: str | None = field(default=None, repr=False)
    media_origin: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class PhotoBatch:
    brand_id: str
    post_id: str
    caption: str = field(repr=False)
    deliveries: tuple[PhotoDestination, ...]
    jpeg: bytes | None = field(default=None, repr=False)


def _read_batch(data: object) -> PhotoBatch:
    def invalid():
        return PhotoBatchProtocolError("Invalid CORE photo batch")

    def text(row: dict, key: str, limit: int, pattern=None) -> str:
        value = row.get(key)
        if not isinstance(value, str) or not 1 <= len(value) <= limit or (pattern and not pattern.fullmatch(value)):
            raise invalid()
        return value

    if not isinstance(data, dict):
        raise invalid()
    brand = text(data, "brand_id", 64)
    post = text(data, "post_id", 64, _DRAFT)
    caption = text(data, "caption", 2200)
    rows = data.get("deliveries")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_PHOTO_DESTINATIONS:
        raise invalid()
    destinations = []
    channels, attempts = set(), set()
    for row in rows:
        if not isinstance(row, dict):
            raise invalid()
        channel = text(row, "channel_id", 64)
        attempt = text(row, "attempt", 32, _ATTEMPT)
        platform = row.get("platform")
        if platform not in ("facebook", "instagram") or channel in channels or attempt in attempts:
            raise invalid()
        channels.add(channel)
        attempts.add(attempt)
        destinations.append(PhotoDestination(
            channel, platform, text(row, "target", 64, _TARGET), attempt, text(row, "task_token", 8192),
            text(row, "image_url", 2048) if platform == "instagram" else None,
            text(row, "media_origin", 512) if platform == "instagram" else None,
        ))
    jpeg = None
    if any(dest.platform == "facebook" for dest in destinations):
        encoded = text(data, "jpeg_base64", 4 * ((MAX_PHOTO_BYTES + 2) // 3))
        try:
            jpeg = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise invalid() from None
        if not 0 < len(jpeg) <= MAX_PHOTO_BYTES:
            raise invalid()
    return PhotoBatch(brand, post, caption, tuple(destinations), jpeg)


def claim_photo_batch(client: httpx.Client, core: str, node: str) -> PhotoBatch | None:
    response = client.post(f"{core}/api/tasks/claim/photo-post", json={"node_name": node}, timeout=15)
    if response.status_code in {404, 405}:  # older CORE; ordinary workload continues
        return None
    response.raise_for_status()
    try:
        body = response.json()
    except ValueError:
        raise PhotoBatchProtocolError("Invalid CORE photo claim response") from None
    if not isinstance(body, dict) or "photo_batch" not in body:
        raise PhotoBatchProtocolError("Invalid CORE photo claim response")
    batch = body["photo_batch"]
    return None if batch is None else _read_batch(batch)


def poll_photo_batch(client: httpx.Client, core: str, node: str, claimed: Event) -> None:
    """Keep policy probes and photo sends off the Worker heartbeat loop."""
    try:
        batch = claim_photo_batch(client, core, node)
    except (PhotoBatchProtocolError, httpx.HTTPError, RuntimeError):
        # A failed claim can have reserved a batch. Let the server expire it
        # without attempting an upload or logging any body/credentials.
        logger.warning("CORE photo claim did not complete", extra={"node_name": node})
        return
    if batch is not None:
        claimed.set()
        execute_photo_batch(client, core, node, batch)


def execute_photo_batch(client: httpx.Client, core: str, node: str, batch: PhotoBatch) -> None:
    """Publish leased channels in parallel. Retry the CORE receipt, not the Meta request."""
    def send(destination: PhotoDestination) -> dict:
        return execute_claimed_photo(
            destination.platform, destination.target, batch.caption, task_token=destination.task_token,
            jpeg=batch.jpeg if destination.platform == "facebook" else None,
            image_url=destination.image_url, media_origin=destination.media_origin,
        )

    def finish(destination: PhotoDestination, outcome: DeliveryOutcome) -> None:
        receipt = {
            "node_name": node, "brand_id": batch.brand_id, "post_id": batch.post_id,
            "channel_id": destination.channel_id, "attempt": destination.attempt, "status": outcome.status,
            "external_id": outcome.external_id, "url": outcome.url, "error": outcome.error,
        }
        for _ in range(2):
            try:
                response = client.post(f"{core}/api/tasks/result/photo-post", json=receipt)
            except (httpx.RequestError, RuntimeError):
                continue
            if response.is_success:
                return
            if response.status_code not in {408, 429} and response.status_code < 500:
                break
        # A transport error cannot justify sending the post again. CORE's lease
        # expiry will mark the result unknown if no receipt reached the server.
        logger.warning("CORE did not acknowledge a photo delivery receipt", extra={"node_name": node})

    send_claimed_photo_channels(list(batch.deliveries), send, finish)
