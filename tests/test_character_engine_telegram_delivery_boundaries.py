"""Independent, local failure-boundary checks for private Telegram replies."""

import json
import os

import pytest

from modules.telegram import character_bot
from modules.telegram.character_bot_outbox import ReplyOutbox

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX private outbox")
KEY = b"fixture-only-outbox-key-material"


def test_transport_success_without_durable_ack_never_retries(tmp_path, monkeypatch):
    folder = tmp_path / "outbox"
    sent = []
    outbox = ReplyOutbox(folder, "fixture-bot", key_material=KEY)
    try:
        outbox.stage(42, {"chat_id": 7, "reply_to_message_id": 31, "text": "synthetic fixture"})
        persist = outbox._write

        def lose_ack(state, *args, **kwargs):
            if state == "delivered":
                raise OSError("synthetic acknowledgment write failure")
            return persist(state, *args, **kwargs)

        def acknowledge(chat, text, *, reply_to_message_id):
            sent.append((chat, text, reply_to_message_id))

        monkeypatch.setattr(outbox, "_write", lose_ack)
        with pytest.raises(OSError, match="acknowledgment write failure"):
            outbox.recover(42, lambda *_: pytest.fail("unexpected checkpoint"), acknowledge, authorize_staged=True)
        assert sent == [(7, "synthetic fixture", 31)]
        row = json.loads((folder / "reply.json").read_text())
        assert row["state"] == "sending" and "encrypted_reply" not in row
    finally:
        outbox.close()

    restarted = ReplyOutbox(folder, "fixture-bot", key_material=KEY)
    try:
        assert restarted.recover(42, lambda *_: pytest.fail("unexpected checkpoint"),
                                 acknowledge) == 42
        assert sent == [(7, "synthetic fixture", 31)]
        row = json.loads((folder / "reply.json").read_text())
        assert row["state"] == "uncertain" and "encrypted_reply" not in row
    finally:
        restarted.close()


@pytest.mark.parametrize("reply_address", [(8, 31), (7, 32)])
def test_wrong_reply_route_is_neither_journaled_nor_checkpointed(tmp_path, monkeypatch, reply_address):
    folder = tmp_path / "outbox"
    outbox = ReplyOutbox(folder, "fixture-bot", key_material=KEY)
    try:
        update = {"update_id": 41, "message": {
            "message_id": 31, "text": "synthetic inbound", "chat": {"id": 7, "type": "private"},
            "from": {"id": 7, "is_bot": False},
        }}
        wrong_reply = {"chat_id": reply_address[0], "reply_to_message_id": reply_address[1],
                       "text": "synthetic reply"}
        monkeypatch.setattr(character_bot, "compose_character_text_reply", lambda *_a, **_kw: wrong_reply)

        def unexpected(*_a, **_kw):
            pytest.fail("wrong route crossed the delivery boundary")

        with pytest.raises(ValueError, match="reply address mismatch"):
            character_bot.poll_batch(offset=41, outbox=outbox, checkpoint=unexpected,
                                     get_updates=lambda *_a, **_kw: {"ok": True, "result": [update]},
                                     send=unexpected)
        row = json.loads((folder / "reply.json").read_text())
        assert row["state"] == "processing" and "encrypted_reply" not in row
    finally:
        outbox.close()
