"""Job lifecycle actions (pause, resume, cancel) and their queue effects."""

from fastapi import HTTPException

from ...models import (
    JobStatus,
    StageName,
    StageStatus,
)
from ...orchestration import transition_stage
from ...state import (
    store,
    task_queue,
)
from .assembly import (
    _clear_assembly_staging,
    _cancel_and_release_state,
    record_assembly_release,
)
from .scene_tasks import _task_for
from .tts import _tts_task_for


def _job_action(job_id: str, status: JobStatus, event: str):
    job = store.jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    if status in {JobStatus.PAUSED, JobStatus.CANCELLED}:
        task_status = "CANCELLED" if status == JobStatus.CANCELLED else "PAUSED"
        # Keep only outstanding acknowledgements. A Worker that has already
        # switched claims or disappeared cannot need release for the old task.
        for retired_id, owners in list(job.image_storyboard_cancelled_task_owners.items()):
            remaining = [owner for owner in owners
                         if store.workers.get(owner, {}).get("current_job") == job.job_id
                         and store.workers.get(owner, {}).get("current_task") == retired_id]
            if remaining:
                job.image_storyboard_cancelled_task_owners[retired_id] = remaining
            else:
                job.image_storyboard_cancelled_task_owners.pop(retired_id, None)
        for task_id, scene_id in list(job.active_task_ids.items()):
            scene = next(
                (item for item in job.scenes if item.scene_id == scene_id), None)
            worker = scene.assigned_worker if scene else None
            if worker:
                task_queue.request_cancel(worker, task_id)
            task_queue.discard(task_id)
            store.repository.record_task(
                _task_for(
                    job,
                    scene) | {
                    "task_id": task_id},
                task_status,
                worker)
            if scene:
                scene.status = StageStatus.CANCELLED if status == JobStatus.CANCELLED else StageStatus.PAUSED
                scene.task_id = None
                scene.assigned_worker = None
        for task_id, scene_id in list(job.tts_active_task_ids.items()):
            scene = next(
                (item for item in job.scenes if item.scene_id == scene_id), None)
            worker = scene.assigned_worker if scene else None
            if worker:
                task_queue.request_cancel(worker, task_id)
            task_queue.discard(task_id)
            store.repository.record_task(
                _tts_task_for(
                    job,
                    scene) | {
                    "task_id": task_id},
                task_status,
                worker)
            if scene:
                scene.task_id = None
        # Preview scenes are assigned individually via the Worker record, not
        # job.assigned_worker or the asset scene's assigned_worker. Retire queued
        # and claimed tasks, but hold a busy Worker until its matching result
        # confirms execution has ended.
        image_tasks = dict.fromkeys((*job.image_storyboard_task_ids,
                                      *job.image_storyboard_task_versions))
        for task_id in image_tasks:
            owners = [worker["node_name"] for worker in store.workers.values()
                      if worker.get("current_job") == job.job_id
                      and worker.get("current_task") == task_id]
            for owner in owners:
                task_queue.request_cancel(owner, task_id)
            if owners:
                job.image_storyboard_cancelled_task_owners[task_id] = owners
            task_queue.discard(task_id)
            store.repository.record_task(
                {"job_id": job.job_id, "task_id": task_id, "task": "image",
                 "kind": "image_storyboard",
                 "scene_id": job.image_storyboard_task_ids.get(task_id),
                 **job.image_storyboard_task_versions.get(task_id, {})},
                task_status, owners[0] if owners else None)
        job.image_storyboard_task_ids.clear()
        job.image_storyboard_task_versions.clear()
        if image_tasks:
            for storyboard in job.storyboards:
                if storyboard.version == job.active_storyboard_version and storyboard.image_status == "generating":
                    storyboard.image_status = "pending"
        if job.storyboard_task_id:
            task_id = job.storyboard_task_id
            worker = job.assigned_worker
            if worker:
                task_queue.request_cancel(worker, task_id)
            task_queue.discard(task_id)
            store.repository.record_task(
                {"job_id": job.job_id, "task_id": task_id, "task": "storyboard"}, task_status, worker)
            job.storyboard_task_id = None
        if job.script_task_id:
            task_id = job.script_task_id
            worker = job.assigned_worker
            if worker:
                task_queue.request_cancel(worker, task_id)
            task_queue.discard(task_id)
            store.repository.record_task(
                {"job_id": job.job_id, "task_id": task_id, "task": "script"}, task_status, worker)
            job.script_task_id = None
        # Issue #122 P5/P6: an in-flight assembly attempt is fenced the same way.
        # The logical cancellation is immediate; the Worker is told to stop the
        # upstream work and a late result is discarded, because a running upstream
        # task cannot be confirmed stopped (the pinned runtime answers DELETE 409
        # while it is busy, §9.8).
        #
        # What the cancel cannot prove is recorded instead of assumed: each cancelled
        # attempt gets its real release state, so a runtime that may still be
        # rendering is kept out of new attempts until evidence frees it (§5).
        if job.assembly_task_ids:
            snapshot = job.video_engine_snapshot or {}
            for task_id, version in list(job.assembly_task_ids.items()):
                worker = job.assigned_worker
                if worker:
                    task_queue.request_cancel(worker, task_id)
                task_queue.discard(task_id)
                store.repository.record_task(
                    {"job_id": job.job_id, "task_id": task_id, "task": "assembly",
                     "version": version}, task_status, worker)
                submit_key = (snapshot.get("submit_key")
                              or job.assembly_submit_keys.get(str(version)))
                if submit_key:
                    state, reason = _cancel_and_release_state(
                        job, submit_key=submit_key)
                    record_assembly_release(
                        job, submit_key=submit_key, snapshot=snapshot,
                        state=state, reason=reason, task_id=task_id,
                    )
            job.assembly_task_ids.clear()
            job.assembly_task_id = None
            job.assembly_cancel_requested = True
            _clear_assembly_staging(store.root, job.job_id)
            if job.stages and job.stages.get(StageName.ASSEMBLY.value) \
                    and job.stages[StageName.ASSEMBLY.value].status == StageStatus.RUNNING:
                transition_stage(
                    job,
                    StageName.ASSEMBLY,
                    StageStatus.CANCELLED if status == JobStatus.CANCELLED else StageStatus.PAUSED)
        for task_id, channel in list(job.publish_task_ids.items()):
            worker = job.assigned_worker
            if worker:
                task_queue.request_cancel(worker, task_id)
            task_queue.discard(task_id)
            store.repository.record_task(
                {
                    "job_id": job.job_id,
                    "task_id": task_id,
                    "task": "publish",
                    "channel": channel},
                task_status,
                worker)
        job.publish_task_ids.clear()
        job.active_task_ids.clear()
        job.tts_active_task_ids.clear()
        job.active_task_id = None
        job.assigned_worker = None
        if job.stages and job.stages[StageName.ASSETS.value].status == StageStatus.RUNNING:
            transition_stage(
                job,
                StageName.ASSETS,
                StageStatus.CANCELLED if status == JobStatus.CANCELLED else StageStatus.PAUSED)
        if job.stages and job.stages[StageName.TTS.value].status == StageStatus.RUNNING:
            transition_stage(
                job,
                StageName.TTS,
                StageStatus.CANCELLED if status == JobStatus.CANCELLED else StageStatus.PAUSED)
        if job.stages and job.stages.get(
                StageName.SCRIPT.value) and job.stages[StageName.SCRIPT.value].status == StageStatus.RUNNING:
            transition_stage(
                job,
                StageName.SCRIPT,
                StageStatus.CANCELLED if status == JobStatus.CANCELLED else StageStatus.PAUSED)
        if getattr(job, "video_regenerating", False):
            from ...pipeline import release_video_regeneration
            release_video_regeneration(store, job)
    elif status == JobStatus.NEW:
        for scene in job.scenes:
            if scene.status in {StageStatus.PAUSED, StageStatus.CANCELLED}:
                scene.status = StageStatus.PENDING
        # Attempts stopped by the pause or cancel are fenced by their cleared task IDs;
        # the flag must not refuse the attempts of the resumed Job.
        job.assembly_cancel_requested = False
        # Issue i.0.0.1.5: a resumed/retried Job re-dispatches its TTS scenes
        # from scratch, so the per-scene attempt budget is reset with it.  A
        # budget spent before the pause must not keep a legitimately resumed Job
        # permanently blocked.
        job.tts_attempts = {}
        if job.stages:
            for stage in job.stages.values():
                if stage.status == StageStatus.CANCELLED:
                    stage.status = StageStatus.PENDING
            if job.stages[StageName.ASSETS.value].status == StageStatus.PAUSED:
                transition_stage(job, StageName.ASSETS, StageStatus.RUNNING)
            if job.stages[StageName.TTS.value].status == StageStatus.PAUSED:
                transition_stage(job, StageName.TTS, StageStatus.RUNNING)
    return store.update(job, status, event)


# Nothing was running here: the Job returns to the same decision, never past it.
_RESTORED_AS_IS = {
    JobStatus.SCRIPT_PENDING_APPROVAL, JobStatus.SCRIPT_REVISION_REQUESTED, JobStatus.SCRIPT_APPROVED,
    JobStatus.STORYBOARD_REJECTED, JobStatus.STORYBOARD_REVISION_REQUESTED,
    JobStatus.VIDEO_PENDING_APPROVAL, JobStatus.VIDEO_REVISION_REQUESTED,
    JobStatus.PENDING_APPROVAL, JobStatus.READY,
}


def restore_cancelled(job):
    """Return a cancelled Job to the step it was cancelled at.

    A plain resume treats an existing script as approved, so it would skip the
    review that the cancelled Job was still waiting for.
    """
    previous = next((JobStatus(event.state) for event in reversed(job.event_log)
                     if event.type == "status" and event.state and event.state != JobStatus.CANCELLED.value), None)
    if previous is None or previous == JobStatus.PUBLISHED:
        raise HTTPException(409, "Cancelled Job cannot be restored")
    job = _job_action(job.job_id, JobStatus.NEW, "JOB RESTORED AFTER CANCEL")
    if job.approval_status == "rejected":
        job.approval_status = "pending"
    if previous == JobStatus.PUBLISHING:
        previous = JobStatus.READY
    elif previous in {JobStatus.STORYBOARD_QUEUED, JobStatus.STORYBOARD_GENERATING}:
        previous = JobStatus.SCRIPT_APPROVED
    elif previous in {JobStatus.STORYBOARD_PENDING_APPROVAL, JobStatus.STORYBOARD_READY}:
        board = next((item for item in job.storyboards if item.version == job.active_storyboard_version), None)
        if board is None or not all(scene.image_artifact_id for scene in board.scenes):
            return job  # the resumed Job queues the missing preview images
        return store.update(job, previous, f"JOB RETURNED TO {previous.value}")
    if previous in _RESTORED_AS_IS:
        return store.update(job, previous, f"JOB RETURNED TO {previous.value}")
    return job


def revision_awaited(job, stage: str) -> bool:
    """Whether the Job still accepts the revision text a chat was asked for.

    The request outlives a cancel or an approval made elsewhere; such a leftover
    must not capture the next Telegram message, which is a new topic.
    """
    if not getattr(job, f"{stage}_revision_chat_id"):
        return False
    if stage == "script":
        return job.script_revision_pending and job.status in {
            JobStatus.SCRIPT_PENDING_APPROVAL, JobStatus.SCRIPT_REVISION_REQUESTED}
    if stage == "video":
        return job.video_revision_pending and job.status == JobStatus.VIDEO_PENDING_APPROVAL
    version = job.storyboard_revision_version
    return (job.status != JobStatus.CANCELLED and version == job.active_storyboard_version
            and any(item.version == version and item.status == "pending_approval" for item in job.storyboards))


def await_revision(job, stage: str, chat_id: str, version: int | None = None, *, images=False):
    """Persist the conversation that may submit the next revision of this Job."""
    from ...state import result_locks
    with result_locks[job.job_id]:
        if stage == "storyboard":
            from ...storyboard import StoryboardConflict
            if version != job.active_storyboard_version or revision_awaited(job, "storyboard"):
                raise StoryboardConflict("Версія змінилася або правки вже очікують на повідомлення")
            job.storyboard_revision_chat_id = chat_id
            job.storyboard_revision_version = version
            job.storyboard_image_revision_pending = images
            label = ("IMAGE " if images else "") + f"STORYBOARD {version}"
        elif stage == "script":
            if revision_awaited(job, "script") or job.status not in {
                JobStatus.SCRIPT_PENDING_APPROVAL, JobStatus.SCRIPT_REVISION_REQUESTED
            }:
                raise ValueError("Сценарій не очікує правок")
            job.script_revision_chat_id = chat_id
            job.script_revision_pending = True
            label = "SCRIPT"
        elif stage == "video":
            if revision_awaited(job, "video") or job.status != JobStatus.VIDEO_PENDING_APPROVAL:
                raise ValueError("Відео не очікує правок")
            job.video_revision_chat_id = chat_id
            job.video_revision_pending = True
            label = "VIDEO"
        else:
            raise ValueError("Unknown review stage")
        store.event(job, f"{label} AWAITS REVISION TEXT")


def claim_revision(job, stage: str, chat_id: str) -> bool:
    """Only one message from the waiting chat can consume the pending revision."""
    from ...state import result_locks
    with result_locks[job.job_id]:
        if (stage not in {"script", "video", "storyboard"} or getattr(job, f"{stage}_revision_chat_id") != chat_id
                or not revision_awaited(job, stage)):
            return False
        setattr(job, f"{stage}_revision_chat_id", None)
        if stage == "storyboard":
            job.storyboard_revision_version = None
        else:
            setattr(job, f"{stage}_revision_pending", False)
        return True


def register_input(job, root, path, *, workflow: str):
    from ...artifacts import register_artifact
    register_artifact(job, root, path, "input", workflow=workflow)
    store.event(job, "TELEGRAM REFERENCES RECORDED")


def record_input_failure(job, error):
    from ...logging_config import secret_redact
    store.event(job, f"TELEGRAM DOWNLOAD FAILED: {secret_redact(str(error))}")
