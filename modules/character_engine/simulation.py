"""Pure CE5 simulation and calendar drafts; no I/O, persistence or delivery.

The persistence owner must compare-and-swap the checkpoint and append drafts
atomically. Drafts remain simulations, not character canon or external actions.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

_UTC_MIN = datetime.min.replace(tzinfo=timezone.utc)
_HOUR = timedelta(hours=1)
_AGE_CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)
_MICROSECONDS_PER_DAY = Decimal(86_400_000_000)


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("an aware datetime is required")
    return value.astimezone(timezone.utc)


def _positive_id(value: str) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > 160:
        raise ValueError("nonempty bounded scope IDs and policy version are required")


def _rate(value: Decimal) -> None:
    if not isinstance(value, Decimal) or not value.is_finite() or not 0 <= value <= 100:
        raise ValueError("aging rate must be a finite Decimal from 0 to 100")


@dataclass(frozen=True)
class SimulationScope:
    brand_id: str
    character_id: str
    timeline_id: str

    def __post_init__(self) -> None:
        for value in (self.brand_id, self.character_id, self.timeline_id):
            _positive_id(value)


@dataclass(frozen=True)
class SimulationPolicy:
    version: str
    max_segments: int = 220
    detailed_days: int = 7
    coarse_weeks: int = 52

    def __post_init__(self) -> None:
        _positive_id(self.version)
        for value, maximum in (
            (self.max_segments, 220), (self.detailed_days, 7), (self.coarse_weeks, 52),
        ):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError("simulation policy exceeds bounded limits")


@dataclass(frozen=True)
class SimulationCheckpoint:
    cursor: datetime
    aging_enabled: bool = False
    age_elapsed_days: Decimal = Decimal("0")
    aging_rate: Decimal = Decimal("1")
    # Persist these along with the cursor. An unchanged aging configuration
    # keeps its original anchor across batches to avoid accumulated rounding.
    age_anchor_cursor: datetime | None = field(default=None, repr=False)
    age_anchor_days: Decimal | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "cursor", _utc(self.cursor))
        if type(self.aging_enabled) is not bool:
            raise ValueError("aging_enabled must be boolean")
        _rate(self.aging_rate)
        _days(self.age_elapsed_days)
        if (self.age_anchor_cursor is None) != (self.age_anchor_days is None):
            raise ValueError("aging anchor requires both timestamp and age")
        if self.age_anchor_cursor is not None:
            anchor = _utc(self.age_anchor_cursor)
            _days(self.age_anchor_days)
            if anchor > self.cursor or self.age_anchor_days > self.age_elapsed_days:
                raise ValueError("aging anchor cannot be after current checkpoint")
            object.__setattr__(self, "age_anchor_cursor", anchor)


def _days(value: Decimal | None) -> None:
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise ValueError("elapsed age must be a finite nonnegative Decimal")


Precision = Literal["hourly", "weekly", "summary"]
Activity = Literal["sleep", "personal_routine", "work", "rest", "creative", "unobserved"]


@dataclass(frozen=True)
class SimulationDraft:
    draft_id: str
    start: datetime
    end: datetime
    precision: Precision
    activity: Activity
    kind: Literal["simulated_interval"] = "simulated_interval"


@dataclass(frozen=True)
class SimulationPlan:
    before: SimulationCheckpoint
    after: SimulationCheckpoint
    drafts: tuple[SimulationDraft, ...]
    has_more: bool
    clock_rollback: bool


def _draft_id(
    scope: SimulationScope,
    policy: SimulationPolicy,
    kind: str,
    start: datetime,
    end: datetime,
    qualifier: str,
) -> str:
    fields = [scope.brand_id, scope.character_id, scope.timeline_id, policy.version,
              kind, start.isoformat(), end.isoformat(), qualifier]
    return str(uuid5(NAMESPACE_URL, "vertep:character_engine:simulation:" + json.dumps(fields)))


def _prior(value: datetime, delta: timedelta) -> datetime:
    return value - min(delta, value - _UTC_MIN)


def _activity(hour: int) -> Activity:
    if hour < 7 or hour >= 23:
        return "sleep"
    if hour < 9:
        return "personal_routine"
    if hour < 17:
        return "work"
    if hour < 20:
        return "rest"
    return "creative"


def _advance(checkpoint: SimulationCheckpoint, end: datetime) -> SimulationCheckpoint:
    if end == checkpoint.cursor:
        return checkpoint
    anchor = checkpoint.age_anchor_cursor
    if anchor is None:
        anchor, base_age = checkpoint.cursor, checkpoint.age_elapsed_days
    else:
        base_age = checkpoint.age_anchor_days
        assert base_age is not None  # enforced by the checkpoint
    with localcontext(_AGE_CONTEXT):
        age = base_age
        if checkpoint.aging_enabled:
            elapsed = end - anchor
            micros = (elapsed.days * 86_400 + elapsed.seconds) * 1_000_000 + elapsed.microseconds
            age += Decimal(micros) * checkpoint.aging_rate / _MICROSECONDS_PER_DAY
    return replace(checkpoint, cursor=end, age_elapsed_days=age,
                   age_anchor_cursor=anchor, age_anchor_days=base_age)


def plan_catch_up(
    scope: SimulationScope, checkpoint: SimulationCheckpoint, now: datetime, policy: SimulationPolicy,
) -> SimulationPlan:
    """Plan interval drafts in [cursor, now) with a hard, bounded per-call budget."""
    now = _utc(now)
    cursor = checkpoint.cursor
    if now <= cursor:
        return SimulationPlan(checkpoint, checkpoint, (), False, now < cursor)
    detail_start = _prior(now, timedelta(days=policy.detailed_days))
    weekly_start = _prior(detail_start, timedelta(weeks=policy.coarse_weeks))
    drafts: list[SimulationDraft] = []
    while cursor < now and len(drafts) < policy.max_segments:
        if cursor < weekly_start:
            end, precision, activity = weekly_start, "summary", "unobserved"
        elif cursor < detail_start:
            end = cursor + min(timedelta(weeks=1), detail_start - cursor)
            precision, activity = "weekly", "unobserved"
        else:
            to_next_hour = _HOUR - (cursor - cursor.replace(minute=0, second=0, microsecond=0))
            end = cursor + min(to_next_hour, now - cursor)
            precision, activity = "hourly", _activity(cursor.hour)
        drafts.append(SimulationDraft(
            _draft_id(scope, policy, "interval", cursor, end, precision),
            cursor, end, precision, activity,
        ))
        cursor = end
    return SimulationPlan(checkpoint, _advance(checkpoint, cursor), tuple(drafts), cursor < now, False)


def plan_aging_toggle(
    scope: SimulationScope,
    checkpoint: SimulationCheckpoint,
    now: datetime,
    enabled: bool,
    policy: SimulationPolicy,
    *,
    rate: Decimal | None = None,
) -> SimulationPlan:
    """Accrue the old regime before changing it, never applying the change retroactively.

    If catch-up is partial, persist the partial plan and retry using its checkpoint
    and the original effective time. A rollback is a no-op, including the toggle.
    """
    if type(enabled) is not bool:
        raise ValueError("enabled must be boolean")
    new_rate = checkpoint.aging_rate if rate is None else rate
    _rate(new_rate)
    plan = plan_catch_up(scope, checkpoint, now, policy)
    if plan.has_more or plan.clock_rollback:
        return plan
    after = plan.after
    if (after.aging_enabled, after.aging_rate) != (enabled, new_rate):
        after = replace(after, aging_enabled=enabled, aging_rate=new_rate,
                        age_anchor_cursor=after.cursor, age_anchor_days=after.age_elapsed_days)
    return replace(plan, after=after)


CycleKind = Literal["daily_consolidation", "weekly_reflection"]


@dataclass(frozen=True)
class ScheduledCycleDraft:
    draft_id: str
    kind: CycleKind
    period_key: str
    due_at: datetime
    count: int
    precision: Literal["period", "summary"]


def plan_due_cycles(
    scope: SimulationScope, start: datetime, now: datetime, policy: SimulationPolicy,
) -> tuple[ScheduledCycleDraft, ...]:
    """Draft UTC calendar events in (start, now], including bounded missed periods.

    Pass a separate scheduler checkpoint as start; the caller owns its atomic
    update and scoped unique-period persistence. Monday 00:00 UTC closes an ISO
    week. Older missed cycles are one local summary per kind, never notifications.
    """
    start, now = _utc(start), _utc(now)
    if now <= start:
        return ()
    last_date = now.date().toordinal()
    start_date = start.date().toordinal()
    first_recent = max(start_date + 1, _prior(now, timedelta(days=policy.detailed_days)).date().toordinal() + 1)
    drafts: list[ScheduledCycleDraft] = []
    # Ordinal 1 (0001-01-01) was a Monday. The day after the watermark's
    # UTC date is always the first candidate strictly greater than start.
    for kind, step, offset in (("daily_consolidation", 1, 0), ("weekly_reflection", 7, 1)):
        first = start_date + 1
        first += (offset - first) % step
        recent = max(first, first_recent)
        recent += (offset - recent) % step
        # The next matching weekday can be beyond now (or beyond year 9999).
        old_last = min(recent - step, last_date)
        old_last -= (old_last - first) % step
        if old_last >= first:
            oldest = _UTC_MIN + timedelta(days=first - 1)
            latest = _UTC_MIN + timedelta(days=old_last - 1)
            key = oldest.date().isoformat() + ".." + latest.date().isoformat()
            drafts.append(ScheduledCycleDraft(
                _draft_id(scope, policy, kind, oldest, latest, "summary"),
                kind, key, latest, (old_last - first) // step + 1, "summary",
            ))
        for day in range(recent, last_date + 1, step):
            due = _UTC_MIN + timedelta(days=day - 1)
            key = due.date().isoformat()
            drafts.append(ScheduledCycleDraft(
                _draft_id(scope, policy, kind, due, due, "period"),
                kind, key, due, 1, "period",
            ))
    return tuple(sorted(drafts, key=lambda item: (item.due_at, item.kind)))
