"""Shared job helpers: result serialization, scheduling and scene lookup."""

import os
from datetime import datetime
from datetime import timezone
from functools import wraps

from fastapi import Request

from ...models import TaskResult
from ...state import result_locks



MAX_VIDEO_ARTIFACT_BYTES = 268435456

# Attempt-scoped staging area of a Job directory (Issue #122 §6/P3): inputs that
# do not live inside the Job directory are copied here content-addressed, so a
# Worker receives Job-relative references and CORE paths never leave CORE.
ASSEMBLY_STAGING_DIR = ".assembly-staging"


def _max_video_artifact_bytes() -> int:
    return int(
        os.getenv(
            "MAX_VIDEO_ARTIFACT_BYTES",
            str(MAX_VIDEO_ARTIFACT_BYTES)))


def _serialize_job_result(function):
    @wraps(function)
    def locked(result: TaskResult, request: Request):
        with result_locks[result.job_id]:
            return function(result, request)
    return locked




def _job_is_due(job) -> bool:
    if not job.scheduled_for:
        return True
    try:
        scheduled = datetime.fromisoformat(
            job.scheduled_for.replace("Z", "+00:00"))
        if scheduled.tzinfo is None:
            scheduled = scheduled.replace(tzinfo=timezone.utc)
        return scheduled <= datetime.now(timezone.utc)
    except ValueError:
        return False


def _scene_for_task(job, task_id: str):
    scene_id = job.active_task_ids.get(
        task_id) or job.tts_active_task_ids.get(task_id)
    return next(
        (scene for scene in job.scenes if scene.scene_id == scene_id),
        None)
