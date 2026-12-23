"""Approved Job results in /vertep_share/library (#573, owner decisions 04.12.2026).

Layout: library/<brand>/<character>/<YY.MM.DD>/<id>_<title>/
with video.mp4, script.md, publication.json and metadata.json (sha256 of every file).
A folder is written once; a later export of the same Job gets a new suffixed folder.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from core import shared_storage

# Ukrainian national transliteration (KMU 2010), lower case; other scripts fall back to NFKD.
_UK = dict(zip("абвгґдеєжзиіїйклмнопрстуфхцчшщьюя'",
               ["a", "b", "v", "h", "g", "d", "e", "ie", "zh", "z", "y", "i", "i", "i", "k", "l", "m",
                "n", "o", "p", "r", "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch", "", "iu", "ia", ""]))


def slug(text: str, fallback: str, limit: int = 48) -> str:
    """ASCII folder name without spaces or special characters."""
    lowered = "".join(_UK.get(char, char) for char in (text or "").lower().replace("ʼ", "'").replace("’", "'"))
    ascii_text = unicodedata.normalize("NFKD", lowered).encode("ascii", "ignore").decode()
    cleaned = re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")[:limit].strip("-")
    return cleaned or fallback


def _brand_name(brand_id: str) -> str:
    try:
        from core.brand_store import get_brand
        return (get_brand(brand_id) or {}).get("name") or brand_id
    except Exception:  # noqa: BLE001 - a missing brand store never blocks the export
        return brand_id


def _character_name(character_id: str) -> str:
    try:
        from core.configuration import load_character
        return load_character(None, character_id).name
    except Exception:  # noqa: BLE001
        return character_id


def _write_atomic(target: Path, data: bytes) -> None:
    shared_storage.atomic_write(target, data)


def _copy_atomic(source: Path, target: Path) -> None:
    """Copy through tmp_work/tmp so a network reader never sees a partial video."""
    shared_storage.VERT_EP_TMP.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=shared_storage.VERT_EP_TMP)
    os.close(fd)
    try:
        shutil.copyfile(source, temporary)
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _script_markdown(job) -> str:
    script = job.script or {}
    lines = [f"# {script.get('title') or job.topic}", ""]
    for index, scene in enumerate(script.get("scenes") or [], 1):
        text = (scene.get("narration") or scene.get("text") or "") if isinstance(scene, dict) else str(scene)
        lines += [f"## Сцена {index}", "", str(text), ""]
    if len(lines) == 2:
        lines.append(json.dumps(script, ensure_ascii=False, indent=2))
    return "\n".join(lines).rstrip() + "\n"


def _publication(job) -> dict:
    return {"published_to": list(job.published_to), "results": job.publication_results}


def library_folder(job, now: datetime | None = None) -> Path:
    when = now or datetime.now(timezone.utc)
    title = (job.script or {}).get("title") or job.topic
    if not all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", value)
               for value in (job.job_id, job.character_id, job.brand_id)):
        raise ValueError("Invalid stable identifier for library export")
    name = f"{job.job_id}_{slug(title, 'video', 40)}"
    from core.share_settings import storage_brand_folder
    brand_folder = storage_brand_folder(job.brand_id)
    base = (shared_storage.LIBRARY / brand_folder
            / job.character_id / f"{when:%y.%m.%d}" / name)
    folder, number = base, 1
    while folder.exists():  # never overwrite an earlier export
        number += 1
        folder = base.with_name(f"{name}-{number}")
    return folder


def export_job(job) -> str:
    """Copy an approved Job into library/ and return the path relative to library/."""
    video = Path(job.output_path or "")
    if not video.is_file():
        raise FileNotFoundError("Фінальне відео відсутнє")
    if not shared_storage.has_space(video.stat().st_size + 16 * 1024 * 1024, shared_storage.LIBRARY):
        raise OSError("Недостатньо вільного місця в /vertep_share/library")
    folder = library_folder(job)
    folder.mkdir(parents=True)
    _copy_atomic(video, folder / "video.mp4")
    _write_atomic(folder / "script.md", _script_markdown(job).encode("utf-8"))
    _write_atomic(folder / "publication.json",
                  json.dumps(_publication(job), ensure_ascii=False, indent=2).encode("utf-8"))
    files = {name: shared_storage.sha256_file(folder / name) for name in ("video.mp4", "script.md")}
    metadata = {"job_id": job.job_id, "brand_id": job.brand_id, "character_id": job.character_id,
                "topic": job.topic, "created_at": job.created_at,
                "exported_at": datetime.now(timezone.utc).isoformat(), "version": job.version,
                "video_version": job.active_video_version,
                "vertep_version": os.getenv("VERTEP_VERSION", ""), "sha256": files}
    _write_atomic(folder / "metadata.json", json.dumps(metadata, ensure_ascii=False, indent=2).encode("utf-8"))
    return folder.relative_to(shared_storage.LIBRARY).as_posix()


def exported_folder(job) -> Path | None:
    """The Job's library folder, only if it really lies inside library/ and exists."""
    if not getattr(job, "library_path", None):
        return None
    root = shared_storage.LIBRARY.resolve()
    folder = (root / job.library_path).resolve()
    if folder == root or not folder.is_relative_to(root) or not folder.is_dir():
        return None
    return folder


def verified_exported_video(job, expected_sha256: str | None = None) -> Path | None:
    """Return only this Job's complete, checksum-verified library video.

    Older exports have no video_version; their checksum must still match the
    immutable active version (or the legacy original at cleanup time).
    """
    folder = exported_folder(job)
    if folder is None:
        return None
    try:
        # The approved file and descriptor must be regular files directly in
        # this job's library folder, never symlinks into another brand.
        video, descriptor = folder / "video.mp4", folder / "metadata.json"
        if any(path.is_symlink() or not path.is_file() for path in (video, descriptor)):
            return None
        metadata = json.loads(descriptor.read_text(encoding="utf-8"))
        if any(metadata.get(key) != getattr(job, key)
               for key in ("job_id", "brand_id", "character_id", "created_at")):
            return None
        if ("video_version" in metadata and
                metadata["video_version"] != job.active_video_version):
            return None
        checksum = (metadata.get("sha256") or {}).get("video.mp4")
        if not isinstance(checksum, str) or not re.fullmatch(r"[a-f0-9]{64}", checksum):
            return None
        expected_sha256 = expected_sha256 or getattr(job, "library_video_sha256", None)
        if expected_sha256 is not None and checksum != expected_sha256:
            return None
        return video if shared_storage.sha256_file(video) == checksum else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def sync_exported_video(video: Path) -> None:
    """Commit the archive bytes and directory entries before dropping a copy."""
    for path in (video, video.parent / "metadata.json"):
        with path.open("rb") as handle:
            os.fsync(handle.fileno())
    if os.name == "posix":
        root = shared_storage.LIBRARY.resolve()
        folder = video.parent
        if not folder.is_relative_to(root):
            raise ValueError("Library path escapes root")
        while True:
            descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            if folder == root:
                break
            folder = folder.parent


def switched_to_library(job) -> bool:
    """The persisted output pointer is authoritative even if the copy is gone."""
    try:
        root = shared_storage.LIBRARY.resolve()
        folder = (root / job.library_path).resolve() if getattr(job, "library_path", None) else None
        return bool(folder and folder != root and folder.is_relative_to(root)
                    and job.output_path and Path(job.output_path).resolve() == folder / "video.mp4")
    except (ValueError, OSError):
        return False


def library_output(job) -> bool:
    """Recognize any library output pointer, including an unavailable export."""
    try:
        return bool(getattr(job, "output_path", None) and
                    Path(job.output_path).resolve().is_relative_to(shared_storage.LIBRARY.resolve()))
    except (ValueError, OSError):
        return False


def approved_archive_digest(job) -> str | None:
    if job.active_video_version is not None:
        active = next((v for v in job.video_versions if v.version == job.active_video_version), None)
        return active.sha256 if active is not None and active.approved else None
    if job.library_video_sha256:
        return job.library_video_sha256
    # Legacy already-cleaned Jobs: only a persisted matching artifact can
    # anchor the checksum; a writable metadata.json is not itself authority.
    digests = {item.sha256 for item in job.artifacts
               if item.kind == "video" and item.path == "final/video.mp4"}
    return next(iter(digests)) if len(digests) == 1 else None


def approved_archive(job) -> Path | None:
    digest = approved_archive_digest(job)
    if not digest or not switched_to_library(job):
        return None
    return verified_exported_video(job, digest)


def video_version_path(job, root: Path, record) -> Path | None:
    """Resolve an immutable version, including the verified retention archive."""
    relative = Path(record.path)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        return None
    if record.version == job.active_video_version and switched_to_library(job):
        return verified_exported_video(job, record.sha256)
    base = (Path(root) / job.job_id).resolve()
    try:
        path = (base / record.path).resolve()
        return path if path.is_relative_to(base) and path != base and path.is_file() else None
    except (OSError, ValueError):
        return None


def archived_artifact_path(job, item) -> Path | None:
    """Only the exact exported video can replace a removed work artifact."""
    if item.kind != "video" or not switched_to_library(job):
        return None
    if job.active_video_version is not None:
        active = next((v for v in job.video_versions if v.version == job.active_video_version), None)
        if active is None or item.sha256 != active.sha256 or item.path not in {
                active.path, "final/video.mp4"}:
            return None
    elif item.path != "final/video.mp4":
        return None
    return verified_exported_video(job, item.sha256)


def update_publication(job) -> None:
    """Refresh publication.json of an exported Job; other library files stay unchanged."""
    folder = exported_folder(job)
    if folder is not None:
        _write_atomic(folder / "publication.json",
                      json.dumps(_publication(job), ensure_ascii=False, indent=2).encode("utf-8"))
