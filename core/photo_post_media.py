"""Attempt-scoped, short-lived Instagram JPEG links for a dedicated HTTPS ingress.

The HTTP handler must also look up the exact Instagram delivery in its current
``sending`` lease before returning bytes. A valid signature is not that lookup.
Only the dedicated media ingress should forward this route.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from publishers.photo_contract import PHOTO_MEDIA_PATH, PHOTO_MEDIA_PREFIX

MAX_PHOTO_MEDIA_TTL_SECONDS = 300
_MIN_KEY_BYTES = 32
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{1,63}")
_DRAFT = re.compile(r"[0-9a-f]{64}")
_ATTEMPT = re.compile(r"[0-9a-f]{32}")
_HOST = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}")


@dataclass(frozen=True)
class PhotoMediaScope:
    brand_id: str
    draft_id: str
    channel_id: str
    attempt: str

    def valid(self) -> bool:
        fields = (
            (self.brand_id, _ID), (self.draft_id, _DRAFT),
            (self.channel_id, _ID), (self.attempt, _ATTEMPT),
        )
        return all(isinstance(value, str) and pattern.fullmatch(value) for value, pattern in fields)


def _origin(value: str) -> str:
    """Require an explicit origin; never derive it from request headers or PUBLIC_URL."""
    if not isinstance(value, str) or not value.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in value):
        raise ValueError("invalid_photo_media_origin")
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        raise ValueError("invalid_photo_media_origin") from None
    if (parts.scheme != "https" or not parts.netloc or parts.username is not None
            or parts.password is not None or parts.path not in ("", "/")
            or "?" in value or "#" in value or "\\" in value
            or parts.netloc.endswith(":") or port == 0):
        raise ValueError("invalid_photo_media_origin")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not _HOST.fullmatch(host) or host.endswith((".localhost", ".local", ".internal")):
            raise ValueError("invalid_photo_media_origin") from None
        authority = host
    else:
        if not address.is_global or address.is_multicast:
            raise ValueError("invalid_photo_media_origin")
        authority = f"[{address.compressed}]" if address.version == 6 else address.compressed
    return f"https://{authority}" + (f":{port}" if port is not None and port != 443 else "")


def _signature(key: bytes, origin: str, scope: PhotoMediaScope, expires_at: int) -> str:
    if not isinstance(key, bytes) or len(key) < _MIN_KEY_BYTES:
        raise ValueError("invalid_photo_media_signing_key")
    payload = json.dumps(
        ["vertep:publisher:instagram-photo:v1", origin, scope.brand_id,
         scope.draft_id, scope.channel_id, scope.attempt, expires_at],
        ensure_ascii=True, separators=(",", ":"),
    ).encode("ascii")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def build_photo_media_url(
    *, origin: str, key: bytes, scope: PhotoMediaScope,
    now: int, lease_expires_at: int, ttl: int = MAX_PHOTO_MEDIA_TTL_SECONDS,
) -> str:
    """Create one JPEG URL expiring no later than its Worker delivery lease."""
    if not scope.valid():
        raise ValueError("invalid_photo_media_scope")
    if (type(now) is not int or now < 0 or type(ttl) is not int
            or not 1 <= ttl <= MAX_PHOTO_MEDIA_TTL_SECONDS
            or type(lease_expires_at) is not int or lease_expires_at <= now):
        raise ValueError("invalid_photo_media_expiry")
    origin = _origin(origin)
    expires_at = min(now + ttl, lease_expires_at)
    signature = _signature(key, origin, scope, expires_at)
    return (f"{origin}{PHOTO_MEDIA_PREFIX}/{scope.brand_id}/{scope.draft_id}/"
            f"{scope.channel_id}/{scope.attempt}/{expires_at}/{signature}.jpg")


def verify_photo_media_signature(
    *, origin: str, key: bytes, scope: PhotoMediaScope, method: str,
    now: int, expires_at: int, signature: str,
) -> bool:
    """Check the method/link only; the handler still verifies the exact active lease."""
    if (method not in ("GET", "HEAD") or not scope.valid() or type(now) is not int or now < 0
            or type(expires_at) is not int or not now < expires_at <= now + MAX_PHOTO_MEDIA_TTL_SECONDS
            or not isinstance(signature, str) or not _DRAFT.fullmatch(signature)):
        return False
    try:
        expected = _signature(key, _origin(origin), scope, expires_at)
    except ValueError:
        return False
    return hmac.compare_digest(expected, signature)

@dataclass(frozen=True)
class PhotoMediaConfig:
    origin: str
    key: bytes = field(repr=False)


def photo_media_config() -> PhotoMediaConfig | None:
    """An opt-in dedicated origin with its own explicitly provisioned key."""
    value = os.getenv("PHOTO_POST_MEDIA_ORIGIN", "")
    secret = os.getenv("PHOTO_POST_MEDIA_SIGNING_KEY", "")
    filename = os.getenv("PHOTO_POST_MEDIA_SIGNING_KEY_FILE", "")
    if filename:
        if secret:
            return None
        try:
            with Path(filename).open("rb") as source:
                data = source.read(259)
            secret = data.decode("ascii").rstrip("\r\n") if len(data) < 259 else ""
        except (OSError, UnicodeError, ValueError):
            return None
    if not re.fullmatch(r"(?:[a-fA-F0-9]{2}){32,128}", secret):
        return None
    try:
        key = bytes.fromhex(secret)
        if len(set(key)) < 2:
            return None
        return PhotoMediaConfig(_origin(value), key)
    except ValueError:
        return None


def photo_media_host_matches(origin: str, host: str) -> bool:
    """Use only the incoming Host, not caller-supplied forwarding headers."""
    if not host or any(char in host for char in "/?#@"):
        return False
    try:
        return _origin("https://" + host) == origin
    except ValueError:
        return False


def is_photo_media_request(method: str, path: str) -> bool:
    """Never exempt another method or a whole path prefix from user authentication."""
    if method not in ("GET", "HEAD"):
        return False
    return PHOTO_MEDIA_PATH.fullmatch(path) is not None


class _PhotoMediaAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn's access log arguments are (client, method, path, version, status).
        args = record.args
        return not (isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str)
                    and args[2].startswith(PHOTO_MEDIA_PREFIX + "/"))


def suppress_photo_media_access_logs() -> None:
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, _PhotoMediaAccessFilter) for item in logger.filters):
        logger.addFilter(_PhotoMediaAccessFilter())
