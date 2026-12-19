"""#638: repaired private Text turns never repeat or apply invalid state."""
import base64
from dataclasses import replace
from datetime import datetime, timezone
import json

import pytest

from modules.character_engine.ce5_postgres import Receipt, Snapshot
from modules.character_engine.cognition import MAX_OUTPUT_BYTES, recover_reply_text
from modules.character_engine.memory import Dataset, Memory, Scope, SourceRef
from modules.character_engine.sessions import MemorySessionHistory, VerifiedInterlocutor
from modules.character_engine.telegram_text import Conversation, TelegramTextBridge
from modules.character_engine.turn_runtime import run_private_turn
from modules.character_engine.turn_service import LiveGrant, TextOnlyReply, TurnKey, TurnService


NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)
START = int(NOW.timestamp())
SCOPE = Scope("instance", "timeline", "principal", "character")
KEY = TurnKey(SCOPE, "brand", "character", "operation")
REF = "00000000-0000-4000-8000-00000000000"
TASK_PATH = "/api/modules/self/tasks"


def output(reply, direction="increase"):
    return {"schema_version": "1.0", "reply": reply, "observations": [], "intents": [],
            "proposals": [{"target_type": "trait", "target_key": "trust", "direction": direction,
                           "intensity": 1, "confidence": 1, "rationale": "fixture",
                           "evidence_ids": ["one"]}]}


class Fixture:
    def __init__(self, outputs):
        self.outputs = outputs
        self.snapshot = Snapshot(0, 3, {"traits": {"trust": {"value": "50", "min": "0", "max": "100",
                                                            "stability": "0", "protected": False}},
                                      "values": {}, "preferences": {}, "relationships": {}, "applied_events": []},
                                 {}, NOW.date())
        self.allowed = True
        self.posts = []
        self.claims = {}
        self.commits = []
        self.waits = []

    def authorize(self, key):
        if not self.allowed:
            return None
        return LiveGrant(key, START, "fixture-model", 3, frozenset({"one"}),
                         proposal_targets=frozenset({("trait", "trust")}),
                         event_context={key.operation_id: {"evidence_ids": {"one"}, "reliability": "1",
                                                        "personal_significance": "1", "emotional_impact": "1",
                                                        "novelty": "1", "relevance": "1",
                                                        "reflection_support": "1", "independent_event_ids": set()}})

    def claim(self, claim):
        if claim.key in self.claims:
            return False
        self.claims[claim.key] = claim
        return (claim.expected_revision == self.snapshot.revision
                and claim.expected_policy_revision == self.snapshot.policy_revision)

    def transport(self, method, path, payload, timeout):
        assert timeout <= 15
        if method == "POST":
            assert path == TASK_PATH and len(self.posts) < len(self.outputs)
            assert payload["capability"] == "text_generation" and payload["task_type"] == "text"
            assert payload["input"]["model"] == "fixture-model"
            self.posts.append(json.loads(payload["input"]["topic"]))
            return {"task_id": REF + str(len(self.posts))}
        ref = path.removeprefix(TASK_PATH + "/")
        raw = self.outputs[int(ref[-1]) - 1]
        if isinstance(raw, dict):
            raw = json.dumps(raw, ensure_ascii=False).encode()
        return {"task_id": ref, "status": "COMPLETED", "output": {"artifacts": [{
            "kind": "text", "filename": "response.txt", "data_base64": base64.b64encode(raw).decode(),
        }]}}

    def service(self):
        fixture = self

        class Ledger:
            def snapshot(self):
                return fixture.snapshot

            def commit(self, plan, *, budget_day, request_digest):
                assert plan.expected_revision == fixture.snapshot.revision
                fixture.commits.append((plan, request_digest))
                fixture.snapshot = replace(fixture.snapshot, state=plan.state, spent=plan.spent,
                                           revision=fixture.snapshot.revision + 1)
                return Receipt(plan.operation_id, fixture.snapshot.revision, "0" * 64, False)

        return TurnService(resolver=self.authorize, ledger_for=lambda _: Ledger(), claim=self.claim,
                           now=lambda: START, digest_key=b"fixture-auth-key" * 3, transport=self.transport)

    def arguments(self):
        memory = Memory("one", SCOPE, "episodic", "simulated", (SourceRef("source", "v1"),),
                        NOW, NOW)
        return dict(dataset=Dataset(SCOPE, (memory,), lambda record: "А що далі? Authorized fixture evidence."),
                    policy="Stay within the verified scope.", text="А що далі?", deadline=START + 60,
                    context_limit=1024, output_reserve=200, safety_reserve=100,
                    count_tokens=lambda payload: len(payload.encode("utf-8")))

    def run(self, key=KEY):
        return run_private_turn(self.service(), key, wait=self.waits.append, **self.arguments())


@pytest.mark.parametrize(("direction", "sign"), [("increase", 1), ("decrease", -1)])
def test_one_scoped_repair_then_exactly_one_commit(direction, sign):
    f = Fixture([output("Old reply", "invalid-direction"), output("Repaired reply", direction)])
    assert f.run() == "Repaired reply"
    assert len(f.posts) == 2
    assert "Repair attempt" in f.posts[1]["policy"] and "Repair attempt" not in f.posts[0]["policy"]
    assert f.posts[0]["memories"] == f.posts[1]["memories"] and f.posts[0]["current_turn"] == f.posts[1]["current_turn"]
    assert "Old reply" not in json.dumps(f.posts[1])
    assert len(f.commits) == 1
    assert f.commits[0][0].operation_id == KEY.operation_id
    assert f.commits[0][0].reply == ""
    assert sign * (float(f.snapshot.state["traits"]["trust"]["value"]) - 50) > 0
    assert f.run() is None
    assert len(f.posts) == 2 and f.snapshot.revision == 1


@pytest.mark.parametrize(("outputs", "reply"), [
    ([output("Безпечна перша відповідь", "not-a-direction"), b'{"reply":'], "Безпечна перша відповідь"),
    ([b'{"reply":', b"Second response in plain text."], "Second response in plain text."),
    ([b'{"reply":', b'{"reply":null,"proposals":[]}'], "Не вдалося отримати коректну відповідь персонажа."),
])
def test_second_invalid_result_stays_nonpersistable(outputs, reply):
    f = Fixture(outputs)
    before = f.snapshot
    answer = f.run()
    assert type(answer) is TextOnlyReply and answer.text == reply
    assert len(f.posts) == 2
    assert f.snapshot == before and not f.commits
    assert f.run() is None and len(f.posts) == 2


def test_repeated_repair_poll_or_delivery_never_commits_or_replies_twice():
    f = Fixture([output("First reply", "wrong"), b'{"broken":'])
    svc = f.service()
    first = svc.submit(svc.prepare(KEY, **f.arguments()))
    repair = svc.poll(first)
    assert repair.status == "in_flight"
    with pytest.raises(ValueError, match="not reserved"):
        svc.poll(first)
    candidate = svc.poll(repair)
    assert candidate.status == "reply_only"
    assert svc.commit_reply(candidate).text == "First reply"
    assert svc.commit_reply(candidate) is None
    assert svc.commit_reply(svc.poll(repair)) is None
    with pytest.raises(ValueError):
        svc.commit(candidate)
    assert len(f.posts) == 2 and not f.commits


def test_revoking_original_grant_before_repair_stops_delivery_and_state_writes():
    f = Fixture([output("First reply", "wrong"), output("Repaired")])
    svc = f.service()
    first = svc.submit(svc.prepare(KEY, **f.arguments()))
    f.allowed = False
    with pytest.raises(ValueError, match="authorization"):
        svc.poll(first)
    assert len(f.posts) == 1 and not f.commits


@pytest.mark.parametrize("outputs", [
    [output("Visible only", "not-a-direction"), b'{"reply":'],
    [b'{"reply":', b'{}'],
])
def test_telegram_delivers_fallback_without_writing_history(outputs):
    f = Fixture(outputs)
    peer = VerifiedInterlocutor("brand", "principal", frozenset({("character", "timeline")}))
    conversation = Conversation(peer, "character", "timeline")
    history = MemorySessionHistory()
    bridge = TelegramTextBridge(bot_scope="fixture", resolve=lambda _: conversation, history=history,
                                bind_inbound=lambda *a, **k: True,
                                complete=lambda route, operation, text: f.run(replace(KEY, operation_id=operation)))
    inbound = {"message": {"chat": {"type": "private", "id": 321}, "from": {"is_bot": False, "id": 321},
                           "message_id": 45, "text": "Inbound content stays out of memory."}}
    reply = bridge.handle(inbound)
    assert reply.chat_id == 321 and reply.reply_to_message_id == 45 and reply.text
    assert bridge.handle(inbound) is None
    assert not history.history(peer, "character", "timeline").entries
    assert not f.commits and len(f.posts) == 2


@pytest.mark.parametrize("raw", [b'{"reply":"first","reply":"second"}', b'{"reply":"partial"', b"\xff",
                                b'["no"]', b"\x00bad control", b"x" * (MAX_OUTPUT_BYTES + 1)])
def test_reply_extraction_does_not_guess_at_broken_or_unsafe_output(raw):
    assert recover_reply_text(raw) is None
