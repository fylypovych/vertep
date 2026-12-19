"""#525 text-only bridge. Input must already come from a trusted bot transport.

No polling, webhook, token handling, or Telegram network calls are defined here.
The resolver binds the verified Telegram sender to current Vertep authorization
and the selected character/context. JSON fields cannot provide these grants.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Callable

from .sessions import SessionError, SessionHistory, VerifiedInterlocutor, _message
from .turn_service import TextOnlyReply


@dataclass(frozen=True, slots=True)
class Conversation:
    peer: VerifiedInterlocutor
    character_id: str
    context_id: str


@dataclass(frozen=True, slots=True)
class Inbound:
    sender_id: int
    message_id: int
    text: str


@dataclass(frozen=True, slots=True)
class Reply:
    chat_id: int
    reply_to_message_id: int
    text: str


def parse_private_text(update: dict, *, allow_commands: bool = False) -> Inbound | None:
    """Reject groups, channels, bots, attachments, edits and non-text messages."""
    if type(update) is not dict or type(update.get("message")) is not dict:
        return None
    msg = update["message"]
    chat, sender = msg.get("chat"), msg.get("from")
    if type(chat) is not dict or type(sender) is not dict:
        return None
    sender_id, chat_id, msg_id = sender.get("id"), chat.get("id"), msg.get("message_id")
    if (chat.get("type") != "private" or sender.get("is_bot") is not False
            or type(sender_id) is not int or not 1 <= sender_id < 2**53
            or type(chat_id) is not int or chat_id != sender_id
            or type(msg_id) is not int or not 1 <= msg_id < 2**53
            or msg.get("business_connection_id") is not None
            or any(key in msg for key in ("photo", "video", "voice", "document", "audio", "sticker"))
            or type(msg.get("text")) is not str):
        return None
    try:
        text = _message(msg["text"])
    except SessionError:
        return None
    if text.lstrip().startswith("/") and not allow_commands:
        return None  # commands and character selection belong to the bot shell
    return Inbound(sender_id, msg_id, text)


class TelegramTextBridge:
    """Deliver one committed answer to the same verified private sender.

    `complete` is a trusted internal callback using the Engine's durable
    dispatch claim. It returns a committed answer, a non-persistable
    TextOnlyReply, or None for unavailable/expired/replayed work. It must not resend a reply
    on a duplicate operation. This adapter cannot itself send a message.
    """
    def __init__(self, *, bot_scope: str, resolve: Callable[[int], Conversation | None],
                 history: SessionHistory, bind_inbound: Callable[..., bool], complete: Callable[[Conversation, str, str], str | TextOnlyReply | None]):
        if not isinstance(bot_scope, str) or not bot_scope or len(bot_scope) > 128:
            raise ValueError("stable bot namespace required")
        self._bot_scope, self._resolve = bot_scope, resolve
        self._history, self._bind, self._complete = history, bind_inbound, complete

    def handle(self, update: dict) -> Reply | None:
        incoming = parse_private_text(update)
        if incoming is None:
            return None
        route = self._resolve(incoming.sender_id)
        if route is None:
            return None
        # The scoped principal is an internal identity, not a username read
        # from Telegram. Its binding is minted by the trusted resolver only.
        route.peer.session_id(route.character_id, route.context_id)
        digest = hashlib.sha256(
            f"{self._bot_scope}\x00{incoming.sender_id}\x00{incoming.message_id}".encode()
        ).hexdigest()
        if self._resolve(incoming.sender_id) != route:
            return None
        if not self._bind(route.peer, route.character_id, route.context_id, delivery_digest=digest):
            return None
        if self._resolve(incoming.sender_id) != route:
            return None
        answer = self._complete(route, digest, incoming.text)
        if answer is None or self._resolve(incoming.sender_id) != route:
            return None
        if type(answer) is TextOnlyReply:
            return Reply(incoming.sender_id, incoming.message_id, answer.text)
        # Neither the rejected model output nor its inbound turn becomes
        # acquired memory when the operation returned a reply-only fallback.
        self._history.append_interlocutor(route.peer, route.character_id, route.context_id,
                                          delivery_id=digest, text=incoming.text)
        saved = self._history.append_committed_reply(route.peer, route.character_id, route.context_id,
                                                    operation_id=digest, text=answer)
        if self._resolve(incoming.sender_id) != route:
            return None
        return Reply(incoming.sender_id, incoming.message_id, saved.text)
