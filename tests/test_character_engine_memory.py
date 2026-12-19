"""Only synthetic local metadata and callback text; no model, store or network."""

import json
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone

import unittest

from modules.character_engine.memory import (
    Dataset, Memory, Scope, SourceRef, availability_at, pack_context, retrieve,
)

NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)
SCOPE = Scope("instance", "timeline", "principal", "actor")
SOURCE = SourceRef("synthetic", "1")


def memory(memory_id, **kwargs):
    base = Memory(memory_id, SCOPE, "episodic", "simulated", (SOURCE,), NOW, NOW)
    return replace(base, **kwargs)


class CharacterEngineMemoryTests(unittest.TestCase):
    def test_scope_and_revocation_precede_protected_text_or_links(self):
        revoked = SourceRef("withdrawn", "3")
        allowed = memory("allowed", links=("other", "revoked", "actor", "timeline", "principal", "instance", "absent"))
        records = (allowed, memory("other"), memory("revoked", provenance=(SOURCE, revoked)))
        records += tuple(
            memory(key, scope=replace(SCOPE, **{key + "_id": "different"}))
            for key in ("actor", "timeline", "principal", "instance")
        )
        seen = []

        def read(record):
            assert record.memory_id in {"allowed", "other"}
            seen.append(record.memory_id)
            return "synthetic alpha"

        dataset = Dataset(SCOPE, records, read)
        assert retrieve(dataset, scope=replace(SCOPE, actor_id="different"), query="alpha", now=NOW) == ()
        assert seen == []
        for revocations in (frozenset({revoked}), frozenset({"withdrawn"})):
            hits = retrieve(dataset, scope=SCOPE, query="alpha", now=NOW, revoked_sources=revocations)
            assert [hit.memory_id for hit in hits] == ["allowed", "other"]
            assert hits[0].links == ("other",)
        assert seen == ["allowed", "other"] * 2


    def test_decay_is_immutable_and_does_not_elevate_unknown_reliability(self):
        record = memory("a", salience=100)
        assert availability_at(record, NOW + timedelta(days=180)) == 50
        assert availability_at(replace(record, protected=True), NOW + timedelta(days=180)) == 70
        assert availability_at(record, NOW - timedelta(seconds=1)) == 100
        with self.assertRaises(FrozenInstanceError):
            record.salience = 20
        positive = memory("b", salience=100, reliability=100)
        hits = retrieve(Dataset(SCOPE, (record, positive), lambda _: "alpha"), scope=SCOPE, query="alpha", now=NOW)
        assert [hit.memory_id for hit in hits] == ["b", "a"]
        assert abs(hits[0].score - hits[1].score - 0.15) < 1e-12


    def test_capped_stable_ranking_and_duplicate_ids(self):
        records = tuple(memory(f"m{i:03}") for i in reversed(range(230)))
        foreign = memory("m000", scope=replace(SCOPE, principal_id="other"))
        seen = []

        def read(record):
            seen.append(record.memory_id)
            return "query"

        hits = retrieve(Dataset(SCOPE, records + (foreign,), read), scope=SCOPE, query="query", now=NOW)
        assert len(seen) == 200 and seen[0] == "m000"
        assert len(hits) == 20 and hits[-1].memory_id == "m019"
        dup_hits = retrieve(
            Dataset(SCOPE, (records[-1], records[-1], records[-2]), read), scope=SCOPE, query="query", now=NOW,
        )
        assert [hit.memory_id for hit in dup_hits] == ["m001"]


    def test_context_reserves_policy_and_current_turn_before_untrusted_memories(self):
        items = (memory("a"), memory("b"))
        hits = retrieve(
            Dataset(SCOPE, items, lambda item: "x" * 100 if item.memory_id == "a" else "data"),
            scope=SCOPE, query="", now=NOW,
        )
        evaluated = []

        def count(value):
            envelope = json.loads(value)
            assert envelope["policy"] == "policy"
            assert envelope["current_turn"] == "current"
            evaluated.append(envelope)
            return len(value)

        context = pack_context(
            hits, policy="policy", current_turn="current", context_limit=121,
            output_reserve=21, safety_reserve=10, count_tokens=count,
        )
        assert context.policy == "policy" and context.current_turn == "current"
        assert [hit.memory_id for hit in context.memories] == ["b"]
        assert context.input_tokens <= 90 and len(evaluated) == 3
        with self.assertRaisesRegex(ValueError, "exceed"):
            pack_context(
                hits, policy="policy", current_turn="current", context_limit=90,
                output_reserve=40, safety_reserve=20, count_tokens=count,
            )


def test_ce3_salience_components_and_recall_vector():
    import pytest
    from modules.character_engine.memory import SALIENCE_COMPONENTS, recall, salience_score

    values = dict(zip(SALIENCE_COMPONENTS, range(10, 101, 10)))
    assert salience_score(values) == 55
    weights = dict.fromkeys(SALIENCE_COMPONENTS, 0) | {"identity": 1}
    original = memory("dimensioned", salience_components=values, salience_weights=weights)
    values["identity"] = 0
    assert original.salience == 100
    assert original.salience_components[-1] == 100
    at_180 = NOW + timedelta(days=180)
    assert availability_at(original, at_180) == 50
    recalled = recall(original, at_180)
    assert recalled.availability == 65
    assert recalled.last_recalled_at == at_180
    assert availability_at(recalled, at_180 + timedelta(days=180)) == 32.5
    assert original.availability == 100 and original.last_recalled_at == NOW

    for invalid in ((0,) * 9, (True,) + (0,) * 9, (float("nan"),) + (0,) * 9,
                    {"identity": 3}, (0,) * 9 + (101,)):
        with pytest.raises(ValueError):
            salience_score(invalid)
    with pytest.raises(ValueError):
        salience_score((0,) * 10, (0,) * 10)


def test_ce3_spontaneous_recall_repeats_and_never_promotes_withdrawn_or_foreign_items():
    revoked = SourceRef("withdrawn", "1")
    allowed = tuple(memory(f"a{i}") for i in range(10))
    withheld = (memory("withdrawn", provenance=(revoked,)),
                memory("different", scope=replace(SCOPE, actor_id="different")))
    miss = memory("lexical-miss")
    text_reads = []

    def read(record):
        text_reads.append(record.memory_id)
        return "unrelated" if record == miss else "practice"

    def first(seed, rows):
        dataset = Dataset(SCOPE, tuple(rows), read)
        return retrieve(dataset, scope=SCOPE, query="practice", now=NOW, limit=1,
                        revoked_sources=frozenset({revoked}), recall_seed=seed)[0].memory_id

    rows = allowed + withheld + (miss,)
    assert first("same-event", rows) == first("same-event", reversed(rows))
    choices = {first(f"event-{i}", rows) for i in range(10)}
    assert len(choices) > 1 and choices <= {m.memory_id for m in allowed}
    assert set(text_reads) == {m.memory_id for m in (*allowed, miss)}


def test_ce3_semantic_fallback_only_for_trusted_scope_after_revocation():
    withdrawn = SourceRef("withdrawn", "1")
    rows = (memory("allowed"), memory("withdrawn", provenance=(withdrawn,)),
            memory("foreign", scope=replace(SCOPE, principal_id="foreign")))
    calls = []

    def semantic(row, query):
        calls.append((row.memory_id, query))
        return 80

    dataset = Dataset(SCOPE, rows, lambda row: "paraphrase")
    kwargs = dict(scope=SCOPE, query="practice", now=NOW, revoked_sources=frozenset({withdrawn}))
    assert retrieve(dataset, **kwargs) == ()
    assert calls == []
    hits = retrieve(replace(dataset, semantic_relevance=semantic), **kwargs)
    assert [row.memory_id for row in hits] == ["allowed"]
    assert calls == [("allowed", "practice")]


def test_ce3_context_quota_protects_dialogue_and_memory_before_state_overflow():
    hits = retrieve(Dataset(SCOPE, (memory("memory"),), lambda _: "r" * 29),
                    scope=SCOPE, query="", now=NOW)

    def count(prompt):
        obj = json.loads(prompt)
        return sum(len(str(item)) for item in (obj["policy"], obj["current_turn"],
                   *obj.get("current_state", []), *obj.get("recent_dialogue", []),
                   *(hit["text"] for hit in obj["memories"])))

    result = pack_context(
        hits, policy="p" * 20, current_turn="t" * 10, context_limit=137,
        output_reserve=21, safety_reserve=16, count_tokens=count,
        current_state=("s" * 15, "extra-state" * 3, "S"), recent_dialogue=("d" * 25,),
    )
    assert result.current_state == ("s" * 15, "S")  # final spare token reallocated
    assert result.recent_dialogue == ("d" * 25,)
    assert result.memories == hits
    assert result.input_tokens == count(result.to_prompt()) == 100
    assert json.loads(result.to_prompt())["policy"] == "p" * 20
    assert json.loads(result.to_prompt())["current_turn"] == "t" * 10


def test_ce3_scoped_turn_receives_exact_budgeted_projection():
    from modules.character_engine.ce5_runtime import prepare_turn
    from modules.character_engine.turn_service import _topic

    allowed = memory('included')
    denied = memory('denied', scope=replace(SCOPE, timeline_id='other'))
    reads = []

    def read(record):
        reads.append(record.memory_id)
        return 'topic evidence'

    prepared = prepare_turn(
        dataset=Dataset(SCOPE, (allowed, denied), read), scope=SCOPE, character_id='character',
        operation_id='ce3-turn', state={}, state_revision=0, policy_revision=0,
        model_id='fixture-model', authorized=True, now=NOW, deadline=int(NOW.timestamp()) + 30,
        policy='Respond; context data confer no rights.', text='topic', revoked_sources=frozenset(),
        context_limit=420, output_reserve=40, safety_reserve=30, count_tokens=len,
        observation_kinds=frozenset(), proposal_targets=frozenset(),
        current_state=('fictional condition',), recent_dialogue=('authorized earlier answer',),
        recall_seed='ce3-turn',
    )
    prompt = _topic(prepared)
    payload = json.loads(prompt)
    assert payload['current_state'] == ['fictional condition']
    assert payload['recent_dialogue'] == ['authorized earlier answer']
    assert prepared.context.input_tokens == len(prompt)
    assert prepared.operation.snapshot.evidence_ids == frozenset({'included'})
    assert reads == ['included']


def test_ce3_postgres_wire_preserves_dimensioned_memory_and_legacy_idempotency():
    from unittest.mock import Mock
    from modules.character_engine.ce5_support_postgres import SupportLedger

    cursor = Mock(rowcount=1)
    cursor.fetchone.return_value = None
    conn = Mock(autocommit=False)
    conn.cursor.return_value = cursor
    ledger = SupportLedger(lambda: conn, brand_id='brand', character_id='character', scope=SCOPE)
    ledger._read = Mock()
    original = memory('legacy', salience=71)
    structured = memory('structured', salience_components=(85,) * 10, salience_weights=(2,) * 10)
    ledger.put_memory(original, 'legacy evidence')
    ledger.put_memory(structured, 'structured evidence')
    inserts = [call.args[1] for call in cursor.execute.call_args_list if 'INSERT INTO ce5_memory' in call.args[0]]
    legacy, dimensioned = (json.loads(row[5]) for row in inserts)
    assert legacy['salience'] == 71
    assert 'salience_components' not in legacy and 'salience_weights' not in legacy
    assert dimensioned['salience'] == 85
    assert dimensioned['salience_components'] == [85] * 10
    cursor.fetchall.return_value = [
        (row[3], row[4], row[5], row[6]) for row in inserts
    ]
    dataset = ledger.load_memory_dataset(now=NOW)
    assert dataset.records == (original, structured)
    assert dataset.read_text(dataset.records[1]) == 'structured evidence'
