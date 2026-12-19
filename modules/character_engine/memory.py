"""CE5 pure memory retrieval; the caller authenticates and grants the Dataset.

An instance, timeline, principal and actor identify one authorized dataset.
Metadata and text reader are trusted internal inputs, never request JSON. Each
derived record must carry all of its upstream source/version refs in provenance;
links are optional retrieval hints and do not grant rights to their targets.
"""

import hashlib
import heapq
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import islice

MEMORY_KINDS = frozenset({
    "biographical", "episodic", "emotional", "semantic", "procedural",
    "prospective", "short_term", "working",
})
SOURCE_KINDS = frozenset({"inherited", "owner", "reconstructed", "interactive", "simulated", "reflective"})
SALIENCE_COMPONENTS = (
    "emotional", "biographical", "psychological", "social", "value", "novelty",
    "practical", "current_relevance", "vividness", "identity",
)
_CONTEXT_SHARES = (20, 15, 25, 30, 10)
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


def _salience_vector(values):
    if isinstance(values, Mapping):
        if set(values) != set(SALIENCE_COMPONENTS):
            raise ValueError("exactly ten named salience components are required")
        values = tuple(values[name] for name in SALIENCE_COMPONENTS)
    if type(values) not in {tuple, list} or len(values) != len(SALIENCE_COMPONENTS):
        raise ValueError("exactly ten salience components are required")
    normalized = tuple(values)
    for value in normalized:
        _percentage(value)
    return normalized


def salience_score(components, weights=None) -> float:
    """CE3 weighted mean of the ten components, equal weighting by default."""
    values = _salience_vector(components)
    weights = (1,) * len(values) if weights is None else _salience_vector(weights)
    total = sum(weights)
    if not total:
        raise ValueError("at least one salience weight must be positive")
    return sum(value * weight for value, weight in zip(values, weights)) / total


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
    # Legacy records may contain only an aggregate. Never infer distinct evidence
    # or overwrite their value solely because dimensioned records are now supported.
    salience_components: tuple[float, ...] | None = None
    salience_weights: tuple[float, ...] | None = None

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
        if self.salience_components is not None:
            components = _salience_vector(self.salience_components)
            weights = None if self.salience_weights is None else _salience_vector(self.salience_weights)
            object.__setattr__(self, "salience_components", components)
            object.__setattr__(self, "salience_weights", weights)
            object.__setattr__(self, "salience", salience_score(components, weights))
        elif self.salience_weights is not None:
            raise ValueError("weights require salience components")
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
    # No default external embedding capability. A trusted caller may supply scores
    # only from a capability already authorized for this exact dataset and scope.
    semantic_relevance: Callable[[Memory, str], float | None] | None = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        if not isinstance(self.scope, Scope) or type(self.records) is not tuple or not callable(self.read_text):
            raise ValueError("invalid authorized memory dataset")
        if self.semantic_relevance is not None and not callable(self.semantic_relevance):
            raise ValueError("invalid authorized semantic relevance")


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
    current_state: tuple[str, ...] = ()
    recent_dialogue: tuple[str, ...] = ()

    def to_prompt(self) -> str:
        return _prompt(self.policy, self.current_turn, self.memories,
                       self.current_state, self.recent_dialogue)


def _prompt(policy, current_turn, memories, current_state, recent_dialogue):
    envelope = {"policy": policy, "current_turn": current_turn,
                "memories": [{"id": hit.memory_id, "text": hit.text} for hit in memories]}
    if current_state:
        envelope["current_state"] = current_state
    if recent_dialogue:
        envelope["recent_dialogue"] = recent_dialogue
    return json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))


def availability_at(memory: Memory, now: datetime) -> float:
    """Decay only retrieval availability; immutable evidence is not discarded."""
    _utc(now)
    elapsed_days = max(0, (now - memory.last_recalled_at).total_seconds() / 86400)
    half_life = 7 + 173 * memory.salience / 100
    return max(70 if memory.protected else 0, memory.availability * 2 ** (-elapsed_days / half_life))


def recall(memory: Memory, now: datetime) -> Memory:
    """Return a new decay baseline after a successful recall (not a write)."""
    availability = min(100, availability_at(memory, now) + 15)
    return replace(memory, last_recalled_at=max(memory.last_recalled_at, now), availability=availability)


def _words(text):
    return frozenset(_WORD.findall(text.casefold()))


def retrieve(
    dataset: Dataset, *, scope: Scope, query: str, now: datetime,
    revoked_sources: frozenset[SourceRef | str] = frozenset(), limit: int = MAX_HITS,
    recall_seed: str | None = None,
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
    if recall_seed is not None:
        _identifier(recall_seed)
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
        if terms and dataset.semantic_relevance is not None:
            semantic = dataset.semantic_relevance(memory, query)
            if semantic is not None:
                _percentage(semantic)
                relevant = max(relevant, semantic / 100)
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
    # One spontaneous candidate can be brought forward from the same authorized,
    # query-relevant top-20. The seed does not broaden the dataset or read more text.
    # No query terms => deliberate recall only; no unrelated spontaneous memories.
    shortlist = scored[:MAX_HITS]
    if recall_seed is not None and terms and len(shortlist) > 1:
        def selection_order(candidate):
            ident = candidate[1].memory_id
            return hashlib.sha256(json.dumps((recall_seed, ident), ensure_ascii=False).encode()).digest()

        spontaneous = min(shortlist, key=selection_order)
        shortlist = [spontaneous, *(candidate for candidate in shortlist if candidate is not spontaneous)]
    best = shortlist[:limit]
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
    current_state: tuple[str, ...] = (), recent_dialogue: tuple[str, ...] = (),
) -> Context:
    """Reserve CE3 context shares, then redistribute space between whole items.

    Policy/current turn are never truncated; an over-budget mandatory envelope
    is rejected. State and dialogue projections must already be authorized.
    The tokenizer sees the exact compact JSON handed to the adapter.
    """
    limits = context_limit, output_reserve, safety_reserve
    if any(type(value) is not int or value < 0 for value in limits) or not callable(count_tokens):
        raise ValueError("invalid context budget")
    if not isinstance(policy, str) or not isinstance(current_turn, str) or not policy.strip() or not current_turn.strip():
        raise ValueError("policy and current turn are required")
    for section in (current_state, recent_dialogue):
        if type(section) is not tuple or len(section) > MAX_HITS or not all(
            type(item) is str and 0 < len(item) <= _MAX_TEXT for item in section
        ):
            raise ValueError("bounded state and dialogue entries are required")
    budget = context_limit - output_reserve - safety_reserve

    def cost(prompt):
        total = count_tokens(prompt)
        if type(total) is not int or total < 0:
            raise ValueError("token counter must return a nonnegative integer")
        return total

    memories = tuple(islice(hits, MAX_HITS))
    # Mutable selection indices preserve the input ordering after the second pass.
    choices = (current_state, recent_dialogue, memories)
    selected = [set(), set(), set()]

    def projection():
        return tuple(tuple(value for i, value in enumerate(group) if i in chosen)
                     for group, chosen in zip(choices, selected))

    def total_cost():
        state, dialogue, included = projection()
        return cost(_prompt(policy, current_turn, included, state, dialogue))

    tokens = total_cost()
    if tokens > budget:
        raise ValueError("policy and current turn exceed input budget")

    if current_state or recent_dialogue:
        # Reserve sections independently; no unused allowance moves to another
        # section until each gets a first pass. Measure marginal cost against
        # the same exact envelope, so framing and Unicode are counted as sent.
        for group, share in enumerate(_CONTEXT_SHARES[1:4]):
            baseline = tokens
            ceiling = min(budget, baseline + budget * share // 100)
            for i, _ in enumerate(choices[group]):
                selected[group].add(i)
                candidate = total_cost()
                if candidate <= ceiling:
                    tokens = candidate
                else:
                    selected[group].remove(i)

    # Policy (20%) and turn (10%) always get their full content even if they
    # exceed nominal shares. Their unused budget, plus other unused quotas,
    # becomes available for additional items in stable section/retrieval order.
    for group, values in enumerate(choices):
        for i, _ in enumerate(values):
            if i in selected[group]:
                continue
            selected[group].add(i)
            candidate = total_cost()
            if candidate <= budget:
                tokens = candidate
            else:
                selected[group].remove(i)

    state, dialogue, included = projection()
    return Context(policy, current_turn, included, tokens, state, dialogue)
