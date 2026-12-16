"""One authorized synthetic component chain; no store commits or model calls."""

from dataclasses import replace
from datetime import datetime, timezone
import json
import unittest

from modules.character_engine.ce5_runtime import prepare_turn, project_turn
from modules.character_engine.cognition import CognitionError
from modules.character_engine.memory import Dataset, Memory, Scope, SourceRef


class TurnTests(unittest.TestCase):
    def setUp(self):
        moment = datetime(2030, 1, 1, tzinfo=timezone.utc)
        self.now = int(moment.timestamp())
        self.scope = Scope("lab-instance", "lab-timeline", "lab-principal", "lab-actor")
        self.state = {"traits": {"sociability": {"value": "80", "min": "0", "max": "100",
                                                  "stability": "50", "protected": False}},
                      "values": {}, "preferences": {}, "relationships": {}, "applied_events": []}
        memory = Memory("allowed-memory", self.scope, "episodic", "simulated",
                        (SourceRef("source-a", "v1"),), moment, moment)
        dataset = Dataset(self.scope, (memory,), lambda record: "Synthetic practice session")
        self.prepared = prepare_turn(
            dataset=dataset, scope=self.scope, character_id="synthetic-character", operation_id="turn-a",
            state=self.state, state_revision=0, policy_revision=4, model_id="fixture-model",
            authorized=True, now=moment, deadline=self.now + 120, policy="Synthetic policy",
            text="Discuss practice", revoked_sources=frozenset(), context_limit=64, output_reserve=8,
            safety_reserve=8, count_tokens=lambda payload: len(payload.split()),
            observation_kinds=frozenset(), proposal_targets=frozenset({("trait", "sociability")}),
            intent_targets=frozenset({("suggestion", "synthetic-project")}))
        raw = json.dumps({
            "schema_version": "1.0", "reply": "Practice discussion",
            "observations": [],
            "proposals": [{"target_type": "trait", "target_key": "sociability", "direction": "increase",
                           "intensity": 1, "confidence": 1, "evidence_ids": ["allowed-memory"],
                           "rationale": "One synthetic practice session"}],
            "intents": [{"kind": "suggestion", "target": "synthetic-project", "reason": "Synthetic only"}],
        }).encode()
        self.received = (self.prepared.operation.begin_dispatch(now=self.now)
                         .record_dispatch("fixture-task", now=self.now)
                         .receive_result("fixture-task", raw, now=self.now))
        self.params = dict(scope=self.scope, state=self.state, state_revision=0, policy_revision=4,
                           active_model_id="fixture-model", allowed_evidence=frozenset({"allowed-memory"}),
                           spent={}, authorized=True, now=self.now, event_context={"turn-a": {
                               "evidence_ids": {"allowed-memory"}, "reliability": "1",
                               "personal_significance": "1", "emotional_impact": "1", "novelty": "1",
                               "relevance": "1", "reflection_support": "1", "independent_event_ids": set(),
                           }})

    def test_only_project_authorized_scoped_turn(self):
        output = project_turn(self.prepared, self.received, **self.params)
        self.assertEqual(self.state["traits"]["sociability"]["value"], "80")
        self.assertEqual(output.state["traits"]["sociability"]["value"], "81.2000")
        self.assertEqual(output.spent, {"trait": {"sociability": "1.2000"}})
        self.assertEqual(output.expected_revision, 0)
        self.assertEqual(output.intents[0].target, "synthetic-project")
        self.assertEqual(self.received.state, "result_ready")

    def test_revocation_scope_and_revision_each_block_projection(self):
        for overrides in (
            {"allowed_evidence": frozenset()},
            {"scope": replace(self.scope, timeline_id="unrelated")},
            {"policy_revision": 5},
            {"state_revision": 1},
            {"authorized": False},
            {"event_context": {}},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(CognitionError):
                project_turn(self.prepared, self.received, **(self.params | overrides))


if __name__ == "__main__":
    unittest.main()
