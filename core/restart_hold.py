"""A pause before CORE hands out work that was already queued when it restarted."""

import time

from core.models import JobStatus

HOLD_SECONDS = 600

# Nothing of these Jobs starts by itself: a person's next action runs at once.
WAITING_FOR_PERSON = frozenset({
    JobStatus.SCRIPT_PENDING_APPROVAL, JobStatus.SCRIPT_REVISION_REQUESTED, JobStatus.SCRIPT_FAILED,
    JobStatus.STORYBOARD_PENDING_APPROVAL, JobStatus.STORYBOARD_READY,
    JobStatus.STORYBOARD_REJECTED, JobStatus.STORYBOARD_FAILED,
    JobStatus.VIDEO_PENDING_APPROVAL, JobStatus.VIDEO_REVISION_REQUESTED, JobStatus.VIDEO_FAILED,
    JobStatus.PENDING_APPROVAL, JobStatus.READY, JobStatus.PUBLISHED,
    JobStatus.FAILED, JobStatus.PAUSED, JobStatus.CANCELLED,
})

_ids: frozenset[str] = frozenset()
_until = 0.0


def begin(ids) -> None:
    """Hold these Job and task ids for HOLD_SECONDS; an empty set lifts the hold."""
    global _ids, _until
    _ids, _until = frozenset(ids), time.monotonic() + HOLD_SECONDS


def release(job_id: str) -> None:
    """A person acted on this Job: it no longer waits."""
    global _ids
    _ids -= {job_id}


def held(*ids: str | None) -> bool:
    return bool(_ids) and time.monotonic() < _until and not _ids.isdisjoint(ids)
