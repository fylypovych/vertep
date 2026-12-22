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
    """Copy through .vertep/tmp so a network reader never sees a partial video."""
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
                "vertep_version": os.getenv("VERTEP_VERSION", ""), "sha256": files}
    _write_atomic(folder / "metadata.json", json.dumps(metadata, ensure_ascii=False, indent=2).encode("utf-8"))
    return folder.relative_to(shared_storage.LIBRARY).as_posix()


def exported_folder(job) -> Path | None:
    """The Job's library folder, only if it really lies inside library/ and exists."""
    if not job.library_path:
        return None
    root = shared_storage.LIBRARY.resolve()
    folder = (root / job.library_path).resolve()
    if folder == root or not folder.is_relative_to(root) or not folder.is_dir():
        return None
    return folder


def update_publication(job) -> None:
    """Refresh publication.json of an exported Job; other library files stay unchanged."""
    folder = exported_folder(job)
    if folder is not None:
        _write_atomic(folder / "publication.json",
                      json.dumps(_publication(job), ensure_ascii=False, indent=2).encode("utf-8"))
