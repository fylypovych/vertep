import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from .models import JobStatus


def cleanup_jobs(store, retention_days: int | None = None, dry_run: bool = True) -> dict:
    days = retention_days or int(os.getenv("JOB_RETENTION_DAYS", "30"))
    cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
    terminal = {JobStatus.READY, JobStatus.PUBLISHED, JobStatus.FAILED, JobStatus.CANCELLED}
    candidates = []
    for job in list(store.jobs.values()):
        if job.status not in terminal or datetime.fromisoformat(job.created_at).timestamp() >= cutoff:
            continue
        candidates.append(job.job_id)
        if not dry_run:
            store.delete(job.job_id)
    return {"dry_run": dry_run, "retention_days": days, "jobs": candidates, "count": len(candidates)}


# Files a Job dir keeps after its work/ files are removed: the record, its events and the topic.
_WORK_KEEP = {"job.json", "events.jsonl", "topic.txt"}


def cleanup_work_files(store, retention_days: int | None = None, dry_run: bool = True) -> dict:
    """#573 (owner 04.12.2026): remove work/ files 7 days after approval or cancellation.

    The Job record stays; an approved Job keeps its result in library/ and its
    ``output_path`` is moved there first, so publishing and download still work.
    """
    days = retention_days or int(os.getenv("WORK_RETENTION_DAYS", "7"))
    cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
    cleaned = []
    for job in list(store.jobs.values()):
        approved = job.status in {JobStatus.READY, JobStatus.PUBLISHED} and job.library_path
        if job.work_cleaned_at or not (approved or job.status == JobStatus.CANCELLED):
            continue
        finished = job.event_log[-1].timestamp if job.event_log else job.created_at
        if datetime.fromisoformat(finished).timestamp() >= cutoff:
            continue
        if approved:
            from .library import exported_folder
            folder = exported_folder(job)
            if folder is None or not (folder / "video.mp4").is_file():
                continue  # no verified copy in library/: keep the work files
        cleaned.append(job.job_id)
        if dry_run:
            continue
        with store.lock:
            if approved:
                job.output_path = str(folder / "video.mp4")
            directory = Path(store.root) / job.job_id
            for item in (directory.iterdir() if directory.is_dir() else []):
                if item.name in _WORK_KEEP:
                    continue
                if item.is_dir() and not item.is_symlink():
                    shutil.rmtree(item, ignore_errors=True)
                else:
                    item.unlink(missing_ok=True)
            job.work_cleaned_at = datetime.now(timezone.utc).isoformat()
            store.event(job, f"WORK FILES REMOVED after {days} days")
    return {"dry_run": dry_run, "retention_days": days, "jobs": cleaned, "count": len(cleaned)}


# Interrupted atomic writes: ``x.tmp``, ``.x.<task>.part`` and ``.x.<task>.part.mp4``,
# never numbered backup chunks such as ``x.vtbackup.part0001``.
_LEFTOVER = re.compile(r"(\.tmp|\.part(\.[A-Za-z][A-Za-z0-9]*)?)$")


def cleanup_temporary_files(root: str | Path, older_than_hours: int = 24, dry_run: bool = True) -> list[str]:
    cutoff = datetime.now(timezone.utc).timestamp() - older_than_hours * 3600
    removed = []
    for path in Path(root).rglob("*"):
        if not _LEFTOVER.search(path.name) or not path.is_file():
            continue
        try:
            modified = path.stat().st_mtime
        except FileNotFoundError:
            continue  # an atomic write renamed it meanwhile: not a leftover
        if modified < cutoff:
            removed.append(str(path))
            if not dry_run:
                path.unlink(missing_ok=True)
    return removed
