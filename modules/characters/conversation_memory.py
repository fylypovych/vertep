"""Private #506 projection of approved canon and the exact dialogue's memories."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timedelta, timezone

from . import characters_logic as db
from .knowledge_logic import CharacterKnowledgeStore, KnowledgeError, _tokens

PATH = "/_internal/character-conversation-memory"
HEADER = "x-vertep-engine-memory-signature"
DOMAIN = b"vertep-characters-conversation-memory-v1\x00"
LIMIT = 16 * 1024
_IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def verified(token: str, signature: str, raw: bytes) -> bool:
    if (not token or type(signature) is not str
            or not re.fullmatch(r"[0-9]{10}:[a-f0-9]{64}", signature)
            or not 1 <= len(raw) <= LIMIT):
        return False
    stamp, expected = signature.split(":", 1)
    if abs(int(stamp) - int(time.time())) > 15:
        return False
    actual = hmac.new(token.encode("ascii"), DOMAIN + stamp.encode("ascii") + b"\x00" + raw,
                      hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, actual)


def _identity(p):
    for field in ("brand", "character"):
        if type(p[field]) is not str or not _IDENT.fullmatch(p[field]):
            raise ValueError("invalid scope")
    if type(p["conversation"]) is not str or not _DIGEST.fullmatch(p["conversation"]):
        raise ValueError("invalid scope")
    return p["character"], p["brand"], p["conversation"]


def _text(p):
    return type(p) is str and p.strip() and len(p.encode("utf-8")) <= 4096 and "\0" not in p


def _acquired_item(row):
    ident, text, occurred_at = row
    return {"id": ident, "kind": "acquired", "text": text[:900],
            "source": {"date": occurred_at.astimezone(timezone.utc).date().isoformat()}}


def execute(store: CharacterKnowledgeStore, payload: dict) -> dict:
    if type(payload) is not dict:
        raise ValueError("invalid private memory request")
    op = payload.get("operation")
    required = {"brand", "character", "conversation", "operation"}
    if op == "read":
        if (set(payload) not in (required | {"query"}, required | {"query", "provenance"})
                or not _text(payload["query"]) or ("provenance" in payload and payload["provenance"] is not True)):
            raise ValueError("invalid read request")
    elif op == "remember":
        if (set(payload) != required | {"memory_id", "text", "occurred_at"} or not _text(payload["text"])
                or type(payload["memory_id"]) is not str or not _DIGEST.fullmatch(payload["memory_id"])
                or type(payload["occurred_at"]) is not int or not 1 <= payload["occurred_at"] <= int(time.time()) + 15):
            raise ValueError("invalid acquired memory")
    elif op == "reflect":
        through = payload.get("through")
        if (set(payload) != required | {"through"} or type(through) is not int
                or not 1 <= through <= int(time.time()) + 15):
            raise ValueError("invalid evidence window")
    else:
        raise ValueError("unavailable memory operation")
    character, brand, conversation = _identity(payload)
    char = store._character_row(character)
    if char["owner_brand_id"] != brand:
        raise KnowledgeError("private memory unavailable", 403)

    if op == "remember":
        stamp = datetime.fromtimestamp(payload["occurred_at"], timezone.utc)
        record = (character, brand, conversation, payload["memory_id"], payload["text"], stamp)
        # Recheck ownership in the statement so a concurrent transfer can't
        # create a stale brand's record. Duplicate source events do not edit.
        saved = db.query("""INSERT INTO character_conversation_memory
            (character_id,owner_brand_id,conversation_digest,item_id,body,occurred_at)
            SELECT id,%s,%s,%s,%s,%s FROM characters WHERE id=%s AND owner_brand_id=%s
            ON CONFLICT DO NOTHING RETURNING item_id""",
            (brand, conversation, payload["memory_id"], payload["text"], stamp, character, brand))
        if not saved:
            saved = db.query("""SELECT m.item_id FROM character_conversation_memory m
                JOIN characters c ON c.id=m.character_id AND c.owner_brand_id=m.owner_brand_id
                WHERE m.character_id=%s AND m.owner_brand_id=%s AND m.conversation_digest=%s
                AND m.item_id=%s AND m.body=%s AND m.occurred_at=%s AND m.revoked_at IS NULL""", record)
            if not saved:
                raise KnowledgeError("private memory unavailable", 409)
        return {"stored": True}

    if op == "reflect":
        # Explicit acquired memories only, never raw history, canon, or a
        # shared/editorial cache. The caller cannot set the window size.
        end = datetime.fromtimestamp(through, timezone.utc)
        rows = db.query("""SELECT m.item_id,m.body,m.occurred_at FROM character_conversation_memory m
            JOIN characters c ON c.id=m.character_id AND c.owner_brand_id=m.owner_brand_id
            WHERE m.character_id=%s AND m.owner_brand_id=%s AND m.conversation_digest=%s
              AND m.revoked_at IS NULL AND m.occurred_at BETWEEN %s AND %s
            ORDER BY m.occurred_at DESC,m.item_id LIMIT 6""",
            (character, brand, conversation, end - timedelta(days=7), end))
        if store._character_row(character)["owner_brand_id"] != brand:
            raise KnowledgeError("private memory unavailable", 403)
        return {"items": [_acquired_item(row) for row in rows]}

    # Reuse #506 rights/provenance checks, not a second copy of canon. Avoid
    # sharing and avoid putting a private dialogue query in the editorial cache.
    query = payload["query"]
    canonical = store.query_context(character, {"profile": "script_agent", "mode": "editorial",
        "timeline_id": "main", "query": query, "layers": ["canon", "knowledge"],
        "budget_tokens": 900, "include_shared_characters": False},
        actor="character-engine", actor_brand=brand, actor_role="moderator", use_cache=False, ensure_timeline=False, include_source_label=True)
    unified = []
    for item in canonical["items"][:6]:
        if item["epistemic_state"] in {"unaware", "conceals"}:
            continue
        if item["truth_status"] not in {"fictional_canon", "verified"}:
            continue
        src = item["source_label"]
        title = "".join(ch for ch in str(src["title"]) if ch.isprintable()).strip()[:160]
        page = src["page"] if type(src["page"]) is int and 1 <= src["page"] <= 100000 else None
        version = src["version"] if type(src["version"]) is int and 1 <= src["version"] < 2**31 else 1
        source = {"title": title or "Схвалений канон персонажа", "page": page, "version": version}
        identifier = hashlib.sha256(json.dumps([item["item_id"], item["version"], item["content"], source],
                                                ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        unified.append({"id": identifier, "kind": "canon", "text": item["content"][:900], "source": source})
    acquired = db.query("""SELECT m.item_id,m.body,m.occurred_at FROM character_conversation_memory m
         JOIN characters c ON c.id=m.character_id AND c.owner_brand_id=m.owner_brand_id
         WHERE m.character_id=%s AND m.owner_brand_id=%s AND m.conversation_digest=%s
           AND m.revoked_at IS NULL ORDER BY occurred_at DESC,item_id LIMIT 32""", (character, brand, conversation))
    terms = set(_tokens(query))
    ranked = sorted(acquired, key=lambda row: len(terms.intersection(_tokens(row[1]))), reverse=True)
    for ident, text, occurred_at in ranked[:6]:
        if not terms or terms.intersection(_tokens(text)):
            unified.append(_acquired_item((ident, text, occurred_at)))
    if store._character_row(character)["owner_brand_id"] != brand:
        raise KnowledgeError("private memory unavailable", 403)
    if payload.get("provenance") is not True:
        # Keep the 1.0 response usable by a caller running the preceding package.
        for item in unified:
            item.pop("source")
    return {"items": unified}


# -- Character card "Memory" block: view / forget / move to canon (owner decision 18.12) --

def _need_brand(brand_id):
    if not brand_id:
        raise KnowledgeError("brand_id is required", 422)
    return brand_id


def list_acquired(store: CharacterKnowledgeStore, character: str, brand_id, role: str) -> list[dict]:
    store._require_read_access(character, _need_brand(brand_id), role)
    rows = db.query("""SELECT item_id,body,occurred_at FROM character_conversation_memory
        WHERE character_id=%s AND owner_brand_id=%s AND revoked_at IS NULL
        ORDER BY occurred_at DESC,item_id LIMIT 500""", (character, brand_id))
    return [{"item_id": i, "body": b, "occurred_at": t.isoformat()} for i, b, t in rows]


def forget_acquired(store: CharacterKnowledgeStore, character: str, item_id: str, brand_id, role: str, actor: str) -> dict:
    store._require_owner_or_admin(character, _need_brand(brand_id), role)
    done = db.query("""UPDATE character_conversation_memory SET revoked_at=NOW()
        WHERE character_id=%s AND owner_brand_id=%s AND item_id=%s AND revoked_at IS NULL
        RETURNING item_id""", (character, brand_id, item_id))
    if not done:
        raise KnowledgeError("acquired memory not found", 404)
    store._audit(character, "acquired_memory_forget", brand_id, {"item_id": item_id, "actor": actor})
    return {"forgotten": True}


def acquired_to_canon(store: CharacterKnowledgeStore, character: str, item_id: str, body: dict,
                      brand_id, role: str, actor: str) -> dict:
    store._require_owner_or_admin(character, _need_brand(brand_id), role)
    rows = db.query("""SELECT body FROM character_conversation_memory
        WHERE character_id=%s AND owner_brand_id=%s AND item_id=%s AND revoked_at IS NULL LIMIT 1""",
        (character, brand_id, item_id))
    if not rows:
        raise KnowledgeError("acquired memory not found", 404)
    text = rows[0][0]
    title = str((body or {}).get("title") or "").strip() or text[:80]
    # The acquired record stays; canon is created as a draft for the usual approval.
    return store.create_item(character, {"layer": "canon", "title": title, "content": text,
                                         "provenance": {"acquired_item_id": item_id}},
                             actor=actor, actor_brand=brand_id, actor_role=role)
