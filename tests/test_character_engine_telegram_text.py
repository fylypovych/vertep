"""Offline Telegram ingress and real Engine turn contract, without any real bot."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from threading import Thread
import time

import pytest

from modules.character_engine.ce5_postgres import TurnLedger
from modules.character_engine.memory import Dataset, Scope
from modules.character_engine.session_postgres import PostgresSessionHistory
from modules.character_engine.sessions import VerifiedInterlocutor
from modules.character_engine.telegram_text import Conversation, TelegramTextBridge, parse_private_text
from modules.character_engine.turn_runtime import connect_turn_service, run_private_turn
from modules.character_engine.turn_service import LiveGrant, TurnKey

pytest_plugins = ("tests.module_postgres",)
ROOT = Path(__file__).resolve().parents[1]
PRIVATE = "/api/modules/self/character-engine/text-tasks"


def telegram(person, msg, text, *, chat_type="private"):
    return {"update_id": 100000 + msg, "message": {"message_id": msg,
            "chat": {"id": person, "type": chat_type}, "from": {"id": person, "is_bot": False},
            "text": text}}


@pytest.mark.parametrize("event", [
    telegram(101, 2, "group fixture", chat_type="supergroup"),
    telegram(101, 2, "/start"),
    {"edited_message": telegram(101, 2, "fixture")["message"]},
    {"message": {**telegram(101, 2, "fixture")["message"], "chat": {"id": 102, "type": "private"}}},
    {"message": {**telegram(101, 2, "fixture")["message"], "voice": {"file_id": "unused"}}},
])
def test_bridge_rejects_non_private_text_and_commands(event):
    assert parse_private_text(event) is None


@pytest.mark.skipif(os.getenv("VERTEP_CE5_DISPATCH_POSTGRES") != "1",
                    reason="opt in to disposable PostgreSQL consumer integration")
def test_synthetic_updates_reach_engine_once_and_keep_histories_isolated(module_postgres):
    import psycopg
    with psycopg.connect(module_postgres) as conn:
        conn.execute("CREATE SCHEMA mod_character_engine")
        conn.execute("SET search_path=mod_character_engine")
        for path in sorted((ROOT / "modules/character_engine/migrations").glob("m00[1-5]*.sql")):
            conn.execute(path.read_text(encoding="utf-8"))
    def connect():
        return psycopg.connect(module_postgres, options="-c search_path=mod_character_engine")

    requests = {}
    repairs = set()
    class FixtureCore(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send_json(self, payload):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def do_POST(self):
            assert self.path == PRIVATE
            assert self.headers["x-vertep-module-token"] == "fixture-only"
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            topic = json.loads(body["topic"])
            ref = f"00000000-0000-4000-8000-{len(requests)+1:012d}"
            requests[ref] = topic["current_turn"]
            if "Repair attempt:" in topic["policy"]:
                repairs.add(ref)
            self.send_json({"task_id": ref})

        def do_GET(self):
            ref = self.path.removeprefix(PRIVATE + "/")
            message = {"schema_version": "1.0", "reply": "Тестова відповідь: " + requests[ref],
                       "observations": [], "proposals": [], "intents": []}
            if requests[ref] == "Відповідь без пам'яті" or (requests[ref] == "Виправна відповідь" and ref not in repairs):
                message["proposals"] = "invalid structured proposals"
            artifact = {"kind": "text", "filename": "response.txt", "data_base64":
                        base64.b64encode(json.dumps(message).encode()).decode()}
            self.send_json({"task_id": ref, "status": "COMPLETED", "output": {"artifacts": [artifact]}})

    p1, p2 = (VerifiedInterlocutor("brand", f"fixture-user-{i}",
                                  frozenset({("one", "chat-a"), ("two", "chat-b")}))
              for i in (101, 102))
    first, other, second_character = (Conversation(p1, "one", "chat-a"), Conversation(p2, "one", "chat-a"),
                                      Conversation(p1, "two", "chat-b"))
    routes = {101: first, 102: other}
    state = {"traits": {}, "values": {}, "preferences": {}, "relationships": {}, "applied_events": []}
    scope_by_route = {}
    for route in (first, other, second_character):
        scope = Scope("fixture-instance", route.context_id, route.peer.interlocutor_id, "fixture-agent")
        scope_by_route[route] = scope
        TurnLedger(connect, brand_id=route.peer.brand_id, character_id=route.character_id,
                   scope=scope).create(state, policy_revision=4, budget_day=datetime.now(timezone.utc).date())

    with ThreadingHTTPServer(("127.0.0.1", 0), FixtureCore) as fixture_core:
        thread = Thread(target=fixture_core.serve_forever)
        thread.start()
        try:
            def grant(key):
                return LiveGrant(key, int(time.time()), "fixture-model", 4, frozenset())
            service = connect_turn_service(connect=connect, resolve_live_grant=grant, digest_key=b"0" * 32,
                                           core_origin=f"http://127.0.0.1:{fixture_core.server_port}",
                                           module_token=b"fixture-only")
            def complete(route, op, text):
                scope = scope_by_route[route]
                key = TurnKey(scope, route.peer.brand_id, route.character_id, op)
                return run_private_turn(service, key, wait=lambda _: None, dataset=Dataset(scope, (), lambda _: ""),
                                        policy="Fixture policy", text=text, deadline=int(time.time()) + 20,
                                        context_limit=1024, output_reserve=128, safety_reserve=128,
                                        count_tokens=lambda payload: len(payload.encode()))
            history = PostgresSessionHistory(connect)
            bridge = TelegramTextBridge(bot_scope="fixture-bot", resolve=routes.get,
                                        history=history, bind_inbound=history.bind_inbound, complete=complete)
            sample = telegram(101, 10, "Перший діалог")
            reply = bridge.handle(sample)
            assert (reply.chat_id, reply.reply_to_message_id, reply.text) == (101, 10, "Тестова відповідь: Перший діалог")
            assert bridge.handle(sample) is None
            assert bridge.handle(telegram(102, 10, "Інший співрозмовник")).chat_id == 102
            routes[101] = second_character
            assert bridge.handle(sample) is None  # old delivery must never reach the newly selected character
            assert bridge.handle(telegram(101, 11, "Інший персонаж")).reply_to_message_id == 11
            assert sorted(requests.values()) == sorted(["Перший діалог", "Інший співрозмовник", "Інший персонаж"])
            persisted = PostgresSessionHistory(connect)
            assert [r.text for r in persisted.history(p1, "one", "chat-a").entries] == [
                "Перший діалог", "Тестова відповідь: Перший діалог"]
            assert [r.text for r in persisted.history(p2, "one", "chat-a").entries][0] == "Інший співрозмовник"
            assert [r.text for r in persisted.history(p1, "two", "chat-b").entries][0] == "Інший персонаж"

            # The stock bridge, private Text client and real scoped Postgres
            # claims must agree on a single settlement without storing fallback text.
            before = persisted.history(p1, "two", "chat-b").entries
            fallback = telegram(101, 12, "Відповідь без пам'яті")
            first = bridge.handle(fallback)
            assert first.text == "Тестова відповідь: Відповідь без пам'яті"
            assert bridge.handle(fallback) is None
            assert persisted.history(p1, "two", "chat-b").entries == before
            corrected = telegram(101, 13, "Виправна відповідь")
            assert bridge.handle(corrected).text == "Тестова відповідь: Виправна відповідь"
            assert bridge.handle(corrected) is None
            assert [entry.text for entry in persisted.history(p1, "two", "chat-b").entries][-2:] == [
                "Виправна відповідь", "Тестова відповідь: Виправна відповідь",
            ]
            assert sorted(requests[ref] for ref in repairs) == sorted(["Відповідь без пам'яті", "Виправна відповідь"])
            with connect() as connection:
                rows = connection.execute(
                    "SELECT operation_id FROM ce5_dispatch_claim WHERE operation_id LIKE 'text-repair:%'"
                    " OR operation_id LIKE 'text-repair-complete:%'"
                ).fetchall()
                assert len(rows) == 4
                assert len(connection.execute("SELECT operation_id FROM ce5_turn_receipt").fetchall()) == 4
        finally:
            fixture_core.shutdown()
            thread.join()
