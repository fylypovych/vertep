"""Explicit, internal CE5 turn steps. No HTTP, scheduler or default transport.

The caller authenticates the user out of band and injects a live resolver,
exact-scope ledger factory, fixed-origin bounded CORE client, and durable
claim. Do not construct these from request data. The claim atomically checks
the current scoped state/policy revision and reserves the full key permanently
(including across a crash or a lost POST response). A second claim for that
key must return false, even for the same digest or a changed deadline. Only
metadata goes to the claim; attempt handles are in-memory.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
import hashlib
import hmac
import json
from typing import Callable, Protocol

from .ce5_postgres import Receipt, Snapshot
from .ce5_runtime import PreparedTurn, TurnProjection, _fingerprint, prepare_turn, project_turn
from .cognition import CognitionError, CognitionRun, _identifier
from .memory import Dataset, Scope, SourceRef
from .modes import Mode
from .text_gateway import CoreTransport, poll_text, submit_text

MAX_GRANT_AGE = 15
_INVALID_REPLY = "Не вдалося отримати коректну відповідь персонажа."

@dataclass(frozen=True, slots=True, repr=False)
class TextOnlyReply:
    """A safe, non-persistable answer or error for the live delivery caller."""

    text: str


@dataclass(frozen=True, slots=True)
class TurnKey:
    scope: Scope
    brand_id: str
    character_id: str
    operation_id: str

    def __post_init__(self) -> None:
        if type(self.scope) is not Scope:
            raise CognitionError("invalid turn scope")
        for value in (self.brand_id, self.character_id, self.operation_id):
            _identifier(value)


@dataclass(frozen=True, slots=True)
class LiveGrant:
    """Current verified policy from a trusted platform resolver, not user input."""

    key: TurnKey
    account_checked_at: int
    model_id: str
    policy_revision: int
    allowed_evidence: frozenset[str]
    revoked_sources: frozenset[SourceRef | str] = frozenset()
    proposal_targets: frozenset[tuple[str, str]] = frozenset()
    observation_kinds: frozenset[str] = frozenset()
    event_context: dict = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class DispatchClaim:
    key: TurnKey
    request_digest: str
    expected_revision: int
    expected_policy_revision: int
    deadline: int
    mode: Mode | None = None


class Ledger(Protocol):
    def snapshot(self) -> Snapshot: ...

    def commit(self, plan: TurnProjection, *, budget_day: date, request_digest: str) -> Receipt: ...


@dataclass(frozen=True, slots=True, repr=False)
class TurnAttempt:
    """Process-local handle; never return it as an HTTP or serialized record."""

    key: TurnKey
    prepared: PreparedTurn
    run: CognitionRun
    request_digest: str
    _owner: object
    mode: Mode | None = None
    repair_started: bool = False
    first_reply_hint: str | None = None

    @property
    def status(self) -> str:
        return self.run.state


def _topic(prepared: PreparedTurn) -> str:
    # Use precisely the envelope counted by pack_context; no duplicated framing.
    return prepared.context.to_prompt()


class TurnService:
    def __init__(self, *, resolver: Callable[[TurnKey], LiveGrant | None],
                 ledger_for: Callable[[TurnKey], Ledger], claim: Callable[[DispatchClaim], bool],
                 now: Callable[[], int], digest_key: bytes, transport: CoreTransport | None = None, mode_for=None):
        if type(digest_key) is not bytes or len(digest_key) < 32:
            raise ValueError("a server-owned request digest key is required")
        self._resolver = resolver
        self._ledger_for = ledger_for
        self._claim = claim
        self._now = now
        self._digest_key = digest_key
        self._transport = transport
        self._owner = object()
        self._mode_for = mode_for

    def _grant(self, key: TurnKey, attempt: TurnAttempt | None = None) -> tuple[LiveGrant, int]:
        grant = self._resolver(key)
        checked = self._now()
        if (type(grant) is not LiveGrant or grant.key != key or type(checked) is not int
                or type(grant.account_checked_at) is not int
                or not 0 <= checked - grant.account_checked_at <= MAX_GRANT_AGE
                or type(grant.allowed_evidence) is not frozenset
                or type(grant.revoked_sources) is not frozenset):
            raise CognitionError("current scoped turn authorization required")
        if attempt is not None:
            if self._mode_for is not None and self._mode_for(key) != attempt.mode:
                raise CognitionError("character mode changed")
            pinned = attempt.prepared.operation.snapshot
            if (grant.model_id != pinned.model_id or grant.policy_revision != pinned.policy_revision
                    or not pinned.evidence_ids <= grant.allowed_evidence
                    or not pinned.proposal_targets <= grant.proposal_targets
                    or not pinned.observation_kinds <= grant.observation_kinds
                    or any(ref in grant.revoked_sources or ref.source_id in grant.revoked_sources
                           for hit in attempt.prepared.context.memories for ref in hit.provenance)):
                raise CognitionError("turn policy or evidence changed")
        return grant, checked

    def _check(self, attempt: TurnAttempt, expected: str) -> None:
        if (type(attempt) is not TurnAttempt or attempt._owner is not self._owner
                or attempt.run.state != expected):
            raise CognitionError("invalid turn service transition")

    def prepare(self, key: TurnKey, *, dataset: Dataset, policy: str, text: str,
                deadline: int, context_limit: int, output_reserve: int, safety_reserve: int,
                count_tokens: Callable[[str], int], current_state: tuple[str, ...] = (),
                recent_dialogue: tuple[str, ...] = ()) -> TurnAttempt:
        if type(key) is not TurnKey or type(dataset) is not Dataset or dataset.scope != key.scope:
            raise CognitionError("invalid turn scope")
        grant, timestamp = self._grant(key)
        mode = self._mode_for(key) if self._mode_for is not None else None
        simple = mode is not None and mode.name == "simple"
        ledger = self._ledger_for(key)
        snapshot = ledger.snapshot()
        if snapshot.policy_revision != grant.policy_revision:
            raise CognitionError("turn policy revision changed")
        # Enforce the live allowlist before retrieve can access a memory body.
        authorized = replace(dataset, records=tuple(r for r in dataset.records
                                                     if r.memory_id in grant.allowed_evidence))
        prepared = prepare_turn(dataset=authorized, scope=key.scope, character_id=key.character_id,
                                operation_id=key.operation_id, state=snapshot.state,
                                state_revision=snapshot.revision, policy_revision=grant.policy_revision,
                                model_id=grant.model_id, authorized=True,
                                now=datetime.fromtimestamp(timestamp, timezone.utc), deadline=deadline,
                                policy=policy, text=text, revoked_sources=grant.revoked_sources,
                                context_limit=context_limit, output_reserve=output_reserve,
                                safety_reserve=safety_reserve, count_tokens=count_tokens,
                                current_state=current_state, recent_dialogue=recent_dialogue,
                                recall_seed=key.operation_id if mode is not None and mode.name == "advanced" else None,
                                observation_kinds=frozenset() if simple else grant.observation_kinds,
                                proposal_targets=frozenset() if simple else grant.proposal_targets)
        digest_fields = [key.scope.instance_id, key.scope.timeline_id, key.scope.principal_id,
                         key.scope.actor_id, key.brand_id, key.character_id, key.operation_id, text]
        message = b"vertep-ce5-turn-v1\x00" + json.dumps(digest_fields, ensure_ascii=False,
                                                          separators=(",", ":")).encode("utf-8")
        digest = hmac.new(self._digest_key, message, hashlib.sha256).hexdigest()
        return TurnAttempt(key, prepared, prepared.operation, digest, self._owner, mode)

    def _transport_for(self, attempt: TurnAttempt) -> CoreTransport:
        transport = self._transport
        if transport is None:
            raise CognitionError("Text transport unavailable")

        def guarded(method: str, path: str, payload: dict | None, timeout: int) -> dict:
            _, now = self._grant(attempt.key, attempt)
            if now >= attempt.run.deadline:
                raise CognitionError("turn deadline elapsed")
            return transport(method, path, payload, min(timeout, attempt.run.deadline - now))

        return guarded

    def submit(self, attempt: TurnAttempt) -> TurnAttempt:
        self._check(attempt, "prepared")
        transport = self._transport_for(attempt)
        self._grant(attempt.key, attempt)
        current = self._ledger_for(attempt.key).snapshot()
        pinned = attempt.prepared.operation.snapshot
        if (current.revision != pinned.state_revision or current.policy_revision != pinned.policy_revision
                or _fingerprint(current.state) != attempt.prepared.state_fingerprint):
            raise CognitionError("turn snapshot changed before dispatch")

        def claim(original: CognitionRun, pending: CognitionRun) -> bool:
            self._grant(attempt.key, attempt)
            if pending.state != "dispatch_pending" or original != attempt.run:
                return False
            return self._claim(DispatchClaim(attempt.key, attempt.request_digest,
                                             original.snapshot.state_revision,
                                             original.snapshot.policy_revision, original.deadline, attempt.mode)) is True

        run = submit_text(attempt.run, topic=_topic(attempt.prepared), transport=transport,
                          claim_dispatch=claim, now=self._now)
        return replace(attempt, run=run)


    def _repair_claim(self, attempt: TurnAttempt, purpose: str) -> bool:
        """Reserve metadata only, under the same scope and original deadline."""
        _, checked = self._grant(attempt.key, attempt)
        if checked >= attempt.run.deadline:
            return False
        original = attempt.prepared.operation
        current = self._ledger_for(attempt.key).snapshot()
        if (current.revision != original.snapshot.state_revision
                or current.policy_revision != original.snapshot.policy_revision
                or _fingerprint(current.state) != attempt.prepared.state_fingerprint):
            return False
        # The request digest is server keyed and scoped. The purpose prefix
        # separates original, repair dispatch, and repair settlement claims.
        key = replace(attempt.key, operation_id=f"text-{purpose}:{attempt.request_digest}")
        return self._claim(DispatchClaim(key, attempt.request_digest,
                                         original.snapshot.state_revision,
                                         original.snapshot.policy_revision,
                                         original.deadline, attempt.mode)) is True

    def _submit_repair(self, attempt: TurnAttempt) -> TurnAttempt:
        failed = attempt.run
        run = replace(failed, state="prepared", task_ref=None, result=None, failure=None, reply_hint=None)
        envelope = json.loads(_topic(attempt.prepared))
        envelope["policy"] += (
            " Repair attempt: the previous output did not match the authorized response schema. "
            "Return one valid object; use empty lists for unwarranted observations, proposals or intents."
        )
        topic = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))

        def claim(original: CognitionRun, pending: CognitionRun) -> bool:
            return (original == run and pending.state == "dispatch_pending"
                    and self._repair_claim(attempt, "repair"))

        repaired = submit_text(run, topic=topic, transport=self._transport_for(attempt),
                               claim_dispatch=claim, now=self._now)
        # A repair must have a separate correlated Text result. Never treat a
        # reused or uncertain task reference as a corrected response.
        if repaired.state == "in_flight" and repaired.task_ref == failed.task_ref:
            repaired = replace(repaired, state="dispatch_unknown", task_ref=None)
        return replace(attempt, run=repaired, repair_started=True, first_reply_hint=failed.reply_hint)

    def poll(self, attempt: TurnAttempt) -> TurnAttempt:
        self._check(attempt, "in_flight")
        transport = self._transport_for(attempt)
        self._grant(attempt.key, attempt)
        run = poll_text(attempt.run, transport=transport, authorized=True, now=self._now,
                        capture_reply_hint=True)
        if run.state != "failed" or run.failure != "invalid_output":
            return replace(attempt, run=run)
        if not attempt.repair_started:
            return self._submit_repair(replace(attempt, run=run))
        return replace(attempt, run=replace(run, state="reply_only", result=None,
                                            reply_hint=attempt.first_reply_hint or run.reply_hint))

    def commit(self, attempt: TurnAttempt) -> Receipt:
        self._check(attempt, "result_ready")
        self._grant(attempt.key, attempt)
        ledger = self._ledger_for(attempt.key)
        current = ledger.snapshot()
        grant, timestamp = self._grant(attempt.key, attempt)
        day = datetime.fromtimestamp(timestamp, timezone.utc).date()
        if day < current.budget_day:
            raise CognitionError("turn budget day moved backwards")
        event_context = deepcopy(grant.event_context)
        plan = project_turn(attempt.prepared, attempt.run, scope=attempt.key.scope,
                            state=current.state, state_revision=current.revision,
                            policy_revision=current.policy_revision, active_model_id=grant.model_id,
                            allowed_evidence=grant.allowed_evidence,
                            spent=current.spent if day == current.budget_day else {},
                            event_context=event_context, authorized=True, now=timestamp)
        latest, final_timestamp = self._grant(attempt.key, attempt)
        if (latest.event_context != event_context or final_timestamp >= attempt.run.deadline
                or datetime.fromtimestamp(final_timestamp, timezone.utc).date() != day):
            raise CognitionError("turn commit grant changed")
        if attempt.repair_started and not self._repair_claim(attempt, "repair-complete"):
            raise CognitionError("repair completion already claimed or expired")
        # The trusted ledger gets only transition data. Never persist the prompt,
        # model reply, observations, or model-suggested intents.
        return ledger.commit(replace(plan, reply="", observations=(), intents=(), changes=(),
                                     mode=attempt.mode),
                             budget_day=day, request_digest=attempt.request_digest)

    def commit_reply(self, attempt: TurnAttempt) -> str | TextOnlyReply | None:
        """Return committed text, or a separately fenced non-persistable fallback."""
        if attempt.status == "reply_only":
            self._check(attempt, "reply_only")
            if not attempt.repair_started or not self._repair_claim(attempt, "repair-complete"):
                return None
            self._grant(attempt.key, attempt)
            return TextOnlyReply(attempt.run.reply_hint or _INVALID_REPLY)
        receipt = self.commit(attempt)
        if receipt.replayed or receipt.operation_id != attempt.key.operation_id:
            return None
        self._grant(attempt.key, attempt)
        return attempt.run.result.reply if attempt.run.result is not None else None
