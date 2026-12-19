"""Exercise the approved registry migration on disposable PostgreSQL only."""
from pathlib import Path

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

        connection.execute(migration)
        connection.execute(migration)  # safe retry after a migration receipt interruption

        assert connection.execute("""
            SELECT node_id, capabilities, capabilities_managed, credential_generation, certificate_serial, status,
                   secret_hash, runtime_status
            FROM registered_nodes ORDER BY node_id
        """).fetchall() == [
            ("explicit-worker", ["image_generation"], True, 3, "0A", "READY", "test-hash-1", "PENDING_SELF_TEST"),
            ("old-node", ["text_generation"], False, 4, "0B", "READY", "test-hash-2", "PENDING_SELF_TEST"),
        ]
        assert connection.execute("""
            SELECT token_hash, expires_at > now()
            FROM node_registration_tokens ORDER BY token_hash
        """).fetchall() == [("test-offer-1", True), ("test-offer-2", False)]
        # The new CORE writes no role; the previous one still reads it during a rolling update.
        connection.execute("""INSERT INTO registered_nodes(node_id, version, secret_hash, status)
                              VALUES ('new-node', '0.0.6.16', 'test-hash-3', 'READY')""")
        connection.execute("""INSERT INTO node_registration_tokens(token_hash, expires_at)
                              VALUES ('test-offer-3', now() + interval '20 minutes')""")
        assert connection.execute("SELECT node_id, role FROM registered_nodes ORDER BY node_id").fetchall() == [
            ("explicit-worker", "worker"), ("new-node", "worker"), ("old-node", "text")]
        assert connection.execute(
            "SELECT role FROM node_registration_tokens WHERE token_hash = 'test-offer-3'").fetchone() == ("worker",)


def test_the_release_is_installable_where_rolling_compatibility_is_required():
    """bootstrap.sh requires it everywhere, so a contract release could never be published or installed."""
    import json

    declared = json.loads((Path(__file__).resolve().parents[1] / "db/compatibility.json").read_text())
    assert declared["strategy"] != "contract"
