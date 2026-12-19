"""Pure CE5 cognition operation and untrusted model-output boundary.

The caller supplies scoped snapshots, reauthorizes before transport, and
persists every transition with CAS. Only a committed result may be forwarded
to domain validation. On recovery of a possibly sent dispatch_pending action,
record_dispatch(None) rather than resubmitting. This module never executes or
authorizes an intent.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Literal

MAX_OUTPUT_BYTES = 16_384
MAX_LIFETIME_SECONDS = 900
MAX_ITEMS = 12
MAX_EVIDENCE_PER_ITEM = 8
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
_NUMBER = re.compile(r"(?:0|1)(?:\.[0-9]{1,6})?")
_TERMINAL = frozenset({"committed", "cancelled", "timed_out", "failed", "reply_only"})


class CognitionError(ValueError):
    """Invalid model output, authorization gate, or operation transition."""


def _identifier(value: object) -> str:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise CognitionError("invalid identifier")
    return value


def _counter(value: object) -> int:
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise CognitionError("invalid counter or timestamp")
    return value


def _allowlist(values: object, *, pairs: bool, maximum: int) -> None:
    if type(values) is not frozenset or len(values) > maximum:
        raise CognitionError("invalid snapshot allowlist")
    for value in values:
        if pairs:
            if type(value) is not tuple or len(value) != 2:
                raise CognitionError("invalid scoped target pair")
            for item in value:
                _identifier(item)
        else:
            _identifier(value)


@dataclass(frozen=True, slots=True)
class Snapshot:
    character_id: str
    actor_id: str
    scope_id: str
    state_revision: int
    policy_revision: int
    model_id: str
    evidence_ids: frozenset[str]
    observation_kinds: frozenset[str]
    proposal_targets: frozenset[tuple[str, str]]
    intent_targets: frozenset[tuple[str, str]]

    def __post_init__(self) -> None:
        for value in (self.character_id, self.actor_id, self.scope_id, self.model_id):
            _identifier(value)
        _counter(self.state_revision)
        _counter(self.policy_revision)
        _allowlist(self.evidence_ids, pairs=False, maximum=256)
        _allowlist(self.observation_kinds, pairs=False, maximum=64)
        _allowlist(self.proposal_targets, pairs=True, maximum=128)
        _allowlist(self.intent_targets, pairs=True, maximum=128)


@dataclass(frozen=True, slots=True)
class Observation:
    kind: str
    content: str
    evidence_ids: tuple[str, ...]
    confidence: Decimal


@dataclass(frozen=True, slots=True)
class Proposal:
    target_type: str
    target_key: str
    direction: Literal["increase", "decrease"]
    intensity: Decimal
    confidence: Decimal
    evidence_ids: tuple[str, ...]
    rationale: str
    indirect_from: tuple[str, str] | None = None


@dataclass(frozen=True, slots=True)
class Intent:
    """An inert candidate record, not a permission or an executable action."""

    kind: str
    target: str
    reason: str


@dataclass(frozen=True, slots=True)
class CognitionResult:
    reply: str
    observations: tuple[Observation, ...]
    proposals: tuple[Proposal, ...]
    intents: tuple[Intent, ...]


def _pairs(items: list[tuple]) -> dict:
    result = {}
    for key, value in items:
        if key in result:
            raise CognitionError("duplicate JSON key")
        result[key] = value
    return result


def _number(raw: str) -> Decimal:
    if _NUMBER.fullmatch(raw) is None:
        raise CognitionError("invalid numeric representation")
    value = Decimal(raw)
    if value > 1:
        raise CognitionError("numeric value exceeds one")
    return value


def _constant(_: str) -> None:
    raise CognitionError("nonfinite JSON value")


def _unit(value: object) -> Decimal:
    if type(value) is not Decimal:
        raise CognitionError("expected JSON number in [0, 1]")
    return value


def _keys(value: object, expected: str) -> dict:
    if type(value) is not dict or set(value) != set(expected.split()):
        raise CognitionError("unexpected record keys")
    return value


def _rows(value: object) -> list:
    if type(value) is not list or len(value) > MAX_ITEMS:
        raise CognitionError("invalid output list")
    return value


def _text(value: object, maximum: int) -> str:
    if type(value) is not str or len(value) > maximum or not value.strip():
        raise CognitionError("invalid output text")
    if any(unicodedata.category(char).startswith("C") and char not in "\t\n" for char in value):
        raise CognitionError("forbidden text code point")
    return value


def _evidence(value: object, snapshot: Snapshot) -> tuple[str, ...]:
    if type(value) is not list or not 1 <= len(value) <= MAX_EVIDENCE_PER_ITEM:
        raise CognitionError("invalid evidence list")
    ids = tuple(_identifier(item) for item in value)
    if len(set(ids)) != len(ids) or not set(ids) <= snapshot.evidence_ids:
        raise CognitionError("duplicate or unauthorized evidence")
    return ids


def decode_output(raw: bytes, snapshot: Snapshot) -> CognitionResult:
    """Decode full UTF-8 output or reject it; never apply unchecked fragments."""
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_OUTPUT_BYTES:
        raise CognitionError("invalid output size")
    if type(snapshot) is not Snapshot:
        raise CognitionError("invalid snapshot")
    try:
        # Keep number tokens bounded and exact; booleans remain distinct.
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                            parse_int=_number, parse_float=_number, parse_constant=_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
        raise CognitionError("invalid UTF-8 JSON") from error
    result = _keys(result, "schema_version reply observations proposals intents")
    if result["schema_version"] != "1.0":
        raise CognitionError("unsupported cognition output schema")
    reply = _text(result["reply"], 4096)
    observations = []
    for item in _rows(result["observations"]):
        item = _keys(item, "kind content evidence_ids confidence")
        kind = _identifier(item["kind"])
        if kind not in snapshot.observation_kinds:
            raise CognitionError("unauthorized observation kind")
        observations.append(Observation(kind, _text(item["content"], 512),
                                        _evidence(item["evidence_ids"], snapshot), _unit(item["confidence"])))
    proposals, proposed = [], set()
    for item in _rows(result["proposals"]):
        required = "target_type target_key direction intensity confidence evidence_ids rationale"
        indirect_from = None
        if type(item) is dict and "indirect_from" in item:
            item = _keys(item, required + " indirect_from")
            source = item["indirect_from"]
            if type(source) is not list or len(source) != 2:
                raise CognitionError("invalid indirect proposal source")
            indirect_from = (_identifier(source[0]), _identifier(source[1]))
        else:
            item = _keys(item, required)
        target = (_identifier(item["target_type"]), _identifier(item["target_key"]))
        direction = item["direction"]
        if target not in snapshot.proposal_targets or target in proposed:
            raise CognitionError("duplicate or unauthorized proposal target")
        if indirect_from is not None and (indirect_from == target or indirect_from not in snapshot.proposal_targets):
            raise CognitionError("unauthorized indirect proposal source")
        if direction not in ("increase", "decrease"):
            raise CognitionError("invalid proposal direction")
        proposed.add(target)
        proposals.append(Proposal(*target, direction, _unit(item["intensity"]), _unit(item["confidence"]),
                                  _evidence(item["evidence_ids"], snapshot), _text(item["rationale"], 512),
                                  indirect_from))
    intents, suggested = [], set()
    for item in _rows(result["intents"]):
        item = _keys(item, "kind target reason")
        target = (_identifier(item["kind"]), _identifier(item["target"]))
        if target not in snapshot.intent_targets or target in suggested:
            raise CognitionError("duplicate or unauthorized intent target")
        suggested.add(target)
        intents.append(Intent(*target, _text(item["reason"], 512)))
    return CognitionResult(reply, tuple(observations), tuple(proposals), tuple(intents))



def recover_reply_text(raw: bytes) -> str | None:
    """Extract one independently valid reply, never a partial mutation.

    Accept unambiguous JSON reply text (or genuinely plain text), not fragments
    of a broken structured envelope. No other values are used or returned.
    """
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_OUTPUT_BYTES:
        return None
    try:
        text = raw.decode("utf-8").strip()
        try:
            value = json.loads(text, object_pairs_hook=_pairs,
                               parse_int=lambda _: None, parse_float=lambda _: None,
                               parse_constant=lambda _: None)
        except json.JSONDecodeError:
            if text[:1] in {"{", "[", '"', "<", "\x60"}:
                return None
            value = text
        reply = value.get("reply") if type(value) is dict else value
        checked = _text(reply, 4096)
        return checked if len(checked.encode("utf-8")) <= 4096 else None
    except (UnicodeError, RecursionError, CognitionError):
        return None


State = Literal[
    "prepared", "dispatch_pending", "dispatch_unknown", "in_flight", "result_ready",
    "committed", "cancelled", "timed_out", "failed", "reply_only",
]


@dataclass(frozen=True, slots=True)
class CognitionRun:
    """One attempt; callers must make read/transition/write atomic per operation ID."""

    operation_id: str
    snapshot: Snapshot
    deadline: int
    updated_at: int
    state: State
    task_ref: str | None = None
    result: CognitionResult | None = None
    failure: str | None = None
    reply_hint: str | None = field(default=None, repr=False)

    @classmethod
    def prepare(
        cls, operation_id: str, snapshot: Snapshot, *, authorized: bool, now: int, deadline: int,
    ) -> CognitionRun:
        if authorized is not True or type(snapshot) is not Snapshot:
            raise CognitionError("operation not authorized")
        now, deadline = _counter(now), _counter(deadline)
        if not 0 < deadline - now <= MAX_LIFETIME_SECONDS:
            raise CognitionError("invalid operation deadline")
        return cls(_identifier(operation_id), snapshot, deadline, now, "prepared")

    def _time(self, now: int) -> int:
        now = _counter(now)
        if now < self.updated_at:
            raise CognitionError("operation clock moved backwards")
        return now

    def _advance(self, expected: State, now: int) -> CognitionRun:
        if self.state != expected:
            raise CognitionError("invalid operation transition")
        now = self._time(now)
        if now >= self.deadline:
            return self.expire(now=now)
        return replace(self, updated_at=now)

    def begin_dispatch(self, *, now: int) -> CognitionRun:
        run = self._advance("prepared", now)
        return replace(run, state="dispatch_pending") if run.state == "prepared" else run

    def record_dispatch(self, task_ref: str | None, *, now: int) -> CognitionRun:
        run = self._advance("dispatch_pending", now)
        if run.state != "dispatch_pending":
            return run
        if task_ref is None:
            return replace(run, state="dispatch_unknown")
        return replace(run, state="in_flight", task_ref=_identifier(task_ref))

    def receive_result(
        self, task_ref: str, raw: bytes, *, now: int, capture_reply_hint: bool = False,
    ) -> CognitionRun:
        run = self._advance("in_flight", now)
        if run.state != "in_flight":
            return run
        if _identifier(task_ref) != run.task_ref:
            raise CognitionError("result belongs to another task")
        try:
            result = decode_output(raw, run.snapshot)
        except CognitionError:
            return replace(run, state="failed", failure="invalid_output",
                           reply_hint=recover_reply_text(raw) if capture_reply_hint else None)
        return replace(run, state="result_ready", result=result)

    def commit(self, current: Snapshot, *, authorized: bool, now: int) -> CognitionRun:
        run = self._advance("result_ready", now)
        if run.state != "result_ready":
            return run
        if authorized is not True or type(current) is not Snapshot or current != run.snapshot:
            return replace(run, state="failed", result=None, failure="snapshot_or_policy_changed")
        return replace(run, state="committed")

    def cancel(self, *, now: int) -> CognitionRun:
        now = self._time(now)
        if self.state in _TERMINAL:
            raise CognitionError("operation is terminal")
        if now >= self.deadline:
            return self.expire(now=now)
        return replace(self, state="cancelled", updated_at=now, result=None)

    def expire(self, *, now: int) -> CognitionRun:
        now = self._time(now)
        if self.state in _TERMINAL:
            raise CognitionError("operation is terminal")
        if now < self.deadline:
            return self
        return replace(self, state="timed_out", updated_at=now, result=None)
