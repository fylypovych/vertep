"""CE2 v0.1 control vectors, without provider calls or a real character package."""

from copy import deepcopy

import pytest

from modules.character_engine.evolution import (
    EvolutionError,
    reduce_proposals,
    update_preference_experience,
    value_context_utility,
)


def record(value="50.0000", *, stability="0.0000", lower="0.0000", upper="100.0000", protected=False):
    return {"value": value, "min": lower, "max": upper, "stability": stability, "protected": protected}


def initial():
    return {
        "traits": {"anchor": record(), "recipient": record()},
        "values": {"integrity": {**record("95", protected=True), "tier": "F"},
                   "loyalty": {**record(protected=True), "tier": "P"}},
        "preferences": {"coffee": {**record(), "frequency": "0", "significance": "60", "formedness": "20"}},
        "relationships": {"peer.trust": record()},
        "applied_events": [],
    }


def proposal(event="lesson", kind="trait", key="anchor", *, direction=1, evidence=("source",), **kwargs):
    return {"event_id": event, "target_type": kind, "target_key": key, "direction": direction,
            "intensity": "1", "confidence": "1", "evidence_ids": evidence, **kwargs}


def context(*, turning=False, reflection="1", sources=("source",), **kwargs):
    return {"evidence_ids": frozenset(sources), "reliability": "1", "personal_significance": "1",
            "emotional_impact": "1", "novelty": "1", "relevance": "1",
            "reflection_support": reflection, "independent_event_ids": frozenset(),
            "turning_point": turning, **kwargs}


def reduce(state, proposals, spent=None, *, trusted=None, evidence=("source",)):
    return reduce_proposals(state, proposals, spent=spent or {}, event_context=trusted,
                            evidence_ids=frozenset(evidence))


def test_turning_point_doubles_direct_cap_and_daily_budget_but_not_regular_budget():
    state = initial()
    changed, _, spent = reduce(state, [proposal()], trusted={"lesson": context(turning=True)})
    assert changed["traits"]["anchor"]["value"] == "54.0000"
    assert spent["trait"]["anchor"] == "4.0000"
    stopped, _, spent = reduce(changed, [proposal("normal")], spent=spent)
    assert stopped["traits"]["anchor"]["value"] == "54.0000"
    changed, _, spent = reduce(stopped, [proposal("second")], spent=spent,
                                trusted={"second": context(turning=True)})
    assert changed["traits"]["anchor"]["value"] == "56.0000"
    assert spent["trait"]["anchor"] == "6.0000"
    assert state == initial()


def test_turning_point_is_a_trusted_reflection_decision_and_protects_value_limits():
    state = initial()
    with pytest.raises(EvolutionError, match="turning point requires trusted reflection"):
        reduce(state, [proposal()], trusted={"lesson": context(turning=True, reflection="0")})
    with pytest.raises(EvolutionError, match="invalid proposal fields"):
        reduce(state, [proposal(turning_point=True)])
    changed, _, spent = reduce(state, [proposal(kind="value", key="loyalty")],
                                trusted={"lesson": context(turning=True)})
    assert changed["values"]["loyalty"]["value"] == "53.0000"
    assert spent["value"]["loyalty"] == "3.0000"
    with pytest.raises(EvolutionError, match="fundamental value"):
        reduce(state, [proposal(kind="value", key="integrity", direction=-1)],
               trusted={"lesson": context(turning=True)})
    state["traits"]["anchor"] = record("98", lower="95", protected=True)
    bounded, _, _ = reduce(state, [proposal(direction=-1)], trusted={"lesson": context(turning=True)})
    assert bounded["traits"]["anchor"]["value"] == "95.0000"


def test_indirect_effects_quarter_the_own_delta_from_one_frozen_event():
    state = initial()
    draft = [
        proposal(),
        proposal(key="recipient", indirect_from=("trait", "anchor")),
        proposal(kind="relationship", key="peer.trust", direction=-1, indirect_from=("trait", "anchor")),
    ]
    changed, changes, spent = reduce(state, draft)
    assert changed["traits"]["anchor"]["value"] == "52.0000"
    assert changed["traits"]["recipient"]["value"] == "50.5000"
    assert changed["relationships"]["peer.trust"]["value"] == "47.0000"
    assert changes[-1]["contributions"][0]["indirect_from"] == ["trait", "anchor"]
    assert reduce(state, list(reversed(draft))) == (changed, changes, spent)


def test_indirect_graph_rejects_cascade_orphan_protection_and_cross_scope_evidence():
    state = initial()
    first = proposal()
    derived = proposal(key="recipient", indirect_from=("trait", "anchor"))
    cascade = proposal(kind="relationship", key="peer.trust", indirect_from=("trait", "recipient"))
    for proposals in ([derived], [first, derived, cascade]):
        with pytest.raises(EvolutionError, match="requires a same-event direct source"):
            reduce(state, proposals)
    with pytest.raises(EvolutionError, match="its own source"):
        reduce(state, [proposal(indirect_from=("trait", "anchor"))])
    with pytest.raises(EvolutionError, match="protected or fundamental"):
        reduce(state, [first, proposal(kind="value", key="loyalty", indirect_from=("trait", "anchor"))])
    with pytest.raises(EvolutionError, match="unauthorized evidence"):
        reduce(state, [first, {**derived, "evidence_ids": ("other-character",)}])
    with pytest.raises(EvolutionError, match="shared evidence"):
        reduce(state, [first, {**derived, "evidence_ids": ("other-character",)}],
               evidence=("source", "other-character"))
    assert state == initial()


def test_aggregate_cap_is_applied_once_and_event_replays_cannot_add_a_target():
    state = initial()
    drafts = [proposal(evidence=("a",)), proposal(evidence=("b",)),
              proposal(key="recipient", indirect_from=("trait", "anchor"), evidence=("a",)),
              proposal(key="recipient", indirect_from=("trait", "anchor"), evidence=("b",))]
    changed, changes, spent = reduce(state, drafts, evidence=("a", "b"))
    assert spent["trait"] == {"anchor": "2.0000", "recipient": "1.0000"}
    assert len(changes[0]["contributions"]) == 2
    new_target = proposal(kind="preference", key="coffee", evidence=("b",))
    assert reduce(changed, [*drafts, new_target], spent=spent, evidence=("a", "b")) == (changed, [], spent)


@pytest.mark.parametrize(("modifier", "expected"), [("-1", "0.3200"), ("0", "0.4000"), ("1", "0.4800")])
def test_value_context_utility_does_not_change_fundamental_weight(modifier, expected):
    assert value_context_utility("80", ".5", modifier) == expected
    assert value_context_utility(None, ".5", modifier) is None
    with pytest.raises(EvolutionError, match="out of range"):
        value_context_utility("80", "1.1", modifier)


def test_preferences_count_distinct_experience_separately_and_replay_once():
    state = initial()
    preference = state["preferences"]["coffee"]
    experience = {"observed_event_ids": ["older", "lesson", "lesson"], "target_count": 4,
                  "consistent_repetitions": True}
    observed = update_preference_experience(preference, event_id="lesson", reliability=".5",
                                            salience=".8", **experience)
    assert observed == {"frequency": "50.0000", "formedness": "22.0000", "stability": "1.0000"}
    assert preference["value"] == "50.0000" and preference["significance"] == "60"
    model_candidate = proposal(kind="preference", key="coffee")
    model_candidate["intensity"] = "0"  # Receipt of independent experience is not affinity.
    ctx = context(preference_experiences={"coffee": experience})
    changed, changes, spent = reduce(state, [model_candidate], trusted={"lesson": ctx})
    assert changed["preferences"]["coffee"] == {
        **preference, "frequency": "50.0000", "formedness": "25.0000", "stability": "1.0000"}
    assert changes[0]["applied_delta"] == "0.0000" and spent == {}
    assert reduce(changed, [model_candidate], trusted={"lesson": ctx}) == (changed, [], {})


def test_preference_has_no_unfounded_defaults_and_ignores_uncorroborated_stability():
    state = initial()
    state["preferences"]["coffee"] = record()
    event = proposal(kind="preference", key="coffee")
    experience = {"observed_event_ids": ["lesson", "lesson"], "target_count": 1,
                  "consistent_repetitions": True}
    changed, _, _ = reduce(state, [event], trusted={"lesson": context(preference_experiences={"coffee": experience})})
    preference = changed["preferences"]["coffee"]
    assert preference["frequency"] == "100.0000"
    assert preference["significance"] is None and preference["formedness"] is None
    assert preference["stability"] == "0.0000"
    state["preferences"]["coffee"] = record(None)
    with pytest.raises(EvolutionError, match="explicit initialization"):
        reduce(state, [event])


def test_authorized_private_text_json_projects_both_direct_and_indirect_effects():
    import json
    from datetime import datetime, timezone

    from modules.character_engine.ce5_runtime import prepare_turn, project_turn
    from modules.character_engine.memory import Dataset, Memory, Scope, SourceRef

    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    ts = int(now.timestamp())
    scope = Scope("seed-instance", "seed-timeline", "seed-principal", "seed-actor")
    state = initial()
    data = Memory("source", scope, "episodic", "simulated", (SourceRef("practice", "v1"),), now, now)
    prepared = prepare_turn(
        dataset=Dataset(scope, (data,), lambda _: "Fictional practice evidence"), scope=scope,
        character_id="seed-character", operation_id="lesson", state=state, state_revision=0,
        policy_revision=4, model_id="fixture-model", authorized=True, now=now, deadline=ts + 120,
        policy="Synthetic policy", text="Discuss practice", revoked_sources=frozenset(), context_limit=64,
        output_reserve=8, safety_reserve=8, count_tokens=lambda payload: len(payload.split()),
        observation_kinds=frozenset(),
        proposal_targets=frozenset({("trait", "anchor"), ("trait", "recipient")}),
    )
    direct = {"target_type": "trait", "target_key": "anchor", "direction": "increase",
              "intensity": 1, "confidence": 1, "evidence_ids": ["source"], "rationale": "One fictional practice"}
    indirect = {**direct, "target_key": "recipient", "indirect_from": ["trait", "anchor"]}
    wire = json.dumps({"schema_version": "1.0", "reply": "Practice discussion", "observations": [],
                       "proposals": [direct, indirect], "intents": []}).encode()
    received = (prepared.operation.begin_dispatch(now=ts).record_dispatch("fixture-task", now=ts)
                .receive_result("fixture-task", wire, now=ts))
    projected = project_turn(
        prepared, received, scope=scope, state=state, state_revision=0, policy_revision=4,
        active_model_id="fixture-model", allowed_evidence=frozenset({"source"}), spent={},
        event_context={"lesson": context(turning=True)}, authorized=True, now=ts,
    )
    assert projected.state["traits"]["anchor"]["value"] == "54.0000"
    assert projected.state["traits"]["recipient"]["value"] == "51.0000"
    assert projected.state["applied_events"] == [["trait", "anchor", "lesson"], ["trait", "recipient", "lesson"]]
    assert projected.reply == "Practice discussion"
    assert state == initial()
