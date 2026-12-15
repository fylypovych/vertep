"""CE5 dispatch runtime contract; all requests and database rows are synthetic."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from threading import Thread
import time

import pytest

from modules.character_engine.ce5_postgres import TurnLedger
from modules.character_engine.cognition import CognitionError
from modules.character_engine.memory import Scope
from modules.character_engine.text_gateway import CoreTextTransport
from modules.character_engine.turn_service import DispatchClaim, TurnKey

pytest_plugins = ("tests.module_postgres",)
ROOT = Path(__file__).resolve().parents[1]
TASK = "12345678-1234-1234-1234-123456789abc"
PATH = "/api/modules/self/tasks"


def test_core_transport_only_calls_exact_jobs_routes():
    seen = []

    class Server(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            seen.append((self.path, self.headers["x-vertep-module-token"],
                         json.loads(self.rfile.read(int(self.headers["content-length"])))))
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"task_id": TASK}).encode())

        def do_GET(self):
            seen.append((self.path, self.headers["x-vertep-module-token"]))
            self.send_response(302)
            self.send_header("location", "/unexpected")
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Server) as server:
        listener = Thread(target=server.serve_forever)
        listener.start()
        try:
            transport = CoreTextTransport(origin=f"http://127.0.0.1:{server.server_port}",
                                          module_token=b"synthetic-token")
            request = {"capability": "text_generation", "input": {"topic": "Fixture"}}
            assert transport("POST", PATH, request, 2) == {"task_id": TASK}
            with pytest.raises(CognitionError, match="response unavailable"):
                transport("GET", f"{PATH}/{TASK}", None, 2)
            for path in ("/unexpected", f"{PATH}/{TASK}?other=1"):
                with pytest.raises(CognitionError):
                    transport("GET", path, None, 2)
            assert seen == [(PATH, "synthetic-token", request),
                            (f"{PATH}/{TASK}", "synthetic-token")]
        finally:
            server.shutdown()
            listener.join()


@pytest.mark.skipif(os.getenv("VERTEP_CE5_DISPATCH_POSTGRES") != "1",
                    reason="opt in to disposable PostgreSQL dispatch integration")
def test_postgres_dispatch_survives_reopen_and_serializes_concurrent_claims(module_postgres):
    import psycopg
    with psycopg.connect(module_postgres) as conn:
        conn.execute("CREATE SCHEMA mod_character_engine")
        conn.execute("SET search_path=mod_character_engine")
        for path in sorted((ROOT / "modules/character_engine/migrations").glob("m00[1-4]*.sql")):
            conn.execute(path.read_text(encoding="utf-8"))

    def connect():
        return psycopg.connect(module_postgres, options="-c search_path=mod_character_engine")

    brand, character = "fixture-brand", "fixture-character"
    original = Scope("fixture-instance", "fixture-context", "first", "fixture-actor")
    other = replace(original, principal_id="second")

    def ledger(scope):
        return TurnLedger(connect, brand_id=brand, character_id=character, scope=scope)

    now = datetime.now(timezone.utc)
    state = {"traits": {}, "values": {}, "preferences": {}, "relationships": {}, "applied_events": []}
    for scope in (original, other):
        ledger(scope).create(state, policy_revision=4, budget_day=now.date())
    key = TurnKey(original, brand, character, "repeated")
    claim = DispatchClaim(key, "a" * 64, 0, 4, int(time.time()) + 60)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: ledger(original).reserve_dispatch(claim), range(2))) == [False, True]
    assert not ledger(original).reserve_dispatch(replace(claim, request_digest="b" * 64))
    assert not ledger(original).reserve_dispatch(replace(claim, key=replace(key, operation_id="expired"),
                                                        deadline=int(time.time()) - 1))
    assert not ledger(original).reserve_dispatch(replace(claim, key=replace(key, operation_id="stale"),
                                                        expected_policy_revision=3))
    assert ledger(other).reserve_dispatch(replace(claim, key=replace(key, scope=other)))
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM ce5_dispatch_claim").fetchone()[0] == 2


def test_private_transport_never_retries_with_durable_jobs_api():
    seen = []

    class PrivateCore(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["content-length"])))))
            self.send_error(503)

    with ThreadingHTTPServer(("127.0.0.1", 0), PrivateCore) as server:
        listener = Thread(target=server.serve_forever)
        listener.start()
        try:
            transport = CoreTextTransport(origin=f"http://127.0.0.1:{server.server_port}",
                                          module_token=b"synthetic-token", private=True)
            data = {"capability": "text_generation", "task_type": "text", "timeout_minutes": 1,
                    "input": {"topic": "Fixture", "model": "ollama-fixture", "stream": False, "timeout": 30}}
            with pytest.raises(CognitionError, match="response unavailable"):
                transport("POST", PATH, data, 2)
            assert seen == [("/api/modules/self/character-engine/text-tasks",
                             {"topic": "Fixture", "model": "ollama-fixture", "timeout": 30})]
        finally:
            server.shutdown()
            listener.join()


@pytest.mark.skipif(os.getenv("VERTEP_CE5_DISPATCH_POSTGRES") != "1",
                    reason="opt in to disposable PostgreSQL history integration")
def test_postgres_history_isolates_interlocutors_characters_and_contexts(module_postgres):
    import psycopg
    from modules.character_engine.session_postgres import PostgresSessionHistory
    from modules.character_engine.sessions import SessionError, VerifiedInterlocutor
    schema = "mod_character_engine"
    sql = ROOT / "modules/character_engine/migrations/m005_session_history.sql"
    with psycopg.connect(module_postgres) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
        conn.execute(f"SET search_path={schema}")
        conn.execute(sql.read_text())
    def history():
        return PostgresSessionHistory(lambda: psycopg.connect(module_postgres, options=f"-c search_path={schema}"))

    grants = frozenset({("one", "chat-a"), ("one", "chat-b"), ("two", "chat-a")})
    first = VerifiedInterlocutor("brand", "user-one", grants)
    second = VerifiedInterlocutor("brand", "user-two", grants)
    foreign = VerifiedInterlocutor("another-brand", "user-one", grants)
    def append():
        return history().append_interlocutor(first, "one", "chat-a", delivery_id="delivery", text="fixture one")
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(lambda _: append(), range(2))
    assert a == b and a.sequence == 1
    reply = history().append_committed_reply(first, "one", "chat-a", operation_id="delivery", text="fixture reply")
    assert reply.sequence == 2
    for person, char, context in ((foreign, "one", "chat-a"), (second, "one", "chat-a"),
                                  (first, "one", "chat-b"), (first, "two", "chat-a")):
        assert history().history(person, char, context).entries == ()
    assert history().history(first, "one", "chat-a", limit=1).next_after == 1
    assert history().history(first, "one", "chat-a", after=1).entries == (reply,)
    with pytest.raises(SessionError, match="conflicts"):
        history().append_interlocutor(first, "one", "chat-a", delivery_id="delivery", text="other")
    with pytest.raises(SessionError, match="not authorized"):
        history().history(first, "one", "chat-c")
