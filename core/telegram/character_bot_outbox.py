"""Private, one-slot durable state machine for the dedicated Telegram poller."""
from __future__ import annotations

import base64
import binascii
import hmac
import json
import os
from pathlib import Path
import stat
import tempfile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_FAILURE_HISTORY_LIMIT = 64
_JOURNAL_LIMIT = 112 * 1024


class DeliveryRejected(RuntimeError):
    """Telegram explicitly rejected the send, rather than losing its outcome."""


def sync_directory(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class ReplyOutbox:
    """One writer; never retry a send for which Telegram may have accepted it."""

    def __init__(self, path: Path, scope: str, *, key_material: bytes):
        if os.name != "posix":
            raise ValueError("private Telegram journal requires a POSIX host")
        import fcntl

        path.mkdir(mode=0o700, exist_ok=True)
        mode = path.lstat()
        if (not stat.S_ISDIR(mode.st_mode) or mode.st_uid != os.getuid()
                or mode.st_mode & 0o077):
            raise ValueError("private Telegram journal directory is not private")
        self.path = path
        self.scope = scope
        if type(key_material) is not bytes or len(key_material) < 32:
            raise ValueError("private Telegram journal requires an installation key")
        self._cipher = AESGCM(hmac.digest(key_material, b"vertep/telegram/outbox/aead/v1", "sha256"))
        self.lock = os.open(path / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            self._private_file(self.lock)
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            sync_directory(path.parent)
        except BaseException:
            self.close()
            raise

    def close(self):
        os.close(self.lock)

    @staticmethod
    def _private_file(fd):
        mode = os.fstat(fd)
        if (not stat.S_ISREG(mode.st_mode) or mode.st_uid != os.getuid()
                or mode.st_mode & 0o077 or mode.st_nlink != 1):
            raise ValueError("private Telegram journal file is not private")

    @staticmethod
    def _valid_reply(reply):
        return (type(reply) is dict and reply.keys() == {"chat_id", "reply_to_message_id", "text"}
                and all(type(reply[k]) is int and 1 <= reply[k] < 2**53
                        for k in ("chat_id", "reply_to_message_id"))
                and type(reply["text"]) is str and 1 <= len(reply["text"].encode()) <= 12000)

    def _read(self):
        try:
            fd = os.open(self.path / "reply.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as journal:
            self._private_file(fd)
            payload = journal.read(_JOURNAL_LIMIT + 1)
        if len(payload) > _JOURNAL_LIMIT:
            raise ValueError("invalid private Telegram journal")
        row = json.loads(payload)
        if (type(row) is not dict or row.get("scope") != self.scope
                or type(row.get("next_offset")) is not int or not 1 <= row["next_offset"] <= 2**53
                or row.get("state") not in ("processing", "handled", "pending", "sending", "delivered", "failed", "uncertain")
                or (row["state"] == "pending" and type(row.get("encrypted_reply")) is not str)
                or set(row) != {"scope", "state", "next_offset", "failure_history",
                                *({"encrypted_reply"} if row["state"] == "pending" else set())}):
            raise ValueError("invalid or different-bot private Telegram journal")
        history = row["failure_history"]
        if type(history) is not list or len(history) > _FAILURE_HISTORY_LIMIT:
            raise ValueError("invalid private Telegram journal history")
        previous = 0
        for item in history:
            if (type(item) is not dict or item.keys() != {"next_offset", "state"}
                    or type(item["next_offset"]) is not int
                    or not previous < item["next_offset"] <= row["next_offset"]
                    or item["state"] not in ("failed", "uncertain", "interrupted")):
                raise ValueError("invalid private Telegram journal history")
            previous = item["next_offset"]
        return row

    def _associated_data(self, next_offset):
        return json.dumps([self.scope, next_offset, "pending"], separators=(",", ":")).encode()

    def _decrypt(self, row):
        try:
            envelope = base64.b64decode(row["encrypted_reply"], validate=True)
            plain = self._cipher.decrypt(envelope[:12], envelope[12:],
                                         self._associated_data(row["next_offset"]))
            reply = json.loads(plain)
            if not self._valid_reply(reply):
                raise ValueError()
            return reply
        except (binascii.Error, InvalidTag, ValueError, RecursionError):
            raise ValueError("private Telegram journal could not be authenticated") from None

    def _write(self, state, next_offset, history, reply=None):
        if state in ("failed", "uncertain", "delivered"):
            # A later terminal outcome supersedes a prior pre-stage interruption for this update.
            history = [row for row in history if row["next_offset"] != next_offset]
        if state in ("failed", "uncertain"):
            history = [*history, {"next_offset": next_offset, "state": state}][-_FAILURE_HISTORY_LIMIT:]
        data = {"scope": self.scope, "state": state, "next_offset": next_offset,
                "failure_history": history}
        if reply is not None:
            nonce = os.urandom(12)
            plain = json.dumps(reply, ensure_ascii=False, separators=(",", ":")).encode()
            encrypted = self._cipher.encrypt(nonce, plain, self._associated_data(next_offset))
            data["encrypted_reply"] = base64.b64encode(nonce + encrypted).decode("ascii")
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path,
                                         prefix=".reply-", delete=False) as journal:
            tmp = Path(journal.name)
            try:
                json.dump(data, journal, ensure_ascii=False, separators=(",", ":"))
                journal.flush()
                os.fsync(journal.fileno())
                tmp.replace(self.path / "reply.json")
                sync_directory(self.path)
            finally:
                tmp.unlink(missing_ok=True)

    def begin(self, next_offset):
        old = self._read()
        if old is not None:
            if old["state"] == "processing" and old["next_offset"] == next_offset:
                return
            interrupted = any(row["next_offset"] == old["next_offset"] and row["state"] == "interrupted"
                              for row in old["failure_history"])
            if (old["state"] in ("pending", "sending") or old["next_offset"] >= next_offset
                    or (old["state"] == "processing" and not interrupted)):
                raise ValueError("out-of-order private Telegram update")
        self._write("processing", next_offset, old["failure_history"] if old is not None else [])

    def handled(self, next_offset):
        old = self._read()
        if old is None or old["state"] != "processing" or old["next_offset"] != next_offset:
            raise ValueError("private Telegram update not processing")
        self._write("handled", next_offset, old["failure_history"])

    def stage(self, next_offset, reply):
        if not self._valid_reply(reply):
            raise ValueError("invalid private Telegram reply")
        old = self._read()
        if old is not None and (
                old["state"] in ("pending", "sending") or old["next_offset"] > next_offset
                or (old["next_offset"] == next_offset and old["state"] != "processing")
                or (old["state"] == "processing" and old["next_offset"] != next_offset)):
            raise ValueError("out-of-order private Telegram reply")
        self._write("pending", next_offset, old["failure_history"] if old is not None else [], reply)

    def recover(self, offset, checkpoint, send, *, stopped=lambda: False, authorize_staged=False):
        # Remove private temp files left by a crash while preparing an atomic write.
        for path in self.path.glob(".reply-*"):
            path.unlink()
        row = self._read()
        if row is None:
            return offset
        seq, state, history = row["next_offset"], row["state"], row["failure_history"]
        if state == "processing":
            # The Engine might already have committed, but no outbound payload
            # was saved. Preserve the uncertainty without acknowledging the
            # original update; a redelivery is fenced by the Engine claim.
            if not any(item["next_offset"] == seq for item in history):
                history = [*history, {"next_offset": seq, "state": "interrupted"}][-_FAILURE_HISTORY_LIMIT:]
            self._write("handled" if seq <= offset else "processing", seq, history)
            return offset
        # Authenticate the pending reply before advancing any offset, including on restart.
        reply = self._decrypt(row) if state == "pending" and seq >= offset else None
        if seq > offset:
            checkpoint(seq)
            offset = seq
        if state == "sending" or (state == "pending" and (seq < offset or not authorize_staged)):
            # An earlier turn grant cannot authorize a delayed disclosure after
            # restart. Keep only the reconciliation marker, not the reply.
            self._write("uncertain", seq, history)
        elif reply is not None and not stopped():
            self._deliver(seq, history, reply, send)
        return offset

    def _deliver(self, seq, history, reply, send):
        # The network boundary has no idempotency key. Drop payload before
        # crossing it, so even a crash after a successful send cannot replay.
        self._write("sending", seq, history)
        try:
            send(reply["chat_id"], reply["text"], reply_to_message_id=reply["reply_to_message_id"])
        except DeliveryRejected:
            self._write("failed", seq, history)
        except Exception:
            self._write("uncertain", seq, history)
            raise
        else:
            self._write("delivered", seq, history)
