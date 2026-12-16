"""CE5 deterministic synthetic component acceptance without a model, DB, or sockets."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import unittest

from modules.character_engine.cognition import CognitionRun, Snapshot
from modules.character_engine.memory import Dataset, Memory, Scope, SourceRef, pack_context, retrieve
from modules.character_engine.simulation import (
    SimulationCheckpoint,
    SimulationPolicy,
    SimulationScope,
    plan_aging_toggle,
    plan_catch_up,
)

START = datetime(2030, 1, 1, tzinfo=timezone.utc)


def trait(value="80.0000", stability="50.0000", protected=False, lower="0.0000", upper="100.0000"):
    return {"value": value, "min": lower, "max": upper,
            "stability": stability, "protected": protected}


def initial_state():
    return {
        "traits": {"sociability": trait()},
        "values": {},
        "preferences": {},
        "relationships": {},
        "applied_events": [],
    }


def proposal(event_id, direction, *, evidence_id="evidence-a"):
    return {"event_id": event_id, "target_type": "trait", "target_key": "sociability",
            "direction": direction, "intensity": "1", "confidence": "1",
            "evidence_ids": [evidence_id]}


class EvolutionAcceptance(unittest.TestCase):
    def test_baseline_vector_and_replay_do_not_double_apply(self):
        from modules.character_engine.evolution import reduce_proposals

        state = initial_state()
        evidence_ids = {"evidence-a"}
        event = proposal("turn-a", 1)
        updated, _, spent = reduce_proposals(state, [event], spent={}, evidence_ids=evidence_ids)
        self.assertEqual(updated["traits"]["sociability"]["value"], "81.2000")
        self.assertEqual(state["traits"]["sociability"]["value"], "80.0000")
        replay, changes, replay_spent = reduce_proposals(
            updated, [event], spent=spent, evidence_ids=evidence_ids,
        )
        self.assertEqual((replay, changes, replay_spent), (updated, [], spent))

    def test_protected_trait_moves_only_within_bounds_while_fundamental_value_is_fixed(self):
        from modules.character_engine.evolution import EvolutionError, reduce_proposals

        state = initial_state()
        state["traits"]["sociability"] = trait("96.0000", "0.0000", True, "95.0000")
        state["values"]["integrity"] = {**trait("95.0000", "0.0000", True), "tier": "F"}
        direction = proposal("protect-turn", -1)
        fundamental = dict(direction, target_type="value", target_key="integrity")
        spent = {}
        with self.assertRaisesRegex(EvolutionError, "fundamental value"):
            reduce_proposals(state, [direction, fundamental], spent=spent, evidence_ids={"evidence-a"})
        self.assertEqual(state["traits"]["sociability"]["value"], "96.0000")
        self.assertEqual(state["values"]["integrity"]["value"], "95.0000")
        self.assertEqual(spent, {})
        changed, _, _ = reduce_proposals(
            state, [direction], spent=spent, evidence_ids={"evidence-a"},
        )
        self.assertEqual(changed["traits"]["sociability"], trait("95.0000", "0.0000", True, "95.0000"))
        self.assertEqual(changed["values"]["integrity"], state["values"]["integrity"])

    def test_opposite_events_do_not_refund_absolute_daily_spend(self):
        from modules.character_engine.evolution import reduce_proposals

        state = initial_state()
        state["traits"]["sociability"]["stability"] = "0.0000"
        spent = {}
        for index, (direction, expected) in enumerate(((1, "82.0000"), (-1, "81.0000"),
                                                        (1, "81.0000")), start=1):
            evidence_id = f"synthetic-evidence-{index}"
            state, _, spent = reduce_proposals(
                state, [proposal(f"synthetic-turn-{index}", direction, evidence_id=evidence_id)],
                spent=spent, evidence_ids={evidence_id},
            )
            self.assertEqual(state["traits"]["sociability"]["value"], expected)


class SimulationAcceptance(unittest.TestCase):
    def test_catch_up_and_toggle_only_age_during_enabled_intervals(self):
        scope = SimulationScope("synthetic-brand", "synthetic-character", "synthetic-timeline")
        policy = SimulationPolicy("synthetic-v1")
        initial = SimulationCheckpoint(START)
        after_off = plan_aging_toggle(scope, initial, START + timedelta(days=10), True, policy)
        after_on = plan_aging_toggle(scope, after_off.after, START + timedelta(days=12), False, policy)
        after_second_off = plan_aging_toggle(scope, after_on.after, START + timedelta(days=15), True, policy)
        final = plan_catch_up(scope, after_second_off.after, START + timedelta(days=16), policy)
        self.assertEqual(final.after.cursor, START + timedelta(days=16))
        self.assertEqual(final.after.age_elapsed_days, Decimal("3"))
        self.assertEqual(
            final, plan_catch_up(scope, after_second_off.after, START + timedelta(days=16), policy),
        )
        rollback = plan_catch_up(scope, final.after, START, policy)
        self.assertTrue(rollback.clock_rollback)
        self.assertEqual(rollback.after, final.after)
        self.assertFalse(rollback.drafts)


def context_fixture():
    scope = Scope("lab-instance", "lab-timeline", "lab-principal", "lab-actor")
    allowed_source = SourceRef("synthetic-source-a", "v1")
    revoked_source = SourceRef("synthetic-source-b", "v1")
    allowed = Memory("allowed-memory", scope, "episodic", "simulated", (allowed_source,), START, START)
    revoked = Memory("revoked-memory", scope, "episodic", "simulated", (revoked_source,), START, START)
    reads = []

    def read(record):
        reads.append(record.memory_id)
        return "Synthetic practice session"

    result = retrieve(Dataset(scope, (allowed, revoked), read),
                      scope=scope, query="practice", now=START, revoked_sources=frozenset({revoked_source}))
    context = pack_context(
        result, policy="Synthetic policy", current_turn="Discuss practice",
        context_limit=64, output_reserve=8, safety_reserve=8,
        count_tokens=lambda text: len(text.split()),
    )
    return result, reads, context


class MemoryAcceptance(unittest.TestCase):
    def test_revoked_synthetic_memory_is_not_read_or_packed(self):
        hits, reads, context = context_fixture()
        self.assertEqual([hit.memory_id for hit in hits], ["allowed-memory"])
        self.assertEqual(reads, ["allowed-memory"])
        self.assertEqual(context.policy, "Synthetic policy")
        self.assertEqual(context.current_turn, "Discuss practice")
        self.assertLessEqual(context.input_tokens, 48)


def candidate(snapshot, selected_evidence):
    output = json.dumps({
        "schema_version": "1.0", "reply": "Synthetic practice recorded.",
        "observations": [], "intents": [],
        "proposals": [{
            "target_type": "trait", "target_key": "sociability", "direction": "increase",
            "intensity": 1, "confidence": 1, "evidence_ids": [selected_evidence],
            "rationale": "One synthetic practice event.",
        }],
    }).encode()
    prepared = CognitionRun.prepare("synthetic-turn-1", snapshot, authorized=True, now=1000, deadline=1040)
    dispatching = prepared.begin_dispatch(now=1001)
    pending = dispatching.record_dispatch("synthetic-task-1", now=1002)
    return pending.receive_result("synthetic-task-1", output, now=1003)


class SyntheticTurnAcceptance(unittest.TestCase):
    def snapshot(self):
        _, _, context = context_fixture()
        return Snapshot(
            "lab-character", "lab-actor", "lab-scope", 0, 0, "offline-synthetic-model",
            frozenset(hit.memory_id for hit in context.memories), frozenset(),
            frozenset({("trait", "sociability")}), frozenset(),
        )

    def test_scoped_context_to_validated_model_proposal_to_revision(self):
        from modules.character_engine.evolution import reduce_proposals

        snapshot = self.snapshot()
        self.assertEqual(snapshot.evidence_ids, {"allowed-memory"})
        run = candidate(snapshot, "allowed-memory").commit(snapshot, authorized=True, now=1004)
        self.assertEqual(run.state, "committed")
        self.assertEqual(run.result.intents, ())
        [typed] = run.result.proposals
        event = {
            "event_id": run.operation_id, "target_type": typed.target_type, "target_key": typed.target_key,
            "direction": {"increase": 1, "decrease": -1}[typed.direction],
            "intensity": str(typed.intensity), "confidence": str(typed.confidence),
            "evidence_ids": list(typed.evidence_ids),
        }
        changed, _, _ = reduce_proposals(
            initial_state(), [event], spent={}, evidence_ids=snapshot.evidence_ids,
        )
        self.assertEqual(changed["traits"]["sociability"]["value"], "81.2000")

    def test_revoked_evidence_or_stale_snapshot_yields_no_committable_result(self):
        snapshot = self.snapshot()
        invalid = candidate(snapshot, "revoked-memory")
        self.assertEqual((invalid.state, invalid.result), ("failed", None))
        stale = candidate(snapshot, "allowed-memory").commit(
            replace(snapshot, state_revision=1), authorized=True, now=1004,
        )
        self.assertEqual((stale.state, stale.result), ("failed", None))
