"""Only synthetic local messages; no live Telegram configuration or calls."""
import json
import os

import pytest

from modules.telegram import character_bot
from modules.telegram.character_bot_outbox import DeliveryRejected, ReplyOutbox

KEY = b"fixture-installation-key-material"

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX private outbox")


def update():
    return {"update_id": 41, "message": {"chat": {"id": 7, "type": "private"},
            "from": {"id": 7, "is_bot": False}, "message_id": 31, "text": "inbound fixture"}}


def reply():
    return {"chat_id": 7, "reply_to_message_id": 31, "text": "private fixture"}


def test_pending_precedes_checkpoint_and_is_not_disclosed_after_restart(tmp_path, monkeypatch):
    folder = tmp_path / "outbox"
    outbox = ReplyOutbox(folder, "fixture-bot", key_material=KEY)
    monkeypatch.setattr(character_bot, "compose_character_text_reply", lambda *a, **k: reply())

    def checkpoint_crash(value):
        raw = (folder / "reply.json").read_text()
        row = json.loads(raw)
        assert (value, row["state"]) == (42, "pending")
        assert "encrypted_reply" in row and "private fixture" not in raw
        assert "chat_id" not in raw and "reply_to_message_id" not in raw
        assert (folder / "reply.json").stat().st_mode & 0o777 == 0o600
        raise OSError("fixture disk failure")

    with pytest.raises(OSError):
        character_bot.poll_batch(offset=41, outbox=outbox, checkpoint=checkpoint_crash,
            get_updates=lambda *a, **k: {"ok": True, "result": [update()]},
            send=lambda *a, **k: pytest.fail("sent before checkpoint"))
    outbox.close()

    outbox = ReplyOutbox(folder, "fixture-bot", key_material=KEY)
    done = []
    def poll(offset, **kwargs):
        assert done == [42]
        assert offset == 42
        return {"ok": True, "result": [update()]}
    try:
        assert character_bot.poll_batch(offset=41, outbox=outbox, checkpoint=done.append,
            get_updates=poll, send=lambda cid, text, *, reply_to_message_id:
                done.append((cid, text, reply_to_message_id))) == 42
        row = json.loads((folder / "reply.json").read_text())
        assert row["state"] == "uncertain" and "encrypted_reply" not in row
        assert row["failure_history"] == [{"next_offset": 42, "state": "uncertain"}]
    finally:
        outbox.close()


@pytest.mark.parametrize("interrupt,terminal", [
    (DeliveryRejected, "failed"), (OSError, "uncertain"), (KeyboardInterrupt, "uncertain")])
def test_no_retry_after_rejection_transport_failure_or_crash(tmp_path, interrupt, terminal):
    folder = tmp_path / "outbox"
    outbox = ReplyOutbox(folder, "fixture-bot", key_material=KEY)
    outbox.stage(42, reply())

    def send(*a, **k):
        row = json.loads((folder / "reply.json").read_text())
        assert row["state"] == "sending" and "encrypted_reply" not in row
        raise interrupt()

    checkpoint = lambda _: pytest.fail("already checkpointed")
    if interrupt is DeliveryRejected:
        outbox.recover(42, checkpoint, send, authorize_staged=True)
    else:
        with pytest.raises(interrupt):
            outbox.recover(42, checkpoint, send, authorize_staged=True)
    outbox.close()

    outbox = ReplyOutbox(folder, "fixture-bot", key_material=KEY)
    try:
        assert outbox.recover(42, checkpoint,
                              lambda *a, **k: pytest.fail("replayed delivery")) == 42
        assert json.loads((folder / "reply.json").read_text())["state"] == terminal
    finally:
        outbox.close()


def test_single_writer_and_scope_guard(tmp_path):
    folder = tmp_path / "outbox"
    outbox = ReplyOutbox(folder, "fixture-bot", key_material=KEY)
    try:
        outbox.stage(42, reply())
        with pytest.raises(BlockingIOError):
            ReplyOutbox(folder, "fixture-bot", key_material=KEY)
    finally:
        outbox.close()
    outbox = ReplyOutbox(folder, "other-bot", key_material=KEY)
    try:
        with pytest.raises(ValueError):
            outbox.recover(41, lambda *_: pytest.fail("cross-bot ack"),
                          lambda *a, **k: pytest.fail("cross-bot send"))
    finally:
        outbox.close()


def test_newer_checkpoint_and_shutdown_never_send_old_reply(tmp_path):
    folder = tmp_path / "outbox"
    outbox = ReplyOutbox(folder, "fixture-bot", key_material=KEY)
    try:
        outbox.stage(42, reply())
        def forbidden(*args, **kwargs):
            pytest.fail("unexpected send or checkpoint")
        assert outbox.recover(42, forbidden, forbidden, stopped=lambda: True, authorize_staged=True) == 42
        assert json.loads((folder / "reply.json").read_text())["state"] == "pending"
        assert outbox.recover(43, forbidden, forbidden) == 43
        assert json.loads((folder / "reply.json").read_text())["state"] == "uncertain"
    finally:
        outbox.close()


def test_wrong_installation_key_cannot_ack_or_send_pending_reply(tmp_path):
    folder = tmp_path / "outbox"
    outbox = ReplyOutbox(folder, "fixture-bot", key_material=KEY)
    try:
        outbox.stage(42, reply())
    finally:
        outbox.close()
    outbox = ReplyOutbox(folder, "fixture-bot", key_material=KEY + b"wrong")
    try:
        def forbidden(*args, **kwargs):
            pytest.fail("unexpected send or checkpoint")
        with pytest.raises(ValueError, match="could not be authenticated"):
            outbox.recover(41, forbidden, forbidden)
        assert json.loads((folder / "reply.json").read_text())["state"] == "pending"
    finally:
        outbox.close()


def test_bounded_failure_history_survives_new_success_and_restart(tmp_path):
    folder = tmp_path / "outbox"
    outbox = ReplyOutbox(folder, "fixture-bot", key_material=KEY)

    def rejected(*args, **kwargs):
        raise DeliveryRejected()

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt()

    checkpoint = lambda _: pytest.fail("already checkpointed")
    try:
        for i in range(1, 68):
            outbox.stage(i, reply())
            assert outbox.recover(i, checkpoint, rejected, authorize_staged=True) == i
        outbox.stage(68, reply())
        with pytest.raises(KeyboardInterrupt):
            outbox.recover(68, checkpoint, interrupted, authorize_staged=True)
    finally:
        outbox.close()

    outbox = ReplyOutbox(folder, "fixture-bot", key_material=KEY)
    try:
        assert outbox.recover(68, checkpoint, lambda *a, **k: pytest.fail("replay")) == 68
        outbox.stage(69, reply())
        assert outbox.recover(69, checkpoint, lambda *a, **k: None, authorize_staged=True) == 69
        row = json.loads((folder / "reply.json").read_text())
        assert row["state"] == "delivered"
        assert row["failure_history"] == [
            *[{"next_offset": i, "state": "failed"} for i in range(5, 68)],
            {"next_offset": 68, "state": "uncertain"}]
        assert "encrypted_reply" not in row
    finally:
        outbox.close()


def test_crash_before_staging_leaves_reconciliation_marker_without_acking(tmp_path, monkeypatch):
    folder = tmp_path / "outbox"
    outbox = ReplyOutbox(folder, "fixture-bot", key_material=KEY)

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt()

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected send or checkpoint")

    monkeypatch.setattr(character_bot, "compose_character_text_reply", interrupted)
    try:
        with pytest.raises(KeyboardInterrupt):
            character_bot.poll_batch(offset=41, outbox=outbox, checkpoint=forbidden,
                                     get_updates=lambda *a, **k: {"ok": True, "result": [update()]},
                                     send=forbidden)
    finally:
        outbox.close()
    outbox = ReplyOutbox(folder, "fixture-bot", key_material=KEY)
    checkpoints = []
    try:
        assert outbox.recover(41, forbidden, forbidden) == 41
        info = json.loads((folder / "reply.json").read_text())
        assert info["failure_history"] == [{"next_offset": 42, "state": "interrupted"}]
        assert "encrypted_reply" not in info
        # The Engine already committed earlier and emits no replay.
        monkeypatch.setattr(character_bot, "compose_character_text_reply", lambda *a, **k: None)
        assert character_bot.poll_batch(offset=41, outbox=outbox, checkpoint=checkpoints.append,
                                        get_updates=lambda *a, **k: {"ok": True, "result": [update()]},
                                        send=forbidden) == 42
        assert checkpoints == [42]
        info = json.loads((folder / "reply.json").read_text())
        assert info["state"] == "handled" and info["failure_history"][-1]["state"] == "interrupted"
    finally:
        outbox.close()
