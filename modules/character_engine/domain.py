"""Deterministic trait updates for the isolated Character Engine demo."""

import re
from decimal import Decimal, ROUND_HALF_UP, localcontext


class DomainError(ValueError):
    """Invalid Character Engine state, event, or budget."""


PLAIN = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)")
QUANTUM = Decimal("0.0001")
ZERO = Decimal("0.0000")
MAX_VALUE = Decimal("100")
EVENT_LIMIT = Decimal("2")
DAILY_LIMIT = Decimal("3")


def number(value, field):
    if type(value) is int and value.bit_length() <= 425:
        value = str(value)
    if not isinstance(value, str) or len(value) > 128 or not PLAIN.fullmatch(value):
        raise DomainError(f"{field} must be a finite plain decimal")
    return Decimal(value)


def quantize(value):
    rounded = value.quantize(QUANTUM, rounding=ROUND_HALF_UP)
    return rounded if rounded else ZERO


def stored(value, field, maximum):
    amount = number(value, field)
    if not ZERO <= amount <= maximum or amount != quantize(amount):
        raise DomainError(f"{field} exceeds its range or precision")
    return quantize(amount)


def apply_event(state: dict, event: dict, *, spent: dict) -> tuple[dict, list[dict], dict]:
    """Apply one trait delta. Spent tracks absolute movement in the caller's day window."""
    if not isinstance(state, dict) or set(state) != {"traits"} or not isinstance(state["traits"], dict):
        raise DomainError("state must contain a traits map")
    traits = state["traits"]
    if not isinstance(event, dict) or set(event) != {"trait", "delta"}:
        raise DomainError("invalid event fields")
    target = event["trait"]
    if not isinstance(target, str) or target not in traits:
        raise DomainError("unknown event trait")
    if not isinstance(spent, dict) or any(name not in traits for name in spent):
        raise DomainError("invalid budget")

    with localcontext() as context:
        context.prec = 140
        requested = number(event["delta"], "event delta")
        new_traits = {}
        for name, rec in traits.items():
            if not isinstance(name, str) or not name.strip():
                raise DomainError("invalid trait name")
            if not isinstance(rec, dict) or set(rec) != {"value", "min", "max", "protected"}:
                raise DomainError("invalid trait fields")
            if type(rec["protected"]) is not bool:
                raise DomainError("protected must be a boolean")
            lower = stored(rec["min"], "trait min", MAX_VALUE)
            upper = stored(rec["max"], "trait max", MAX_VALUE)
            before = stored(rec["value"], "trait value", MAX_VALUE)
            if not lower <= before <= upper:
                raise DomainError("trait value not within bounds")
            new_traits[name] = dict(rec)

        budget = {name: stored(value, "spent", DAILY_LIMIT) for name, value in spent.items()}
        limit = min(EVENT_LIMIT, DAILY_LIMIT - budget.get(target, ZERO))
        movement = quantize(max(-limit, min(limit, requested)))
        record = new_traits[target]
        before = number(record["value"], "trait value")
        lower = number(record["min"], "trait min")
        upper = number(record["max"], "trait max")
        after = quantize(max(lower, min(upper, before + movement)))
        applied = quantize(after - before)
        changes = []
        if applied:
            record["value"] = format(after, "f")
            budget[target] = budget.get(target, ZERO) + abs(applied)
            changes.append({"trait": target, "before": format(quantize(before), "f"),
                            "after": format(after, "f"), "applied_delta": format(applied, "f")})
        return {"traits": new_traits}, changes, {k: format(quantize(v), "f") for k, v in budget.items()}
