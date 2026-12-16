"""CE5 ledger data/transaction boundary with a synthetic DB-API fixture."""

from datetime import date
import unittest
from unittest.mock import Mock

from modules.character_engine.ce5_postgres import TurnLedger
from modules.character_engine.ce5_runtime import TurnProjection, _fingerprint, _scope_key
from modules.character_engine.memory import Scope
from modules.character_engine.store import Conflict


class TurnLedgerTests(unittest.TestCase):
    def setUp(self):
        self.cursor = Mock(rowcount=1)
        self.connection = Mock(autocommit=False)
        self.connection.cursor.return_value = self.cursor
        self.connect = Mock(return_value=self.connection)
        self.scope = Scope("lab-instance", "lab-timeline", "lab-principal", "lab-actor")
        self.ledger = TurnLedger(self.connect, brand_id="lab-brand", character_id="lab-character",
                                 scope=self.scope)
        self.day = date(2030, 1, 1)
        self.request = _fingerprint({"fixture_request": 1})
        self.state = {"traits": {}, "values": {}, "preferences": {}, "relationships": {}, "applied_events": []}
        self.base_row = (0, 4, '{"traits":{},"values":{},"preferences":{},"relationships":{},"applied_events":[]}',
                         "{}", self.day)

    def plan(self, scope=None):
        return TurnProjection(
            expected_revision=0, expected_policy_revision=4,
            scope_digest=_scope_key(scope or self.scope), character_id="lab-character",
            base_state_digest=_fingerprint(self.state), base_spent_digest=_fingerprint({}),
            operation_id="turn-1", state=self.state, spent={}, changes=(),
            reply="not persisted", observations=(), intents=(),
        )

    def test_scoped_revision_then_receipt_commit_atomically(self):
        self.cursor.fetchone.side_effect = [self.base_row, None]
        receipt = self.ledger.commit(self.plan(), budget_day=self.day, request_digest=self.request)
        self.assertEqual((receipt.revision, receipt.replayed), (1, False))
        calls = self.cursor.execute.call_args_list
        self.assertIn("actor_id=%s FOR UPDATE", calls[1].args[0])
        self.assertIn("UPDATE ce5_snapshot", calls[3].args[0])
        self.assertIn("INSERT INTO ce5_turn_receipt", calls[4].args[0])
        self.assertNotIn("not persisted", str(calls))
        self.connection.commit.assert_called_once()

    def test_matching_receipt_does_not_reapply_state_or_recheck_stale_revision(self):
        row_after = (1, *self.base_row[1:])
        self.cursor.fetchone.side_effect = [row_after, (self.request, "b" * 64, 1)]
        replay = self.ledger.commit(self.plan(), budget_day=self.day, request_digest=self.request)
        self.assertTrue(replay.replayed)
        self.assertEqual(self.cursor.execute.call_count, 3)

    def test_foreign_scope_never_opens_connection(self):
        foreign = Scope("lab-instance", "other-timeline", "lab-principal", "lab-actor")
        with self.assertRaises(ValueError):
            self.ledger.commit(self.plan(foreign), budget_day=self.day, request_digest=self.request)
        self.connect.assert_not_called()

    def test_cas_failure_rolls_back_without_receipt(self):
        self.cursor.fetchone.side_effect = [self.base_row, None]
        self.cursor.rowcount = 0
        with self.assertRaisesRegex(Conflict, "revision_conflict"):
            self.ledger.commit(self.plan(), budget_day=self.day, request_digest=self.request)
        self.assertEqual(self.cursor.execute.call_count, 4)
        self.connection.commit.assert_not_called()
        self.connection.rollback.assert_called_once()


if __name__ == "__main__":
    unittest.main()
