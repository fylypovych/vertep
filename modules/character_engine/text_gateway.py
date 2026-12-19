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
import json
import re
import time
import urllib.request
from urllib.error import HTTPError
from urllib.parse import urlsplit
from dataclasses import replace
from typing import Callable, Protocol
from uuid import UUID

from .cognition import MAX_OUTPUT_BYTES, CognitionError, CognitionRun

_TASK_PATH = "/api/modules/self/tasks"
_PRIVATE_TASK_PATH = "/api/modules/self/character-engine/text-tasks"
_MAX_TOPIC_BYTES = 64 * 1024
_MAX_REQUEST_SECONDS = 15
_MAX_WORKER_SECONDS = 120
_PENDING = frozenset({"NEW", "IN_PROGRESS", "PAUSED"})


class CoreTransport(Protocol):
    def __call__(
        self, method: str, path: str, payload: dict | None, timeout_seconds: int,
    ) -> dict: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class CoreTextTransport:
    """Authenticated CORE Jobs transport for trusted in-process turn callers."""

    def __init__(self, *, origin: str, module_token: bytes, private: bool = False):
        parsed = urlsplit(origin)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
                or any(c.isspace() for c in origin)):
            raise ValueError("invalid configured CORE origin")
        if type(module_token) is not bytes or not re.fullmatch(rb"[!-~]{1,2048}", module_token):
            raise ValueError("invalid configured module credential")
        self._private = private is True
        self._origin = origin.rstrip("/")
        self._token = module_token.decode("ascii")
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def __call__(self, method: str, path: str, payload: dict | None, timeout_seconds: int) -> dict:
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= _MAX_REQUEST_SECONDS:
            raise CognitionError("invalid CORE Text deadline")
        if method == "POST" and path == _TASK_PATH and type(payload) is dict:
            if self._private:
                params = payload.get("input")
                if (payload.get("capability") != "text_generation" or payload.get("task_type") != "text"
                        or type(params) is not dict or set(params) != {"topic", "model", "stream", "timeout"}
                        or params["stream"] is not False):
                    raise CognitionError("unsupported private CORE Text request")
                payload = {key: params[key] for key in ("topic", "model", "timeout")}
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
            if len(body) > 2 * _MAX_TOPIC_BYTES:
                raise CognitionError("CORE Text request too large")
        elif method == "GET" and path.startswith(_TASK_PATH + "/") and payload is None:
            _task_id(path[len(_TASK_PATH) + 1:])
            body = None
        else:
            raise CognitionError("unsupported CORE Text request")
        limit = 32 * 1024
        deadline = time.monotonic() + timeout_seconds
        actual_path = _PRIVATE_TASK_PATH + path[len(_TASK_PATH):] if self._private else path
        request = urllib.request.Request(self._origin + actual_path, method=method, data=body, headers={
            "x-vertep-module-token": self._token, "accept": "application/json",
            "content-type": "application/json",
        })
        try:
            with self._opener.open(request, timeout=timeout_seconds) as response:
                if response.headers.get_content_type() != "application/json":
                    raise ValueError("unexpected response content type")
                data = bytearray()
                while len(data) <= limit:
                    if time.monotonic() >= deadline:
                        raise TimeoutError()
                    chunk = response.read1(min(4096, limit + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                if len(data) > limit or time.monotonic() >= deadline:
                    raise ValueError("invalid response size or elapsed deadline")
                result = json.loads(data)
            if type(result) is not dict:
                raise ValueError("invalid response")
            return result
        except HTTPError as error:
            error.close()  # do not read provider error payloads
            raise CognitionError("CORE Text response unavailable") from None
        except (OSError, ValueError, RecursionError):
            raise CognitionError("CORE Text response unavailable") from None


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
              authorized: bool, now: Callable[[], int], capture_reply_hint: bool = False) -> CognitionRun:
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
        return current.receive_result(ref, _output(result.get("output")), now=timestamp,
                                      capture_reply_hint=capture_reply_hint)
    if state == "FAILED":
        return replace(current, state="failed", failure="text_task_failed", updated_at=timestamp)
    if state == "CANCELLED":
        return current.cancel(now=timestamp)
    raise CognitionError("unsupported Text task state")
