"""Reference images attached to a character and used as the default likeness sample."""

import base64
from urllib.parse import quote

MAX_REFERENCES = 5
MAX_BYTES = 10 * 1024 * 1024
_SIGNATURES = ((b"\x89PNG\r\n\x1a\n", ".png"), (b"\xff\xd8\xff", ".jpg"))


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

    from .module.gateway import call_module
    try:
        answer = call_module("characters", "GET", route, raw=raw)
    except (httpx.HTTPError, ValueError) as error:
        raise ValueError("Characters module is unavailable") from error
    if answer is None:
        raise ValueError("Characters module is unavailable")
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
    return []


def save_reference(character_id: str, data: bytes) -> dict:
    suffix = _suffix(data)
    if suffix is None:
        raise ValueError("Підтримуються лише зображення PNG, JPEG або WebP")
    if len(data) > MAX_BYTES:
        raise ValueError("Зображення більше за 10 МБ")
    from .module.gateway import call_module
    answer = call_module("characters", "POST", f"/characters/{quote(character_id, safe='')}/references",
                         json_body={"data_base64": base64.b64encode(data).decode("ascii")})
    if not answer or answer[0] not in {200, 201}:
        raise ValueError("Characters module could not save the reference")
    return answer[1]


def reference_bytes(character_id: str, filename: str) -> bytes | None:
    """Fetch the module's version even if an old import has the same filename."""
    if not _safe_reference(filename):
        return None
    data = _module_get(f"/characters/{quote(character_id, safe='')}/references/{quote(filename, safe='')}", raw=True)
    return data or None


def capture_references(character_id: str) -> list[tuple[dict, bytes]]:
    """Freeze verified generation inputs before admitting a job."""
    import hashlib

    inputs = []
    for item in list_references(character_id):
        data = reference_bytes(character_id, item["filename"])
        if not data or hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise ValueError("Character reference changed during job creation")
        inputs.append((item, data))
    return inputs


def job_references(job) -> list[dict]:
    from .configuration import job_profile_path
    import json

    path = job_profile_path(job)
    if path.is_file():
        saved = json.loads(path.read_bytes()).get("references")
        if saved is not None:
            return saved
    return list_references(job.character_id)


def job_reference_bytes(job, filename: str) -> bytes | None:
    from .configuration import job_profile_path
    import hashlib
    import json

    path = job_profile_path(job)
    if path.is_file():
        saved = json.loads(path.read_bytes()).get("references")
        if saved is not None:
            for index, item in enumerate(saved):
                if item["filename"] == filename:
                    data = (path.with_suffix(".refs") / str(index)).read_bytes()
                    if hashlib.sha256(data).hexdigest() != item["sha256"]:
                        raise ValueError("Stored character reference is corrupt")
                    return data
            return None
    return reference_bytes(job.character_id, filename)
