"""Reference images attached to a character and used as the default likeness sample."""

import hashlib
import os
import re
from urllib.parse import quote
from pathlib import Path

MAX_REFERENCES = 5
MAX_BYTES = 10 * 1024 * 1024
_SIGNATURES = ((b"\x89PNG\r\n\x1a\n", ".png"), (b"\xff\xd8\xff", ".jpg"))
_SAFE_NAME = re.compile(r"[a-f0-9]{16}\.(png|jpg|webp)")


def _directory(character_id: str) -> Path:
    return Path(os.getenv("CHARACTERS_ROOT", "characters")) / character_id / "references"


def _suffix(data: bytes) -> str | None:
    for signature, suffix in _SIGNATURES:
        if data.startswith(signature):
            return suffix
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _module_get(route: str, *, raw: bool = False):
    """A READY Characters module's answer (#499: module characters live in its own volume)."""
    import httpx

    from .module.gateway import call_module, module_registered
    try:
        answer = call_module("characters", "GET", route, raw=raw)
    except (httpx.HTTPError, ValueError) as error:
        raise ValueError("Characters module is unavailable") from error
    if answer is None:
        if module_registered("characters"):
            raise ValueError("Characters module is unavailable")
        return None
    if answer[0] == 404:
        return b"" if raw else []
    if answer[0] != 200 or answer[1] is None:
        raise ValueError("Characters module cannot provide references")
    return answer[1]


def _safe_reference(name: str) -> bool:
    return bool(name and name not in {".", ".."} and "/" not in name and "\\" not in name
                and "\x00" not in name and len(name) <= 255)


def list_references(character_id: str) -> list[dict]:
    listed = _module_get(f"/characters/{quote(character_id, safe='')}/references")
    if listed is not None:
        return [{"filename": item["filename"], "sha256": item["sha256"], "size": item.get("size")}
                for item in (listed if isinstance(listed, list) else [])
                if isinstance(item, dict) and isinstance(item.get("filename"), str)
                and _safe_reference(item["filename"]) and isinstance(item.get("sha256"), str)]
    directory = _directory(character_id)
    if not directory.is_dir():
        return []
    return [{"filename": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
             "size": path.stat().st_size}
            for path in sorted(directory.iterdir()) if _SAFE_NAME.fullmatch(path.name)]


def save_reference(character_id: str, data: bytes) -> dict:
    suffix = _suffix(data)
    if suffix is None:
        raise ValueError("Підтримуються лише зображення PNG, JPEG або WebP")
    if len(data) > MAX_BYTES:
        raise ValueError("Зображення більше за 10 МБ")
    digest = hashlib.sha256(data).hexdigest()
    name = f"{digest[:16]}{suffix}"
    directory = _directory(character_id)
    existing = {item["filename"] for item in list_references(character_id)}
    if name not in existing and len(existing) >= MAX_REFERENCES:
        raise ValueError(f"Можна прикріпити не більше {MAX_REFERENCES} зображень")
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / f".{name}.tmp"
    temporary.write_bytes(data)
    temporary.replace(directory / name)
    return {"filename": name, "sha256": digest, "size": len(data)}


def reference_bytes(character_id: str, filename: str) -> bytes | None:
    """Fetch the module's version even if an old import has the same filename."""
    if not _safe_reference(filename):
        return None
    data = _module_get(f"/characters/{quote(character_id, safe='')}/references/{quote(filename, safe='')}", raw=True)
    if data is not None:
        return data if isinstance(data, bytes) and _suffix(data) else None
    path = reference_path(character_id, filename)
    return path.read_bytes() if path is not None else None


def reference_path(character_id: str, filename: str) -> Path | None:
    if not _SAFE_NAME.fullmatch(filename):
        return None
    path = _directory(character_id) / filename
    return path if path.is_file() else None
