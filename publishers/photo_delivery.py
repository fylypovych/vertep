"""Contract for sending a claimed photo plan without serial platform dependencies."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Barrier
from typing import Callable, TypeVar

from publishers.base import PhotoOutcomeUnknown


T = TypeVar("T")


@dataclass(frozen=True)
class DeliveryOutcome:
    status: str
    external_id: str | None = None
    url: str | None = None
    error: str | None = None


def send_claimed_photo_channels(deliveries: list[T], send: Callable[[T], dict],
                                finish: Callable[[T, DeliveryOutcome], None]) -> None:
    """Start a small claimed batch together, persist each result independently.

    The caller provides authorized credentials and a brand/attempt-fenced
    finish function. The caller must not run this from CORE's API process.
    """
    if not deliveries:
        return
    if len(deliveries) > 16:
        raise ValueError("Too many destinations for one photo plan")
    start = Barrier(len(deliveries))

    def publish(delivery: T) -> None:
        start.wait(timeout=10)
        try:
            receipt = send(delivery)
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
