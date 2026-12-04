"""SMB share settings for /vertep_share (issue #573, Part B AC5).

Persisted as an integration secret so it follows the same encryption and
access rules as other administrator settings.
"""
from __future__ import annotations

import json

from .first_run import (ensure_secret_store, set_integration_secret,
                        integration_secret_status)

_SECRET_NAME = "vertep_share_smb"


def share_settings() -> dict:
    """Return the current SMB share configuration (never exposes the raw secret value)."""
    status = integration_secret_status()
    configured = bool(status.get(_SECRET_NAME)) if isinstance(status, dict) else False
    doc = _read_document() if configured else {}
    return {
        "enabled": bool(doc.get("enabled", False)),
        "address": str(doc.get("address", "")),
        "read_only": bool(doc.get("read_only", True)),
        "configured": configured,
    }


def save_share_settings(payload: dict) -> dict:
    """Save the SMB share configuration.

    Accepts: enabled (bool), address (str), read_only (bool).
    Password is intentionally not stored separately — the owner decision uses
    shared Web UI credentials for SMB access.
    """
    enabled = bool(payload.get("enabled", False))
    address = str(payload.get("address") or "").strip()
    read_only = bool(payload.get("read_only", True))

    if enabled and not address:
        raise ValueError("Вкажіть адресу спільної теки (наприклад \\\\<сервер>\\vertep_share)")

    document = {"enabled": enabled, "address": address, "read_only": read_only}
    set_integration_secret(_SECRET_NAME, json.dumps(document, ensure_ascii=False))
    return share_settings()


def _read_document() -> dict:
    try:
        stored = ensure_secret_store()
        value = stored.get(_SECRET_NAME)
        if isinstance(value, str) and value:
            return json.loads(value)
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return {}
