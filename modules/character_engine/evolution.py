"""Pure CE5 evolution. Authorization, day-window selection and commits are external."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal as D, ROUND_HALF_UP, localcontext


class EvolutionError(ValueError):
    """Invalid or disallowed evolution input."""


ZERO, ONE, HUNDRED = D(0), D(1), D(100)
QUANTUM = D("0.0001")
PLAIN = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)")
POLICY_VERSION = "ce5-v2"
TURNING_POINT_MULTIPLIER = D(2)
INDIRECT_EFFECT_MULTIPLIER = D(".25")
PREFERENCE_FORMATION_RATE = D(5)
PREFERENCE_STABILITY_RATE = ONE
RULES = {
    "trait": ("traits", D(2), D(2), D(3)),
    "value": ("values", D(3), D(3), D(5)),
    "preference": ("preferences", D(5), D(5), D(10)),
    "relationship": ("relationships", D(8), D(8), D(15)),
}
COLLECTIONS = {rule[0] for rule in RULES.values()}
BASE_RECORD = {"value", "min", "max", "stability", "protected"}
IDENTITY = {"event_id", "target_type", "target_key", "evidence_ids"}
STANDARD = {"direction", "intensity", "confidence"}
PREFERENCE_FIELDS = {"significance", "frequency", "formedness"}


@dataclass(frozen=True)
class _Contribution:
    fingerprint: tuple
    initial: bool
    magnitude: D
    indirect_from: tuple[str, str] | None = None


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value):
        raise EvolutionError("invalid identifier")
    return value


def _number(value):
    if type(value) is int and value.bit_length() <= 425:
        value = str(value)
    if isinstance(value, D):
        if not value.is_finite() or len(value.as_tuple().digits) > 128:
            raise EvolutionError("expected finite decimal")
        if not -128 <= value.as_tuple().exponent <= 128:
            raise EvolutionError("decimal exponent out of range")
        return value
    if not isinstance(value, str) or len(value) > 128 or not PLAIN.fullmatch(value):
        raise EvolutionError("expected finite plain decimal")
    return D(value)


def _range(value, lower, upper):
    value = _number(value)
    if not lower <= value <= upper:
        raise EvolutionError("number out of range")
    return value


def _unit(value):
    return _range(value, ZERO, ONE)


def _round(value):
    rounded = value.quantize(QUANTUM, rounding=ROUND_HALF_UP)
    return rounded if rounded else D("0.0000")


def _text(value):
    return format(_round(value), ".4f")


def _stored(value, lower=ZERO, upper=HUNDRED):
    value = _range(value, lower, upper)
    if value != _round(value):
        raise EvolutionError("state or budget exceeds four-place precision")
    return value


def _clamp(value, lower, upper):
    return max(lower, min(upper, value))


def _event_parameters(event_context, event, evidence):
    if event_context is None:
        return ONE, ONE, ONE, ONE, False, {}
    context = event_context.get(event)
    expected = {"evidence_ids", "reliability", "personal_significance", "emotional_impact",
                "novelty", "relevance", "reflection_support", "independent_event_ids"}
    optional = {"turning_point", "preference_experiences"}
    if not isinstance(context, dict) or not expected <= context.keys() <= expected | optional:
        raise EvolutionError("missing or invalid trusted event context")
    turning_point = context.get("turning_point", False)
    reflection_support = _unit(context["reflection_support"])
    if type(turning_point) is not bool or (turning_point and reflection_support == ZERO):
        raise EvolutionError("turning point requires trusted reflection")
    experiences = context.get("preference_experiences", {})
    if not isinstance(experiences, dict) or len(experiences) > 200:
        raise EvolutionError("invalid trusted preference experiences")
    bound = context["evidence_ids"]
    independent = context["independent_event_ids"]
    if not isinstance(bound, (set, frozenset)) or not evidence <= bound:
        raise EvolutionError("evidence is not bound to the event")
    if not isinstance(independent, (set, frozenset)) or event in independent:
        raise EvolutionError("invalid independent events")
    for item in independent:
        _id(item)
    salience = sum(weight * _unit(context[name]) for name, weight in (
        ("personal_significance", D(".35")), ("emotional_impact", D(".25")),
        ("novelty", D(".20")), ("relevance", D(".20")),
    ))
    recurrence = ONE + D(".1") * min(5, len(independent))
    reflection = D(".5") + D(".5") * reflection_support
    return _unit(context["reliability"]), salience, recurrence, reflection, turning_point, experiences


def _turning_multiplier(kind, record, turning_point):
    if turning_point and not (kind == "value" and record["protected"]):
        return TURNING_POINT_MULTIPLIER
    return ONE


def _indirect_source(proposal, kind, key, record):
    if "indirect_from" not in proposal:
        return None
    source = proposal["indirect_from"]
    if not isinstance(source, (tuple, list)) or len(source) != 2:
        raise EvolutionError("invalid indirect source target")
    source = tuple(map(_id, source))
    if source == (kind, key):
        raise EvolutionError("an indirect effect cannot target its own source")
    if record["protected"] or (kind == "value" and record["tier"] == "F"):
        raise EvolutionError("indirect effect cannot change a protected or fundamental target")
    return source


def reduce_proposals(state, proposals, *, spent, evidence_ids, event_context=None):
    """Return a new state, changes and spent budget without mutating inputs.

    Supply events in trusted journal order. Contributions for one event must
    be in one batch; overlapping evidence cannot contribute twice to a target.
    The caller commits the replay ledger and day budget with the new state.
    """
    if not isinstance(state, dict) or set(state) != COLLECTIONS | {"applied_events"}:
        raise EvolutionError("invalid state fields")
    if not isinstance(proposals, (tuple, list)) or len(proposals) > 200:
        raise EvolutionError("invalid proposal batch")
    if not isinstance(spent, dict) or set(spent) - RULES.keys():
        raise EvolutionError("invalid budget fields")
    if not isinstance(evidence_ids, (set, frozenset)):
        raise EvolutionError("expected authorized evidence set")
    if event_context is not None and not isinstance(event_context, dict):
        raise EvolutionError("invalid trusted event context")

    with localcontext() as ctx:
        ctx.prec = 160
        ctx.rounding = ROUND_HALF_UP
        result, metadata, budget = {}, {}, {}
        for kind, (collection, _, _, daily) in RULES.items():
            bucket = state[collection]
            if not isinstance(bucket, dict):
                raise EvolutionError("invalid state collection")
            result[collection] = {}
            for key, record in bucket.items():
                _id(key)
                expected = BASE_RECORD | ({"tier"} if kind == "value" else set())
                accepted = (expected, expected | PREFERENCE_FIELDS) if kind == "preference" else (expected,)
                if not isinstance(record, dict) or set(record) not in accepted:
                    raise EvolutionError("invalid target fields")
                if kind == "preference":
                    for field in PREFERENCE_FIELDS & record.keys():
                        if record[field] is not None:
                            _stored(record[field])
                if type(record["protected"]) is not bool:
                    raise EvolutionError("invalid protected flag")
                if kind == "value" and record["tier"] not in ("F", "P", "S"):
                    raise EvolutionError("invalid value tier")
                low, high = _stored(record["min"]), _stored(record["max"])
                if low > high:
                    raise EvolutionError("invalid target bounds")
                before = None if record["value"] is None else _stored(record["value"], low, high)
                metadata[kind, key] = (before, low, high, _stored(record["stability"]))
                result[collection][key] = dict(record)
            day = spent.get(kind, {})
            if not isinstance(day, dict) or set(day) - bucket.keys():
                raise EvolutionError("unknown budget target")
            budget[kind] = {
                key: _stored(value, ZERO, daily * _turning_multiplier(kind, bucket[key], True))
                for key, value in day.items()
            }

        consumed = set()
        if not isinstance(state["applied_events"], list):
            raise EvolutionError("invalid replay ledger")
        for receipt in state["applied_events"]:
            if not isinstance(receipt, (tuple, list)) or len(receipt) != 3:
                raise EvolutionError("invalid replay receipt")
            kind, key, event = map(_id, receipt)
            identity = (kind, key, event)
            if (kind, key) not in metadata or identity in consumed:
                raise EvolutionError("invalid replay receipt")
            consumed.add(identity)

        previously_applied = {receipt[2] for receipt in consumed}
        staged = defaultdict(dict)
        turning = {}
        experiences = {}
        ordered_events = {}
        for proposal in proposals:
            if not isinstance(proposal, dict):
                raise EvolutionError("invalid proposal")
            init = "initial_value" in proposal
            fields = IDENTITY | ({"initial_value"} if init else STANDARD)
            accepted_optional = {"rationale"} if init else {"rationale", "indirect_from"}
            if not fields <= proposal.keys() <= fields | accepted_optional:
                raise EvolutionError("invalid proposal fields")
            if "rationale" in proposal and (
                not isinstance(proposal["rationale"], str) or len(proposal["rationale"]) > 2000
            ):
                raise EvolutionError("invalid rationale")
            kind, key, event = (_id(proposal[name]) for name in ("target_type", "target_key", "event_id"))
            if (kind, key) not in metadata:
                raise EvolutionError("unknown target")
            source_ids = proposal["evidence_ids"]
            if not isinstance(source_ids, (list, tuple)) or not 1 <= len(source_ids) <= 64:
                raise EvolutionError("invalid evidence")
            evidence = frozenset(map(_id, source_ids))
            if not evidence <= evidence_ids:
                raise EvolutionError("unauthorized evidence")
            identity = (kind, key, event)
            q, salience, recurrence, reflection, turning_point, preference_experiences = _event_parameters(
                event_context, event, evidence)
            record = result[RULES[kind][0]][key]
            indirect_from = _indirect_source(proposal, kind, key, record)
            turning[identity] = _turning_multiplier(kind, record, turning_point)
            if kind == "preference" and key in preference_experiences:
                experiences[identity] = q, salience, preference_experiences[key]
            _, low, high, stability = metadata[kind, key]
            if init:
                movement = _stored(proposal["initial_value"], low, high)
                fingerprint = (True, movement)
            else:
                direction = proposal["direction"]
                if type(direction) is not int or direction not in (-1, 1):
                    raise EvolutionError("invalid direction")
                intensity, confidence = _unit(proposal["intensity"]), _unit(proposal["confidence"])
                fingerprint = (False, direction, intensity, confidence, indirect_from)
                rate = RULES[kind][1]
                multiplier = ONE
                if kind == "relationship" and key.rsplit(".", 1)[-1] == "trust":
                    multiplier = D("1.5") if direction < 0 else D(".5")
                movement = (D(direction) * rate * intensity * confidence * q * salience
                            * (ONE - stability / HUNDRED * D(".8"))
                            * recurrence * reflection * multiplier * turning[identity]
                            * (INDIRECT_EFFECT_MULTIPLIER if indirect_from is not None else ONE))
            prior = staged[identity]
            if evidence in prior:
                if prior[evidence].fingerprint != fingerprint:
                    raise EvolutionError("conflicting duplicate event")
            elif any(evidence & previous for previous in prior):
                raise EvolutionError("overlapping evidence for a target and event")
            else:
                prior[evidence] = _Contribution(fingerprint, init, movement, indirect_from)
            ordered_events.setdefault(event, len(ordered_events))

        for (_, _, event), entries in staged.items():
            if event in previously_applied:
                continue
            for evidence, item in entries.items():
                if item.indirect_from is None:
                    continue
                direct = staged.get((*item.indirect_from, event), {})
                if not any(candidate.indirect_from is None and not candidate.initial and (evidence & source_ids)
                           for source_ids, candidate in direct.items()):
                    raise EvolutionError("indirect effect requires a same-event direct source with shared evidence")

        changes = []
        for (kind, key, event), entries in sorted(
            staged.items(), key=lambda item: (ordered_events[item[0][2]], item[0][0], item[0][1])
        ):
            identity = (kind, key, event)
            if event in previously_applied:
                continue
            collection, _, cap, daily = RULES[kind]
            record = result[collection][key]
            before = None if record["value"] is None else _number(record["value"])
            _, low, high, _ = metadata[kind, key]
            if kind == "value" and record["tier"] == "F":
                raise EvolutionError("fundamental value requires separate approval")
            ordered = sorted(entries.items(), key=lambda entry: sorted(entry[0]))
            is_init = any(item.initial for _, item in ordered)
            if is_init:
                if before is not None or len(ordered) != 1:
                    raise EvolutionError("initialization requires one event and an unknown target")
                after = ordered[0][1].magnitude
                applied = None
            else:
                if before is None:
                    raise EvolutionError("unknown target requires explicit initialization")
                already = budget[kind].get(key, ZERO)
                factor = turning[identity]
                limit = min(cap * factor, max(ZERO, daily * factor - already))
                total = sum((item.magnitude for _, item in ordered), ZERO)
                movement = _round(_clamp(total, -limit, limit))
                after = _round(_clamp(before + movement, low, high))
                applied = after - before
                if applied:
                    budget[kind][key] = already + abs(applied)
            observed = {}
            if identity in experiences and any(item.indirect_from is None for _, item in ordered):
                q, salience, facts = experiences[identity]
                prior = {field: record.get(field) for field in PREFERENCE_FIELDS | {"stability"}}
                updated = _preference_experience(prior, q, salience, event, facts)
                observed = {field: value for field, value in updated.items() if prior[field] != value}
                if observed and not PREFERENCE_FIELDS <= record.keys():
                    # Preserve unknown ratings in old records; only observed frequency is knowable.
                    record.update({field: None for field in PREFERENCE_FIELDS})
                record.update(observed)
            if applied is None or applied:
                record["value"] = _text(after)
            if applied is None or applied or observed:
                change = {
                    "target_type": kind, "target_key": key,
                    "before": None if before is None else _text(before),
                    "after": _text(after), "applied_delta": None if applied is None else _text(applied),
                    "contributions": [
                        {"event_id": event, "raw_delta": None if item.initial else _text(item.magnitude),
                         **({"indirect_from": list(item.indirect_from)} if item.indirect_from is not None else {})}
                        for _, item in ordered
                    ],
                }
                if observed:
                    change["preference_metadata"] = observed
                changes.append(change)
            consumed.add((kind, key, event))

        result["applied_events"] = [list(entry) for entry in sorted(consumed)]
        return result, changes, {
            kind: {key: _text(value) for key, value in sorted(day.items())}
            for kind, day in budget.items() if day
        }


def value_context_utility(weight, relevance, context_modifier):
    """Project utility after the caller applies hard constraints; do not change weight."""
    with localcontext() as ctx:
        ctx.prec = 160
        relevance = _unit(relevance)
        modifier = _range(context_modifier, -ONE, ONE)
        if weight is None:
            return None
        return _text(_range(weight, ZERO, HUNDRED) / HUNDRED * relevance * (ONE + D(".2") * modifier))


def _preference_experience(record, q, salience, event, facts):
    expected = {"observed_event_ids", "target_count", "consistent_repetitions"}
    if not isinstance(facts, dict) or set(facts) != expected:
        raise EvolutionError("invalid trusted preference experience")
    return update_preference_experience(record, event_id=event, reliability=q, salience=salience, **facts)


def update_preference_experience(record, *, event_id, observed_event_ids, target_count, reliability,
                                 salience, consistent_repetitions=False):
    """Project preference metadata from trusted distinct observations inside the selected window.

    The reducer commits it once per event. Counts and consistency are trusted inputs, not LLM proposals.
    """
    if not isinstance(record, dict) or not PREFERENCE_FIELDS | {"stability"} <= record.keys():
        raise EvolutionError("preference metadata requires explicit initialization")
    event_id = _id(event_id)
    if (type(target_count) is not int or not 1 <= target_count <= 10_000
            or type(consistent_repetitions) is not bool
            or not isinstance(observed_event_ids, (list, tuple, set, frozenset))
            or len(observed_event_ids) > 10_000):
        raise EvolutionError("invalid preference window or repetition evidence")
    distinct = frozenset(map(_id, observed_event_ids))
    with localcontext() as ctx:
        ctx.prec = 160
        q, s = _unit(reliability), _unit(salience)
        stability = _stored(record["stability"])
        formedness = None if record["formedness"] is None else _stored(record["formedness"])
        if record["frequency"] is not None:
            _stored(record["frequency"])
        if record["significance"] is not None:
            _stored(record["significance"])
        # No independent evidence for this event: do not infer a preference change from a proposal.
        if event_id not in distinct or q == ZERO:
            return {field: record[field] for field in ("frequency", "formedness", "stability")}
        return {
            "frequency": _text(HUNDRED * min(ONE, D(len(distinct)) / D(target_count))),
            "formedness": (None if formedness is None else
                           _text(_clamp(formedness + PREFERENCE_FORMATION_RATE * q * s, ZERO, HUNDRED))),
            "stability": _text(_clamp(stability + (PREFERENCE_STABILITY_RATE if
                               consistent_repetitions and len(distinct) >= 2 and s > ZERO else ZERO), ZERO, HUNDRED)),
        }


def effective_trait(current, context_offset):
    """Context projection only; it does not persist a trait update."""
    with localcontext() as ctx:
        ctx.prec = 160
        offset = _range(context_offset, D(-15), D(15))
        return _text(_clamp(_range(current, ZERO, HUNDRED) + offset, ZERO, HUNDRED))


def decay_emotion(current, baseline, hours, half_life):
    """Decay one independent emotion toward its baseline."""
    with localcontext() as ctx:
        ctx.prec = 50
        ctx.rounding = ROUND_HALF_UP
        current = _range(current, ZERO, HUNDRED)
        baseline = _range(baseline, ZERO, HUNDRED)
        hours = _range(hours, ZERO, D("1000000000"))
        half_life = _range(half_life, QUANTUM, D("1000000000"))
        ratio = hours / half_life
        factor = ZERO if ratio >= 32 else D(2) ** -ratio
        return _text(baseline + (current - baseline) * factor)


def goal_score(importance, urgency, need, value_alignment, feasibility):
    """Priority projection only; dependency and permission gates are external."""
    with localcontext() as ctx:
        ctx.prec = 160
        weighted = sum(_unit(value) * weight for value, weight in zip(
            (importance, urgency, need, value_alignment, feasibility),
            map(D, (".30", ".25", ".20", ".15", ".10")),
        ))
        return _text(HUNDRED * weighted)
