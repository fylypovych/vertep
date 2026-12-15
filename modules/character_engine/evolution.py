"""Pure CE5 evolution. Authorization, day-window selection and commits are external."""

from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal as D, ROUND_HALF_UP, localcontext


class EvolutionError(ValueError):
    """Invalid or disallowed evolution input."""


ZERO, ONE, HUNDRED = D(0), D(1), D(100)
QUANTUM = D("0.0001")
PLAIN = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)")
POLICY_VERSION = "ce5-v1"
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
        return ONE, ONE, ONE, ONE
    context = event_context.get(event)
    expected = {"evidence_ids", "reliability", "personal_significance", "emotional_impact",
                "novelty", "relevance", "reflection_support", "independent_event_ids"}
    if not isinstance(context, dict) or set(context) != expected:
        raise EvolutionError("missing or invalid trusted event context")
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
    reflection = D(".5") + D(".5") * _unit(context["reflection_support"])
    return _unit(context["reliability"]), salience, recurrence, reflection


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
                if not isinstance(record, dict) or set(record) != expected:
                    raise EvolutionError("invalid target fields")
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
            budget[kind] = {key: _stored(value, ZERO, daily) for key, value in day.items()}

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

        staged = defaultdict(dict)
        ordered_events = {}
        for proposal in proposals:
            if not isinstance(proposal, dict):
                raise EvolutionError("invalid proposal")
            init = "initial_value" in proposal
            fields = IDENTITY | ({"initial_value"} if init else STANDARD)
            if set(proposal) not in (fields, fields | {"rationale"}):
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
            q, salience, recurrence, reflection = _event_parameters(event_context, event, evidence)
            _, low, high, stability = metadata[kind, key]
            if init:
                movement = _stored(proposal["initial_value"], low, high)
                fingerprint = (True, movement)
            else:
                direction = proposal["direction"]
                if type(direction) is not int or direction not in (-1, 1):
                    raise EvolutionError("invalid direction")
                intensity, confidence = _unit(proposal["intensity"]), _unit(proposal["confidence"])
                fingerprint = (False, direction, intensity, confidence)
                rate = RULES[kind][1]
                multiplier = ONE
                if kind == "relationship" and key.rsplit(".", 1)[-1] == "trust":
                    multiplier = D("1.5") if direction < 0 else D(".5")
                movement = (D(direction) * rate * intensity * confidence * q * salience
                            * (ONE - stability / HUNDRED * D(".8"))
                            * recurrence * reflection * multiplier)
            prior = staged[identity]
            if evidence in prior:
                if prior[evidence][0] != fingerprint:
                    raise EvolutionError("conflicting duplicate event")
            elif any(evidence & previous for previous in prior):
                raise EvolutionError("overlapping evidence for a target and event")
            else:
                prior[evidence] = fingerprint, init, movement
            ordered_events.setdefault(event, len(ordered_events))

        changes = []
        for (kind, key, event), entries in sorted(
            staged.items(), key=lambda item: (ordered_events[item[0][2]], item[0][0], item[0][1])
        ):
            if (kind, key, event) in consumed:
                continue
            collection, _, cap, daily = RULES[kind]
            record = result[collection][key]
            before = None if record["value"] is None else _number(record["value"])
            _, low, high, _ = metadata[kind, key]
            if kind == "value" and record["tier"] == "F":
                raise EvolutionError("fundamental value requires separate approval")
            ordered = sorted(entries.items(), key=lambda entry: sorted(entry[0]))
            is_init = any(init for _, (_, init, _) in ordered)
            if is_init:
                if before is not None or len(ordered) != 1:
                    raise EvolutionError("initialization requires one event and an unknown target")
                after = ordered[0][1][2]
                applied = None
            else:
                if before is None:
                    raise EvolutionError("unknown target requires explicit initialization")
                already = budget[kind].get(key, ZERO)
                limit = min(cap, daily - already)
                total = sum((amount for _, (_, _, amount) in ordered), ZERO)
                movement = _round(_clamp(total, -limit, limit))
                after = _round(_clamp(before + movement, low, high))
                applied = after - before
                if applied:
                    budget[kind][key] = already + abs(applied)
            if applied is None or applied:
                record["value"] = _text(after)
                changes.append({
                    "target_type": kind, "target_key": key,
                    "before": None if before is None else _text(before),
                    "after": _text(after), "applied_delta": None if applied is None else _text(applied),
                    "contributions": [
                        {"event_id": event, "raw_delta": None if init else _text(amount)}
                        for _, (_, init, amount) in ordered
                    ],
                })
            consumed.add((kind, key, event))

        result["applied_events"] = [list(entry) for entry in sorted(consumed)]
        return result, changes, {
            kind: {key: _text(value) for key, value in sorted(day.items())}
            for kind, day in budget.items() if day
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
