"""Private, read-only CE6 reflection acceptance with synthetic #506 evidence."""

import base64
from dataclasses import replace
from datetime import datetime, timezone
import json
import os

import pytest

from modules.character_engine.ce5_postgres import Snapshot
from modules.character_engine.cognition import CognitionError
from modules.character_engine.memory import Dataset, Memory, Scope, SourceRef
from modules.character_engine.modes import Mode
from modules.character_engine.reflection import _run_reflection
from modules.character_engine.turn_service import LiveGrant, TurnKey


class Harness:
    def __init__(self):
        self.stamp = 1_800_000_000
        self.date = datetime.fromtimestamp(self.stamp, timezone.utc)
        self.mode = Mode("advanced", 1, self.date)
        self.scope = Scope("instance", "timeline", "principal", "actor")
        self.key = TurnKey(self.scope, "brand", "character", "reflect-1")
        self.memory = Memory("dialogue-1", self.scope, "semantic", "interactive",
                             (SourceRef("dialogue-1", "v1"),), self.date, self.date)
        self.records = [self.memory]
        self.text = {"dialogue-1": "A framed photo on the shelf."}
        self.visible = frozenset({"dialogue-1"})
        self.revoked = frozenset()
        self.snapshot_value = Snapshot(5, 2, {"stable": True}, {"retained": 1}, self.date.date())
        self.model = "private-text"
        self.reserved = []
        self.receipts = []
        self.requests = []
        self.reads = []
        self.projections = 0
        self.allowed = True
        self.wait_hook = None
        self.transport_hook = None
        self.record_hook = None
        self.reply = json.dumps({"claims": [{"text": "Personal objects may make a space familiar.",
                                             "evidence_ids": ["dialogue-1"]}]})
        self.proposals = []
        self.observations = []

    def snapshot(self):
        return self.snapshot_value

    def reserve_dispatch(self, value):
        if self.reserved:
            return False
        self.reserved.append(value)
        return True

    def record(self, value):
        if self.record_hook:
            self.record_hook()
        if self.receipts:
            return False
        assert value == self.reserved[0]
        self.receipts.append(value)
        return True

    def wait(self, _):
        self.stamp += 1
        if self.wait_hook:
            self.wait_hook()

    def dataset(self):
        self.projections += 1
        return Dataset(self.scope, tuple(self.records), self.read)

    def read(self, record):
        self.reads.append(record.memory_id)
        return self.text[record.memory_id]

    def grant(self, key):
        if self.allowed:
            return LiveGrant(key, self.stamp, self.model, 2, self.visible, self.revoked)

    def transport(self, method, path, payload, timeout):
        self.requests.append((method, path, payload, timeout))
        if self.transport_hook:
            self.transport_hook(method)
        task = "12345678-9abc-4def-8123-456789abcdef"
        if method == "POST":
            return {"task_id": task}
        result = json.dumps({"schema_version": "1.0", "reply": self.reply, "observations": self.observations,
                             "proposals": self.proposals, "intents": []})
        return {"task_id": task, "status": "COMPLETED", "output": {"artifacts": [
            {"kind": "text", "filename": "response.txt",
             "data_base64": base64.b64encode(result.encode()).decode()}]}}

    def run(self):
        return _run_reflection(self.key, ledger=self, mode_for=lambda: self.mode,
                               resolve_live_grant=self.grant, read_dataset=self.dataset,
                               question="What mattered in this conversation?",
                               digest_key=b"x"*32, transport=self.transport,
                               now=lambda: self.stamp, wait=self.wait)


def test_reflection_reads_only_explicit_dialogue_and_preserves_state():
    h = Harness()
    other_scope = replace(h.scope, principal_id="other")
    h.records.extend((replace(h.memory, memory_id="canon", source_kind="owner"),
                      replace(h.memory, memory_id="other", scope=other_scope),
                      replace(h.memory, memory_id="not-allowed")))
    h.visible |= {"canon", "other"}
    previous = h.snapshot_value
    assert h.run() == "Personal objects may make a space familiar."
    assert set(h.reads) == {"dialogue-1"}
    assert h.snapshot_value == previous
    assert len(h.receipts) == len(h.reserved) == 1
    assert "familiar" not in repr(h.receipts)
    assert len(h.reserved[0].request_digest) == 64
    post, get = h.requests
    assert post[0] == "POST" and get[0] == "GET"
    topic = json.loads(post[2]["input"]["topic"])
    assert topic["memories"] == [{"id": "dialogue-1", "text": h.text["dialogue-1"]}]
    assert topic["current_turn"] == "What mattered in this conversation?"
    assert "reply" in topic["policy"]
    with pytest.raises(CognitionError, match="not reserved"):
        h.run()
    assert len(h.requests) == 2


def test_typed_reflection_claim_reuses_private_worker_schema():
    h = Harness()
    h.reply = "reflection"
    h.observations = [{"kind": "reflection_claim", "content": "A bounded observation.",
                       "evidence_ids": ["dialogue-1"], "confidence": 0.6}]
    original = h.snapshot_value
    assert h.run() == "A bounded observation."
    assert h.snapshot_value == original


def test_simple_and_ungranted_modes_do_not_read():
    h = Harness()
    advanced = h.mode
    h.mode = Mode()
    assert h.run() is None
    h.mode = advanced
    h.allowed = False
    with pytest.raises(CognitionError, match="authorization"):
        h.run()
    assert h.projections == 0
    assert not h.requests and not h.reserved and not h.receipts


def test_no_eligible_input_never_dispatches_even_when_advanced():
    h = Harness()
    h.revoked = frozenset({h.memory.provenance[0]})
    assert h.run() is None
    assert not h.reads and not h.requests and not h.reserved


@pytest.mark.parametrize("change", ["mode", "revoke", "mutate", "scope", "model", "rights"])
def test_changes_midflight_stop_poll_and_release(change):
    h = Harness()

    def fence():
        if change == "mode":
            h.mode = replace(h.mode, epoch=3)
        elif change == "revoke":
            h.revoked = frozenset({h.memory.provenance[0]})
        elif change == "mutate":
            h.text[h.memory.memory_id] = "Changed without changing ID"
        elif change == "scope":
            h.records[0] = replace(h.memory, scope=replace(h.scope, timeline_id="elsewhere"))
        elif change == "model":
            h.model = "other-model"
        else:
            h.allowed = False

    h.wait_hook = fence
    with pytest.raises(CognitionError):
        h.run()
    assert len(h.requests) == 1
    assert not h.receipts


@pytest.mark.parametrize("reply", [
    "free form",
    '{"claims":[]}',
    '{"claims":[{"text":"bogus","evidence_ids":["never-projected"]}]}',
    '{"claims":[{"text":"bogus","evidence_ids":["dialogue-1","dialogue-1"]}]}',
    '{"claims":[{"text":"bogus","text":"override","evidence_ids":["dialogue-1"]}]}',
    '{"claims":[{"text":"bogus","evidence_ids":[],"mutate":{"trait":"forbidden"}}]}',
])
def test_bad_result_never_commits(reply):
    h = Harness()
    h.reply = reply
    with pytest.raises(CognitionError):
        h.run()
    assert not h.receipts


def test_model_cannot_propose_state_change():
    h = Harness()
    h.proposals = [{"target_type": "trait", "target_key": "friendly", "direction": "increase",
                    "intensity": 0.1, "confidence": 0.95, "evidence_ids": ["dialogue-1"],
                    "rationale": "try to change state"}]
    assert h.run() is None
    assert not h.receipts


def test_revocation_after_worker_result_or_receipt_never_releases_summary():
    for after_commit in (False, True):
        h = Harness()

        def revoke(method="GET"):
            if method == "GET":
                h.revoked = frozenset({h.memory.provenance[0]})

        if after_commit:
            h.record_hook = revoke
        else:
            h.transport_hook = revoke
        with pytest.raises(CognitionError, match="evidence changed"):
            h.run()
        assert bool(h.receipts) is after_commit


def test_deadline_prevents_poll_and_commit():
    h = Harness()

    def expire():
        h.stamp += 90

    h.wait_hook = expire
    with pytest.raises(CognitionError, match="deadline"):
        h.run()
    assert len(h.requests) == 1
    assert not h.receipts


pytest_plugins = ("tests.module_postgres",)


@pytest.mark.skipif(os.getenv("VERTEP_CE5_DISPATCH_POSTGRES") != "1",
                    reason="opt in to disposable PostgreSQL dispatch integration")
def test_postgres_reflection_receipt_never_updates_state_and_fences_old_mode(module_postgres):
    from pathlib import Path
    import time

    import psycopg

    from modules.character_engine.modes import CharacterModes
    from modules.character_engine.reflection import _ReflectionLedger
    from modules.character_engine.turn_service import DispatchClaim

    def connect():
        return psycopg.connect(module_postgres, options="-c search_path=mod_character_engine")

    migrations = Path(__file__).resolve().parents[1] / "modules/character_engine/migrations"
    with connect() as db:
        db.execute("CREATE SCHEMA mod_character_engine")
        for path in sorted(migrations.glob("*.sql")):
            db.execute(path.read_text(encoding="utf-8"))

    h = Harness()
    modes = CharacterModes(connect)
    ledger = _ReflectionLedger(connect, brand_id=h.key.brand_id,
                               character_id=h.key.character_id, scope=h.scope)
    day = datetime.now(timezone.utc).date()
    ledger.create({"traits": {}, "values": {}, "preferences": {}, "relationships": {},
                   "applied_events": []}, policy_revision=4, budget_day=day)
    before = ledger.snapshot()
    mode = modes.set(h.key.brand_id, h.key.character_id, "advanced", expected_epoch=0)
    first = DispatchClaim(h.key, "a"*64, before.revision, before.policy_revision,
                          int(time.time()) + 60, mode)
    assert ledger.record(first) is False  # no unreserved receipt
    assert ledger.reserve_dispatch(first)
    assert not ledger.record(replace(first, request_digest="b"*64))
    assert ledger.record(first)
    assert not ledger.record(first)       # no duplicate release
    assert not ledger.reserve_dispatch(first)
    assert ledger.snapshot() == before   # no revision increment, budget reset or state write

    stale = replace(first, key=replace(h.key, operation_id="reflect-2"))
    assert ledger.reserve_dispatch(stale)
    modes.set(h.key.brand_id, h.key.character_id, "simple", expected_epoch=mode.epoch)
    modes.set(h.key.brand_id, h.key.character_id, "advanced", expected_epoch=mode.epoch + 1)
    assert not ledger.record(stale)
    with connect() as db:
        assert db.execute("SELECT operation_id FROM ce6_reflection_receipt").fetchall() == [
            (first.key.operation_id,)]
        assert db.execute("SELECT count(*) FROM ce5_turn_receipt").fetchone() == (0,)
