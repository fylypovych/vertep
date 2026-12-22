"""Publish tasks, public video URLs, receipts and publish results."""

import hashlib
import hmac
import json
import os
import time
from pathlib import Path

from ...logging_config import secret_redact
from ...models import JobStatus
from ...state import task_queue


def _has_publisher_worker(job_store) -> bool:
    return any("publish" in (worker.get("supported_tasks") or []) or worker.get(
        "role") == "publisher" for worker in job_store.workers.values())


def _public_video_signature(job_id: str, version: int, expires: int) -> str:
    secret = os.getenv("SESSION_SECRET", "")
    message = f"{job_id}:{version}:{expires}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest() if secret else ""


def _public_video_url(job) -> dict:
    """Time-limited address of exactly one video version, or nothing when CORE is not public."""
    from ...publishing_settings import publishing_settings
    base = publishing_settings()["public_url"] or os.getenv("PUBLIC_URL", "").rstrip("/")
    version = job.active_video_version
    if not base or version is None:
        return {}
    expires = int(time.time()) + int(os.getenv("PUBLIC_VIDEO_LINK_TTL_SECONDS", "21600"))
    signature = _public_video_signature(job.job_id, version, expires)
    if not signature:
        return {}
    return {"video_url": f"{base}/api/public/videos/{job.job_id}/{version}/{expires}/{signature}.mp4"}


def publish_dispatch_key(channel: str, channel_id: str | None = None) -> str:
    return f"{channel}:{channel_id}" if channel_id else channel


def publish_platform(dispatch_key: str) -> str:
    return dispatch_key.split(":", 1)[0]


def _publish_task_for(job, channel: str, target: str | None = None, *, channel_record=None) -> dict:
    """Build a publish task carrying the durable delivery contract.

    The contract pins the exact video version (path + sha256 + size) that the
    Publisher Worker must upload, so a retry after a lost ack or a restart
    re-publishes the same artifact instead of a stale/different one.  The
    contract also declares the receipt correlation keys (job_id, version,
    channel) that CORE uses to match an incoming receipt back to the intent.
    """
    delivery = _publish_delivery_contract(job)
    key = publish_dispatch_key(channel, channel_record.channel_id if channel_record else None)
    previous = job.publish_intent.get(key) or {}
    intent = {
        "job_id": job.job_id,
        "channel": channel,
        "video_version": delivery.get("version"),
        "video_sha256": delivery.get("sha256"),
        "video_size": delivery.get("size"),
        "attempt": (job.publish_retry_count.get(key, 0) + 1),
    }
    telegram_chat_id = ""
    if channel == "telegram":
        # var.0.0.4.86: the target is the Telegram channel of the job's brand.
        from ...publishing_targets import telegram_target
        telegram_chat_id = telegram_target(job, previous.get("target") if channel_record and previous else target)
        intent["target"] = telegram_chat_id
    from ...publishing_targets import brand_channel
    record = channel_record or brand_channel(job.brand_id, channel, intent.get("target"),
                                             previous.get("channel_id"))
    if record is not None:
        intent["channel_id"] = record.channel_id
    if channel_record is not None:
        intent["target"] = previous.get("target") or channel_record.target
        intent["dispatch_key"] = key
    job.publish_intent[key] = intent
    # Threads downloads the video itself; other channels receive the file.
    public_link = _public_video_url(job) if channel == "threads" else {}
    if channel == "telegram":
        public_link = {"telegram_chat_id": telegram_chat_id}
    return {"job_id": job.job_id,
            "task": "publish",
            "priority": job.priority,
            "channel": channel,
            "topic": job.topic,
            "task_id": None,
            "video_path": job.output_path or "",
            "delivery_contract": delivery,
            "publish_intent": intent,
            "metadata": {"job_id": job.job_id,
                         "topic": job.topic,
                         "character_id": job.character_id,
                         "brand_id": job.brand_id,
                         **(job.script or {}),
                         **((job.script or {}).get("platforms",
                                                   {}).get(channel) or {}),
                         **(getattr(job, "publication_metadata", None) or {}),
                         **public_link},
            "task_type": "publish"}


def _publish_delivery_contract(job) -> dict:
    """Compute the immutable delivery contract for the current job video.

    Returns a dict with the version, path, sha256, size and mime type of the
    artifact the Publisher Worker must upload.  Missing files degrade to a
    best-effort contract (path only) so a retry still targets the same path.
    """
    path = job.output_path or ""
    contract = {"version": job.active_video_version, "path": path,
                "mime_type": "video/mp4"}
    if path and os.path.isfile(path):
        try:
            data = Path(path).read_bytes()
            contract["sha256"] = hashlib.sha256(data).hexdigest()
            contract["size"] = len(data)
        except OSError:
            contract["sha256"] = None
            contract["size"] = None
    else:
        contract["sha256"] = None
        contract["size"] = None
    from ...library import library_output, approved_archive, approved_archive_digest
    if library_output(job):
        # Pin the delivered bytes to the immutable approval, never re-authorize
        # an overwrite of the library file simply by hashing changed contents.
        expected = approved_archive_digest(job)
        if expected is None or contract.get("sha256") != expected or approved_archive(job) is None:
            from fastapi import HTTPException
            raise HTTPException(409, "Approved publish input is corrupt")
    job.publish_delivery_contract = contract
    return contract


def _match_publish_receipt(
        job, channel: str, receipt: dict) -> tuple[str, str | None]:
    """Correlate a receipt with the durable publish intent.

    Returns (decision, reason) where decision is one of:
      - "accept"   — receipt matches the intent (or no intent was recorded yet,
                     e.g. a direct test/helper call) and the channel is not yet published
      - "skip"     — channel already published with an identical version (idempotent)
      - "reject"   — receipt does not match the intent (wrong version/owner/lease)
    """
    intent = job.publish_intent.get(channel)
    if intent:
        if ":" in channel and receipt.get("channel_id") != intent.get("channel_id"):
            return "reject", "Receipt does not match the issued publication channel ID"
        receipt_version = receipt.get(
            "video_version") or receipt.get("version")
        if receipt_version is not None and intent.get("video_version") is not None \
                and str(receipt_version) != str(intent["video_version"]):
            return "reject", (f"Receipt video_version {receipt_version!r} does not match "
                              f"intent version {intent['video_version']!r}")
        receipt_sha = receipt.get("video_sha256") or receipt.get("sha256")
        if receipt_sha and intent.get(
                "video_sha256") and receipt_sha != intent["video_sha256"]:
            return "reject", "Receipt video_sha256 does not match delivery contract"
    if channel in job.published_channels:
        return "skip", "Channel already published (idempotent)"
    return "accept", None


def _enqueue_publish_task(
        job_store,
        job,
        channel: str,
        delay: float = 0,
        target: str | None = None, *, channel_record=None) -> dict | None:
    has_publisher = _has_publisher_worker(job_store)
    from ...local_fallback import local_fallback_allowed
    if not has_publisher and local_fallback_allowed():
        _publish_local(job_store, job, channel)
        return None
    task = _publish_task_for(job, channel, target, channel_record=channel_record) if channel_record else _publish_task_for(job, channel, target)
    if delay:
        task["not_before"] = time.time() + delay
    queued = task_queue.enqueue(task)
    job.publish_task_ids[queued["task_id"]] = task["publish_intent"].get("dispatch_key") or channel
    job_store.repository.record_task(queued, "QUEUED")
    job_store.event(
        job, f"PUBLISH TASK {queued['task_id']} QUEUED FOR {channel}")
    return queued


def _reenqueue_publish_task(job_store, job, key: str, *, delay: float = 0):
    """Retry the same destination/credentials, never another channel of its platform."""
    if ":" not in key:
        return _enqueue_publish_task(job_store, job, key, delay=delay) if delay else _enqueue_publish_task(job_store, job, key)
    from ...publishing_targets import exact_brand_channel
    platform = publish_platform(key)
    intent = job.publish_intent.get(key) or {}
    record = exact_brand_channel(job.brand_id, platform, intent.get("channel_id"))
    if record is None or record.target != intent.get("target"):
        job.publication_results[key] = {"channel": platform, "channel_id": intent.get("channel_id"),
                                        "status": "FAILED", "error": "Publication destination no longer available"}
        return None
    return _enqueue_publish_task(job_store, job, platform, delay=delay, target=record.target, channel_record=record)


def _publish_local(job_store, job, channel: str) -> dict:
    # i.0.0.1.4 (#104): fail-closed even if a caller skips the gate — local
    # execution is dev/demo only.
    from ...local_fallback import require_no_local_execution
    require_no_local_execution("publish")
    from ...pipeline import _do_publish_single
    result = _do_publish_single(job, channel)
    # Local (dev/demo) publication crosses the same operator-visible boundary
    # as a worker receipt, so mask secret-shaped values before storing it.
    result = _redact_payload(result)
    job.publication_results[channel] = result
    if result.get("status") == "PUBLISHED":
        channel_str = ",".join(result.get("channels", [channel]))
        job.published_to.append(channel_str)
    elif result.get("status") == "NOT_CONFIGURED":
        job.publish_error = result.get("error", "NOT_CONFIGURED")
    job.publish_attempt = 0
    job_store.event(job, f"PUBLISHED {channel}: {result.get('status')}")
    return result


def _is_mock_receipt(receipt: dict) -> bool:
    upload = receipt.get("upload")
    mode = str(upload.get("mode") or "") if isinstance(upload, dict) else ""
    return mode.startswith("mock") or "example.invalid" in str(receipt.get("url") or "")


def _validate_publication_receipt(
        receipt: dict, expected_channel: str) -> tuple[bool, str | None]:
    """Validate a publication receipt schema and channel match.

    Returns (is_valid, error_message). Receipt must have:
    - channel (matches expected)
    - status (PUBLISHED, FAILED, NOT_CONFIGURED)
    - remote_id (for PUBLISHED)
    - url (for PUBLISHED)
    - timestamp
    - error (for FAILED/NOT_CONFIGURED)
    """
    if not isinstance(receipt, dict):
        return False, "Receipt must be a dict"
    if receipt.get("channel") != expected_channel:
        return False, f"Receipt channel mismatch: expected {expected_channel}, got {receipt.get('channel')}"
    status = receipt.get("status")
    if status not in {"PUBLISHED", "FAILED", "NOT_CONFIGURED"}:
        return False, f"Invalid receipt status: {status}"
    if not isinstance(receipt.get("timestamp"), (int, float)):
        return False, "Receipt must have numeric timestamp"
    if status == "PUBLISHED":
        if not receipt.get("remote_id"):
            return False, "PUBLISHED receipt must have remote_id"
        # A platform may confirm a post without returning its public address; the
        # adapter then says so explicitly instead of inventing a link.
        if not receipt.get("url") and receipt.get("permalink_available") is not False:
            return False, "PUBLISHED receipt must have url"
        if os.getenv("DEMO_MODE", "false").lower() != "true" and _is_mock_receipt(receipt):
            return False, "Mock publication receipt is not accepted outside demo mode"
    elif status in {"FAILED", "NOT_CONFIGURED"}:
        if not receipt.get("error"):
            return False, f"{status} receipt must have error"
    return True, None


def _redact_payload(value):
    """Recursively redact secret-shaped values in an operator-visible payload.

    Receipts and worker errors cross from an external runtime into CORE state
    that is served by ``/api/jobs`` and rendered in the Web UI.  A secret that a
    publisher or transport put into ``error``/``url``/metadata must be masked at
    this boundary, not only when a log line is written (Issue #190).
    """
    from ...logging_config import redact_payload

    return redact_payload(value)


def _handle_publish_result(
        job_store,
        job,
        result,
        artifacts,
        channel: str) -> None:
    platform = publish_platform(channel)
    success = result.get("success", False)
    task_id = result.get("task_id")
    if job.active_task_id == task_id:
        job.active_task_id = None

    # Initialize per-channel retry tracking
    if not hasattr(job, 'publish_retry_count'):
        job.publish_retry_count = {}
    if channel not in job.publish_retry_count:
        job.publish_retry_count[channel] = 0

    # Initialize published channels set for idempotency
    if not hasattr(job, 'published_channels'):
        job.published_channels = set()

    def _backoff_seconds(attempt: int) -> float:
        """Bounded exponential backoff for transient channel failures."""
        base = float(os.getenv("PUBLISH_RETRY_BACKOFF_BASE", "2"))
        cap = float(os.getenv("PUBLISH_RETRY_BACKOFF_CAP", "60"))
        return min(cap, base ** max(0, attempt))

    def _enqueue_with_backoff(reason: str) -> None:
        """Retry a failed publish channel with bounded exponential backoff.

        ``max_retries`` counts *additional* attempts after the first failure, so
        ``max_retries=0`` fails immediately and ``max_retries=2`` allows two
        retries (three total attempts).  The counter is incremented only when a
        retry is actually scheduled, so a lost ack does not burn a retry slot.
        """
        # The current task is resolved here: a retry replaces it with a new
        # task_id and an exhausted budget fails the channel for good.  Its id
        # must leave the pending map either way, otherwise the publish stage
        # never sees an empty map and the job cannot reach PUBLISHED/FAILED.
        if task_id and job.publish_task_ids.get(task_id) == channel:
            job.publish_task_ids.pop(task_id, None)
        attempt = job.publish_retry_count.get(channel, 0) + 1
        if attempt <= job.max_retries:
            delay = _backoff_seconds(attempt)
            job.publish_retry_count[channel] = attempt
            job_store.event(
                job, f"PUBLISH {channel}: RETRY {attempt}/{job.max_retries} "
                f"(backoff {delay:.1f}s): {reason}")
            job_store.update(
                job,
                JobStatus.PUBLISHING,
                f"PUBLISH RETRY {attempt}/{job.max_retries}: {channel} ({reason})")
            queued = _reenqueue_publish_task(job_store, job, channel, delay=delay)
            if queued is None and ":" in channel and not job.publish_task_ids:
                job_store.update(job, JobStatus.FAILED, f"Publication destination unavailable: {channel}")
        else:
            job.publish_retry_count[channel] = attempt
            job.publication_results.setdefault(
                channel, {
                    "channel": platform, "status": "FAILED", "error": f"{reason} AFTER RETRIES",
                     **({"channel_id": channel.split(":", 1)[1]} if ":" in channel else {})})
            job_store.update(
                job,
                JobStatus.PUBLISHING if job.publish_task_ids else JobStatus.FAILED,
                f"PUBLISH {channel} FAILED: {reason} AFTER RETRIES")

    if success:
        receipt_artifact = next(
            (a for a in artifacts if a.get("kind") == "publication_receipt"), None)
        if not receipt_artifact:
            job_store.event(job, f"PUBLISH {channel}: NO RECEIPT ARTIFACT")
            job.publish_error = "NO RECEIPT ARTIFACT"
            _enqueue_with_backoff("no receipt")
            return

        import base64 as _b64
        try:
            data = _b64.b64decode(receipt_artifact["data_base64"])
            receipt = json.loads(data.decode("utf-8"))
        except (KeyError, ValueError, UnicodeDecodeError) as exc:
            detail = secret_redact(str(exc))
            job_store.event(
                job, f"PUBLISH {channel}: MALFORMED RECEIPT: {detail}")
            job.publish_error = f"MALFORMED RECEIPT: {detail}"
            _enqueue_with_backoff(f"malformed receipt: {detail}")
            return

        # Receipts are produced by an external publisher runtime; redact any
        # secret-shaped value before it becomes operator-visible CORE state.
        receipt = _redact_payload(receipt)

        # Validate receipt schema
        valid, error = _validate_publication_receipt(receipt, platform)
        if not valid:
            job_store.event(
                job, f"PUBLISH {channel}: INVALID RECEIPT: {error}")
            job.publish_error = f"INVALID RECEIPT: {error}"
            _enqueue_with_backoff(f"invalid receipt: {error}")
            return

        # Correlate the receipt with the durable publish intent
        # (owner/lease/version).
        decision, reason = _match_publish_receipt(job, channel, receipt)
        if decision == "reject":
            job_store.event(
                job, f"PUBLISH {channel}: RECEIPT REJECTED: {reason}")
            job.publish_error = f"RECEIPT REJECTED: {reason}"
            job.publication_results.setdefault(
                channel, {
                    "channel": channel, "status": "FAILED", "error": f"RECEIPT REJECTED: {reason}"})
            if task_id and job.publish_task_ids.get(task_id) == channel:
                job.publish_task_ids.pop(task_id, None)
            job_store.update(
                job,
                JobStatus.PUBLISHING if job.publish_task_ids else JobStatus.FAILED,
                f"PUBLISH {channel} FAILED: RECEIPT REJECTED")
            return
        if decision == "skip":
            job_store.event(
                job, f"PUBLISH {channel}: ALREADY PUBLISHED (idempotent skip)")
            # Only pop the task_id after successful validation and processing
            if task_id and job.publish_task_ids.get(task_id) == channel:
                job.publish_task_ids.pop(task_id, None)
            return

        receipt_status = receipt.get("status")
        job.publication_results[channel] = receipt

        if receipt_status == "PUBLISHED":
            job.published_channels.add(channel)
            if platform not in job.published_to:
                job.published_to.append(platform)
            job.publish_retry_count[channel] = 0
            job.publish_intent.pop(channel, None)
            # Only pop the task_id after successful validation and processing
            if task_id and job.publish_task_ids.get(task_id) == channel:
                job.publish_task_ids.pop(task_id, None)
            job_store.update(
                job,
                JobStatus.PUBLISHING,
                f"PUBLISH TASK {task_id} COMPLETED FOR {channel}")
        elif receipt_status == "NOT_CONFIGURED":
            job.publish_error = receipt.get("error", "NOT_CONFIGURED")
            job.publish_retry_count[channel] = 0
            job.publish_intent.pop(channel, None)
            # Only pop the task_id after successful validation and processing
            if task_id and job.publish_task_ids.get(task_id) == channel:
                job.publish_task_ids.pop(task_id, None)
            job_store.event(job, f"PUBLISH {channel} NOT CONFIGURED; NO RETRY")
            return
        else:  # FAILED — permanent or transient; retry with bounded backoff
            job.publish_error = receipt.get("error", "UNKNOWN")
            # Only pop the task_id after successful validation and processing
            if task_id and job.publish_task_ids.get(task_id) == channel:
                job.publish_task_ids.pop(task_id, None)
            if receipt.get("retryable") is False:
                if not receipt.get("outcome_unknown"):
                    job.publish_intent.pop(channel, None)
                job_store.event(
                    job, f"PUBLISH {channel} PERMANENT FAILURE; NO RETRY")
                return
            _enqueue_with_backoff(f"FAILED: {job.publish_error}")
    else:
        error = secret_redact(
            str(result.get("error") or "UNKNOWN PUBLISH ERROR"))
        job.publish_error = error
        job_store.event(job, f"PUBLISH TASK FAILED for {channel}: {error}")
        _enqueue_with_backoff(error)


def publish_exact_channel(store, job, channel) -> dict:
    from ...models import StageName, StageStatus
    from ...orchestration import transition_stage
    if job.approval_status != "approved":
        return {"status": "REJECTED", "error": "Job не схвалено для публікації"}
    if not _has_publisher_worker(store):
        return {"status": "NOT_CONFIGURED", "error": "Publisher Worker не зареєстровано; публікація неможлива без Publisher Worker"}
    from core.publishing_targets import exact_brand_channel
    record = exact_brand_channel(job.brand_id, channel.channel_type, channel.channel_id)
    if record is None:
        return {"status": "REJECTED", "error": "Канал не належить бренду або вимкнений"}
    key = publish_dispatch_key(record.channel_type, record.channel_id)
    receipts = getattr(job, "publication_results", None) or {}
    receipt = receipts.get(key)
    legacy = receipts.get(record.channel_type)
    if legacy and legacy.get("status") == "PUBLISHED" and not receipt:
        if legacy.get("channel_id") == record.channel_id or legacy.get("target") == record.target:
            receipt = legacy
        elif not (legacy.get("channel_id") or legacy.get("target")):
            return {"status": "REJECTED", "error": "Попередня публікація не має ID каналу; перевірте її перед повтором"}
    if receipt and receipt.get("status") == "PUBLISHED":
        return {"status": "PUBLISHED", "channel": record.channel_type, "channel_id": record.channel_id,
                "remote_id": receipt.get("remote_id"), "url": receipt.get("url"),
                "duplicate": True}
    in_flight = set((getattr(job, "publish_task_ids", None) or {}).values())
    if key in in_flight or record.channel_type in in_flight:
        return {"status": "QUEUED", "channel": record.channel_type, "channel_id": record.channel_id, "duplicate": True}
    from core.api.jobs import check_publication
    from core.module.navigation import module_ready
    from core.channel_secrets import mock_publishing, mode
    from fastapi import HTTPException
    if not module_ready("publisher"):
        return {"status": "NOT_CONFIGURED", "error": "Модуль Publisher недоступний"}
    try:
        check_publication(job, store, additional=True)
    except HTTPException as error:
        return {"status": "REJECTED", "error": error.detail}
    if not mock_publishing() and mode(record) == "missing":
        return {"status": "NOT_CONFIGURED", "error": "Не налаштовано облікові дані каналу"}
    queued = _enqueue_publish_task(store, job, record.channel_type, target=record.target, channel_record=record)
    if queued is None:
        return {"status": "NOT_CONFIGURED", "error": f"Publisher для {channel.channel_type} не налаштовано"}
    if job.status != JobStatus.PUBLISHING:
        transition_stage(job, StageName.PUBLISH, StageStatus.RUNNING)
        store.update(job, JobStatus.PUBLISHING,
                     "PUBLISHING 1 channel(s) via Publisher Worker")
    return {"status": "QUEUED", "task_id": queued["task_id"], "channel": channel.channel_type}
