"""Only the JPEG for a signed, still leased Instagram delivery is readable here."""

from datetime import datetime, timezone
import sqlite3

from fastapi import APIRouter, Request, Response

from core.photo_post_media import (
    PHOTO_MEDIA_PREFIX,
    PhotoMediaScope,
    photo_media_config,
    photo_media_host_matches,
    verify_photo_media_signature,
)
from .photo_posts import _posts


router = APIRouter()
_CACHE_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _missing() -> Response:
    return Response(status_code=404, headers=_CACHE_HEADERS)


@router.api_route(
    PHOTO_MEDIA_PREFIX + "/{brand_id}/{draft_id}/{channel_id}/{attempt}/{expires_at}/{signature}.jpg",
    methods=["GET", "HEAD"], include_in_schema=False,
)
def read_delivery_photo(
    request: Request, brand_id: str, draft_id: str, channel_id: str, attempt: str,
    expires_at: str, signature: str,
) -> Response:
    settings = photo_media_config()
    if (settings is None or request.url.query
            or not photo_media_host_matches(settings.origin, request.headers.get("host", ""))
            or not expires_at.isascii() or not expires_at.isdecimal() or len(expires_at) > 12):
        return _missing()
    scope = PhotoMediaScope(brand_id, draft_id, channel_id, attempt)
    now = _now()
    if not verify_photo_media_signature(
        origin=settings.origin, key=settings.key, scope=scope, method=request.method,
        now=int(now.timestamp()), expires_at=int(expires_at), signature=signature,
    ):
        return _missing()
    try:
        photo = _posts().instagram_delivery_photo(brand_id, draft_id, channel_id, attempt, now)
    except sqlite3.Error:
        return _missing()
    if not photo:
        return _missing()
    return Response(
        content=b"" if request.method == "HEAD" else photo,
        media_type="image/jpeg",
        headers={**_CACHE_HEADERS, "Content-Length": str(len(photo))},
    )
