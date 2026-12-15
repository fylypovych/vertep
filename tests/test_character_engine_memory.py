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
