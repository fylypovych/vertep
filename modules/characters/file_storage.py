"""Characters' bounded file client. File bytes belong to CORE, not the module."""
from __future__ import annotations

import base64
import hashlib
import re
import threading
from functools import wraps
from urllib.parse import quote

_ID = re.compile(r"[a-z0-9][a-z0-9_-]{1,63}")
_REF = re.compile(r"[a-f0-9]{16}\.(png|jpg|webp)")
_BOOK = re.compile(r"[a-z0-9][a-z0-9_-]{1,100}_v[0-9]+\.(txt|md|pdf|docx|html)")
_LIMITS = {"references": 10 * 1024 * 1024, "knowledge": 50 * 1024 * 1024}  # ceiling; CORE applies the administrator's limit
# Characters has a single owner/container. Serialize file metadata mutations
# with the verified migration; the CORE callback only reads profile metadata.
_FILE_LOCK = threading.RLock()


def serialized(function):
    @wraps(function)
    def locked(*args, **kwargs):
        with _FILE_LOCK:
            return function(*args, **kwargs)
    return locked


def valid_filename(kind: str, filename: str) -> bool:
    if (not isinstance(filename, str) or not filename or filename.startswith(".")
            or "/" in filename or "\\" in filename or len(filename.encode()) > 255
            or any(ord(c) < 32 or ord(c) == 127 for c in filename)):
        return False
    suffixes = {"references": {"png", "jpg", "jpeg", "webp", "gif"},
                "knowledge": {"txt", "md", "pdf", "docx", "html"}}
    return "." in filename and filename.rsplit(".", 1)[-1].lower() in suffixes.get(kind, set())


def _route(character: str, kind: str, filename: str) -> str:
    if not _ID.fullmatch(character) or not valid_filename(kind, filename):
        raise ValueError("Invalid shared character file identity")
    return "/api/modules/self/character-files/" + "/".join(quote(s, safe="") for s in (character, kind, filename))


def _request(method, character, kind, filename, body=None):
    # Reuse the token-bound module client; no public credentials or direct mount.
    from . import characters_logic
    return characters_logic._core(method, _route(character, kind, filename), body)


def put(character: str, kind: str, filename: str, data: bytes) -> dict:
    if not 0 < len(data) <= _LIMITS[kind]:
        raise ValueError("Character file size outside allowed limits")
    digest = hashlib.sha256(data).hexdigest()
    result = _request("POST", character, kind, filename,
                      {"sha256": digest, "data_base64": base64.b64encode(data).decode("ascii")})
    if result.get("sha256") != digest or result.get("size") != len(data):
        raise RuntimeError("Shared character file receipt mismatch")
    return result


def read(character: str, kind: str, filename: str, digest: str, size: int) -> bytes:
    result = _request("GET", character, kind, filename)
    data = base64.b64decode(result["data_base64"], validate=True)
    if (len(data) != size or len(data) > _LIMITS[kind] or result.get("size") != size
            or result.get("sha256") != digest or hashlib.sha256(data).hexdigest() != digest):
        raise RuntimeError("Shared character file checksum mismatch")
    return data


def delete(character: str, kind: str, filename: str) -> None:
    if _request("DELETE", character, kind, filename).get("deleted") is not True:
        raise RuntimeError("Shared character file deletion not confirmed")


def replace(character: str, kind: str, filename: str, data: bytes, previous: str | None) -> dict:
    if not 0 < len(data) <= _LIMITS[kind]:
        raise ValueError("Character file size outside allowed limits")
    digest = hashlib.sha256(data).hexdigest()
    result = _request("PUT", character, kind, filename,
                      {"sha256": digest, "data_base64": base64.b64encode(data).decode("ascii"),
                       "expected_sha256": previous})
    if result.get("sha256") != digest or result.get("size") != len(data):
        raise RuntimeError("Shared character file receipt mismatch")
    return result


def rename(character: str, kind: str, filename: str, name: str, digest: str) -> dict:
    if not valid_filename(kind, name):
        raise ValueError("Invalid managed filename")
    result = _request("PATCH", character, kind, filename, {"name": name, "expected_sha256": digest})
    if result.get("renamed") is not True:
        raise RuntimeError("Shared character file rename not confirmed")
    return result
