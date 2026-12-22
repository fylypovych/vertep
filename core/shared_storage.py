"""Shared Vertep storage layout under /vertep_share (issue #573).

Centralises paths so models and generated files live in one network-shareable
tree instead of scattered /opt/vertep paths and Docker volumes.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from pathlib import Path


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def free_space_bytes(path: Path | None = None) -> int:
    """Free bytes on the filesystem holding ``path`` (default: share root)."""
    target = path or SHARE_ROOT
    try:
        return shutil.disk_usage(str(target)).free
    except OSError:
        return 0


def has_space(needed_bytes: int, path: Path | None = None) -> bool:
    """True if the filesystem holding ``path`` has at least ``needed_bytes`` free."""
    return free_space_bytes(path) >= needed_bytes


def atomic_write(target: Path, data: bytes) -> None:
    """Write data to target atomically via .vertep/tmp on same filesystem."""
    target.parent.mkdir(parents=True, exist_ok=True)
    VERT_EP_TMP.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=VERT_EP_TMP)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass

SHARE_ROOT = Path(os.getenv("VERTEP_SHARE_ROOT", "/vertep_share"))

MODELS = SHARE_ROOT / "models"
MODELS_OLLAMA = MODELS / "ollama"
MODELS_COMFYUI = MODELS / "comfyui"
MODELS_TTS = MODELS / "tts"
MODELS_STT = MODELS / "stt"
MODELS_MUSETALK = MODELS / "musetalk"

LIBRARY = SHARE_ROOT / "library"
WORK = SHARE_ROOT / "work"
WORK_JOBS = WORK / "jobs"
ASSETS = SHARE_ROOT / "assets"
ASSETS_CHARACTERS = ASSETS / "characters"
ASSETS_BRANDS = ASSETS / "brands"
ASSETS_WORKFLOWS = ASSETS / "workflows"
INBOX = SHARE_ROOT / "inbox"
VERT_EP_TMP = SHARE_ROOT / ".vertep" / "tmp"


def ensure_layout() -> None:
    for path in (MODELS_OLLAMA, MODELS_COMFYUI, MODELS_TTS, MODELS_STT, MODELS_MUSETALK,
                 LIBRARY, WORK_JOBS, ASSETS_CHARACTERS, ASSETS_BRANDS, ASSETS_WORKFLOWS,
                 INBOX, VERT_EP_TMP):
        path.mkdir(parents=True, exist_ok=True)


# #651 target layout. The legacy paths above remain authoritative until the
# deployment transaction has migrated and verified every source (including
# module volumes). Creating these destinations is not evidence of migration.
KNOWLEDGE = SHARE_ROOT / "knowledge"
AI = SHARE_ROOT / "ai"
AI_MODELS = AI / "models"
AI_WORKFLOWS = AI / "workflows"
TMP_WORK = SHARE_ROOT / "tmp_work"
TMP_JOBS = TMP_WORK / "jobs"
TMP_FILES = TMP_WORK / "tmp"
SYSTEM = SHARE_ROOT / "system"
SYSTEM_STORAGE = SYSTEM / "storage"
SYSTEM_BACKUPS = SYSTEM / "backups"
SYSTEM_LOGS = SYSTEM / "logs"
SYSTEM_SPRITES = SYSTEM / "sprites"


def ensure_target_layout() -> None:
    for path in (LIBRARY, KNOWLEDGE, AI_WORKFLOWS, TMP_JOBS, TMP_FILES, INBOX,
                 SYSTEM_STORAGE, SYSTEM_BACKUPS, SYSTEM_LOGS, SYSTEM_SPRITES,
                 *(AI_MODELS / name for name in ("ollama", "comfyui", "tts", "stt", "musetalk"))):
        path.mkdir(mode=0o750, parents=True, exist_ok=True)
