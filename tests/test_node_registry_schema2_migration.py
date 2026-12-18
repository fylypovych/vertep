"""Exercise the approved registry migration on disposable PostgreSQL only."""
from pathlib import Path

import pytest

from tests.module_postgres import module_postgres  # noqa: F401


def test_node_registry_migration_preserves_ids_credentials_and_explicit_grants(module_postgres):
    import psycopg

    db = Path(__file__).resolve().parents[1] / "db"
    migration = (db / "014_retire_node_roles.sql").read_text(encoding="utf-8")
    with psycopg.connect(module_postgres, autocommit=True) as connection:
        for name in ("006_node_registry.sql", "009_node_registration_push_token.sql",
                     "012_node_runtime_status.sql"):
            connection.execute((db / name).read_text(encoding="utf-8"))

        connection.execute("""
            INSERT INTO registered_nodes
                (node_id, role, capabilities, version, secret_hash, status,
                 credential_generation, certificate_serial, runtime_status)
            VALUES ('explicit-worker', 'worker', '["image_generation"]', '0.0.6.7',
                    'test-hash-1', 'READY', 3, '0A', 'ONLINE'),
                   ('old-node', 'text', '["text_generation"]', '0.0.6.7',
                    'test-hash-2', 'READY', 4, '0B', 'ONLINE')
        """)
        connection.execute("""
            INSERT INTO node_registration_tokens(token_hash, role, expires_at)
            VALUES ('test-offer-1', 'worker', now() + interval '20 minutes'),
                   ('test-offer-2', 'text', now() + interval '20 minutes')
        """)

        with pytest.raises(psycopg.Error, match="administrator review"):
            connection.execute(migration)
        assert connection.execute("""
            SELECT node_id, role, capabilities, credential_generation, certificate_serial, status
            FROM registered_nodes ORDER BY node_id
        """).fetchall() == [
            ("explicit-worker", "worker", ["image_generation"], 3, "0A", "READY"),
            ("old-node", "text", ["text_generation"], 4, "0B", "READY"),
        ]
        assert connection.execute("""
            SELECT count(*) FROM node_registration_tokens WHERE expires_at > now()
        """).fetchone() == (2,)

        # An administrator has resolved the one ambiguous test record.
        connection.execute("UPDATE registered_nodes SET capabilities='[]' WHERE node_id='old-node'")
        connection.execute(migration)
        connection.execute(migration)  # safe retry after a migration receipt interruption

        assert connection.execute("""
            SELECT node_id, capabilities, credential_generation, certificate_serial, status,
                   secret_hash, runtime_status
            FROM registered_nodes ORDER BY node_id
        """).fetchall() == [
            ("explicit-worker", ["image_generation"], 3, "0A", "READY", "test-hash-1", "PENDING_SELF_TEST"),
            ("old-node", [], 4, "0B", "READY", "test-hash-2", "PENDING_SELF_TEST"),
        ]
        assert connection.execute("""
            SELECT token_hash, expires_at > now()
            FROM node_registration_tokens ORDER BY token_hash
        """).fetchall() == [("test-offer-1", True), ("test-offer-2", False)]
        assert connection.execute("""
            SELECT count(*) FROM information_schema.columns
            WHERE table_name IN ('registered_nodes', 'node_registration_tokens') AND column_name = 'role'
        """).fetchone() == (0,)
