"""Largest request body CORE accepts (Settings → Загальне).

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

_cached: int | None = None


def _stored_mb() -> int | None:
    try:
        value = json.loads((config_root() / _FILE).read_text(encoding="utf-8")).get("max_request_mb")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, int) and MIN_MB <= value <= MAX_MB else None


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
    return {"max_request_mb": max_request_bytes() // MB, "min_mb": MIN_MB, "max_mb": MAX_MB}


def save_request_limit(value: object) -> dict:
    global _cached
    if isinstance(value, bool) or not isinstance(value, int) or not MIN_MB <= value <= MAX_MB:
        raise ValueError(f"Ліміт має бути цілим числом від {MIN_MB} до {MAX_MB} МБ")
    path = config_root() / _FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{_FILE}.tmp")
    temporary.write_text(json.dumps({"max_request_mb": value}), encoding="utf-8")
    os.replace(temporary, path)
    _cached = value * MB
    return request_limit_settings()
