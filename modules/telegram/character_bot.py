"""CORE adapter for a separate, explicitly enabled #525 text polling owner."""
from __future__ import annotations

import hashlib
import hmac
import json
import time

import httpx

_PATH = "/_internal/character-text/telegram-update"
_PERMISSION = "character_engine.telegram.private"
_SIGNATURE = "x-vertep-character-bot-signature"
_CONTEXT = b"vertep-character-bot-update-v1\x00"


def _private_message(update):
    if type(update) is not dict or type(update.get("message")) is not dict:
        return None
    msg = update["message"]
    chat, sender = msg.get("chat"), msg.get("from")
    if type(chat) is not dict or type(sender) is not dict:
        return None
    person, chat_id, message = sender.get("id"), chat.get("id"), msg.get("message_id")
    if (chat.get("type") != "private" or sender.get("is_bot") is not False
            or any(type(value) is not int or not 1 <= value < 2**53 for value in (person, chat_id, message))
            or person != chat_id or type(msg.get("text")) is not str
            or msg.get("business_connection_id") is not None
            or any(key in msg for key in ("photo", "video", "voice", "document", "audio", "sticker"))):
        return None
    return person, message


class BotUnavailable(RuntimeError):
    """Retryable staging/transport failure, without private diagnostics."""


def compose_character_text_reply(update, *, require_available=False):
    """Call only for updates received by the dedicated authenticated poller."""
    address = _private_message(update)
    if address is None:
        return None
    def unavailable():
        if require_available:
            raise BotUnavailable("Character Engine is unavailable")
        return None

    from core.module.gateway import _modules_or_none, _ready_instance, issue_token
    from core.module.character_engine_memory import GRANT_HEADER, grant_for_update
    registry = _modules_or_none()
    if registry is None:
        return unavailable()
    module = _ready_instance(registry, "character_engine")
    if (module is None or not module.endpoint or _PERMISSION not in module.manifest.permissions
            or _PERMISSION not in registry.placement.approvals.get("character_engine", ())):
        return unavailable()
    try:
        person, message = address
        minimal = {"message": {"chat": {"id": person, "type": "private"},
                               "from": {"id": person, "is_bot": False},
                               "message_id": message, "text": update["message"]["text"]}}
        date = update["message"].get("date")
        if type(date) is int and 1 <= date <= int(time.time()) + 15:
            minimal["message"]["date"] = date
        with grant_for_update(module.node_id, minimal["message"]) as grant:
            if grant is not None:
                minimal[GRANT_HEADER] = grant  # inside the authenticated signed body, never from Telegram
            data = json.dumps(minimal, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
            if not 1 <= len(data) <= 24 * 1024:
                return None
            stamp = str(int(time.time()))
            key = issue_token(module.module_id, module.node_id).encode("ascii")
            digest = hmac.new(key, _CONTEXT + stamp.encode("ascii") + b"\x00" + data, hashlib.sha256).hexdigest()
            with httpx.Client(timeout=100, trust_env=False, follow_redirects=False) as client:
                response = client.post(module.endpoint.rstrip("/") + _PATH, content=data,
                                       headers={_SIGNATURE: f"{stamp}:{digest}", "content-type": "application/json"})
        if response.status_code >= 500:
            return unavailable()
        if response.status_code != 200 or len(response.content) > 24 * 1024:
            return None
        content = response.json()
        if (type(content) is not dict or set(content) != {"chat_id", "reply_to_message_id", "text"}
                or type(content["chat_id"]) is not int or type(content["reply_to_message_id"]) is not int
                or (content["chat_id"], content["reply_to_message_id"]) != address
                or type(content["text"]) is not str or not 1 <= len(content["text"].encode()) <= 12000):
            return None
        return content
    except httpx.HTTPError:
        return unavailable()
    except (ValueError, RecursionError):
        return None


def handle_character_text_update(update, *, send):
    """Send via a dedicated bot client, not the existing Vertep service bot.

    The caller owns authorization to connect to Telegram. No pollers are
    started, tokens discovered, messages sent, or settings changed at import.
    """
    reply = compose_character_text_reply(update, require_available=True)
    if reply is not None:
        send(reply["chat_id"], reply["text"], reply_to_message_id=reply["reply_to_message_id"])


def poll_batch(*, offset: int, get_updates, send, checkpoint=None, outbox=None,
               stopped=lambda: False) -> int:
    """One explicit poll. The deployed worker journals before checkpointing."""
    if type(offset) is not int or not 0 <= offset <= 2**53:
        raise ValueError("invalid private bot offset")
    if outbox is not None:
        if checkpoint is None:
            raise ValueError("durable Telegram polling requires a checkpoint")
        offset = outbox.recover(offset, checkpoint, send, stopped=stopped)
    if stopped():
        return offset
    page = get_updates(offset, timeout=15, allowed_updates='["message"]')
    if type(page) is not dict or page.get("ok") is not True or type(page.get("result")) is not list:
        raise RuntimeError("private Telegram polling unavailable")
    for update in page["result"]:
        if stopped():
            break
        if type(update) is not dict or type(update.get("update_id")) is not int:
            continue
        seq = update["update_id"]
        if not offset <= seq < 2**53:
            continue
        pending = outbox is not None and _private_message(update) is not None
        if pending:
            outbox.begin(seq + 1)
        reply = compose_character_text_reply(update, require_available=True)
        if reply is not None and outbox is not None:
            # Do not let a mismatched reply become durable even if composition changes.
            if _private_message(update) != (reply["chat_id"], reply["reply_to_message_id"]):
                raise ValueError("private Telegram reply address mismatch")
            outbox.stage(seq + 1, reply)
        elif pending:
            outbox.handled(seq + 1)
        next_offset = seq + 1
        if checkpoint is not None:
            checkpoint(next_offset)
        offset = next_offset
        if reply is not None:
            if outbox is not None:
                outbox.recover(offset, checkpoint, send, stopped=stopped, authorize_staged=True)
            else:
                send(reply["chat_id"], reply["text"], reply_to_message_id=reply["reply_to_message_id"])
    return offset
