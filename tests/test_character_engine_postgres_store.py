"""Contract tests with a mocked connection, no PostgreSQL server or credentials."""

import unittest
from unittest.mock import Mock
from uuid import UUID

from modules.character_engine.postgres_store import PostgresStore
from modules.character_engine.store import Conflict, NotFound
from modules.character_engine.package import load_seed
from modules.character_engine.seed_fixture import build_fixture


SCOPE = UUID("00000000-0000-0000-0000-000000000001")
INSTANCE = "00000000000000000000000000000002"


class PostgresStoreContract(unittest.TestCase):
    def setUp(self):
        self.cursor = Mock()
        self.connection = Mock(autocommit=False)
        self.connection.cursor.return_value = self.cursor
        self.store = PostgresStore(lambda: self.connection, scope_id=SCOPE)

    def test_create_commit_uses_scoped_advisory_lock_and_seed_revision(self):
        self.cursor.fetchone.return_value = (0,)
        data = self.store.create("synthetic-char", load_seed(build_fixture()))
        self.assertEqual(data["revision"], 0)
        self.assertEqual(data["state"]["traits"]["trust"]["value"], "98.0000")
        calls = self.cursor.execute.call_args_list
        self.assertIn("pg_advisory_xact_lock", calls[1].args[0])
        self.assertEqual(calls[2].args[1], (str(SCOPE),))
        for statement in calls[3:]:
            self.assertEqual(statement.args[1][:2], (str(SCOPE), str(UUID(data["id"]))))
        self.connection.commit.assert_called_once()
        self.connection.close.assert_called_once()

    def test_scoped_lookup_miss_rolls_back(self):
        self.cursor.fetchone.return_value = None
        with self.assertRaises(NotFound):
            self.store.get(INSTANCE)
        sql, params = self.cursor.execute.call_args.args
        self.assertIn("scope_id=%s::uuid", sql)
        self.assertEqual(params, (str(SCOPE), str(UUID(INSTANCE))))
        self.connection.rollback.assert_called_once()
        self.connection.commit.assert_not_called()

    def test_stale_event_with_conflicting_id_checks_idempotency_first(self):
        self.cursor.fetchone.side_effect = [("synthetic-char", 2, None), ("a" * 64, 1)]
        with self.assertRaisesRegex(Conflict, "event_id_conflict"):
            self.store.event(INSTANCE, {"event_id": "same-event", "expected_revision": 0,
                                        "trait": "trust", "delta": "-2"})
        self.assertIn("FOR UPDATE", self.cursor.execute.call_args_list[1].args[0])
        self.assertIn("FROM ce_receipt", self.cursor.execute.call_args_list[2].args[0])
        self.connection.rollback.assert_called_once()
        self.connection.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
