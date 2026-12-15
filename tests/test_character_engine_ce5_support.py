"""CE5 support storage: wire compatibility, scope fencing and real PG exercise."""

from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from modules.character_engine import memory
from modules.character_engine.ce5_support_postgres import SupportLedger, _command, _receipt, _wire
from modules.character_engine.simulation import SimulationCheckpoint, SimulationPolicy, SimulationScope
from modules.character_engine.simulation_runtime import (
    InMemorySimulationJournal, SimulationCommand, SimulationConflict, SimulationScopeNotFound,
)
from modules.character_engine.store import Conflict
from tests.module_postgres import module_postgres  # noqa: F401

SCOPE = memory.Scope("lab-instance", "lab-timeline", "lab-principal", "lab-actor")
SIM_SCOPE = SimulationScope("lab-brand", "lab-character", SCOPE.timeline_id)
START = datetime(2030, 1, 1, tzinfo=timezone.utc)
STATE = {"traits": {}, "values": {}, "preferences": {}, "relationships": {}, "applied_events": []}


def _ledger(connect, scope=SCOPE):
    return SupportLedger(connect, brand_id=SIM_SCOPE.brand_id, character_id=SIM_SCOPE.character_id, scope=scope)


def _record(scope, ident, version):
    return memory.Memory(ident, scope, "episodic", "simulated", (memory.SourceRef("test-source", version),),
                         START, START)


def test_reference_drafts_roundtrip_without_losing_decimal_anchors_or_pending_change():
    checkpoint = SimulationCheckpoint(START, True, Decimal("3.0001"), Decimal("0.33333333333333333333"))
    command = SimulationCommand("draft-run", 0, START + timedelta(days=1),
                                SimulationPolicy("test-policy", max_segments=1), False, Decimal("0"))
    journal = InMemorySimulationJournal()
    journal.initialize(SIM_SCOPE, checkpoint)
    receipt = journal.commit(SIM_SCOPE, command)
    assert receipt.pending_aging_change is not None
    assert _command(_wire(asdict(command))) == command
    assert _receipt(SIM_SCOPE, _wire(asdict(receipt))) == receipt


def test_foreign_memory_cannot_open_connection():
    connection = Mock()
    foreign = replace(SCOPE, actor_id="different-actor")
    with pytest.raises(ValueError, match="scoped memory"):
        _ledger(connection).put_memory(_record(foreign, "memory-a", "v1"), "synthetic")
    connection.assert_not_called()


def test_revoke_updates_turn_policy_revision_atomically_and_only_once():
    cursor = Mock(rowcount=1)
    cursor.fetchone.return_value = (0, 3, "{}", "{}", START.date())
    connection = Mock(autocommit=False)
    connection.cursor.return_value = cursor
    ledger = _ledger(lambda: connection)
    ledger.revoke_source(memory.SourceRef("source", "v1"))
    statements = [call.args[0] for call in cursor.execute.call_args_list]
    assert "FOR UPDATE" in statements[1]
    assert "INSERT INTO ce5_memory_revocation" in statements[2]
    assert "policy_revision=policy_revision+1" in statements[3]
    connection.commit.assert_called_once()
    cursor.reset_mock()
    connection.reset_mock()
    cursor.rowcount = 0
    ledger.revoke_source(memory.SourceRef("source", "v1"))
    assert cursor.execute.call_count == 3
    connection.commit.assert_called_once()


@pytest.fixture
def support_db(request):
    if os.getenv("VERTEP_CE5_SUPPORT_POSTGRES") != "1":
        pytest.skip("opt in to disposable PostgreSQL support storage integration")
    url = request.getfixturevalue("module_postgres")
    import psycopg
    root = Path(__file__).resolve().parents[1] / "modules/character_engine/migrations"
    with psycopg.connect(url) as connection:
        connection.execute("CREATE SCHEMA mod_character_engine")
        connection.execute("SET search_path=mod_character_engine")
        for migration in ["m001_initial.sql", "m002_ce5_turns.sql", "m003_ce5_support.sql"]:
            connection.execute((root / migration).read_text(encoding="utf-8"))
    return lambda: psycopg.connect(url, options="-c search_path=mod_character_engine")


def test_postgres_reopen_revocation_and_scope_isolation(support_db):
    foreign = replace(SCOPE, actor_id="different-actor")
    first, other = _ledger(support_db), _ledger(support_db, foreign)
    for ledger in (first, other):
        ledger.create(STATE, policy_revision=3, budget_day=START.date())
    for ledger, scope in ((first, SCOPE), (other, foreign)):
        ledger.put_memory(_record(scope, "memory-a", "v1"), "fixture first")
        ledger.put_memory(_record(scope, "memory-b", "v2"), "fixture second")
    first.put_memory(_record(SCOPE, "memory-a", "v1"), "fixture first")
    with pytest.raises(Conflict, match="memory_id_conflict"):
        first.put_memory(_record(SCOPE, "memory-a", "v1"), "different")
    first.revoke_source(memory.SourceRef("test-source", "v1"))
    first.revoke_source(memory.SourceRef("test-source", "v1"))
    first = _ledger(support_db)
    assert first.snapshot().policy_revision == 4
    assert other.snapshot().policy_revision == 3
    assert [hit.text for hit in first.retrieve_memory(query="fixture", now=START)] == ["fixture second"]
    assert {hit.text for hit in other.retrieve_memory(query="fixture", now=START)} == {"fixture first", "fixture second"}
    first.revoke_source("test-source")
    assert first.retrieve_memory(query="fixture", now=START) == ()
    with pytest.raises(Conflict, match="memory_source_revoked"):
        first.put_memory(_record(SCOPE, "memory-c", "v3"), "fixture third")


def test_postgres_simulation_restart_and_idempotent_receipt(support_db):
    ledger = _ledger(support_db)
    ledger.create(STATE, policy_revision=3, budget_day=START.date())
    with pytest.raises(SimulationScopeNotFound):
        ledger.simulation_snapshot()
    baseline = SimulationCheckpoint(START, True, Decimal("0"), Decimal("0.031"))
    simulation = InMemorySimulationJournal()
    simulation.initialize(SIM_SCOPE, baseline)
    assert ledger.initialize_simulation(baseline) == simulation.read(SIM_SCOPE)
    command = SimulationCommand("draft-run", 0, START + timedelta(days=1), SimulationPolicy("test-policy"))
    first = ledger.commit_simulation(command)
    assert first == simulation.commit(SIM_SCOPE, command)
    reopened = _ledger(support_db)
    assert reopened.simulation_snapshot() == simulation.read(SIM_SCOPE)
    assert reopened.commit_simulation(command) == first
    with pytest.raises(SimulationConflict, match="request ID"):
        reopened.commit_simulation(replace(command, now=command.now + timedelta(hours=1)))
    with pytest.raises(SimulationConflict, match="revision"):
        reopened.commit_simulation(replace(command, request_id="other"))
    with pytest.raises(SimulationConflict, match="already initialized"):
        reopened.initialize_simulation(replace(baseline, aging_enabled=False))


def test_migration_single_backend_has_scoped_revocation_and_atomic_rollback(tmp_path):
    if os.getenv("VERTEP_CE5_POSTGRES_SINGLE") != "1":
        pytest.skip("opt in to disposable PostgreSQL single-user SQL")
    import shutil
    import subprocess
    initdb, postgres = shutil.which("initdb"), shutil.which("postgres")
    if not initdb or not postgres or not hasattr(os, "geteuid") or os.geteuid() == 0:
        pytest.skip("local PostgreSQL binaries and non-root Unix account required")
    cluster = tmp_path / "data"
    subprocess.run([initdb, "-D", cluster, "--encoding=UTF8", "--no-locale", "--username=ce5local"],
                   capture_output=True, text=True, timeout=30, check=True)

    def single(sql):
        text = "\n".join(" ".join(i.splitlines()).strip() + ";" for i in sql.split(";") if i.strip()) + "\n"
        run = subprocess.run([postgres, "--single", "-D", cluster, "postgres"], input=text,
                             capture_output=True, text=True, timeout=20, check=True)
        assert "ERROR" not in run.stderr, run.stderr
        return run.stdout

    root = Path(__file__).resolve().parents[1] / "modules/character_engine/migrations"
    begin = "SET search_path=mod_character_engine;"
    versions = ("m001_initial.sql", "m002_ce5_turns.sql", "m003_ce5_support.sql")
    setup = "\n".join(line for name in versions for line in (root / name).read_text(encoding="utf-8").splitlines()
                      if not line.lstrip().startswith("--"))
    single("CREATE SCHEMA mod_character_engine;" + begin + setup)
    out = single(begin + """
        INSERT INTO ce5_snapshot (brand_id,character_id,scope_digest,instance_id,timeline_id,principal_id,
                actor_id,policy_revision,state,budget_day_utc)
        SELECT 'b','c',repeat(a,64),'i','t','p',a,1,
               '{"traits":{},"values":{},"preferences":{},"relationships":{},"applied_events":[]}',DATE '2030-01-01'
            FROM (VALUES ('a'),('b')) AS test(a);
        INSERT INTO ce5_memory SELECT brand_id,character_id,scope_digest,'m','2030-01-01Z',
            '{"provenance":[{"source_id":"s","version":"v1"}]}','fixture' FROM ce5_snapshot;
        INSERT INTO ce5_memory_revocation SELECT brand_id,character_id,scope_digest,'s','v1'
            FROM ce5_snapshot WHERE actor_id='a';
        INSERT INTO ce5_simulation (brand_id,character_id,scope_digest,initial_checkpoint,checkpoint)
            SELECT brand_id,character_id,scope_digest,'{}','{}' FROM ce5_snapshot;
        BEGIN;
        UPDATE ce5_simulation SET revision=1 WHERE scope_digest=repeat('a',64);
        INSERT INTO ce5_simulation_receipt SELECT brand_id,character_id,scope_digest,'r',0,1,'{}','{}'
            FROM ce5_simulation WHERE scope_digest=repeat('a',64);
        ROLLBACK;
        SELECT CASE WHEN count(*)=2 THEN 'ATOMIC_ROLLBACK_PASS' ELSE 'UNEXPECTED_REVISION' END
            FROM ce5_simulation WHERE revision=0;
        SELECT CASE WHEN count(*)=0 THEN 'ATOMIC_RECEIPT_PASS' ELSE 'UNEXPECTED_RECEIPT' END
            FROM ce5_simulation_receipt;
        SELECT CASE WHEN count(*)=1 THEN 'REVOCATION_SCOPE_PASS' ELSE 'UNEXPECTED_VISIBILITY' END
            FROM ce5_memory m WHERE NOT EXISTS (
                SELECT 1 FROM jsonb_array_elements(m.metadata->'provenance') AS source
                JOIN ce5_memory_revocation r ON r.brand_id=m.brand_id AND r.character_id=m.character_id
                    AND r.scope_digest=m.scope_digest AND r.source_id=source->>'source_id'
                    AND (r.source_version='' OR r.source_version=source->>'version'));
    """)
    assert all(marker in out for marker in ("ATOMIC_ROLLBACK_PASS", "ATOMIC_RECEIPT_PASS", "REVOCATION_SCOPE_PASS"))
