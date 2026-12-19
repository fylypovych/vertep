"""Contract for sending a claimed photo plan without serial platform dependencies."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from typing import Callable, TypeVar
from urllib.parse import urlsplit

from publishers.base import PhotoOutcomeUnknown, PhotoRejected
from publishers.photo_contract import MAX_PHOTO_BYTES, MAX_PHOTO_DESTINATIONS, PHOTO_MEDIA_PATH


T = TypeVar("T")


@dataclass(frozen=True)
class DeliveryOutcome:
    status: str
    external_id: str | None = None
    url: str | None = None
    error: str | None = None


def execute_claimed_photo(platform: str, target: str, caption: str, *, task_token: str,
                          jpeg: bytes | None = None, image_url: str | None = None,
                          media_origin: str | None = None, transport=None) -> dict:
    """Publisher execution boundary for one already-authorized delivery.

    The claimant supplies the exact channel's credential (never process/global
    fallback) and, for Instagram, a photo URL minted by the trusted media service.
    This function does not issue claims, verify OAuth grants or expose files.
    """
    if transport is None and any(os.getenv(flag, "false").lower() == "true"
                                 for flag in ("PUBLISHER_MOCK", "DEMO_MODE")):
        raise PhotoRejected("Live photo delivery is disabled in mock or demo mode")
    if not isinstance(task_token, str) or not task_token.strip():
        raise PhotoRejected("The claimed channel has no task credential")
    if platform == "facebook":
        if image_url is not None or not jpeg or len(jpeg) > MAX_PHOTO_BYTES:
            raise PhotoRejected("The claimed Facebook photo is missing or oversized")
        from publishers.facebook import FacebookPublisher

        with TemporaryDirectory(prefix="publisher-photo-") as temporary:
            photo = Path(temporary) / "photo.jpg"
            photo.write_bytes(jpeg)
            return FacebookPublisher(transport=transport).publish_photo(
                str(photo), caption, page_id=target, task_token=task_token)
    if platform == "instagram":
        if jpeg is not None or not image_url or not media_origin:
            raise PhotoRejected("The claimed Instagram photo has no scoped URL")
        if (not media_origin.isascii() or not image_url.isascii()
                or any(ord(char) <= 32 or ord(char) == 127 for char in media_origin + image_url)):
            raise PhotoRejected("The claimed Instagram photo URL is outside the configured media origin")
        try:
            origin, url = urlsplit(media_origin), urlsplit(image_url)

            def authority(parts):
                return parts.hostname, parts.port or 443

            same_authority = authority(url) == authority(origin)
        except ValueError:
            raise PhotoRejected("The claimed Instagram photo URL is outside the configured media origin") from None
        if (origin.scheme != "https" or url.scheme != "https" or not origin.hostname
                or not same_authority or origin.username is not None or url.username is not None
                or origin.path not in {"", "/"} or "?" in media_origin or "#" in media_origin
                or "?" in image_url or "#" in image_url or not PHOTO_MEDIA_PATH.fullmatch(url.path)):
            raise PhotoRejected("The claimed Instagram photo URL is outside the configured media origin")
        from publishers.instagram import InstagramPublisher

        return InstagramPublisher(transport=transport).publish_photo(
            image_url, caption, user_id=target, task_token=task_token)
    raise PhotoRejected("Platform does not support photo delivery")


def send_claimed_photo_channels(deliveries: list[T], send: Callable[[T], dict],
                                finish: Callable[[T, DeliveryOutcome], None]) -> None:
    """Start a small claimed batch together, persist each result independently.

    The caller provides authorized credentials and a brand/attempt-fenced
    finish function. The caller must not run this from CORE's API process.
    """
    if not deliveries:
        return
    if len(deliveries) > MAX_PHOTO_DESTINATIONS:
        raise ValueError("Too many destinations for one photo plan")
    start = Barrier(len(deliveries))

    def publish(delivery: T) -> None:
        start.wait(timeout=10)
        try:
            receipt = send(delivery)
        except PhotoRejected:
            result = DeliveryOutcome("failed", error="channel_rejected")
        except PhotoOutcomeUnknown:
            result = DeliveryOutcome("unknown", error="meta_acknowledgement_unknown")
        except Exception:
            # Unknown exceptions are not sufficient evidence to retry safely.
            result = DeliveryOutcome("unknown", error="delivery_outcome_unknown")
        else:
            if receipt.get("status") == "PUBLISHED" and receipt.get("remote_id"):
                result = DeliveryOutcome("published", receipt["remote_id"], receipt.get("url") or None)
            elif receipt.get("status") in {"FAILED", "NOT_CONFIGURED"}:
                result = DeliveryOutcome("failed", error="channel_rejected")
            else:
                result = DeliveryOutcome("unknown", error="receipt_incomplete")
        finish(delivery, result)

    with ThreadPoolExecutor(max_workers=len(deliveries)) as pool:
        futures = [pool.submit(publish, delivery) for delivery in deliveries]
        for future in futures:
            future.result()
