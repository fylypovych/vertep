"""Largest request body and uploaded files CORE accepts (Settings → Загальне).

A Worker returns a finished video inside its JSON result (base64, a third larger
than the file), so the limit bounds the longest video a job can deliver. The
proxy in front of CORE accepts up to 256 MB, so a higher value would not help.
"""

from __future__ import annotations

import json
import os

from core.first_run import config_root

_FILE = "request-limit.json"
MB = 1024 * 1024
MIN_MB = 1
MAX_MB = 256  # the proxy's client_max_body_size
DEFAULT_MB = 256
# setting: (default, ceiling). A book travels as base64 through the task queue and the
# 512 MB Characters container, and the Worker extracts at most 50 MB.
FILE_LIMITS = {"max_file_mb": (100, 250), "max_knowledge_mb": (25, 50)}

_cached: int | None = None


def _valid(value: object, maximum: int) -> bool:
    return type(value) is int and MIN_MB <= value <= maximum


def _stored() -> dict:
    try:
        value = json.loads((config_root() / _FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _stored_mb() -> int | None:
    value = _stored().get("max_request_mb")
    return value if _valid(value, MAX_MB) else None


def _fits_request(name: str, request_mb: int) -> int:
    """Largest file whose upload still fits the request limit (a book is sent as base64)."""
    room = request_mb - 1
    return max(MIN_MB, room * 3 // 4 if name == "max_knowledge_mb" else room)


def _file_mb(name: str) -> int:
    default, ceiling = FILE_LIMITS[name]
    value = _stored().get(name)
    return min(value if _valid(value, ceiling) else default, _fits_request(name, max_request_bytes() // MB))


def max_file_bytes() -> int:
    return _file_mb("max_file_mb") * MB


def max_knowledge_bytes() -> int:
    return _file_mb("max_knowledge_mb") * MB


def max_request_bytes() -> int:
    """The saved setting, else MAX_REQUEST_BYTES from the environment, else 256 MB."""
    global _cached
    if _cached is None:
        stored = _stored_mb()
        if stored is not None:
            _cached = stored * MB
        else:
            try:
                _cached = int(os.getenv("MAX_REQUEST_BYTES") or DEFAULT_MB * MB)
            except ValueError:
                _cached = DEFAULT_MB * MB
    return _cached


def request_limit_settings() -> dict:
    return {"max_request_mb": max_request_bytes() // MB, "min_mb": MIN_MB, "max_mb": MAX_MB,
            **{name: _file_mb(name) for name in FILE_LIMITS},
            **{f"{name}_ceiling": ceiling for name, (_, ceiling) in FILE_LIMITS.items()}}


def save_request_limit(value: object, files: dict | None = None) -> dict:
    """``files`` holds the FILE_LIMITS to change; the others keep their saved value."""
    global _cached
    if not _valid(value, MAX_MB):
        raise ValueError(f"Ліміт має бути цілим числом від {MIN_MB} до {MAX_MB} МБ")
    for name, limit in (files or {}).items():
        ceiling = FILE_LIMITS[name][1]
        if not _valid(limit, ceiling):
            raise ValueError(f"Ліміт має бути цілим числом від {MIN_MB} до {ceiling} МБ")
        if limit > _fits_request(name, value):
            raise ValueError(f"Файл {limit} МБ не вміститься в запит {value} МБ: збільште розмір запиту "
                             "або зменште розмір файлу")
    path = config_root() / _FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{_FILE}.tmp")
    temporary.write_text(json.dumps({**_stored(), **(files or {}), "max_request_mb": value}), encoding="utf-8")
    os.replace(temporary, path)
    _cached = value * MB
    return request_limit_settings()
