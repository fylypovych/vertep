"""Read-only, fail-closed Meta authorization check for an exact photo destination."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


# Match the Graph API revision used by the existing Facebook/Instagram adapters.
_DEBUG_TOKEN = "https://graph.facebook.com/v21.0/debug_token"
_GRAPH_ID = re.compile(r"[1-9][0-9]{0,31}")
_TIMEOUT = 5
_MAX_RESPONSE_BYTES = 128 * 1024
_PREFIX = "PHOTO_POST_META"
_PLATFORMS = {
    "facebook": frozenset({"pages_manage_posts", "pages_read_engagement"}),
    "instagram": frozenset({"instagram_content_publish", "instagram_basic", "pages_read_engagement"}),
}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        # The task credential appears in the documented input_token query parameter.
        return None


def _graph_get(url, *, params, headers, timeout) -> dict:
    # No HTTP client URL logger, implicit forward proxy, or redirect. Python's
    # standard HTTPS handler verifies the public hostname and server certificate.
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    request = Request(f"{url}?{urlencode(params)}", headers=headers, method="GET")
    with opener.open(request, timeout=timeout) as response:
        if response.status != 200:
            return {}
        raw = response.read(_MAX_RESPONSE_BYTES + 1)
        if len(raw) > _MAX_RESPONSE_BYTES:
            return {}
        return json.loads(raw)


def _token(value: object) -> bool:
    return (isinstance(value, str) and 1 <= len(value) <= 8192
            and all(33 <= ord(character) <= 126 for character in value))


def _settings(platform: str) -> tuple[str, str] | None:
    if not isinstance(platform, str) or platform not in _PLATFORMS:
        return None
    separate = f"{_PREFIX}_{platform.upper()}"
    if any(f"{separate}_{suffix}" in os.environ for suffix in
           ("APP_ID", "APP_ACCESS_TOKEN", "APP_ACCESS_TOKEN_FILE")):
        root = separate
    else:
        root = _PREFIX
    app_id = os.getenv(f"{root}_APP_ID", "")
    app_access_token = _read_token_setting(f"{root}_APP_ACCESS_TOKEN")
    if _GRAPH_ID.fullmatch(app_id) and _token(app_access_token):
        return app_id, app_access_token
    return None


def _read_token_setting(name: str) -> str:
    """Allow a mounted CORE-only secret rather than sharing the Compose environment."""
    value = os.getenv(name, "")
    filename = os.getenv(name + "_FILE", "")
    if not filename:
        return value
    if value:
        return ""
    try:
        with Path(filename).open("rb") as secret:
            data = secret.read(8194)
        return data.decode("ascii").rstrip("\r\n") if len(data) < 8194 else ""
    except (OSError, UnicodeError, ValueError):
        return ""


def meta_photo_verifier_configured(platform: str | None = None) -> bool:
    """Check explicit deployment settings only; this does not prove permissions."""
    if platform is None:
        return any(_settings(name) is not None for name in _PLATFORMS)
    return _settings(platform) is not None


def _now() -> float:
    return time.time()


def _grants(data: dict) -> dict[str, set[str]] | None:
    raw = data.get("granular_scopes")
    if not isinstance(raw, list):
        return None
    result: dict[str, set[str]] = {}
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            return None
        name = item.get("scope")
        if not isinstance(name, str) or name in seen:
            return None
        seen.add(name)
        ids = item.get("target_ids")
        if ids is None:
            continue  # no explicit target advertised
        if not isinstance(ids, list) or not all(isinstance(value, str) for value in ids):
            return None
        result[name] = set(ids)
    return result


def _authorized(data: object, platform: str, target: str, app_id: str) -> bool:
    if (not isinstance(data, dict) or "error" in data or data.get("is_valid") is not True
            or data.get("app_id") != app_id or data.get("type") != "PAGE"):
        return False

    profile_id = data.get("profile_id")
    if not isinstance(profile_id, str) or not _GRAPH_ID.fullmatch(profile_id):
        return False
    if platform == "facebook" and profile_id != target:
        return False

    now = _now()
    expires = data.get("expires_at")
    # Require explicit future expiry. This deliberately does not infer a valid
    # lifetime from metadata that is missing or uses an unverified sentinel.
    if type(expires) is not int or expires <= now:
        return False
    if "data_access_expires_at" in data:
        data_expiry = data["data_access_expires_at"]
        if type(data_expiry) is not int or data_expiry <= now:
            return False

    raw_scopes = data.get("scopes")
    if not isinstance(raw_scopes, list) or not all(isinstance(scope, str) for scope in raw_scopes):
        return False
    if not _PLATFORMS[platform].issubset(raw_scopes):
        return False

    grants = _grants(data)
    if grants is None or ("pages_read_engagement" in grants and profile_id not in grants["pages_read_engagement"]):
        return False
    if platform == "facebook":
        return target in grants.get("pages_manage_posts", ())
    # The design does not assume that a Page ID is the same as the configured
    # Instagram professional account ID. Require direct granular publication
    # evidence for that Instagram account. No account discovery or write probe.
    if "instagram_basic" in grants and target not in grants["instagram_basic"]:
        return False
    return target in grants.get("instagram_content_publish", ())


def verify_photo_channel(platform: str, target: str, task_token: str, *, get=None) -> bool:
    """Check the current exact channel credential; no publication is attempted.

    The caller obtains task_token from the exact selected brand-channel secret
    record. It must not pass a global token or let browser input supply one.
    """
    settings = _settings(platform)
    if (settings is None or not isinstance(target, str) or not _GRAPH_ID.fullmatch(target)
            or not _token(task_token)):
        return False
    app_id, app_access_token = settings
    if app_access_token == task_token:
        return False
    try:
        payload = (get if get is not None else _graph_get)(
            _DEBUG_TOKEN, params={"input_token": task_token},
            headers={"Authorization": f"Bearer {app_access_token}", "Accept": "application/json"},
            timeout=_TIMEOUT,
        )
        return isinstance(payload, dict) and "error" not in payload and _authorized(payload.get("data"), platform, target, app_id)
    except Exception:  # Fail closed without logging URLs, input tokens or provider responses.
        return False
