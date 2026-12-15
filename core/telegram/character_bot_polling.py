"""Opt-in #525 polling lifecycle, fully independent of the Vertep service bot."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
from threading import Event, Thread
import urllib.request

from .character_bot import poll_batch

_LOG = logging.getLogger(__name__)
_TOKEN = re.compile(r"[0-9]{5,24}:[A-Za-z0-9_-]{20,128}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class DedicatedTelegram:
    def __init__(self, token: str):
        if not _TOKEN.fullmatch(token):
            raise ValueError("invalid private Telegram credential")
        self._origin = "https://api.telegram.org/bot" + token
        self._client = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def _call(self, operation, payload, timeout):
        try:
            request = urllib.request.Request(
                f"{self._origin}/{operation}", method="POST",
                data=json.dumps(payload, ensure_ascii=False).encode(), headers={"content-type": "application/json"})
            with self._client.open(request, timeout=timeout) as response:
                raw = response.read(512 * 1024 + 1)
            if len(raw) > 512 * 1024:
                raise ValueError()
            value = json.loads(raw)
            if type(value) is not dict or value.get("ok") is not True:
                raise ValueError()
            return value
        except (OSError, ValueError, RecursionError):
            raise RuntimeError("private Telegram request failed") from None

    def get_updates(self, offset, timeout=15, allowed_updates=None):
        return self._call("getUpdates", {"offset": offset, "timeout": timeout, "limit": 4,
                                        "allowed_updates": ["message"]}, timeout + 5)

    def send(self, chat_id, text, *, reply_to_message_id):
        # Plain text, with no automatic retry after uncertain network delivery.
        self._call("sendMessage", {"chat_id": chat_id, "text": text,
                                   "reply_parameters": {"message_id": reply_to_message_id}}, 10)


def launch():
    """Return no worker unless a separate bot is explicitly configured."""
    if os.getenv("VERTEP_CHARACTER_BOT_POLLING") != "1":
        return lambda: None
    from adapters.telegram import TelegramAdapter
    from core.first_run import config_root
    from core.module.gateway import _modules_or_none, _ready_instance
    from .character_bot import _PERMISSION

    token_file = os.getenv("VERTEP_CHARACTER_BOT_TOKEN_FILE")
    if not token_file:
        _LOG.warning("Private Telegram polling disabled: missing dedicated token file")
        return lambda: None
    try:
        with Path(token_file).open(encoding="utf-8") as file:
            token = file.read(257).strip()
        if token == TelegramAdapter().token:
            raise ValueError("dedicated bot must not be the service bot")
        client = DedicatedTelegram(token)
        state = config_root() / "character-bot-offset.txt"
        offset = int(state.read_text()) if state.exists() else 0
        if not 0 <= offset < 2**53:
            raise ValueError("invalid private bot offset")
    except (OSError, ValueError):
        _LOG.warning("Private Telegram polling disabled: invalid configuration")
        return lambda: None

    stop = Event()

    def send(chat_id, text, *, reply_to_message_id):
        if not stop.is_set():
            client.send(chat_id, text, reply_to_message_id=reply_to_message_id)

    def checkpoint(new):
        nonlocal offset
        saved = state.with_suffix(".tmp")
        with saved.open("w", encoding="ascii") as file:
            file.write(str(new))
            file.flush()
            os.fsync(file.fileno())
        saved.replace(state)
        offset = new

    def loop():
        nonlocal offset
        while not stop.is_set():
            try:
                registry = _modules_or_none()
                module = _ready_instance(registry, "character_engine") if registry is not None else None
                if (module is None or _PERMISSION not in module.manifest.permissions
                        or _PERMISSION not in registry.placement.approvals.get("character_engine", ())):
                    stop.wait(5)
                    continue
                poll_batch(offset=offset, get_updates=client.get_updates, send=send,
                           checkpoint=checkpoint)
            except Exception:
                # A credential or raw update may be attached to a transport error.
                _LOG.warning("Private Telegram polling paused after a request failure")
                stop.wait(5)

    thread = Thread(target=loop, daemon=True, name="vertep-character-text-bot")
    thread.start()
    return stop.set
