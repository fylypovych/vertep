"""Synthetic CE5 cognition contract fixtures; no model, database or network."""

import json
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal

import pytest

from modules.character_engine.cognition import (
    MAX_OUTPUT_BYTES,
    CognitionError,
    CognitionRun,
    Snapshot,
    decode_output,
)


def snapshot(**changes):
    base = Snapshot("ce:lab", "operator:lab", "scope:lab", 3, 5, "fixture-model",
                    frozenset({"dialogue:1", "memory:2"}), frozenset({"claim"}),
                    frozenset({("trait", "trust")}), frozenset({("review", "local:queue")}))
    return replace(base, **changes)


def data():
    return {
        "schema_version": "1.0", "reply": "Мені треба подумати.",
        "observations": [{"kind": "claim", "content": "У діалозі це стверджувалось.",
                          "evidence_ids": ["dialogue:1"], "confidence": 0.5}],
        "proposals": [{"target_type": "trait", "target_key": "trust", "direction": "increase",
                       "intensity": 0.25, "confidence": 1, "evidence_ids": ["memory:2"],
                       "rationale": "Synthetic evidence."}],
        "intents": [{"kind": "review", "target": "local:queue", "reason": "Synthetic intent only."}],
    }


def raw():
    return json.dumps(data(), ensure_ascii=False).encode()


def prepared():
    return CognitionRun.prepare("run:1", snapshot(), authorized=True, now=10, deadline=25)


def in_flight():
    return prepared().begin_dispatch(now=11).record_dispatch("task:1", now=12)


def ready():
    return in_flight().receive_result("task:1", raw(), now=13)


def test_lifecycle_via_synthetic_provider_and_immutable_result():
    calls = []

    def fixture_submit(run):
        assert run.state == "dispatch_pending"
        calls.append((run.operation_id, run.snapshot.model_id))
        return "task:1"

    run0 = prepared()
    run1 = run0.begin_dispatch(now=11)
    run2 = run1.record_dispatch(fixture_submit(run1), now=12)
    run3 = run2.receive_result("task:1", raw(), now=13)
    run4 = run3.commit(snapshot(), authorized=True, now=14)
    assert [r.state for r in (run0, run1, run2, run3, run4)] == [
        "prepared", "dispatch_pending", "in_flight", "result_ready", "committed",
    ]
    assert calls == [("run:1", "fixture-model")]
    assert run0.result is None
    assert run4.result.proposals[0].intensity == Decimal("0.25")
    assert run4.result.intents[0].target == "local:queue"
    with pytest.raises(FrozenInstanceError):
        run4.result.proposals[0].target_key = "another"
    with pytest.raises(CognitionError):
        run4.commit(snapshot(), authorized=True, now=15)


def test_unknown_dispatch_cannot_retry_or_guess_task_id():
    pending = prepared().begin_dispatch(now=11)
    with pytest.raises(CognitionError):
        pending.begin_dispatch(now=12)
    unknown = pending.record_dispatch(None, now=12)
    assert unknown.state == "dispatch_unknown"
    assert unknown.task_ref is None
    for op in (lambda: unknown.begin_dispatch(now=13),
               lambda: unknown.record_dispatch("task:1", now=13),
               lambda: unknown.receive_result("task:1", raw(), now=13)):
        with pytest.raises(CognitionError):
            op()
    assert unknown.cancel(now=13).state == "cancelled"
    assert unknown.expire(now=25).state == "timed_out"


def test_rejects_mismatched_cancels_and_late_results():
    run = in_flight()
    with pytest.raises(CognitionError):
        run.receive_result("task:2", raw(), now=13)
    with pytest.raises(CognitionError):
        run.receive_result("task:1", raw(), now=11)
    assert run.expire(now=24) is run
    expired = run.receive_result("task:1", raw(), now=25)
    assert (expired.state, expired.result) == ("timed_out", None)
    cancelled = ready().cancel(now=14)
    assert (cancelled.state, cancelled.result) == ("cancelled", None)
    with pytest.raises(CognitionError):
        cancelled.receive_result("task:1", raw(), now=15)
    with pytest.raises(CognitionError):
        cancelled.commit(snapshot(), authorized=True, now=15)


@pytest.mark.parametrize("changes", [
    {"policy_revision": 6}, {"state_revision": 4}, {"scope_id": "scope:other"},
    {"character_id": "ce:other"}, {"actor_id": "operator:other"},
    {"evidence_ids": frozenset({"dialogue:1"})}, {"model_id": "another-model"},
])
def test_commit_requires_current_snapshot(changes):
    failed = ready().commit(snapshot(**changes), authorized=True, now=14)
    assert (failed.state, failed.result, failed.failure) == (
        "failed", None, "snapshot_or_policy_changed",
    )


def test_authorization_and_deadline_at_commit():
    assert ready().commit(snapshot(), authorized=False, now=14).result is None
    assert ready().commit(snapshot(), authorized=True, now=25).state == "timed_out"
    assert prepared().begin_dispatch(now=25).state == "timed_out"
    with pytest.raises(CognitionError):
        CognitionRun.prepare("run:1", snapshot(), authorized=1, now=10, deadline=11)
    with pytest.raises(CognitionError):
        CognitionRun.prepare("run:1", snapshot(), authorized=True, now=True, deadline=11)
    with pytest.raises(CognitionError):
        CognitionRun.prepare("run:1", snapshot(), authorized=True, now=10, deadline=911)


@pytest.mark.parametrize("payload", [
    b"{" * MAX_OUTPUT_BYTES + b"}", b"\xff", b"{} {}",
    raw().replace(b'"schema_version":', b'"schema_version":"1.0","schema_version":'),
    raw().replace(b'"confidence": 0.5', b'"confidence": NaN'),
    raw().replace(b'"confidence": 0.5', b'"confidence": true'),
    raw().replace(b'"confidence": 0.5', b'"confidence": "0.5"'),
    raw().replace(b'"confidence": 0.5', b'"confidence": 1e-1'),
    raw().replace(b'"confidence": 0.5', b'"confidence": -0.5'),
    raw().replace(b'"confidence": 0.5', b'"confidence": 1.5'),
    raw().replace(b'"confidence": 0.5', b'"confidence": 0.5000001'),
    raw().replace(b'"dialogue:1"', b'"scope:other"'),
    raw().replace(b'"dialogue:1"', b'"dialogue:1","dialogue:1"'),
    raw().replace(b'"trait"', b'"tool"'),
    raw().replace(b'"review"', b'"send"'),
    raw().replace(b'"review"', b'"review","command":"run"'),
    b'{"a":' + b"[" * 1500 + b"[]" + b"]" * 1500 + b"}",
])
def test_decode_refuses_invalid_or_unscoped_model_output(payload):
    with pytest.raises(CognitionError):
        decode_output(payload, snapshot())
    failed = in_flight().receive_result("task:1", payload, now=13)
    assert (failed.state, failed.result, failed.failure) == ("failed", None, "invalid_output")
    with pytest.raises(CognitionError):
        failed.receive_result("task:1", raw(), now=14)


def test_array_length_and_duplicate_targets():
    payload = data()
    payload["observations"] *= 13
    with pytest.raises(CognitionError):
        decode_output(json.dumps(payload).encode(), snapshot())
    payload = data()
    payload["intents"] *= 2
    with pytest.raises(CognitionError):
        decode_output(json.dumps(payload).encode(), snapshot())
    payload = data()
    payload["proposals"] *= 2
    with pytest.raises(CognitionError):
        decode_output(json.dumps(payload).encode(), snapshot())
