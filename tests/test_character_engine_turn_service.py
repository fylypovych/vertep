"""Synthetic boundary tests for explicit CE5 turn steps, not live CORE access."""

import base64
from dataclasses import replace
from datetime import datetime, timezone
import json
from uuid import uuid4

import pytest

from modules.character_engine.ce5_postgres import Receipt, Snapshot
from modules.character_engine.cognition import CognitionError
from modules.character_engine.memory import Dataset, Memory, Scope, SourceRef
from modules.character_engine.store import Conflict
from modules.character_engine.turn_service import LiveGrant, TurnKey, TurnService


def make_fixture(*, transport=True):
    start = datetime(2030, 1, 1, tzinfo=timezone.utc)
    t = int(start.timestamp())
    scope = Scope("instance", "timeline", "principal", "actor")
    key = TurnKey(scope, "brand-a", "character-a", "operation-a")
    clock = [t]
    grant = [LiveGrant(key, t, "model-a", 4, frozenset({"allowed", "revoked"}),
                       frozenset({"ref-revoked"}), frozenset({("trait", "sociability")}),
                       event_context={"operation-a": {"evidence_ids": {"allowed"}, "reliability": "1",
                                                      "personal_significance": "1", "emotional_impact": "1",
                                                      "novelty": "1", "relevance": "1",
                                                      "reflection_support": "1", "independent_event_ids": set()}})]
    snapshot = [Snapshot(0, 4, {"traits": {"sociability": {"value": "80", "min": "0", "max": "100",
                                                           "stability": "50", "protected": False}},
                                 "values": {}, "preferences": {}, "relationships": {}, "applied_events": []},
                         {}, start.date())]
    calls = []
    claimed = {}
    problems = {}

    def read(record):
        calls.append(("read", record.memory_id))
        assert record.memory_id == "allowed"
        return "practice from allowed memory"

    dataset = Dataset(scope, tuple(Memory(name, scope, "episodic", "simulated", (SourceRef("ref-" + name, "v1"),),
                                         start, start) for name in ("denied", "allowed", "revoked")), read)

    def resolver(request):
        calls.append(("authorize", request))
        return grant[0]

    def claim(reservation):
        calls.append(("claim", reservation))
        if reservation.key in claimed or problems.get("claim"):
            return False
        claimed[reservation.key] = reservation
        if problems.get("revoke_after_claim"):
            grant[0] = None
        return True

    def client(method, path, payload, timeout):
        calls.append((method, path, payload, timeout))
        if method == "POST":
            if problems.get("ambiguous_submit"):
                raise TimeoutError("sensitive upstream message")
            return {"task_id": str(uuid4())}
        ref = path.rsplit("/", 1)[-1]
        if problems.get("pending"):
            return {"task_id": ref, "status": "IN_PROGRESS"}
        body = {"schema_version": "1.0", "reply": "do not persist this generated text",
                "observations": [], "proposals": [{"target_type": "trait", "target_key": "sociability",
                                                   "direction": "increase", "intensity": 1, "confidence": 1,
                                                   "evidence_ids": ["allowed"], "rationale": "private rationale"}],
                "intents": []}
        if problems.get("external_intent"):
            body["intents"] = [{"kind": "dispatch", "target": "external", "reason": "not allowed"}]
        return {"task_id": ref, "status": "COMPLETED", "output": {"artifacts": [
            {"kind": "text", "filename": "response.txt",
             "data_base64": base64.b64encode(json.dumps(body).encode()).decode()}]}}

    class Ledger:
        def snapshot(self):
            calls.append(("snapshot",))
            return snapshot[0]

        def commit(self, plan, *, budget_day, request_digest):
            calls.append(("commit", plan, budget_day, request_digest))
            if problems.get("cas"):
                raise Conflict("revision_conflict")
            assert plan.expected_revision == snapshot[0].revision
            snapshot[0] = replace(snapshot[0], revision=snapshot[0].revision + 1, state=plan.state,
                                  spent=plan.spent, budget_day=budget_day)
            return Receipt(plan.operation_id, snapshot[0].revision, "0" * 64, False)

    def ledger_for(request):
        assert request == key, "must choose an exact-scope ledger"
        return Ledger()

    def service():
        return TurnService(resolver=resolver, ledger_for=ledger_for, claim=claim, now=lambda: clock[0],
                           digest_key=b"test-key" * 4, transport=client if transport else None)

    def prepare(coordinator, request=key):
        return coordinator.prepare(request, dataset=dataset, policy="synthetic bounded policy",
                                   text="practice", deadline=t + 60, context_limit=256,
                                   output_reserve=64, safety_reserve=16,
                                   count_tokens=lambda payload: len(payload.encode()))

    return service, prepare, calls, grant, clock, key, problems, snapshot


def kinds(calls, *filters):
    return [event[0] for event in calls if event[0] in filters]


def test_explicit_user_turn_only_persists_bounded_projection_after_cas():
    factory, prepare, calls, _, _, _, problems, snapshot = make_fixture()
    service = factory()
    prepared = prepare(service)
    assert prepared.status == "prepared"
    assert "practice" not in repr(prepared)
    assert [entry for entry in calls if entry[0] == "read"] == [("read", "allowed")]
    assert kinds(calls, "claim", "POST", "GET", "commit") == []
    dispatched = service.submit(prepared)
    problems["pending"] = True
    pending = service.poll(dispatched)
    assert pending.status == "in_flight"
    problems["pending"] = False
    ready = service.poll(pending)
    assert ready.status == "result_ready" and snapshot[0].revision == 0
    receipt = service.commit(ready)
    assert receipt.revision == 1 and not receipt.replayed
    assert kinds(calls, "claim", "POST", "GET", "commit") == ["claim", "POST", "GET", "GET", "commit"]
    submitted = next(value for value in calls if value[0] == "POST")
    envelope = json.loads(submitted[2]["input"]["topic"])
    assert set(envelope) == {"policy", "current_turn", "memories"}
    assert [record["id"] for record in envelope["memories"]] == ["allowed"]
    committed = calls[-1][1]
    assert committed.state["traits"]["sociability"]["value"] == "81.2000"
    assert committed.reply == "" and committed.observations == committed.intents == committed.changes == ()
    assert "private rationale" not in repr(committed)
    reservation = next(value[1] for value in calls if value[0] == "claim")
    assert reservation.request_digest == calls[-1][3] and "practice" not in repr(reservation)


def test_missing_or_stale_grant_stops_before_snapshot_and_memory():
    factory, prepare, calls, grant, clock, key, _, _ = make_fixture()
    service = factory()
    with pytest.raises(CognitionError):
        prepare(service, replace(key, brand_id="not-allowed"))
    clock[0] += 16
    with pytest.raises(CognitionError):
        prepare(service)
    assert kinds(calls, "snapshot", "read", "claim", "POST", "commit") == []
    grant[0] = None
    with pytest.raises(CognitionError):
        prepare(service)
    assert kinds(calls, "snapshot", "read", "claim", "POST", "commit") == []


def test_no_transport_by_default_and_no_durable_claim_for_offline_prepare():
    factory, prepare, calls, *_ = make_fixture(transport=False)
    service = factory()
    with pytest.raises(CognitionError, match="transport unavailable"):
        service.submit(prepare(service))
    assert kinds(calls, "claim", "POST", "GET", "commit") == []


def test_ambiguous_submit_never_reposts_even_with_a_fresh_attempt_or_service():
    factory, prepare, calls, _, _, _, problems, _ = make_fixture()
    service = factory()
    problems["ambiguous_submit"] = True
    unknown = service.submit(prepare(service))
    assert unknown.status == "dispatch_unknown"
    with pytest.raises(CognitionError):
        service.poll(unknown)
    restarted = factory()
    with pytest.raises(CognitionError, match="not reserved"):
        restarted.submit(prepare(restarted))
    assert kinds(calls, "POST", "GET", "commit") == ["POST"]


def test_permission_lost_after_reservation_never_sends():
    factory, prepare, calls, _, _, _, problems, _ = make_fixture()
    service = factory()
    problems["revoke_after_claim"] = True
    assert service.submit(prepare(service)).status == "dispatch_unknown"
    assert kinds(calls, "claim", "POST", "GET", "commit") == ["claim"]


def test_revoked_evidence_or_invalidated_policy_blocks_poll_and_commit():
    factory, prepare, calls, grant, _, _, _, _ = make_fixture()
    service = factory()
    dispatched = service.submit(prepare(service))
    original = grant[0]
    grant[0] = replace(original, revoked_sources=frozenset({"ref-allowed"}))
    with pytest.raises(CognitionError, match="policy or evidence changed"):
        service.poll(dispatched)
    assert kinds(calls, "GET", "commit") == []
    grant[0] = original
    ready = service.poll(dispatched)
    grant[0] = replace(original, policy_revision=5)
    with pytest.raises(CognitionError, match="policy or evidence changed"):
        service.commit(ready)
    assert kinds(calls, "commit") == []


def test_model_external_intent_rejected_and_cas_conflict_does_not_retry():
    factory, prepare, calls, _, _, _, problems, snapshot = make_fixture()
    service = factory()
    sent = service.submit(prepare(service))
    problems["external_intent"] = True
    repair = service.poll(sent)
    assert repair.status == "in_flight"
    with pytest.raises(CognitionError):
        service.commit(repair)
    assert kinds(calls, "commit") == []
    problems["external_intent"] = False
    valid = service.poll(repair)
    problems["cas"] = True
    with pytest.raises(Conflict, match="revision_conflict"):
        service.commit(valid)
    assert snapshot[0].revision == 0
    assert kinds(calls, "POST", "commit") == ["POST", "POST", "commit"]


def test_concurrent_revision_change_before_submit_does_not_make_a_claim_or_post():
    factory, prepare, calls, _, _, _, _, snapshot = make_fixture()
    service = factory()
    prepared = prepare(service)
    snapshot[0] = replace(snapshot[0], revision=snapshot[0].revision + 1)
    with pytest.raises(CognitionError, match="snapshot changed before dispatch"):
        service.submit(prepared)
    assert kinds(calls, "claim", "POST", "GET", "commit") == []
