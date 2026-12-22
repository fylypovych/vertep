"""Conservative, reference-aware retention of Job records and work files."""
import logging
import os
import re
import shutil
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path

from .models import JobStatus

logger = logging.getLogger("core")
_TERMINAL = {JobStatus.READY, JobStatus.PUBLISHED, JobStatus.FAILED, JobStatus.CANCELLED}
_WORK_KEEP = {"job.json", "events.jsonl", "topic.txt", "manifest.json", "references"}


def _retention(value: int | None, variable: str, default: int) -> int:
    days = int(os.getenv(variable, str(default))) if value is None else value
    if days <= 0:
        raise ValueError("Retention days must be positive")
    return days


def _last_activity(job) -> float:
    stamps = [job.created_at, *(event.timestamp for event in job.event_log)]
    stamps.extend(v.approved_at for v in job.video_versions if v.approved_at)
    try:
        # Legacy events may not have timezone offsets; treat those as
        # uncertain rather than prematurely deleting anything.
        values = [datetime.fromisoformat(value.replace("Z", "+00:00")) for value in stamps]
        if any(value.tzinfo is None for value in values):
            return float("inf")
        return max(value.timestamp() for value in values)
    except (ValueError, TypeError, AttributeError):
        return float("inf")


def _queue_reason(store, job, queue, preparing) -> str | None:
    if preparing is not None and job.job_id in preparing:
        return "preparation running"
    if (job.assigned_worker or job.video_regenerating or job.active_task_id
            or job.active_task_ids or job.tts_active_task_ids or job.script_task_id
            or job.storyboard_task_id or job.image_storyboard_task_ids
            or job.assembly_task_id or job.assembly_task_ids or job.publish_task_ids):
        return "active task or generation recorded"
    if any(worker.get("current_job") == job.job_id for worker in store.workers.values()):
        return "worker still owns job"
    if any(item.get("status") not in {"COMPLETED", "FAILED", "CANCELLED"}
           for item in job.media_operations.values()):
        return "media operation pending or unknown"
    if any(item.get("state") != "released"
           for item in job.assembly_releases.values()):
        return "assembly release not confirmed"
    if job.publish_intent or any(receipt.get("status") != "PUBLISHED"
                                 for receipt in job.publication_results.values()):
        return "publication intent or retry pending"
    if queue is not None:
        try:
            # Read inflight after ready; the job's persistent task IDs also
            # fence a claim/requeue moving between these two snapshots.
            # Only a scene dead letter can be retried by the operator.
            retryable = [task for task in queue.dead_letters() if task.get("scene_id")]
            for task in queue.ready_tasks() + queue.inflight_tasks() + retryable:
                if task.get("job_id") == job.job_id:
                    return "queue, lease or dead-letter references job"
        except Exception:
            return "queue state unavailable"
    return None


def _job_directory(store, job) -> Path:
    root = Path(store.root).resolve()
    directory = root / job.job_id
    if directory.is_symlink() or directory.resolve().parent != root or directory == root:
        raise ValueError("Unsafe job directory")
    return directory


def _points_into(path: str | None, directory: Path) -> bool:
    if not path:
        return False
    try:
        return Path(path).resolve().is_relative_to(directory)
    except (OSError, ValueError):
        return True  # unknown ownership: keep


def _external_reference(store, job, directory: Path, *, files_only: bool) -> str | None:
    for other in store.jobs.values():
        if other.job_id == job.job_id:
            continue
        if not files_only and (other.shared_source or {}).get("job_id") == job.job_id:
            return "source for another job"
        if (_points_into(other.output_path, directory)
                or _points_into(other.publish_delivery_contract.get("path"), directory)):
            return "another job refers to work files"
    return None


def _empty_job_reason(store, job, directory: Path) -> str | None:
    # Metadata from a completed job, a recoverable failure, an approval, or a
    # published result is not scratch data. Keep it even if the media is gone.
    if job.status not in {JobStatus.FAILED, JobStatus.CANCELLED}:
        return "approved/finished job record retained"
    if (job.approved or job.approval_status == "approved" or job.approved_channels
            or job.published_to or job.published_channels or job.publication_results
            or job.shared_approvals or job.shared_publications or job.shared_source
            or job.character_owner_brand or job.character_owner_brands
            or job.output_path or job.library_path or job.script or job.scenes
            or job.artifacts or job.video_versions or job.storyboards
            or job.knowledge_snapshot or job.voice_knowledge_snapshot
            or job.scenario_source or job.scheduled_for or job.completed_task_ids
            or job.media_operations or job.stages or job.publish_delivery_contract):
        return "data, approval, provenance or retry history retained"
    from .configuration import job_profile_path
    profile = job_profile_path(job)
    if profile.exists() or profile.is_symlink() or profile.with_suffix(".refs").exists() or profile.with_suffix(".refs").is_symlink():
        return "generation snapshot retained"
    if directory.exists():
        for path in directory.rglob("*"):
            if path.is_symlink() or (not path.is_dir()
                                     and path.relative_to(directory).as_posix()
                                     not in {"job.json", "events.jsonl", "topic.txt", "manifest.json"}):
                return "unclassified work material retained"
    return None


def _report(days, dry_run, cleaned, retained, errors):
    return {"dry_run": dry_run, "retention_days": days, "jobs": cleaned,
            "count": len(cleaned), "retained": retained, "errors": errors}


def _job_ids(store):
    with store.lock:
        return list(store.jobs)


def _guard(locks, job_id):
    return locks[job_id] if locks is not None else nullcontext()


def cleanup_jobs(store, retention_days: int | None = None, dry_run: bool = True, *,
                 queue=None, result_locks=None, preparing=None) -> dict:
    """Retire only empty, unreferenced failed/cancelled records after retention.

    READY/PUBLISHED and recoverable material are governed by work retention,
    not silent deletion of their approval/publication history.
    """
    days = _retention(retention_days, "JOB_RETENTION_DAYS", 30)
    cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
    cleaned, retained, errors = [], {}, {}
    for job_id in _job_ids(store):
        with _guard(result_locks, job_id), store.lock:
            job = store.jobs.get(job_id)
            if job is None or job.status not in _TERMINAL:
                continue
            if _last_activity(job) >= cutoff:
                retained[job_id] = "retention not reached"
                continue
            try:
                directory = _job_directory(store, job)
                reason = (_queue_reason(store, job, queue, preparing)
                          or _external_reference(store, job, directory, files_only=False)
                          or _empty_job_reason(store, job, directory)
                          or store.repository.retention_reason(job, files_only=False))
                if reason:
                    retained[job_id] = reason
                    continue
                if not dry_run:
                    # Repository must confirm deletion before any filesystem
                    # data is removed (JobStore.delete handles both).
                    if not store.delete(job_id):
                        raise RuntimeError("Job disappeared before removal")
                    if directory.exists():
                        raise OSError("Job directory still exists after cleanup")
                    logger.info("Maintenance retired empty job", extra={"job_id": job_id})
                cleaned.append(job_id)
            except Exception as error:
                errors[job_id] = type(error).__name__
                logger.warning("Job cleanup failed (%s)", type(error).__name__, extra={"job_id": job_id})
    return _report(days, dry_run, cleaned, retained, errors)


def _local_file(directory: Path, relative: str) -> Path:
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError("Unsafe work-file reference")
    return directory / path


def _verified_handoff(job, directory: Path) -> tuple[Path, set[Path]] | None:
    from .library import verified_exported_video, switched_to_library
    from .shared_storage import sha256_file

    active = next((v for v in job.video_versions if v.version == job.active_video_version), None)
    if job.active_video_version is not None and (active is None or not active.approved):
        return None
    archived = verified_exported_video(job, active.sha256 if active else None)
    if archived is None:
        return None
    checksum = sha256_file(archived)
    # Verify both the authoritative work copy and the exported digest. An
    # already switched pointer is legitimate on retry/after CORE restart.
    original = _local_file(directory, active.path if active else "final/video.mp4")
    if not switched_to_library(job):
        if (not job.output_path or Path(job.output_path).resolve() != original.resolve()
                or original.is_symlink() or not original.is_file()
                or not original.resolve().is_relative_to(directory)
                or sha256_file(original) != checksum):
            return None
    removable = set()
    for path in {original, directory / "final" / "video.mp4"}:
        if (path.is_file() and path.resolve().is_relative_to(directory)
                and (not path.is_symlink() or path.resolve() == original.resolve())
                and sha256_file(path) == checksum):
            removable.add(path)
    return archived, removable


def _keep_paths(job, directory: Path, removable: set[Path]) -> set[Path]:
    keep = {directory / name for name in _WORK_KEEP - {"references"}}
    references = directory / "references"
    if references.is_symlink() or (references.is_dir() and any(references.iterdir())):
        keep.add(references)
    # Old immutable versions, input/reference files and all registered
    # non-archived artifacts retain their historical paths and verification.
    for version in job.video_versions:
        path = _local_file(directory, version.path)
        if version.version != job.active_video_version or path not in removable:
            keep.add(path)
    for artifact in job.artifacts:
        path = _local_file(directory, artifact.path)
        if path not in removable or artifact.kind != "video":
            keep.add(path)
        elif not path.is_file():
            keep.add(path)
        else:
            from .shared_storage import sha256_file
            if sha256_file(path) != artifact.sha256:
                keep.add(path)
    if job.output_path and _points_into(job.output_path, directory):
        path = Path(job.output_path).resolve()
        if path not in removable:
            keep.add(path)
    return keep


def _remove_work(directory: Path, keep: set[Path], removable: set[Path]) -> None:
    """Only proven duplicates and stale scratch inside generated work folders.

    Unregistered does not mean disposable (e.g. manually supplied material).
    Never recurse through unknown root entries or a symlink.
    """
    scratch_cutoff = datetime.now(timezone.utc).timestamp() - 24 * 3600

    def remove(path):
        if path in keep:
            return
        if path in removable:
            path.unlink()
        elif path.is_symlink():
            return
        elif path.is_dir():
            for child in list(path.iterdir()):
                remove(child)
            if not any(path.iterdir()):
                path.rmdir()
        elif _LEFTOVER.search(path.name) and path.stat().st_mtime < scratch_cutoff:
            path.unlink()

    if directory.is_dir():
        for name in ("images", "video", "audio", "subtitles", "final", "operations", "references"):
            item = directory / name
            if item.exists() and not item.is_symlink():
                remove(item)


def cleanup_work_files(store, retention_days: int | None = None, dry_run: bool = True, *,
                       queue=None, result_locks=None, preparing=None) -> dict:
    """#573: remove unreferenced work, retaining Job history.

    Persist the verified archive pointer before deleting its duplicate.
    Preserve non-exported registered artifacts and old versions, rather than
    silently invalidating artifact/history/download/approval contracts.
    """
    days = _retention(retention_days, "WORK_RETENTION_DAYS", 7)
    cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
    cleaned, retained, errors = [], {}, {}
    for job_id in _job_ids(store):
        with _guard(result_locks, job_id), store.lock:
            job = store.jobs.get(job_id)
            if job is None or job.work_cleaned_at or job.status not in {
                    JobStatus.READY, JobStatus.PUBLISHED, JobStatus.CANCELLED}:
                continue
            if _last_activity(job) >= cutoff:
                retained[job_id] = "retention not reached"
                continue
            try:
                directory = _job_directory(store, job)
                reason = (_queue_reason(store, job, queue, preparing)
                          or _external_reference(store, job, directory, files_only=True)
                          or store.repository.retention_reason(job, files_only=True, queue_idle=queue is not None))
                if reason:
                    retained[job_id] = reason
                    continue
                approved = job.status in {JobStatus.READY, JobStatus.PUBLISHED}
                handoff = _verified_handoff(job, directory) if approved else None
                if approved and handoff is None:
                    retained[job_id] = "verified copy of approved video unavailable"
                    continue
                archive, removable = handoff if handoff else (None, set())
                keep = _keep_paths(job, directory, removable)
                if dry_run:
                    cleaned.append(job_id)
                    continue
                if archive is not None:
                    from .shared_storage import sha256_file
                    from .library import sync_exported_video
                    sync_exported_video(archive)
                    old_path, old_hash = job.output_path, job.library_video_sha256
                    job.output_path = str(archive)
                    job.library_video_sha256 = sha256_file(archive)
                    try:
                        # Commit the location before unlink; retry after a
                        # partial filesystem error can still use the archive.
                        store._save(job)
                    except Exception:
                        job.output_path, job.library_video_sha256 = old_path, old_hash
                        raise
                if archive is not None:
                    from .library import verified_exported_video
                    if verified_exported_video(job, job.library_video_sha256) != archive:
                        job.output_path, job.library_video_sha256 = old_path, old_hash
                        store._save(job)
                        raise OSError("Library copy changed before cleanup")
                _remove_work(directory, keep, removable)
                job.work_cleaned_at = datetime.now(timezone.utc).isoformat()
                try:
                    store.event(job, f"WORK FILES REMOVED after {days} days")
                except Exception:
                    job.work_cleaned_at = None
                    raise
                cleaned.append(job_id)
            except Exception as error:
                errors[job_id] = type(error).__name__
                logger.warning("Work cleanup failed (%s)", type(error).__name__, extra={"job_id": job_id})
    return _report(days, dry_run, cleaned, retained, errors)


# Interrupted atomic writes: ``x.tmp``, ``.x.<task>.part`` and ``.x.<task>.part.mp4``,
# never numbered backup chunks such as ``x.vtbackup.part0001``.
_LEFTOVER = re.compile(r"(\.tmp|\.part(\.[A-Za-z][A-Za-z0-9]*)?)$")


def cleanup_temporary_files(root: str | Path, older_than_hours: int = 24, dry_run: bool = True, *,
                            store=None, queue=None, result_locks=None, preparing=None) -> list[str]:
    cutoff = datetime.now(timezone.utc).timestamp() - older_than_hours * 3600
    removed = []
    root = Path(root).resolve()
    for path in root.rglob("*"):
        if not _LEFTOVER.search(path.name) or path.is_symlink() or not path.is_file():
            continue
        if store is not None:
            relative = path.relative_to(root)
            if len(relative.parts) < 3 or relative.parts[1] not in {
                    "images", "video", "audio", "subtitles", "final", "operations"}:
                continue  # unknown files and references are not per-job scratch
            job_id = relative.parts[0]
        else:
            job_id = ""
        with _guard(result_locks, job_id), (store.lock if store is not None else nullcontext()):
            if store is not None:
                job = store.jobs.get(job_id)
                if (job is None or job.status not in _TERMINAL
                        or _queue_reason(store, job, queue, preparing)):
                    continue
                try:
                    directory = _job_directory(store, job)
                    keep = _keep_paths(job, directory, set())
                    if (not path.resolve().is_relative_to(directory)
                            or any(path.is_relative_to(item) for item in keep)
                            or _external_reference(store, job, directory, files_only=True)
                            or store.repository.retention_reason(job, files_only=True, queue_idle=queue is not None)):
                        continue
                except Exception:
                    continue  # unknown ownership / unavailable repository
            try:
                modified = path.stat().st_mtime
                if modified < cutoff and not path.is_symlink():
                    if not dry_run:
                        path.unlink(missing_ok=True)
                    removed.append(str(path))
            except FileNotFoundError:
                continue  # an atomic write renamed it meanwhile: not a leftover
            except OSError as error:
                logger.warning("Temporary file cleanup failed (%s)", type(error).__name__)
    return removed
