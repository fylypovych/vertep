"""Result handling of a Worker ``knowledge_extract`` task (#506 K2): parse and hand to Characters."""
from __future__ import annotations

import base64
import json
import logging
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

MAX_RESULT_BYTES = 32 * 1024 * 1024


def parse_result(output: object) -> dict | None:
    """The single ``knowledge_extract`` artifact as a dict with ``chunks``, else None."""
    if type(output) is not list or len(output) != 1 or type(output[0]) is not dict:
        return None
    item = output[0]
    value = item.get("data_base64")
    if item.get("kind") != "knowledge_extract" or type(value) is not str or len(value) > MAX_RESULT_BYTES * 4 // 3 + 4:
        return None
    try:
        body = json.loads(base64.b64decode(value, validate=True))
    except ValueError:
        return None
    return body if isinstance(body, dict) and isinstance(body.get("chunks"), list) else None


def ingest(meta: dict, extraction: dict | None) -> bool:
    """Hand the extraction to Characters (publish_items makes knowledge items); never raises."""
    from core.module.gateway import call_module
    if extraction is None:
        return False
    route = (f"/characters/{quote(str(meta['character_id']), safe='')}"
             f"/knowledge/sources/{quote(str(meta['source_id']), safe='')}/chunks")
    try:
        answer = call_module("characters", "POST", route, params={"brand_id": meta["brand_id"]},
                             json_body={**extraction, "publish_items": True})
    except (httpx.HTTPError, ValueError) as error:
        logger.warning("Knowledge ingest failed: source_id=%s reason=%s", meta.get("source_id"), error)
        return False
    if answer is None or answer[0] >= 400:
        logger.warning("Knowledge ingest rejected: source_id=%s status=%s",
                       meta.get("source_id"), answer[0] if answer else "module not READY")
        return False
    return True
