"""Secret-bearing request contract shared by CORE and Backup Service."""

import logging
import re

from fastapi import HTTPException, Request


# The dependency parses the body directly so a malformed secret-bearing payload
# never reaches FastAPI's default validation response (which echoes input).
RESTORE_CONFIRMATION_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "required": ["token"],
                    "properties": {"token": {"type": "string", "writeOnly": True}},
                }
            }
        },
    }
}


async def read_restore_confirmation_token(request: Request) -> str:
    """Accept only a JSON body, not the historical query parameter."""
    if "token" in request.query_params:
        raise HTTPException(422, "Confirmation token must be in the JSON body")
    try:
        payload = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Invalid confirmation body") from None
    token = payload.get("token") if isinstance(payload, dict) else None
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        raise HTTPException(422, "Invalid confirmation token")
    return token


class _RestoreConfirmationAccessFilter(logging.Filter):
    """Keep method, route and response status, but never log a legacy query."""

    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn's access log arguments: client, method, URI, HTTP version, status.
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            path, separator, _ = args[2].partition("?")
            if separator and re.fullmatch(r"/(?:api/system/backups|snapshots)/[^/]+/restore/confirm/?", path):
                record.args = (*args[:2], path, *args[3:])
        return True


def protect_restore_confirmation_access_logs() -> None:
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, _RestoreConfirmationAccessFilter) for item in logger.filters):
        logger.addFilter(_RestoreConfirmationAccessFilter())
