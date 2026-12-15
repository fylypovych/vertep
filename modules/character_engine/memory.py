"""CE5 pure memory retrieval; the caller authenticates and grants the Dataset.

An instance, timeline, principal and actor identify one authorized dataset.
Metadata and text reader are trusted internal inputs, never request JSON. Each
derived record must carry all of its upstream source/version refs in provenance;
links are optional retrieval hints and do not grant rights to their targets.
"""

import heapq
import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

MEMORY_KINDS = frozenset({
    "biographical", "episodic", "emotional", "semantic", "procedural",
    "prospective", "short_term", "working",
})
SOURCE_KINDS = frozenset({"inherited", "owner", "reconstructed", "interactive", "simulated", "reflective"})
MAX_CANDIDATES = 200
MAX_HITS = 20
_MAX_TEXT = 8192
_MAX_QUERY = 2048
_WORD = re.compile(r"[^\W_]+", re.UNICODE)


def _identifier(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 160:
        raise ValueError("invalid scope, record or source identifier")


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise ValueError("UTC timestamps are required")


def _percentage(value):
    if type(value) not in {int, float} or not 0 <= value <= 100:
        raise ValueError("expected finite percentage in [0,100]")


@dataclass(frozen=True)
class Scope:
    instance_id: str
    timeline_id: str
    principal_id: str
    actor_id: str

    def __post_init__(self):
        for value in (self.instance_id, self.timeline_id, self.principal_id, self.actor_id):
            _identifier(value)


@dataclass(frozen=True)
class SourceRef:
    source_id: str
    version: str

    def __post_init__(self):
        _identifier(self.source_id)
        _identifier(self.version)


@dataclass(frozen=True)
class Memory:
    memory_id: str
    scope: Scope
    kind: str
    source_kind: str
    provenance: tuple[SourceRef, ...]
    occurred_at: datetime
    last_recalled_at: datetime
    salience: float = 50
    detail_level: int = 3
    reliability: float | None = None
    availability: float = 100
    protected: bool = False
    relation: float = 0
    links: tuple[str, ...] = ()

    def __post_init__(self):
        _identifier(self.memory_id)
        if not isinstance(self.scope, Scope) or self.kind not in MEMORY_KINDS or self.source_kind not in SOURCE_KINDS:
            raise ValueError("invalid memory scope, type or source kind")
        if type(self.provenance) is not tuple or not 1 <= len(self.provenance) <= 64:
            raise ValueError("bounded source/version provenance is required")
        if not all(isinstance(item, SourceRef) for item in self.provenance):
            raise ValueError("invalid provenance reference")
        if type(self.links) is not tuple or len(self.links) > 32:
            raise ValueError("invalid links")
        for linked_id in self.links:
            _identifier(linked_id)
        _utc(self.occurred_at)
        _utc(self.last_recalled_at)
        if self.last_recalled_at < self.occurred_at:
            raise ValueError("recall predates memory")
        for value in (self.salience, self.availability, self.relation):
            _percentage(value)
        if self.reliability is not None:
            _percentage(self.reliability)
        if type(self.detail_level) is not int or not 1 <= self.detail_level <= 5 or type(self.protected) is not bool:
            raise ValueError("invalid memory detail level or protection")


@dataclass(frozen=True)
class Dataset:
    """Authorized immutable metadata snapshot and its scoped text projection."""

    scope: Scope
    records: tuple[Memory, ...]
    read_text: Callable[[Memory], str] = field(repr=False, compare=False)

    def __post_init__(self):
        if not isinstance(self.scope, Scope) or type(self.records) is not tuple or not callable(self.read_text):
            raise ValueError("invalid authorized memory dataset")


@dataclass(frozen=True)
class Hit:
    memory_id: str
    text: str
    links: tuple[str, ...]
    score: float
    availability: float
    provenance: tuple[SourceRef, ...]
    kind: str
    source_kind: str
    detail_level: int


@dataclass(frozen=True)
class Context:
    policy: str
    current_turn: str
    memories: tuple[Hit, ...]
    input_tokens: int


def availability_at(memory: Memory, now: datetime) -> float:
    """Decay only retrieval availability; immutable evidence is not discarded."""
    _utc(now)
    elapsed_days = max(0, (now - memory.last_recalled_at).total_seconds() / 86400)
    half_life = 7 + 173 * memory.salience / 100
    return max(70 if memory.protected else 0, memory.availability * 2 ** (-elapsed_days / half_life))


def _words(text):
    return frozenset(_WORD.findall(text.casefold()))


def retrieve(
    dataset: Dataset, *, scope: Scope, query: str, now: datetime,
    revoked_sources: frozenset[SourceRef | str] = frozenset(), limit: int = MAX_HITS,
) -> tuple[Hit, ...]:
    """Gate scope and flattened provenance before accessing candidate text.

    The newest authorized metadata provides a deterministic, bounded shortlist.
    Lexical relevance is the CPU-only baseline. Link projection is one hop and
    only between returned records; hidden/missing targets are indistinguishable.
    """
    if dataset.scope != scope:
        return ()
    _utc(now)
    if not isinstance(query, str) or len(query) > _MAX_QUERY or type(limit) is not int or not 0 <= limit <= MAX_HITS:
        raise ValueError("invalid query or retrieval limit")
    if limit == 0:
        return ()

    def eligible(memory):
        return (
            memory.scope == scope and memory.occurred_at <= now
            and not any(ref in revoked_sources or ref.source_id in revoked_sources for ref in memory.provenance)
        )

    def order(memory):
        return -memory.occurred_at.timestamp(), memory.memory_id

    # Ignore all duplicate IDs in the allowed set; an ID outside it has no effect.
    # This metadata pass never reads text or emits per-scope counters.
    eligible_records = {}
    for memory in dataset.records:
        if eligible(memory):
            eligible_records[memory.memory_id] = (
                None if memory.memory_id in eligible_records else memory
            )
    candidates = heapq.nsmallest(
        MAX_CANDIDATES, (memory for memory in eligible_records.values() if memory is not None), key=order,
    )
    terms = _words(query)
    scored = []
    for memory in candidates:
        availability = availability_at(memory, now)
        text = dataset.read_text(memory)
        if not isinstance(text, str) or len(text) > _MAX_TEXT:
            raise ValueError("invalid authorized memory text")
        relevant = len(terms & _words(text)) / len(terms) if terms else 0
        if terms and not relevant:
            continue
        days = (now - memory.occurred_at).total_seconds() / 86400
        recency = 2 ** (-days / 30)
        reliability = memory.reliability or 0
        score = (
            0.35 * relevant + 0.20 * memory.salience / 100 + 0.15 * availability / 100
            + 0.15 * reliability / 100 + 0.10 * memory.relation / 100 + 0.05 * recency
        )
        scored.append((score, memory, availability, text))
    scored.sort(key=lambda hit: (-hit[0], *order(hit[1])))
    best = scored[:limit]
    visible = {memory.memory_id for _, memory, _, _ in best}
    return tuple(
        Hit(
            memory.memory_id, text, tuple(sorted(set(memory.links) & visible - {memory.memory_id})),
            score, availability, memory.provenance, memory.kind, memory.source_kind, memory.detail_level,
        )
        for score, memory, availability, text in best
    )


def pack_context(
    hits: Iterable[Hit], *, policy: str, current_turn: str, context_limit: int,
    output_reserve: int, safety_reserve: int, count_tokens: Callable[[str], int],
) -> Context:
    """Pack in retrieval order, never truncate trusted policy or current turn.

    The token callback receives the exact compact UTF-8/Unicode JSON envelope
    projection used for budgeting. A later model adapter must budget its own
    framing and maintain policy/user/memory separation; memory is untrusted data.
    """
    limits = context_limit, output_reserve, safety_reserve
    if any(type(value) is not int or value < 0 for value in limits) or not callable(count_tokens):
        raise ValueError("invalid context budget")
    if not isinstance(policy, str) or not isinstance(current_turn, str) or not policy.strip() or not current_turn.strip():
        raise ValueError("policy and current turn are required")
    budget = context_limit - output_reserve - safety_reserve

    def cost(selected):
        envelope = json.dumps({
            "policy": policy, "current_turn": current_turn,
            "memories": [{"id": hit.memory_id, "text": hit.text} for hit in selected],
        }, ensure_ascii=False, separators=(",", ":"))
        total = count_tokens(envelope)
        if type(total) is not int or total < 0:
            raise ValueError("token counter must return a nonnegative integer")
        return total

    selected = ()
    tokens = cost(selected)
    if tokens > budget:
        raise ValueError("policy and current turn exceed input budget")
    for idx, hit in enumerate(hits):
        if idx >= MAX_HITS:
            break
        candidate = (*selected, hit)
        projected_tokens = cost(candidate)
        if projected_tokens <= budget:
            selected, tokens = candidate, projected_tokens
    return Context(policy, current_turn, selected, tokens)
