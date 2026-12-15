"""One-shot module Text dispatch; CORE routes to the configured Text provider.

The injected transport must use the module's authenticated CORE client on a
fixed origin, enforce the per-request deadline and bound response body size.
Neither this adapter nor its caller may authorize a turn by knowing a task ID.
The caller rechecks scoped access before polling and applies the returned
typed result only through the revision/authorization gate in ce5_runtime.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import replace
from typing import Callable, Protocol
from uuid import UUID

from .cognition import MAX_OUTPUT_BYTES, CognitionError, CognitionRun

_TASK_PATH = "/api/modules/self/tasks"
_MAX_TOPIC_BYTES = 64 * 1024
_MAX_REQUEST_SECONDS = 15
_MAX_WORKER_SECONDS = 120
_PENDING = frozenset({"NEW", "IN_PROGRESS", "PAUSED"})


class CoreTransport(Protocol):
    def __call__(
        self, method: str, path: str, payload: dict | None, timeout_seconds: int,
    ) -> dict: ...


def _task_id(value: object) -> str:
    if type(value) is str and len(value) == 36:
        try:
            if str(UUID(value)) == value:
                return value
        except ValueError:
            pass
    raise CognitionError("invalid Text task reference")


def _output(value: object) -> bytes:
    # CORE currently returns a mapping with artifacts. The original module
    # consumer also accepts a list; exactly one Text Worker artifact is valid.
    artifacts = value.get("artifacts") if isinstance(value, dict) else value
    if not isinstance(artifacts, list) or len(artifacts) != 1:
        return b""
    artifact = artifacts[0]
    if (not isinstance(artifact, dict) or artifact.get("kind") != "text"
            or artifact.get("filename") != "response.txt"):
        return b""
    encoded = artifact.get("data_base64")
    if type(encoded) is not str or len(encoded) > 4 * ((MAX_OUTPUT_BYTES + 2) // 3):
        return b""
    try:
        return base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        return b""


def submit_text(
    run: CognitionRun, *, topic: str, transport: CoreTransport,
    claim_dispatch: Callable[[CognitionRun, CognitionRun], bool],
    now: Callable[[], int],
) -> CognitionRun:
    """Reserve durable dispatch before POST, once.

    claim_dispatch must atomically compare the original prepared state and
    persist dispatch_pending after checking active scope/authorization. A
    persisted pending state found after a crash is ambiguous, not retryable.
    The caller must persist the result against the same pending reservation.
    """
    if type(topic) is not str or not topic.strip():
        raise CognitionError("invalid Text topic")
    try:
        size = len(topic.encode("utf-8"))
    except UnicodeEncodeError as error:
        raise CognitionError("invalid Text topic") from error
    if size > _MAX_TOPIC_BYTES:
        raise CognitionError("Text topic exceeds size limit")
    dispatch = run.begin_dispatch(now=now())
    if dispatch.state != "dispatch_pending":
        return dispatch
    if claim_dispatch(run, dispatch) is not True:
        raise CognitionError("Text dispatch was not reserved")
    remaining = dispatch.deadline - now()
    if remaining <= 0:
        return dispatch.expire(now=now())
    payload = {
        "capability": "text_generation", "task_type": "text",
        "timeout_minutes": max(1, (remaining + 59) // 60),
        "input": {"topic": topic, "model": dispatch.snapshot.model_id,
                  "stream": False, "timeout": min(_MAX_WORKER_SECONDS, remaining)},
    }
    try:
        submitted = transport("POST", _TASK_PATH, payload, min(_MAX_REQUEST_SECONDS, remaining))
        ref = _task_id(submitted.get("task_id")) if isinstance(submitted, dict) else None
    except Exception:
        # A network or response fault is not evidence that CORE didn't enqueue
        # the task. Do not retry or publish upstream diagnostics/model input.
        ref = None
    return dispatch.record_dispatch(ref, now=now())


def poll_text(run: CognitionRun, *, transport: CoreTransport,
              authorized: bool, now: Callable[[], int]) -> CognitionRun:
    """Read one known in-flight task, without remote cancellation or resubmit."""
    if authorized is not True or run.state != "in_flight":
        raise CognitionError("Text status is not authorized")
    ref = _task_id(run.task_ref)
    current = run.expire(now=now())
    if current.state != "in_flight":
        return current
    remaining = current.deadline - now()
    if remaining <= 0:
        return current.expire(now=now())
    try:
        result = transport("GET", f"{_TASK_PATH}/{ref}", None, min(_MAX_REQUEST_SECONDS, remaining))
    except Exception:
        return current.expire(now=now())
    timestamp = now()
    current = current.expire(now=timestamp)
    if current.state != "in_flight":
        return current
    if not isinstance(result, dict) or result.get("task_id") != ref:
        raise CognitionError("uncorrelated Text response")
    state = result.get("status")
    if type(state) is str and state in _PENDING:
        return replace(current, updated_at=timestamp)
    if state == "COMPLETED":
        return current.receive_result(ref, _output(result.get("output")), now=timestamp)
    if state == "FAILED":
        return replace(current, state="failed", failure="text_task_failed", updated_at=timestamp)
    if state == "CANCELLED":
        return current.cancel(now=timestamp)
    raise CognitionError("unsupported Text task state")
