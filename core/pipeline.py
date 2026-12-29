import json
import os
import shutil
import threading
import wave
from pathlib import Path
from .models import Job, JobEvent, JobStatus, utc_now, job_transition_allowed, VideoVersion, VideoRevision
from adapters.providers import providers
from adapters.telegram import TelegramAdapter
from .logging_config import configure_logging
from .repository import StateRepository, build_repository
from .orchestration import initialize_plan, recover_after_restart, transition_stage
from .models import StageName, StageStatus
from .artifacts import register_artifact, _digest
from .script_schema import normalize_script
from .dispatcher import available_worker

logger = configure_logging("core")


def _active_video_file(job: Job, job_root: Path) -> Path:
    """Resolve the current active video file path, with backward compat fallback.

    Prefers the versioned active output (``final/video-v<N>.mp4``); falls back to
    the legacy ``final/video.mp4`` when no versioned record exists yet.
    """
    if job.active_video_version is not None:
        vv = next((v for v in job.video_versions if v.version == job.active_video_version), None)
        if vv and vv.path:
            candidate = (job_root / job.job_id / vv.path).resolve()
            if candidate.is_file():
                return candidate
    legacy = (job_root / job.job_id / "final" / "video.mp4")
    return legacy

def _progress(job: Job, text: str) -> None:
    if not job.source.startswith("telegram:"):
        return
    chat_id = job.source.split(":", 2)[1]
    try:
        from .job_status_text import job_status_text
        TelegramAdapter().send_message(chat_id, f"{job.job_id}: {job_status_text(text)}")
    except Exception:
        logger.warning("Telegram progress notification failed", extra={"job_id": job.job_id})

def _test_job_root_writable(root: Path) -> None:
    """Verify JOB_ROOT is writable by creating and removing a test file.

    Raises OSError if the directory is not writable (e.g., read-only filesystem,
    permission denied, or disk full). This fails fast at startup instead of
    producing cryptic errors later during job execution.
    """
    test_file = root / f".write-test-{os.getpid()}-{threading.current_thread().ident}"
    try:
        test_file.write_text("writable", encoding="utf-8")
        test_file.unlink()
    except OSError as error:
        raise OSError(f"JOB_ROOT {root} is not writable: {error}") from error


class JobStore:
    def __init__(self, root: str = "jobs", repository: StateRepository | None = None, executor=None) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        # D10: Verify JOB_ROOT is writable before proceeding
        _test_job_root_writable(self.root)
        self._deleted: set[str] = set()
        self.jobs: dict[str, Job] = {}
        self.workers: dict[str, dict] = {}
        # Re-entrant: the status gate of approve/revision request must hold the
        # same lock that store.update() takes, otherwise two concurrent callers
        # can both pass the gate (Issue #81 R3 concurrency evidence).
        self.lock = threading.RLock()
        self.sequence = 0
        self.repository = repository or build_repository(root)
        self.executor = executor
        # Queue tasks of Jobs recovered at startup; the queue is built after the store
        # (core.state), so it discards them once it exists (#520).
        self.restart_dropped_tasks: list[str] = []
        self._load()
        self.workers = {worker["node_name"]: worker for worker in self.repository.load_workers()}

    def load_workers(self, status: str | None = None, capability: str | None = None) -> list[dict]:
        return list(self.repository.load_workers(status=status, capability=capability))

    def _load(self) -> None:
        for loaded_job in self.repository.load_jobs():
            try:
                job = loaded_job
                original_status = job.status
                # Issue #82: a regeneration claim is a per-attempt lease held by an
                # in-process render thread. No such thread survives a CORE restart,
                # so a persisted claim is stale by definition and is released on
                # load; otherwise Telegram/Web would refuse every later attempt.
                if job.video_regenerating:
                    job.video_regenerating = False
                    job.events.append(f"{utc_now()} STALE VIDEO REGENERATION CLAIM RELEASED")
                    job.event_log.append(JobEvent(
                        message="STALE VIDEO REGENERATION CLAIM RELEASED",
                        type="status", state=original_status.value))
                    self.repository.save_job(job)
                if original_status == JobStatus.PUBLISHING and not job.publish_task_ids:
                    job.status = JobStatus.READY
                    job.events.append(f"{utc_now()} PUBLISHING INTERRUPTED; RETURNED TO READY")
                    job.event_log.append(JobEvent(message="PUBLISHING INTERRUPTED; RETURNED TO READY",
                                                  type="status", state="READY"))
                    self.repository.save_job(job)
                elif original_status == JobStatus.VIDEO_READY and _active_video_file(job, self.root).is_file():
                    approved_version = next(
                        (vv for vv in job.video_versions if vv.approved), None
                    ) if job.video_versions else None
                    if approved_version and job.active_video_version and approved_version.version == job.active_video_version:
                        job.status = JobStatus.READY
                        job.events.append(f"{utc_now()} VIDEO RECOVERED AS READY (version {approved_version.version} approved)")
                        job.event_log.append(JobEvent(message=f"VIDEO RECOVERED AS READY (version {approved_version.version} approved)",
                                                      type="status", state="READY"))
                    else:
                        job.status = JobStatus.VIDEO_PENDING_APPROVAL
                        job.events.append(f"{utc_now()} VIDEO RECOVERED; REQUIRES APPROVAL")
                        job.event_log.append(JobEvent(message="VIDEO RECOVERED; REQUIRES APPROVAL",
                                                      type="status", state="VIDEO_PENDING_APPROVAL"))
                    self.repository.save_job(job)
                elif original_status == JobStatus.TTS_GENERATING and job.tts_active_task_ids:
                    # Issued Voice work is reconciled against the real queue at
                    # startup; replaying assets here can silently skip narration.
                    pass
                elif original_status in {JobStatus.SCRIPTING, JobStatus.SCRIPT_GENERATING, JobStatus.SCRIPT_READY,
                                          JobStatus.ASSET_GENERATION, JobStatus.ASSETS_READY,
                                          JobStatus.TTS_GENERATING, JobStatus.TTS_READY,
                                          JobStatus.VIDEO_GENERATION, JobStatus.VIDEO_READY,
                                          JobStatus.ASSEMBLY}:
                    recover_after_restart(job, discard=self.restart_dropped_tasks.append)
                    job.status = JobStatus.NEW
                    job.events.append(f"{utc_now()} RECOVERED AFTER RESTART")
                    job.event_log.append(JobEvent(message="RECOVERED AFTER RESTART",
                                                  type="status", state="NEW"))
                    self.repository.save_job(job)
                self.jobs[job.job_id] = job
                self.sequence = max(self.sequence, int(job.job_id.split("-")[-1]))
            except (ValueError, OSError):
                continue

    def create(self, topic: str, character_id: str, priority: int, source: str = "web",
               task_type: str = "image", min_vram_mb: int = 0, brand_id: str = "brand01",
               workflow: str | None = None, aspect_ratio: str = "16:9", output_preset: str = "youtube",
               scheduled_for: str | None = None, required_tags: list[str] | None = None, *, profile=None,
               target_duration: int | None = None) -> Job:
        from .configuration import generation_inputs, save_job_profile
        inputs = generation_inputs(brand_id, character_id, profile) if profile is not None else None
        with self.lock:
            year = int(utc_now()[:4])
            self.sequence = self.repository.next_job_sequence(year, self.sequence)
            job_id = f"{year}-{self.sequence:06d}"
            job = Job(job_id=job_id, topic=topic, character_id=character_id,
                      priority=priority, status=JobStatus.NEW,
                      created_at=utc_now(), source=source,
                      task_type=task_type, min_vram_mb=min_vram_mb,
                      brand_id=brand_id, workflow=workflow,
                      aspect_ratio=aspect_ratio,
                      output_preset=output_preset,
                      target_duration=target_duration,
                      scheduled_for=scheduled_for,
                      required_tags=list(required_tags or []),
                      max_retries=int(os.getenv("MAX_RETRIES", "3")),
                      events=[f"{utc_now()} JOB CREATED"],
                      event_log=[JobEvent(message="JOB CREATED", type="create", state="NEW")])
            directory = self.root / job_id
            for name in ("references", "images", "video", "audio", "subtitles", "final"):
                (directory / name).mkdir(parents=True, exist_ok=True)
            if inputs is not None:
                save_job_profile(job, inputs)
            self.jobs[job_id] = job
            (directory / "topic.txt").write_text(topic + "\n", encoding="utf-8")
            self._save(job)
            return job

    def delete(self, job_id: str) -> bool:
        with self.lock:
            if job_id not in self.jobs:
                return False
            from .configuration import job_profile_path
            profile_path = job_profile_path(self.jobs[job_id])
            self.repository.delete_job(job_id)
            del self.jobs[job_id]
            self._deleted.add(job_id)
            profile_path.unlink(missing_ok=True)
            shutil.rmtree(profile_path.with_suffix(".refs"), ignore_errors=True)
            shutil.rmtree(self.root / job_id, ignore_errors=True)
            return True

    def event(self, job: Job, message: str, *, type: str = "info",
              state: str | None = None, attempt: int | None = None,
              node: str | None = None, task_id: str | None = None,
              artifact_id: str | None = None, error: str | None = None) -> Job:
        with self.lock:
            if job.job_id in self._deleted:
                return job  # a stale reference must not recreate a deleted Job
            created_at = utc_now()
            job.events.append(f"{created_at} {message}")
            job.event_log.append(JobEvent(timestamp=created_at, message=message, type=type,
                                          state=state, attempt=attempt, node=node,
                                          task_id=task_id, artifact_id=artifact_id, error=error))
            self._save(job)
            self.repository.append_event(job.job_id, created_at, message)
            logger.info(message, extra={"job_id": job.job_id})
            return job

    def update(self, job: Job, status: JobStatus, event: str,
               *, attempt: int | None = None, node: str | None = None,
               task_id: str | None = None, artifact_id: str | None = None,
               error: str | None = None, state: str | None = None) -> Job:
        with self.lock:
            if job.job_id in self._deleted:
                return job  # a stale reference must not recreate a deleted Job
            job.status = status
            created_at = utc_now()
            job.events.append(f"{created_at} {event}")
            job.event_log.append(JobEvent(timestamp=created_at, message=event, type="status",
                                          state=state or status.value, attempt=attempt,
                                          node=node, task_id=task_id,
                                          artifact_id=artifact_id, error=error))
            self._save(job)
            self.repository.append_event(job.job_id, created_at, event)
            logger.info(event, extra={"job_id": job.job_id})
            from core import shared_storage
            if not shared_storage.LIBRARY.is_dir():
                return job  # no shared tree on this host (dev, tests): nothing to export
            if status == JobStatus.READY and not job.library_path and job.output_path:
                threading.Thread(target=self._export_library, args=(job,), daemon=True).start()
            elif status == JobStatus.PUBLISHED and job.library_path:
                threading.Thread(target=self._refresh_library, args=(job,), daemon=True).start()
            return job

    def _export_library(self, job: Job) -> None:
        """#573: an approved result is copied once into /vertep_share/library."""
        from core.library import export_job
        try:
            path = export_job(job)
        except Exception as error:  # noqa: BLE001 - the Job stays READY; the operator sees why
            self.event(job, f"LIBRARY EXPORT FAILED: {error}", type="error", error=str(error))
            return
        with self.lock:
            job.library_path = path
            self.event(job, f"LIBRARY EXPORTED: {path}")

    def _refresh_library(self, job: Job) -> None:
        from core.library import update_publication
        try:
            update_publication(job)
        except Exception as error:  # noqa: BLE001
            logger.warning("Library publication refresh failed: %s", error, extra={"job_id": job.job_id})

    def transition(self, job: Job, status: JobStatus, event: str) -> Job:
        with self.lock:
            if not job_transition_allowed(job.status, status):
                raise ValueError(f"Invalid job transition: {job.status.value} -> {status.value}")
            return self.update(job, status, event)

    def _save(self, job: Job) -> None:
        if job.job_id in self._deleted:
            return
        from core.workflow.runtime import workflow_runtime
        runtime = workflow_runtime()
        if runtime:
            runtime.observe_legacy_job(job)
        self.repository.save_job(job)

    def save_worker(self, worker: dict) -> None:
        self.workers[worker["node_name"]] = worker
        self.repository.save_worker(worker)

def _load_character_prompt(job: Job) -> tuple[str, dict | None]:
    from .configuration import job_character
    try:
        profile = job_character(job)
    except FileNotFoundError:
        return "", None
    return profile.system_prompt or "", profile.model_dump()


def generate_script(store: JobStore, job: Job) -> Job:
    if job.status in {JobStatus.PAUSED, JobStatus.CANCELLED}:
        return job
    initialize_plan(job)
    system_prompt, character = _load_character_prompt(job)
    if job.script is not None:
        job.script = normalize_script(job.script, job.topic)
        transition_stage(job, StageName.SCRIPT, StageStatus.RUNNING)
        store.event(job, "APPROVED STORYBOARD USED AS SCRIPT")
        store.transition(job, JobStatus.SCRIPT_PENDING_APPROVAL, "SCRIPT PENDING APPROVAL")
        if job.source.startswith("telegram:"):
            _send_script_approval_to_telegram(job)
        else:
            _progress(job, "SCRIPT_PENDING_APPROVAL")
        return job
    from .api.job_helpers import _enqueue_script_task
    from .knowledge_context import (
        KnowledgeRightsBlocked,
        KnowledgeVerificationUnavailable,
        pin_job_knowledge_snapshot,
    )
    if job.knowledge_snapshot is None:
        try:
            snap = pin_job_knowledge_snapshot(job, profile="script_agent", query=job.topic)
        except (KnowledgeVerificationUnavailable, KnowledgeRightsBlocked) as error:
            job.script_error = str(error)
            store.update(job, JobStatus.SCRIPT_FAILED, f"SCRIPT BLOCKED BY KNOWLEDGE RIGHTS: {error}")
            raise
        if snap is not None:
            store.event(job, f"KNOWLEDGE SNAPSHOT PINNED: {snap.get('snapshot_id') or 'none'}")
    if isinstance(job.knowledge_snapshot, dict) and job.knowledge_snapshot.get("formatted_context"):
        character = {**(character or {}), "knowledge_context": job.knowledge_snapshot["formatted_context"]}
    revision = getattr(job, 'revision', None)
    queued = _enqueue_script_task(store, job, system_prompt, character, revision)
    if queued is not None:
        return job
    return job

def approve_script(store: JobStore, job: Job, actor: str = "api") -> Job:
    if job.status != JobStatus.SCRIPT_PENDING_APPROVAL and job.status != JobStatus.SCRIPT_REVISION_REQUESTED:
        raise ValueError(f"Cannot approve script in status {job.status.value}")
    job.approved = True
    job.approval_status = "approved"
    job.version += 1
    store.transition(job, JobStatus.SCRIPT_APPROVED, f"SCRIPT APPROVED by {actor}")
    _progress(job, "SCRIPT_APPROVED")
    return job

def request_script_revision(store: JobStore, job: Job, revision: str, actor: str = "api") -> Job:
    if job.status != JobStatus.SCRIPT_PENDING_APPROVAL:
        raise ValueError(f"Cannot request script revision in status {job.status.value}")
    job.approval_status = "revision_requested"
    job.version += 1
    job.revision = revision
    store.transition(job, JobStatus.SCRIPT_REVISION_REQUESTED, f"SCRIPT REVISION REQUESTED by {actor}: {revision}")
    _progress(job, "SCRIPT_REVISION_REQUESTED")
    return job

def queue_script_regeneration(
    store: JobStore, job: Job, revision: str | None = None, *,
    from_approval: bool = False, actor: str | None = None,
) -> Job:
    """Prepare a fresh script attempt without doing generation inline."""
    if job.status != JobStatus.SCRIPT_REVISION_REQUESTED and not (
        from_approval and job.status == JobStatus.SCRIPT_PENDING_APPROVAL
    ):
        raise ValueError(f"Cannot regenerate script in status {job.status.value}")
    if job.knowledge_snapshot or job.voice_knowledge_snapshot:
        from .knowledge_context import verify_job_rerun_rights
        verify_job_rerun_rights(job)
        job.knowledge_snapshot = None
        job.voice_knowledge_snapshot = None
    # Issue #64 T3: carry the revision request forward.  Without this the
    # regenerated script is produced without the feedback that triggered the
    # revision, so the worker re-reads a stale prompt and the loop repeats.
    job.revision = revision
    job.script_revision_pending = False
    job.script_revision_chat_id = None
    job.script = None
    job.scenes = []
    job.stages = {}
    job.artifacts = [a for a in job.artifacts if a.kind == "input"]
    job.active_task_id = None
    job.script_task_id = None
    job.script_attempt = 0
    job.script_error = None
    job.active_task_ids.clear()
    job.completed_task_ids.clear()
    job.assigned_worker = None
    job.output_path = None
    job.version += 1
    event = f"SCRIPT REGENERATING by {actor}" if actor else "SCRIPT REGENERATING"
    return store.transition(job, JobStatus.SCRIPT_QUEUED, event)


def regenerate_script(store: JobStore, job: Job, revision: str | None = None) -> Job:
    return generate_script(store, queue_script_regeneration(store, job, revision))

def queue_storyboard(store: JobStore, job: Job, revision: str | None = None) -> Job:
    from .storyboard import StoryboardService
    job.storyboard_error = None
    # When the storyboard task is already in flight (job is STORYBOARD_GENERATING)
    # or pending approval, do not transition the job status — only re-queue the
    # task.  The normal flow (STORYBOARD_APPROVED -> STORYBOARD_QUEUED) still
    # works.
    if job.status not in {JobStatus.STORYBOARD_GENERATING, JobStatus.STORYBOARD_PENDING_APPROVAL}:
        store.transition(job, JobStatus.STORYBOARD_QUEUED, "STORYBOARD QUEUED")
    service = StoryboardService(store, executor=store.executor)
    service.queue(job, revision)
    return job

def _write_subtitles(store: JobStore, job: Job, durations: list[float]) -> Path | None:
    scenes = (job.script or {}).get("scenes", [])
    if not scenes:
        return None
    def stamp(seconds: float) -> str:
        millis = int(seconds * 1000)
        return f"{millis // 3600000:02d}:{millis // 60000 % 60:02d}:{millis // 1000 % 60:02d},{millis % 1000:03d}"
    cursor = 0.0
    blocks = []
    for index, scene in enumerate(scenes, 1):
        duration = durations[index - 1]
        text = scene.get("voiceover") or scene.get("text") or ""
        if text:
            blocks.append(f"{index}\n{stamp(cursor)} --> {stamp(cursor + duration)}\n{text}\n")
        cursor += duration
    if not blocks:
        return None
    path = store.root / job.job_id / "subtitles" / "video.srt"
    path.write_text("\n".join(blocks), encoding="utf-8")
    return path

def _narration_missing(job: Job) -> bool:
    """The script has lines to speak, but no scene was ever voiced."""
    return (any(scene.voiceover for scene in job.scenes)
            and not any(artifact.kind == "audio" for artifact in job.artifacts))


def _send_video_approval_to_telegram(job: Job) -> None:
    """Only the source chat has authority to use Telegram video approval buttons."""
    chat_id = job.source.split(":", 2)[1]
    from .storyboard_telegram import send_video_for_approval, video_approval_keyboard
    keyboard = video_approval_keyboard(job.job_id, job.active_video_version)
    delivered = send_video_for_approval(chat_id, job)
    text = (f"🎥 Відео {job.job_id} зібрано. Затвердити для публікації?" if delivered else
            f"⚠️ MP4 для {job.job_id} не доставлено в Telegram. Перегляньте відео у Web UI.")
    if _narration_missing(job):
        text += "\n🔇 Відео без озвучки. Увімкніть голос у картці персонажа й перегенеруйте відео."
    try:
        TelegramAdapter().send_message(chat_id, text, keyboard if delivered else None)
    except Exception:
        logger.warning("Telegram video approval notification failed", extra={"job_id": job.job_id})
    for admin_chat in dict.fromkeys(str(item) for item in _admin_chat_ids()):
        if admin_chat == chat_id:
            continue
        delivered_copy = send_video_for_approval(admin_chat, job)
        copy_text = (f"🎥 Відео {job.job_id} очікує затвердження в чаті-джерелі." if delivered_copy else
                     f"⚠️ MP4 для {job.job_id} не доставлено в Telegram. Статус доступний у Web UI.")
        try:
            TelegramAdapter().send_message(admin_chat, copy_text)
        except Exception:
            logger.warning("Telegram admin video notification failed", extra={"job_id": job.job_id})


def _send_script_approval_to_telegram(job: Job) -> None:
    """Send script approval request to Telegram admin chats."""
    chat_id = job.source.split(":", 2)[1]
    from .storyboard_telegram import render_script, script_keyboard
    script = job.script or {}
    try:
        chunks = render_script(script, job.job_id)
        keyboard = script_keyboard(job.job_id)
        for index, chunk in enumerate(chunks):
            markup = keyboard if index == len(chunks) - 1 else None
            TelegramAdapter().send_message(chat_id, chunk, markup)
    except Exception:
        logger.warning("Telegram script approval notification failed",
                       extra={"job_id": job.job_id})
    for admin_chat in _admin_chat_ids():
        if admin_chat == chat_id:
            continue
        try:
            chunks = render_script(script, job.job_id)
            keyboard = script_keyboard(job.job_id)
            for index, chunk in enumerate(chunks):
                markup = keyboard if index == len(chunks) - 1 else None
                TelegramAdapter().send_message(admin_chat, chunk, markup)
        except Exception:
            pass


def approve_video(store: JobStore, job: Job, actor: str = "api", *, expected_version: int | None = None,
                  expected_sha256: str | None = None) -> Job:
    """Approve assembled video and transition to READY.

    Approval is bound to the current ``active_video_version``.  An optional
    ``expected_version`` allows callers (Telegram callbacks) to reject a stale
    approval if the video has been regenerated since the preview was sent.
    ``expected_sha256`` binds the approval to the exact artifact the reviewer
    saw: it must match the immutable version record and the file on disk.

    The gate and the state mutation run under the store lock, so concurrent
    approvals of the same Job admit exactly one winner (Issue #81 R3).
    """
    with store.lock:
        if job.status != JobStatus.VIDEO_PENDING_APPROVAL:
            raise ValueError(f"Cannot approve video in status {job.status.value}")
        active = job.active_video_version
        if active is None:
            raise ValueError("No active video version to approve")
        if expected_version is not None and expected_version != active:
            raise ValueError(f"Stale video approval: expected v{expected_version}, active is v{active}")
        # Persist approval on the immutable version record
        vv = next((v for v in job.video_versions if v.version == active), None)
        if expected_sha256 is not None:
            if vv is None or vv.sha256 != expected_sha256:
                raise ValueError(
                    f"Stale video approval: reviewed hash does not match active v{active}")
            reviewed = store.root / job.job_id / vv.path
            if not reviewed.is_file():
                raise ValueError(f"Reviewed video artifact for v{active} is missing")
            if _digest(reviewed) != expected_sha256:
                raise ValueError(
                    f"Video artifact integrity mismatch for v{active}")
        if vv:
            vv.approved = True
            vv.approved_by = actor
            vv.approved_at = utc_now()
        job.approved = True
        job.approval_status = "approved"
        store.transition(job, JobStatus.VIDEO_APPROVED, f"VIDEO APPROVED by {actor} (v{active})")
        store.transition(job, JobStatus.VIDEO_READY, f"VIDEO READY (v{active})")
        store.transition(job, JobStatus.READY, f"VIDEO APPROVED; JOB READY by {actor} (v{active})")
    _progress(job, "VIDEO_APPROVED")
    return job


def request_video_revision(store: JobStore, job: Job, revision: str, actor: str = "api") -> Job:
    """Request video revision — store structured revision and apply it.

    Two supported outcomes (Issue #81 R1):

    * ``regenerate`` — pure re-render of the current inputs, the Job enters
      ``VIDEO_REVISION_REQUESTED`` and the caller dispatches regeneration.
    * free text — the revision has no render parameter to change, so it is
      applied to generation: the Job is routed through script regeneration and
      the same text is carried forward to the storyboard regeneration that
      follows script approval (``video_revision_upstream``).

    Empty/whitespace text is unsupported and rejected explicitly instead of
    being recorded as a revision that would never change the video.

    The gate and the state mutation run under the store lock, so concurrent
    requests admit exactly one routed revision (Issue #81 R3).
    """
    text = (revision or "").strip()
    if not text:
        raise ValueError("Video revision text is required")
    with store.lock:
        if job.status != JobStatus.VIDEO_PENDING_APPROVAL:
            raise ValueError(f"Cannot request video revision in status {job.status.value}")
        job.video_revisions.append(VideoRevision(
            version=job.active_video_version or 0,
            text=text, actor=actor,
        ))
        if text == "regenerate":
            store.transition(job, JobStatus.VIDEO_REVISION_REQUESTED,
                             f"VIDEO REVISION REQUESTED by {actor}: regenerate")
            return job
        # Issue #81 R1: apply the revision to generation, not only to revision_note.
        job.video_revision_upstream = text
        job.approval_status = "revision_requested"
        store.transition(job, JobStatus.SCRIPT_REVISION_REQUESTED,
                         f"VIDEO REVISION ROUTED TO SCRIPT by {actor}: {text}")
    return regenerate_script(store, job, revision=text)


def claim_video_regeneration(store: JobStore, job: Job, actor: str = "api") -> Job:
    """Reserve the single regeneration attempt slot of a Job (Issue #82).

    The claim is taken *before* the render is submitted and is persisted, so a
    second concurrent request — Web, Telegram or retry — is refused instead of
    starting a parallel render that would race on the same version number. The
    claim is released by :func:`release_video_regeneration` and by CORE restart
    (an in-flight render thread never survives a restart, so a persisted claim
    is stale by definition).
    """
    with store.lock:
        if job.status in {JobStatus.PAUSED, JobStatus.CANCELLED}:
            raise ValueError(f"Cannot regenerate video in status {job.status.value}")
        if job.video_regenerating:
            raise ValueError("Video regeneration already in progress")
        job.video_regenerating = True
        store._save(job)
        store.event(job, f"VIDEO REGENERATION CLAIMED by {actor}")
    return job


def release_video_regeneration(store: JobStore, job: Job) -> Job:
    """Release the regeneration claim on every exit path, success included."""
    with store.lock:
        if not job.video_regenerating:
            return job
        job.video_regenerating = False
        store._save(job)
        store.event(job, "VIDEO REGENERATION CLAIM RELEASED")
    return job


def _collect_reassembly_inputs(job) -> list:
    """Ordered render inputs for a video re-assembly (Issue #81 R2, #119).

    Registered scene artifacts are the only source: ordered by scene index and
    integrity-checked with SHA256.  For each scene the *current* registered
    artifact (the last one appended by ``finish_scene``) is selected **before**
    the integrity check: a corrupted or missing current artifact must never be
    silently replaced by an older, historical one (Issue #119).  The collection
    is extension-agnostic, so non-PNG frames and ``video_scene`` clips for
    ``task_type == "video"`` are covered.

    If any scene has no registered accepted artifact at all (empty or
    unresolved ``artifact_ids``) or its current artifact is missing/fails its
    checksum, the set of current artifacts is insufficient: re-assembly is
    explicitly blocked by returning an empty list (the caller keeps the previous
    immutable video versions and fails the render) instead of proceeding with a
    partial slide.

    No globbing of ``images/``, ``storyboard/`` or ``frames/`` is performed:
    those directories hold historical versions, and lexicographic filename
    order is wrong (``sb-1-10`` sorts before ``sb-1-2``).
    """
    from .state import store
    from .artifacts import _digest
    root = store.root / job.job_id
    accepted = {"video_scene"} if job.task_type == "video" else {"image"}
    by_id = {artifact.artifact_id: artifact for artifact in job.artifacts}
    inputs: dict[int, object] = {}
    rejected: list[str] = []
    for scene in sorted(job.scenes, key=lambda value: value.index):
        # The current artifact is the last id appended by ``finish_scene``. If
        # that newest id does not resolve (Issue #119 / #177.2), the current
        # registration is missing: we must NOT silently fall back to an older,
        # historical artifact, because that would resurrect a stale revision.
        newest_id = scene.artifact_ids[-1] if scene.artifact_ids else None
        if newest_id is not None and newest_id not in by_id:
            rejected.append(f"scene {scene.index} (current artifact id unresolved)")
            continue
        resolved = [by_id[artifact_id] for artifact_id in scene.artifact_ids
                    if artifact_id in by_id]
        registered = [artifact for artifact in resolved if artifact.kind in accepted]
        if not registered:
            if not resolved:
                # A scene with empty or unresolved ``artifact_ids`` has no
                # registration at all: the required set is incomplete, so
                # re-assembly is blocked instead of rendering a partial slide.
                rejected.append(f"scene {scene.index} (no registered artifact)")
            else:
                # Resolved but none of the required kind (e.g. an image or
                # audio artifact on a video task): the scene lacks its required
                # artifact. This is an incomplete required set for ANY task
                # type, so re-assembly is blocked instead of silently skipping
                # the scene and rendering a partial input list (Issue #177.1).
                rejected.append(f"scene {scene.index} (no required {accepted} artifact)")
            continue
        # finish_scene appends new artifacts, so the last one is current.
        current = registered[-1]
        path = root / current.path
        if not path.is_file():
            rejected.append(f"{current.artifact_id} (missing)")
            continue
        if current.sha256 and _digest(path) != current.sha256:
            rejected.append(f"{current.filename} (integrity)")
            continue
        inputs[scene.index] = path
    if rejected:
        store.event(job, f"RE-ASSEMBLY ARTIFACTS REJECTED: {', '.join(rejected)}")
        return []
    return [inputs[index] for index in sorted(inputs)]


def _notify_video_regeneration(job, prefix: str) -> None:
    """Notify the owning Telegram chat; Web jobs are reported via job events."""
    source = str(getattr(job, "source", "") or "")
    if not source.startswith("telegram:"):
        return
    try:
        TelegramAdapter().send_message(source.split(":", 2)[1], f"{prefix}{job.job_id}.")
    except Exception:
        pass


def _narrate_before_reassembly(store: JobStore, job: Job) -> bool:
    """Voice a silent Job whose character got a voice later; the TTS result then assembles it."""
    from .api.job_helpers.dispatch import (
        CharacterVoiceUnavailable, _character_voice_enabled, _dispatch_tts, _has_voice_worker)
    try:
        if not (_narration_missing(job) and _has_voice_worker(store) and _character_voice_enabled(job)):
            return False
    except CharacterVoiceUnavailable:
        return False  # a re-assembly never needed the Characters module
    store.transition(job, JobStatus.TTS_GENERATING, "TTS GENERATION STARTED")
    _dispatch_tts(store, job)
    return True


def _finalize_video_regenerate(job) -> None:
    """Re-run assembly for video revision using registered scene artifacts.

    The claim taken before dispatch is released on *every* exit path — success,
    refusal, no inputs and failure — so a finished or aborted render can never
    leave the Job permanently blocked for regeneration (Issue #82).
    """
    from .state import store
    try:
        job = store.jobs.get(job.job_id)
        if not job:
            return
        if job.status in {JobStatus.PAUSED, JobStatus.CANCELLED}:
            logger.info("Video regeneration skipped: job is %s", job.status.value,
                        extra={"job_id": job.job_id})
            return
        images = _collect_reassembly_inputs(job)
        if images:
            with store.lock:
                job.status = JobStatus.ASSETS_READY
                job.video_regenerating = True
                store._save(job)
            if not _narrate_before_reassembly(store, job):
                finalize_job_safe(store, job, images)
        else:
            # store.update acquires the store lock itself (non-reentrant).
            job.video_regenerating = False
            store.update(job, JobStatus.VIDEO_FAILED,
                         "NO REGISTERED SCENE ARTIFACTS FOR RE-ASSEMBLY")
            _notify_video_regeneration(job, f"❌ Не знайдено зареєстрованих кадрів для перезбірки {job.job_id}.")
    except Exception as error:
        logger.error("Video regeneration failed: %s", error, extra={"job_id": job.job_id})
        try:
            with store.lock:
                job.video_regenerating = False
            _notify_video_regeneration(job, f"❌ Помилка перегенерування {job.job_id}: {error}")
        except Exception:
            pass
    finally:
        # Success path included: the claim is a per-attempt lease, not a state.
        # When assembly was dispatched asynchronously to a Worker, the claim stays
        # active until assembly_result (or pause/cancel) completes it.
        try:
            current = store.jobs.get(job.job_id)
            if current is not None and not (
                current.status == JobStatus.ASSEMBLY and bool(current.assembly_task_ids)
            ):
                release_video_regeneration(store, current)
        except Exception:
            pass


def regenerate_video(store: JobStore, job: Job) -> Job:
    """Re-run assembly after video revision request."""
    if job.status != JobStatus.VIDEO_REVISION_REQUESTED:
        raise ValueError(f"Cannot regenerate video in status {job.status.value}")
    store.transition(job, JobStatus.ASSEMBLY, "VIDEO REGENERATING")
    return job


def _admin_chat_ids() -> list[str]:
    from .telegram_store import get_admin_chat_ids
    return get_admin_chat_ids()


def _do_publish_single(job: Job, channel: str) -> dict:
    """Direct (CORE-side) publication to a single channel — used by local fallback.

    Returns the publication receipt dict. This is the synchronous, non-task-queue
    path; when a Publisher Worker is available the task goes through the queue
    instead.
    """
    from adapters.providers import providers
    video_path = job.output_path or ""
    metadata = (job.script or {}) | {"job_id": job.job_id, "character_id": job.character_id,
                                     "brand_id": job.brand_id}
    if channel == "telegram":
        from .publishing_targets import telegram_target
        metadata["telegram_chat_id"] = telegram_target(job)
    publisher = providers.publisher()
    if channel not in publisher.available_channels():
        return {"channel": channel, "status": "FAILED", "error": f"Unknown channel: {channel}"}
    return publisher.publish(channel, video_path, metadata)


def _scene_narration(store: JobStore, job: Job, durations: list[float]) -> tuple[Path | None, list[float]]:
    """Join the per-scene voices into one track, each line starting with its scene.

    A scene shorter than its line grows to fit it, so no line is cut or overlaps the next.
    shortcut: finished video clips keep their own length, so a line longer than its clip
    shifts the following ones; stretch the clips if that becomes audible.
    """
    root = store.root / job.job_id
    voices = {artifact.scene_id: root / artifact.path for artifact in job.artifacts
              if artifact.kind == "audio" and artifact.scene_id}
    scenes = sorted(job.scenes, key=lambda scene: scene.index)[:len(durations)]
    lines = [voices.get(scene.scene_id) if scene.voiceover else None for scene in scenes]
    if not any(lines):
        return None, durations
    fitted, chunks, sound = list(durations), [], None
    for index, line in enumerate(lines):
        if line is None:
            chunks.append(b"")
            continue
        with wave.open(str(line), "rb") as source:
            current = (source.getnchannels(), source.getsampwidth(), source.getframerate())
            if sound not in (None, current):
                raise ValueError("Scene voices have different audio formats")
            sound = current
            channels, width, rate = current
            if channels > 2 or width != 2 or not 8000 <= rate <= 48000:
                raise ValueError("Unsupported scene voice format")
            # The length comes from the sound itself: a header may claim any number of frames.
            chunks.append(source.readframes(source.getnframes()))
            fitted[index] = max(durations[index], round(len(chunks[-1]) / (channels * width * rate) + 0.3, 2))
    path = root / "audio" / "narration.wav"
    with wave.open(str(path), "wb") as target:
        target.setnchannels(channels)
        target.setsampwidth(width)
        target.setframerate(rate)
        for chunk, duration in zip(chunks, fitted):
            target.writeframes(chunk.ljust(round(duration * rate) * channels * width, b"\0"))
    return path, fitted


def assembly_plan(job_store: JobStore, job: Job, images: list[Path]) -> dict:
    """Resolve the approved inputs of one assembly attempt (Issue #122 §9.3).

    Everything the render needs is read from the approved Job state, so the plan
    is identical for the Native route and for a Worker-executed attempt: the same
    materials, voice, music, subtitles, watermark, aspect, preset and script.
    """
    image_list = [images] if isinstance(images, Path) else list(images)
    scenes = (job.script or {}).get("scenes", [])
    durations = [float(scene.get("duration", 5)) for scene in scenes]
    voice, durations = _scene_narration(job_store, job, durations)
    audio_files = [path for path in (job_store.root / job.job_id / "audio").glob("*")
                   if path.suffix.lower() in {".wav", ".mp3", ".aac", ".m4a", ".ogg"}]
    voice = voice or next((path for path in audio_files if path.stem.startswith("voice")), None)
    music = next((path for path in audio_files if path.stem.startswith("music")), None)
    subtitles = _write_subtitles(job_store, job, durations)
    from .configuration import job_brand
    brand = job_brand(job)
    watermark_value = brand.get("metadata", {}).get("watermark")
    existing = [int(v.version) for v in job.video_versions if v.version is not None]
    next_version = max(existing, default=0) + 1
    job_dir = job_store.root / job.job_id
    return {
        "materials": image_list,
        "audio": voice,
        "music": music,
        "subtitles": subtitles,
        "watermark": Path(watermark_value) if watermark_value else None,
        "durations": durations,
        "aspect_ratio": job.aspect_ratio,
        "preset": job.output_preset,
        "task_type": job.task_type,
        "script": approved_narration(job),
        "version": next_version,
        "output": job_dir / "final" / f"video-v{next_version}.mp4",
    }


def approved_narration(job: Job) -> str:
    """Canonical approved narration text (Issue #122 §9.11.1).

    The concatenation of the approved scene texts in scene order, separated by one
    newline, with no pause tags and no content the operator has not approved: the
    external engine may never generate its own script (LLM) or narration (TTS).
    """
    scenes = (job.script or {}).get("scenes", [])
    lines = []
    for scene in scenes:
        if not isinstance(scene, dict):
            continue
        line = str(scene.get("voiceover") or "").strip() or str(scene.get("text") or "").strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def effective_engine_id(engine) -> str:
    """Identifier of the effective video engine, ``native`` when there is none.

    Engines without an explicit identity use the Native identifier. The caller
    must reject an unidentified engine that declares a foreign provider.
    """
    value = getattr(engine, "engine_id", None)
    return value if isinstance(value, str) and value else "native"


def _is_native_engine(engine) -> bool:
    """Check whether the engine identity and provider permit Native assembly."""
    engine_id = getattr(engine, "engine_id", None)
    if isinstance(engine_id, str) and engine_id and engine_id != "native":
        return False
    provider = getattr(engine, "provider", None)
    if isinstance(provider, str) and provider and provider.strip().lower() != "native":
        return False
    return True


def _finish_video_version(job: Job, job_store: JobStore, output: Path, version: int) -> None:
    """Record an accepted render as the new current immutable video version.

    Shared by the Native route and the Worker-executed assembly result, so a
    version is registered identically no matter which engine produced it.
    """
    revision_note = job.video_revisions[-1].text if job.video_revisions else None
    job.video_versions.append(VideoVersion(
        version=version, path=f"final/{output.name}", sha256=_digest(output),
        revision_note=revision_note,
    ))
    job.active_video_version = version
    job.output_path = str(output)
    # Issue #81 R1: the upstream text (script + storyboard regeneration) has
    # been consumed by this render, so it must not leak into later storyboard
    # regenerations of the job.
    job.video_revision_upstream = None
    final_dir = output.parent
    # Backward-compat pointer so legacy consumers of final/video.mp4 keep working
    legacy_latest = final_dir / "video.mp4"
    try:
        if legacy_latest.exists() or legacy_latest.is_symlink():
            legacy_latest.unlink()
        legacy_latest.symlink_to(output.name)
    except OSError:
        # Windows without developer mode: fallback to copying the file
        try:
            shutil.copy2(str(output), str(legacy_latest))
        except OSError:
            pass


def finalize_job(store: JobStore, job: Job, images: Path | list[Path]) -> Job:
    if job.status in {JobStatus.PAUSED, JobStatus.CANCELLED}:
        return job
    image_list = [images] if isinstance(images, Path) else images
    store.update(job, JobStatus.ASSETS_READY, f"{len(image_list)} IMAGE(S) READY")
    transition_stage(job, StageName.ASSEMBLY, StageStatus.RUNNING)
    store.update(job, JobStatus.ASSEMBLY, "ASSEMBLY STARTED")
    _progress(job, "ASSEMBLY")
    video_engine = providers.video_engine()
    if effective_engine_id(video_engine) == "native" and not _is_native_engine(video_engine):
        transition_stage(job, StageName.ASSEMBLY, StageStatus.FAILED)
        store.update(job, JobStatus.FAILED, "UNIDENTIFIED VIDEO ENGINE IS NOT NATIVE")
        return job
    plan = assembly_plan(store, job, image_list)
    subtitles = plan["subtitles"]
    next_version = plan["version"]
    # i.0.0.4.98 (#498): every final assembly, including the native FFmpeg engine,
    # is executed by a Worker. CORE only decides the attempt (immutable
    # engine/config/input snapshot, durable submit key), dispatches it and later
    # verifies/imports the result. There is no CORE-side render and no fallback
    # to one: a missing or incapable Worker leaves the task queued (refusal, not
    # substitution).
    from .api.job_helpers import (_assembly_submit_key, _assembly_input_digest,
                                  _assembly_task_for, _engine_snapshot,
                                  _enqueue_assembly_task)
    digest = _assembly_input_digest(
        job, materials=plan["materials"], audio=plan["audio"],
        music=plan["music"], subtitles=subtitles, watermark=plan["watermark"],
        script=plan["script"],
    )
    submit_key = _assembly_submit_key(job, version=next_version, input_digest=digest)
    snapshot = _engine_snapshot(job, version=next_version, submit_key=submit_key,
                             engine=video_engine)
    task = _assembly_task_for(job, submit_key=submit_key, snapshot=snapshot,
                              job_store=store, **plan)
    _enqueue_assembly_task(job, task)
    store.event(job, f"ASSEMBLY v{next_version} DISPATCHED TO WORKER "
                     f"(engine={snapshot['engine_id']})")
    return job


def prepare_job(store: JobStore, job: Job) -> Job:
    if job.status in {JobStatus.PAUSED, JobStatus.CANCELLED}:
        return job
    if job.status == JobStatus.NEW:
        store.transition(job, JobStatus.SCRIPT_QUEUED, "SCRIPT QUEUED")
    if job.script is None and job.status in {JobStatus.SCRIPT_QUEUED, JobStatus.SCRIPT_FAILED}:
        generate_script(store, job)
    return job

def prepare_job_safe(store: JobStore, job: Job) -> Job:
    try:
        return prepare_job(store, job)
    except Exception as error:
        logger.exception("Pipeline failed", extra={"job_id": job.job_id})
        store.update(job, JobStatus.FAILED, f"PIPELINE FAILED: {error}")
        return job

def finalize_job_safe(store: JobStore, job: Job, image: Path | list[Path]) -> Job:
    try:
        return finalize_job(store, job, image)
    except Exception as error:
        logger.exception("Assembly failed", extra={"job_id": job.job_id})
        try:
            transition_stage(job, StageName.ASSEMBLY, StageStatus.FAILED, str(error))
        except ValueError:
            pass
        store.update(job, JobStatus.FAILED, f"ASSEMBLY FAILED: {error}")
        return job
