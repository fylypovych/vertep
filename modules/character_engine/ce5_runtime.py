"""Offline composition for a single CE5 turn, with no transport or database I/O.

The trusted caller owns authentication, scope/rights resolution, revision CAS,
delivery and the atomic persistence of a successful projection. A projection
is not itself a commit, and returned intents never authorize their execution.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import datetime

from .cognition import CognitionError, CognitionRun, Intent, Observation, Snapshot
from .evolution import reduce_proposals
from .memory import Context, Dataset, Scope, pack_context, retrieve
from .modes import Mode


def _fingerprint(value: object) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _scope_key(scope: Scope) -> str:
    return _fingerprint([scope.instance_id, scope.timeline_id, scope.principal_id, scope.actor_id])


@dataclass(frozen=True)
class PreparedTurn:
    operation: CognitionRun
    context: Context
    state_fingerprint: str


@dataclass(frozen=True)
class TurnProjection:
    expected_revision: int
    expected_policy_revision: int
    scope_digest: str
    character_id: str
    base_state_digest: str
    base_spent_digest: str
    operation_id: str
    state: dict
    spent: dict
    changes: tuple[dict, ...]
    reply: str
    observations: tuple[Observation, ...]
    intents: tuple[Intent, ...]
    mode: Mode | None = None


def prepare_turn(
    *, dataset: Dataset, scope: Scope, character_id: str, operation_id: str,
    state: dict, state_revision: int, policy_revision: int, model_id: str,
    authorized: bool, now: datetime, deadline: int, policy: str, text: str,
    revoked_sources, context_limit: int, output_reserve: int, safety_reserve: int,
    count_tokens, observation_kinds: frozenset[str],
    proposal_targets: frozenset[tuple[str, str]],
    intent_targets: frozenset[tuple[str, str]] = frozenset(),
    current_state: tuple[str, ...] = (), recent_dialogue: tuple[str, ...] = (),
    recall_seed: str | None = None,
) -> PreparedTurn:
    """Read only an authorized snapshot, then pin precisely the memories sent."""
    if authorized is not True:
        raise CognitionError("operation not authorized")
    hits = retrieve(dataset, scope=scope, query=text, now=now, revoked_sources=revoked_sources,
                    recall_seed=recall_seed)
    context = pack_context(hits, policy=policy, current_turn=text, context_limit=context_limit,
                           output_reserve=output_reserve, safety_reserve=safety_reserve,
                           count_tokens=count_tokens, current_state=current_state,
                           recent_dialogue=recent_dialogue)
    snapshot = Snapshot(character_id, scope.actor_id, _scope_key(scope), state_revision,
                        policy_revision, model_id, frozenset(hit.memory_id for hit in context.memories),
                        observation_kinds, proposal_targets, intent_targets)
    operation = CognitionRun.prepare(operation_id, snapshot, authorized=True,
                                     now=int(now.timestamp()), deadline=deadline)
    return PreparedTurn(operation, context, _fingerprint(state))


def project_turn(
    prepared: PreparedTurn, received: CognitionRun, *, scope: Scope, state: dict,
    state_revision: int, policy_revision: int, active_model_id: str, allowed_evidence: frozenset[str],
    spent: dict, event_context: dict, authorized: bool, now: int,
) -> TurnProjection:
    """Plan a write against the authorized revision and current provenance.

    A caller must claim an operation ID and apply this plan in the same store
    transaction as the state revision and budget update. Use a fresh policy
    revision whenever a target or visibility grant has changed.
    """
    base = prepared.operation.snapshot
    if (authorized is not True or received.operation_id != prepared.operation.operation_id
            or received.snapshot != base or received.deadline != prepared.operation.deadline
            or _scope_key(scope) != base.scope_id or not isinstance(allowed_evidence, frozenset)
            or not base.evidence_ids <= allowed_evidence
            or _fingerprint(state) != prepared.state_fingerprint):
        raise CognitionError("turn scope, evidence or state changed")
    current = replace(base, state_revision=state_revision, policy_revision=policy_revision,
                      model_id=active_model_id)
    committed = received.commit(current, authorized=True, now=now)
    if committed.state != "committed" or committed.result is None:
        raise CognitionError("turn cannot be committed")
    operation_id = committed.operation_id
    proposals = []
    for proposal in committed.result.proposals:
        direction = {"increase": 1, "decrease": -1}.get(proposal.direction)
        if direction is None:
            raise CognitionError("invalid proposal direction")
        item = {
            "event_id": operation_id,
            "target_type": proposal.target_type, "target_key": proposal.target_key,
            "direction": direction,
            "intensity": proposal.intensity, "confidence": proposal.confidence,
            "evidence_ids": proposal.evidence_ids, "rationale": proposal.rationale,
        }
        if proposal.indirect_from is not None:
            item["indirect_from"] = proposal.indirect_from
        proposals.append(item)
    if proposals and (not isinstance(event_context, dict) or set(event_context) != {operation_id}):
        raise CognitionError("trusted context for the operation is required")
    next_state, changes, next_spent = reduce_proposals(
        state, proposals, spent=spent, evidence_ids=base.evidence_ids, event_context=event_context)
    return TurnProjection(
        expected_revision=state_revision, expected_policy_revision=policy_revision,
        scope_digest=base.scope_id, character_id=base.character_id,
        base_state_digest=prepared.state_fingerprint, base_spent_digest=_fingerprint(spent),
        operation_id=operation_id, state=next_state, spent=next_spent, changes=tuple(changes),
        reply=committed.result.reply, observations=committed.result.observations,
        intents=committed.result.intents,
    )
