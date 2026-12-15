from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext

import unittest

from modules.character_engine.simulation import (
    SimulationCheckpoint,
    SimulationPolicy,
    SimulationScope,
    plan_aging_toggle,
    plan_catch_up,
    plan_due_cycles,
)

UTC = timezone.utc
ORIGIN = datetime(2026, 12, 1, tzinfo=UTC)
SCOPE = SimulationScope("synthetic-brand", "synthetic-character", "synthetic-timeline")
POLICY = SimulationPolicy("synthetic-policy-1")


class TestCharacterEngineSimulation(unittest.TestCase):
    def test_aware_utc_and_no_replay_after_clock_moves_back(self):
        offset = timezone(timedelta(hours=2))
        before = SimulationCheckpoint(ORIGIN.astimezone(offset), aging_enabled=True)
        assert before.cursor.tzinfo is UTC
        with self.assertRaisesRegex(ValueError, "aware"):
            SimulationCheckpoint(ORIGIN.replace(tzinfo=None))
        with self.assertRaisesRegex(ValueError, "aware"):
            plan_catch_up(SCOPE, before, ORIGIN.replace(tzinfo=None), POLICY)
        first = plan_catch_up(SCOPE, before, ORIGIN + timedelta(hours=2), POLICY)
        rollback = plan_aging_toggle(SCOPE, first.after, ORIGIN + timedelta(hours=1), False, POLICY)
        assert rollback.clock_rollback and rollback.before == rollback.after == first.after
        assert rollback.after.aging_enabled and rollback.drafts == ()
        same = plan_catch_up(SCOPE, first.after, first.after.cursor, POLICY)
        assert not same.clock_rollback and same.after == first.after and not same.drafts
        forward = plan_catch_up(SCOPE, rollback.after, ORIGIN + timedelta(hours=3), POLICY)
        assert forward.drafts[0].start == first.after.cursor
        assert forward.after.age_elapsed_days == Decimal(".125")


    def test_historical_intervals_are_approximate_and_catch_up_is_bounded(self):
        before = SimulationCheckpoint(ORIGIN - timedelta(days=3660))
        now = ORIGIN + timedelta(minutes=19)
        policy = SimulationPolicy("budget-v1", max_segments=11)
        drafts = []
        checkpoint = before
        for _ in range(25):
            plan = plan_catch_up(SCOPE, checkpoint, now, policy)
            assert 0 < len(plan.drafts) <= 11
            assert plan.drafts[0].start == checkpoint.cursor
            assert len({draft.draft_id for draft in plan.drafts}) == len(plan.drafts)
            drafts.extend(plan.drafts)
            checkpoint = plan.after
            if not plan.has_more:
                break
        assert checkpoint.cursor == now
        assert len(drafts) <= 222
        assert len({draft.draft_id for draft in drafts}) == len(drafts)
        assert [draft.precision for draft in drafts].count("summary") == 1
        assert [draft.precision for draft in drafts].count("weekly") == 52
        assert drafts[0].start == before.cursor
        assert all(previous.end == current.start for previous, current in zip(drafts, drafts[1:]))
        for draft in drafts:
            assert draft.kind == "simulated_interval"
            if draft.precision == "hourly":
                assert draft.start >= now - timedelta(days=7)
                assert timedelta(0) < draft.end - draft.start <= timedelta(hours=1)
            else:
                assert draft.activity == "unobserved"


    def test_replay_is_pure_and_ids_change_across_brand_character_timeline_and_policy(self):
        checkpoint = SimulationCheckpoint(ORIGIN)
        now = ORIGIN + timedelta(minutes=30)
        first = plan_catch_up(SCOPE, checkpoint, now, POLICY)
        assert first == plan_catch_up(SCOPE, checkpoint, now.astimezone(timezone(timedelta(hours=-3))), POLICY)
        assert checkpoint.cursor == ORIGIN and checkpoint.age_elapsed_days == 0
        variants = [
            plan_catch_up(SimulationScope("other", SCOPE.character_id, SCOPE.timeline_id), checkpoint, now, POLICY),
            plan_catch_up(SimulationScope(SCOPE.brand_id, "other", SCOPE.timeline_id), checkpoint, now, POLICY),
            plan_catch_up(SimulationScope(SCOPE.brand_id, SCOPE.character_id, "other"), checkpoint, now, POLICY),
            plan_catch_up(SCOPE, checkpoint, now, SimulationPolicy("other")),
            plan_catch_up(SCOPE, checkpoint, now + timedelta(minutes=1), POLICY),
        ]
        assert len({item.drafts[0].draft_id for item in [first, *variants]}) == 6


    def test_aging_only_accrues_in_enabled_segments_and_toggle_closes_before_rate_change(self):
        checkpoint = SimulationCheckpoint(ORIGIN)
        for day, enabled in ((10, True), (12, False), (15, True)):
            checkpoint = plan_aging_toggle(SCOPE, checkpoint, ORIGIN + timedelta(days=day), enabled, POLICY).after
        result = plan_catch_up(SCOPE, checkpoint, ORIGIN + timedelta(days=16), POLICY)
        assert result.after.age_elapsed_days == Decimal("3")
        switch = plan_aging_toggle(SCOPE, result.after, ORIGIN + timedelta(days=17), True, POLICY, rate=Decimal(".5"))
        assert switch.after.age_elapsed_days == Decimal("4")
        assert plan_catch_up(SCOPE, switch.after, ORIGIN + timedelta(days=18), POLICY).after.age_elapsed_days == Decimal("4.5")


    def test_partial_toggle_waits_at_original_rate_and_aging_is_batch_independent(self):
        checkpoint = SimulationCheckpoint(ORIGIN, True, Decimal("0"), Decimal(".7"))
        boundary = ORIGIN + timedelta(hours=2, microseconds=3)
        policy = SimulationPolicy(POLICY.version, max_segments=1)
        first = plan_aging_toggle(SCOPE, checkpoint, boundary, False, policy)
        assert first.has_more and first.after.aging_enabled
        second = plan_aging_toggle(SCOPE, first.after, boundary, False, policy)
        assert second.has_more and second.after.aging_enabled
        with localcontext() as context:
            context.prec = 7
            last = plan_aging_toggle(SCOPE, second.after, boundary, False, policy)
        single = plan_aging_toggle(SCOPE, checkpoint, boundary, False, POLICY)
        assert not last.has_more and not last.after.aging_enabled
        assert last.after == single.after
        assert first.drafts + second.drafts + last.drafts == single.drafts


    def test_scheduler_has_stable_utc_periods_and_bounded_missed_cycle_summaries(self):
        # 7 Dec 2026 is Monday. The start boundary is excluded, the end is included.
        sunday = datetime(2026, 12, 6, tzinfo=UTC)
        monday = sunday + timedelta(days=1)
        short = plan_due_cycles(SCOPE, sunday, monday, POLICY)
        assert [(item.kind, item.due_at, item.count, item.precision) for item in short] == [
            ("daily_consolidation", monday, 1, "period"),
            ("weekly_reflection", monday, 1, "period"),
        ]
        assert plan_due_cycles(SCOPE, monday, sunday, POLICY) == ()
        assert plan_due_cycles(SCOPE, sunday, monday - timedelta(microseconds=1), POLICY) == ()
        missed = plan_due_cycles(SCOPE, sunday - timedelta(days=1000), monday, POLICY)
        assert len(missed) <= 10
        assert sum(item.count for item in missed if item.kind == "daily_consolidation") == 1001
        assert [item for item in missed if item.precision == "summary" and item.kind == "weekly_reflection"]
        assert missed[-2:] == short
        assert {item.draft_id for item in short}.isdisjoint({
            item.draft_id for item in plan_due_cycles(SimulationScope("B", "C", "T"), sunday, monday, POLICY)
        })


    def test_rejects_unbounded_policy(self):
        for kwargs in ({"max_segments": 221}, {"detailed_days": 8}, {"coarse_weeks": 53}, {"max_segments": True}):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, "bounded"):
                SimulationPolicy("v1", **kwargs)

    def test_rejects_invalid_rate(self):
        for rate in (Decimal("NaN"), Decimal("Infinity"), Decimal("-1"), Decimal("101"), 1):
            with self.subTest(rate=rate), self.assertRaisesRegex(ValueError, "aging rate"):
                SimulationCheckpoint(ORIGIN, aging_rate=rate)
