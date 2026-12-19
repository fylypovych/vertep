"""Data limits shared by the photo scheduling and execution boundaries."""

import re

MAX_PHOTO_DESTINATIONS = 16
MAX_PHOTO_BYTES = 8 * 1024 * 1024
PHOTO_MEDIA_PREFIX = "/api/public/photo-post-media"
PHOTO_MEDIA_PATH = re.compile(
    rf"{re.escape(PHOTO_MEDIA_PREFIX)}/[a-z0-9][a-z0-9_-]{{1,63}}/[0-9a-f]{{64}}/"
    r"[a-z0-9][a-z0-9_-]{1,63}/[0-9a-f]{32}/[0-9]{1,12}/[0-9a-f]{64}\.jpg"
)
