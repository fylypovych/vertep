"""Private bot polling -> signed module HTTP -> current grants; no Telegram token."""
from pathlib import Path
from datetime import datetime, timezone
from hashlib import sha256
import time
from threading import Thread
from types import SimpleNamespace
from urllib.parse import urlsplit
import os

import httpx
import pytest

from core.module import gateway
from modules.telegram import character_bot
from modules.character_engine.module_app import Runtime, Server
from modules.character_engine.ce5_postgres import TurnLedger
from modules.character_engine.memory import Scope
from modules.character_engine.modes import EngineMode
from modules.character_engine.memory import Dataset, Memory, SourceRef
from modules.character_engine import telegram_bot
from modules.character_engine.telegram_internal import PATH

pytest_plugins = ("tests.module_postgres",)
ROOT = Path(__file__).resolve().parents[1]


def message(seq, sender, text, *, chat_type="private"):
    return {"update_id": seq, "message": {"message_id": 100 + seq, "chat": {"id": sender, "type": chat_type},
            "from": {"id": sender, "is_bot": False, "username": "not-an-authority"}, "text": text, "date": int(time.time())}}


@pytest.mark.skipif(os.getenv("VERTEP_CE5_DISPATCH_POSTGRES") != "1",
                    reason="opt in to disposable PostgreSQL bot composition")
def test_private_polling_signed_gate_selection_and_revocation(module_postgres, monkeypatch):
    import pg8000.dbapi
    import psycopg
    with psycopg.connect(module_postgres) as conn:
        conn.execute("CREATE SCHEMA mod_character_engine")
        conn.execute("SET search_path=mod_character_engine")
        for path in [*sorted((ROOT / "modules/character_engine/migrations").glob("m00[1-7]*.sql")),
                     ROOT / "modules/character_engine/migrations/m012_engine_mode.sql"]:
            conn.execute(path.read_text())
        conn.execute("""INSERT INTO ce6_telegram_grant
          (bot_scope,sender_id,alias,brand_id,character_id,context_id,instance_id,interlocutor_id,
           model_id,policy_revision,enabled)
          VALUES ('character-text',11,'one','brand','one','private','engine','same','fixture-model',3,true),
                 ('character-text',11,'two','brand','two','private','engine','same','fixture-model',3,true),
                 ('character-text',22,'one','brand','one','private','engine','same','fixture-model',3,true)""")
    uri = urlsplit(module_postgres)
    def connect():
        conn = pg8000.dbapi.connect(user=uri.username, password=uri.password, host=uri.hostname,
                                     port=uri.port, database=uri.path[1:])
        cursor = conn.cursor()
        cursor.execute("SET search_path=mod_character_engine")
        cursor.close()
        conn.commit()
        return conn

    empty = {"traits": {}, "values": {}, "preferences": {}, "relationships": {}, "applied_events": []}
    for owner, character in ((11, "one"), (11, "two"), (22, "one")):
        peer = sha256(f"character-text:{owner}:same".encode()).hexdigest()
        ledger = TurnLedger(connect, brand_id="brand", character_id=character,
                            scope=Scope("engine", "private", peer, character))
        ledger.create(empty, policy_revision=3, budget_day=datetime.now(timezone.utc).date())
    token = b"fixture-token-abcdef123456789012345678"
    modes = EngineMode(connect)
    class FixtureMemory:
        notes = {}
        def remember(self, brand, char, scope, ident, text, date, *, grant=None):
            self.notes[brand, char, scope, ident] = text
            return True
        def dataset(self, brand, char, scope, query, *, now, grant=None):
            entries = {ident: text for (b, c, s, ident), text in self.notes.items() if (brand, char, scope) == (b, c, s)}
            return Dataset(scope, tuple(Memory(ident, scope, "semantic", "interactive",
                                              (SourceRef(ident, "fixture"),), now, now) for ident in entries),
                           lambda row: entries[row.memory_id])
    bot = telegram_bot.CharacterTextBot(connect=connect, bot_scope="character-text", digest_key=b"0" * 32,
                                        core_origin="http://127.0.0.1:1", module_token=token, modes=modes, memory=FixtureMemory())
    operations = set()
    who = []
    recalled = {}
    def fixture_text(service, key, *, text, **kwargs):
        if key.operation_id in operations:
            return None
        operations.add(key.operation_id)
        who.append((key.scope.principal_id, key.character_id, text))
        dataset = kwargs["dataset"]
        recalled[text] = [dataset.read_text(record) for record in dataset.records]
        return f"fixture: {text}"
    monkeypatch.setattr(telegram_bot, "run_private_turn", fixture_text)

    with Server(("127.0.0.1", 0), token=token, ui=b"fixture", runtime=Runtime(connect=connect, bot=bot)) as server:
        parent = Thread(target=server.serve_forever)
        parent.start()
        try:
            server_url = f"http://127.0.0.1:{server.server_port}"
            perm = character_bot._PERMISSION
            registry = SimpleNamespace(placement=SimpleNamespace(approvals={"character_engine": [perm]}))
            instance = SimpleNamespace(endpoint=server_url, module_id="character_engine", node_id="fixture-node",
                                       manifest=SimpleNamespace(permissions=[perm]))
            monkeypatch.setattr(gateway, "_modules_or_none", lambda: registry)
            monkeypatch.setattr(gateway, "_ready_instance", lambda *_: instance)
            monkeypatch.setattr(gateway, "issue_token", lambda *_: token.decode())
            assert httpx.post(server_url + PATH, json=message(1, 11, "/use one"),
                              headers={"x-vertep-module-token": token.decode()}).status_code == 403
            assert character_bot.compose_character_text_reply(message(1, 33, "/characters")) is None
            assert character_bot.compose_character_text_reply(message(2, 22, "/use two")) is None
            batch = [message(1, 11, "/use one"), message(2, 11, "first"),
                     message(3, 11, "/use two"), message(4, 11, "second"),
                     message(5, 22, "/use one"), message(6, 22, "third"),
                     message(7, 11, "group", chat_type="supergroup")]
            sent = []
            offset = character_bot.poll_batch(offset=0, get_updates=lambda *a, **k: {"ok": True, "result": batch},
                                               send=lambda peer, text, **k: sent.append((peer, text, k)))
            assert offset == 8
            assert [(chat, text) for chat, text, _ in sent if text.startswith("fixture:")] == [
                (11, "fixture: first"), (11, "fixture: second"), (22, "fixture: third")]
            assert who[0][0] != who[2][0]
            assert character_bot.compose_character_text_reply(message(2, 11, "first")) is None
            assert "first" not in character_bot.compose_character_text_reply(message(8, 11, "/history"))["text"]
            assert "Збережено" in character_bot.compose_character_text_reply(
                message(12, 11, "/remember люблю зелений чай"))["text"]
            assert character_bot.compose_character_text_reply(message(13, 11, "мій чай")) is not None
            assert recalled["мій чай"] == ["люблю зелений чай"]
            assert character_bot.compose_character_text_reply(message(14, 22, "чий чай")) is not None
            assert recalled["чий чай"] == []
            modes.set("advanced", expected_epoch=1)
            assert character_bot.compose_character_text_reply(message(15, 11, "а зараз чай")) is not None
            assert recalled["а зараз чай"] == ["люблю зелений чай"]
            with psycopg.connect(module_postgres) as conn:
                conn.execute("UPDATE mod_character_engine.ce6_telegram_grant SET enabled=false WHERE sender_id=11")
            assert character_bot.compose_character_text_reply(message(9, 11, "revoked")) is None
            assert character_bot.compose_character_text_reply(message(10, 11, "/history")) is None
            registry.placement.approvals["character_engine"] = []
            assert character_bot.compose_character_text_reply(message(11, 22, "permission removed")) is None
        finally:
            server.shutdown()
            parent.join()


def test_dedicated_poller_has_no_default_start(monkeypatch):
    from modules.telegram import character_bot_polling
    monkeypatch.delenv("VERTEP_CHARACTER_BOT_POLLING", raising=False)
    monkeypatch.setattr(character_bot_polling, "Thread", lambda **_: pytest.fail("poller started without opt-in"))
    character_bot_polling.launch()()


def test_polling_does_not_ack_update_when_engine_is_unavailable(monkeypatch):
    monkeypatch.setattr(gateway, "_modules_or_none", lambda: None)
    with pytest.raises(character_bot.BotUnavailable):
        character_bot.poll_batch(offset=4, get_updates=lambda *a, **k: {
            "ok": True, "result": [message(4, 101, "fixture")]}, send=lambda *a, **k: pytest.fail("unexpected send"))


def test_private_polling_checkpoints_before_uncertain_send(monkeypatch):
    handled, sent, checkpoints = [], [], []
    def compose(update, *, require_available):
        handled.append(update["update_id"])
        return {"chat_id": 11, "text": "fixture reply", "reply_to_message_id": 100 + update["update_id"]}
    def send(chat, text, *, reply_to_message_id):
        sent.append(reply_to_message_id)
        if reply_to_message_id == 102:
            raise OSError("uncertain delivery")
    monkeypatch.setattr(character_bot, "compose_character_text_reply", compose)
    page = {"ok": True, "result": [message(i, 11, "fixture") for i in range(1, 4)]}
    with pytest.raises(OSError):
        character_bot.poll_batch(offset=0, get_updates=lambda *a, **k: page, send=send,
                                 checkpoint=checkpoints.append)
    assert checkpoints == [2, 3]
    assert character_bot.poll_batch(offset=checkpoints[-1], get_updates=lambda *a, **k: page,
                                    send=send, checkpoint=checkpoints.append) == 4
    assert sent == [101, 102, 103]
    assert handled == [1, 2, 3]
