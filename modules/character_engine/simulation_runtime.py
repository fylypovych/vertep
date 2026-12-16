"""In-memory reference for scoped, atomic CE5 simulation commits.

The caller supplies an already authorized scope and time. No clock reads, I/O,
persistent storage, job execution, delivery, or connection to the turn store.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from threading import RLock

from .simulation import (
    ScheduledCycleDraft,
    SimulationCheckpoint,
    SimulationDraft,
    SimulationPolicy,
    SimulationScope,
    plan_aging_toggle,
    plan_catch_up,
    plan_due_cycles,
)


class SimulationConflict(ValueError):
    """The supplied revision, initialization or idempotency key conflicts."""


class SimulationScopeNotFound(KeyError):
    """No journal was initialized for this exact scope."""


@dataclass(frozen=True)
class SimulationCommand:
    request_id: str
    expected_revision: int
    now: datetime
    policy: SimulationPolicy
    aging_enabled: bool | None = None
    aging_rate: Decimal | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.request_id, str) or not self.request_id.strip() or len(self.request_id) > 160:
            raise ValueError("request_id must be nonempty and bounded")
        if type(self.expected_revision) is not int or self.expected_revision < 0:
            raise ValueError("expected_revision must be a nonnegative integer")
        if not isinstance(self.now, datetime) or self.now.utcoffset() is None:
            raise ValueError("an aware datetime is required")
        object.__setattr__(self, "now", self.now.astimezone(timezone.utc))
        if not isinstance(self.policy, SimulationPolicy):
            raise ValueError("simulation policy is required")
        if self.aging_enabled is not None and type(self.aging_enabled) is not bool:
            raise ValueError("aging_enabled must be boolean")
        if self.aging_rate is not None:
            if self.aging_enabled is None:
                raise ValueError("changing the aging rate requires an explicit aging setting")
            if (not isinstance(self.aging_rate, Decimal) or not self.aging_rate.is_finite()
                    or not 0 <= self.aging_rate <= 100):
                raise ValueError("aging rate must be a finite Decimal from 0 to 100")


@dataclass(frozen=True)
class PendingAgingChange:
    effective_at: datetime
    enabled: bool
    rate: Decimal
    policy: SimulationPolicy


@dataclass(frozen=True)
class SimulationJournalSnapshot:
    scope: SimulationScope
    revision: int
    checkpoint: SimulationCheckpoint
    schedule_cursor: datetime
    pending_aging_change: PendingAgingChange | None
    intervals: tuple[SimulationDraft, ...]
    due_cycles: tuple[ScheduledCycleDraft, ...]


@dataclass(frozen=True)
class SimulationReceipt:
    scope: SimulationScope
    request_id: str
    revision: int
    before: SimulationCheckpoint
    after: SimulationCheckpoint
    schedule_cursor: datetime
    pending_aging_change: PendingAgingChange | None
    intervals: tuple[SimulationDraft, ...]
    due_cycles: tuple[ScheduledCycleDraft, ...]
    has_more: bool
    clock_rollback: bool


@dataclass
class _Journal:
    initial: SimulationCheckpoint
    checkpoint: SimulationCheckpoint
    schedule_cursor: datetime
    revision: int = 0
    pending_aging_change: PendingAgingChange | None = None
    intervals: dict[str, SimulationDraft] = field(default_factory=dict)
    due_cycles: dict[tuple[str, str], ScheduledCycleDraft] = field(default_factory=dict)
    receipts: dict[str, tuple[SimulationCommand, SimulationReceipt]] = field(default_factory=dict)


class InMemorySimulationJournal:
    """Reference transaction boundary. Memory is process-local and not durable.

    Each scope has a single revision, schedule watermark and append-only journal.
    A later durable adapter must emulate this lock's atomic commit of checkpoint,
    drafts and idempotency receipt; nothing here executes due-cycle drafts.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._scopes: dict[SimulationScope, _Journal] = {}

    def initialize(self, scope: SimulationScope, checkpoint: SimulationCheckpoint) -> SimulationJournalSnapshot:
        if not isinstance(scope, SimulationScope) or not isinstance(checkpoint, SimulationCheckpoint):
            raise ValueError("a scope and simulation checkpoint are required")
        with self._lock:
            journal = self._scopes.get(scope)
            if journal is None:
                journal = _Journal(checkpoint, checkpoint, checkpoint.cursor)
                self._scopes[scope] = journal
            elif checkpoint != journal.initial:
                raise SimulationConflict("scope is already initialized")
            return self._snapshot(scope, journal)

    def read(self, scope: SimulationScope) -> SimulationJournalSnapshot:
        with self._lock:
            return self._snapshot(scope, self._get(scope))

    def commit(self, scope: SimulationScope, command: SimulationCommand) -> SimulationReceipt:
        if not isinstance(command, SimulationCommand):
            raise ValueError("a simulation command is required")
        with self._lock:
            journal = self._get(scope)
            prior = journal.receipts.get(command.request_id)
            if prior is not None:
                if prior[0] != command:
                    raise SimulationConflict("request ID reused with a different command")
                return prior[1]
            if command.expected_revision != journal.revision:
                raise SimulationConflict("simulation revision is stale")

            aging_change = None
            if command.aging_enabled is not None:
                rate = journal.checkpoint.aging_rate if command.aging_rate is None else command.aging_rate
                aging_change = PendingAgingChange(command.now, command.aging_enabled, rate, command.policy)
            if journal.pending_aging_change is not None and aging_change != journal.pending_aging_change:
                raise SimulationConflict("continue the pending aging change at its original effective time")

            if aging_change is None:
                plan = plan_catch_up(scope, journal.checkpoint, command.now, command.policy)
            else:
                plan = plan_aging_toggle(scope, journal.checkpoint, aging_change.effective_at,
                                         aging_change.enabled, aging_change.policy, rate=aging_change.rate)
            pending = aging_change if plan.has_more else None
            if plan.before != journal.checkpoint or plan.after.cursor < journal.schedule_cursor:
                raise SimulationConflict("simulation plan moved backwards")

            # Only time covered by this commit may become due. Even a partially
            # processed catch-up cannot draft cycles past its committed cursor.
            watermark = plan.after.cursor
            cycles = plan_due_cycles(scope, journal.schedule_cursor, watermark, command.policy)
            intervals: dict[str, SimulationDraft] = {}
            boundary = plan.before.cursor
            for draft in plan.drafts:
                if (draft.start != boundary or draft.end <= draft.start or draft.end > watermark
                        or draft.draft_id in intervals or draft.draft_id in journal.intervals):
                    raise SimulationConflict("simulation interval is not a new contiguous draft")
                intervals[draft.draft_id] = draft
                boundary = draft.end
            if boundary != watermark:
                raise SimulationConflict("simulation cursor has no corresponding interval")

            due: dict[tuple[str, str], ScheduledCycleDraft] = {}
            for draft in cycles:
                key = (draft.kind, draft.period_key)
                if (key in due or key in journal.due_cycles
                        or not journal.schedule_cursor < draft.due_at <= watermark):
                    raise SimulationConflict("scheduled cycle is not a new eligible period")
                due[key] = draft

            changed = plan.after != journal.checkpoint or pending != journal.pending_aging_change
            receipt = SimulationReceipt(scope, command.request_id, journal.revision + int(changed),
                                        plan.before, plan.after, watermark, pending, tuple(intervals.values()),
                                        tuple(due.values()), plan.has_more, plan.clock_rollback)
            journal.intervals.update(intervals)
            journal.due_cycles.update(due)
            journal.checkpoint = plan.after
            journal.schedule_cursor = watermark
            journal.pending_aging_change = pending
            journal.revision = receipt.revision
            journal.receipts[command.request_id] = (command, receipt)
            return receipt

    def _get(self, scope: SimulationScope) -> _Journal:
        if not isinstance(scope, SimulationScope):
            raise ValueError("a simulation scope is required")
        try:
            return self._scopes[scope]
        except KeyError:
            raise SimulationScopeNotFound("simulation scope is not initialized") from None

    @staticmethod
    def _snapshot(scope: SimulationScope, journal: _Journal) -> SimulationJournalSnapshot:
        return SimulationJournalSnapshot(scope, journal.revision, journal.checkpoint, journal.schedule_cursor,
                                         journal.pending_aging_change, tuple(journal.intervals.values()), tuple(journal.due_cycles.values()))
