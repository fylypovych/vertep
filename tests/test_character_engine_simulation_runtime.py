from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from threading import Barrier
import unittest
from unittest.mock import patch

from modules.character_engine.simulation import SimulationCheckpoint, SimulationPolicy, SimulationScope, plan_catch_up
from modules.character_engine.simulation_runtime import (
    InMemorySimulationJournal,
    SimulationCommand,
    SimulationConflict,
    SimulationScopeNotFound,
)

START = datetime(2026, 12, 6, 22, tzinfo=timezone.utc)
MONDAY = START + timedelta(hours=2)
SCOPE = SimulationScope("synthetic-brand", "synthetic-character", "synthetic-timeline")
POLICY = SimulationPolicy("synthetic-policy")


class TestSimulationRuntime(unittest.TestCase):
    def setUp(self):
        self.journal = InMemorySimulationJournal()
        self.start = SimulationCheckpoint(START)
        self.journal.initialize(SCOPE, self.start)

    def test_scoped_initialization_and_separate_revisions_and_idempotency(self):
        command = SimulationCommand("same-key", 0, MONDAY, POLICY)
        first = self.journal.commit(SCOPE, command)
        variants = [
            replace(SCOPE, brand_id="other"),
            replace(SCOPE, character_id="other"),
            replace(SCOPE, timeline_id="other"),
        ]
        for scope in variants:
            with self.assertRaises(SimulationScopeNotFound):
                self.journal.read(scope)
            with self.assertRaises(SimulationScopeNotFound):
                self.journal.commit(scope, command)
            self.journal.initialize(scope, self.start)
            result = self.journal.commit(scope, command)
            self.assertEqual(result.revision, first.revision)
            self.assertNotEqual(result.intervals[0].draft_id, first.intervals[0].draft_id)
            self.assertNotEqual(result.due_cycles[0].draft_id, first.due_cycles[0].draft_id)
        self.assertEqual(self.journal.initialize(SCOPE, self.start).revision, 1)
        with self.assertRaises(SimulationConflict):
            self.journal.initialize(SCOPE, SimulationCheckpoint(MONDAY))

    def test_same_command_replays_original_receipt_after_new_commits(self):
        first = SimulationCommand("first", 0, MONDAY, POLICY)
        old_receipt = self.journal.commit(SCOPE, first)
        later = SimulationCommand("later", 1, MONDAY + timedelta(minutes=5), POLICY)
        self.assertEqual(self.journal.commit(SCOPE, later).revision, 2)
        equivalent_time = first.now.astimezone(timezone(timedelta(hours=2)))
        self.assertIs(self.journal.commit(SCOPE, replace(first, now=equivalent_time)), old_receipt)
        with self.assertRaisesRegex(SimulationConflict, "different command"):
            self.journal.commit(SCOPE, replace(first, expected_revision=2))
        with self.assertRaisesRegex(SimulationConflict, "stale"):
            self.journal.commit(SCOPE, replace(later, request_id="stale"))
        self.assertEqual(len(self.journal.read(SCOPE).intervals), 3)
        self.assertEqual(len(self.journal.read(SCOPE).due_cycles), 2)

    def test_drafts_and_snapshots_cannot_be_modified(self):
        receipt = self.journal.commit(SCOPE, SimulationCommand("one", 0, MONDAY, POLICY))
        before = self.journal.read(SCOPE)
        for obj, attr in ((receipt, "revision"), (receipt.intervals[0], "activity"),
                          (receipt.due_cycles[0], "count"), (before.checkpoint, "cursor")):
            with self.assertRaises(FrozenInstanceError):
                setattr(obj, attr, None)
        self.journal.commit(SCOPE, SimulationCommand("two", 1, MONDAY + timedelta(hours=1), POLICY))
        self.assertEqual(len(before.intervals), 2)
        self.assertEqual(len(self.journal.read(SCOPE).intervals), 3)

    def test_competing_commits_cannot_both_pass_cas(self):
        starts = Barrier(2)

        def commit(request_id):
            starts.wait(timeout=5)
            try:
                return self.journal.commit(SCOPE, SimulationCommand(request_id, 0, MONDAY, POLICY))
            except SimulationConflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as workers:
            receipts = list(workers.map(commit, ("left", "right")))
        self.assertEqual(sum(item is not None for item in receipts), 1)
        self.assertEqual(len(self.journal.read(SCOPE).intervals), 2)
        self.assertEqual(len(self.journal.read(SCOPE).due_cycles), 2)

    def test_partial_toggle_preserves_effective_time_and_due_watermark(self):
        policy = replace(POLICY, max_segments=1)
        at = MONDAY + timedelta(hours=1)
        first = SimulationCommand("toggle-1", 0, at, policy, True, Decimal("2"))
        one = self.journal.commit(SCOPE, first)
        self.assertTrue(one.has_more)
        self.assertIsNotNone(one.pending_aging_change)
        self.assertFalse(one.after.aging_enabled)
        self.assertEqual(one.schedule_cursor, START + timedelta(hours=1))
        self.assertEqual(one.due_cycles, ())
        with self.assertRaisesRegex(SimulationConflict, "pending aging change"):
            self.journal.commit(SCOPE, SimulationCommand("skip", 1, at, policy))
        with self.assertRaisesRegex(SimulationConflict, "pending aging change"):
            self.journal.commit(SCOPE, replace(first, request_id="later", expected_revision=1,
                                              now=at + timedelta(hours=1)))
        two = self.journal.commit(SCOPE, replace(first, request_id="toggle-2", expected_revision=1))
        self.assertTrue(two.has_more)
        self.assertEqual({cycle.kind for cycle in two.due_cycles}, {"daily_consolidation", "weekly_reflection"})
        self.assertEqual(two.schedule_cursor, MONDAY)
        three = self.journal.commit(SCOPE, replace(first, request_id="toggle-3", expected_revision=2))
        self.assertFalse(three.has_more)
        self.assertIsNone(three.pending_aging_change)
        self.assertTrue(three.after.aging_enabled)
        self.assertEqual(three.after.age_elapsed_days, Decimal("0"))
        self.assertEqual(three.due_cycles, ())
        next_day = at + timedelta(days=1)
        four = self.journal.commit(SCOPE, SimulationCommand("next-day", 3, next_day, POLICY))
        self.assertEqual(four.after.age_elapsed_days, Decimal("2"))
        self.assertEqual(len(four.due_cycles), 1)
        self.assertEqual(len(self.journal.read(SCOPE).due_cycles), 3)

    def test_rollback_records_receipt_without_advancing_or_appending(self):
        command = SimulationCommand("rollback", 0, START - timedelta(seconds=1), POLICY, True)
        receipt = self.journal.commit(SCOPE, command)
        self.assertTrue(receipt.clock_rollback)
        self.assertEqual(receipt.revision, 0)
        self.assertEqual(receipt.after, self.start)
        self.assertEqual(receipt.schedule_cursor, START)
        self.assertIsNone(receipt.pending_aging_change)
        self.assertEqual(receipt.intervals, ())
        self.assertEqual(receipt.due_cycles, ())
        self.assertIs(self.journal.commit(SCOPE, command), receipt)

    def test_invalid_draft_leaves_checkpoint_and_receipt_uncommitted(self):
        command = SimulationCommand("new", 0, MONDAY, POLICY)
        valid = plan_catch_up(SCOPE, self.start, MONDAY, POLICY)
        invalid = replace(valid, drafts=(valid.drafts[0], valid.drafts[0]))
        with patch("modules.character_engine.simulation_runtime.plan_catch_up", return_value=invalid):
            with self.assertRaisesRegex(SimulationConflict, "contiguous draft"):
                self.journal.commit(SCOPE, command)
        snapshot = self.journal.read(SCOPE)
        self.assertEqual((snapshot.revision, snapshot.checkpoint, snapshot.intervals, snapshot.due_cycles),
                         (0, self.start, (), ()))
        self.assertEqual(self.journal.commit(SCOPE, command).revision, 1)

    def test_invalid_rate_fails_before_commit(self):
        with self.assertRaises(ValueError):
            SimulationCommand("invalid", 0, MONDAY, POLICY, aging_rate=Decimal("2"))
        with self.assertRaises(ValueError):
            SimulationCommand("invalid", 0, MONDAY, POLICY, True, Decimal("NaN"))
        self.assertEqual(self.journal.read(SCOPE).revision, 0)
