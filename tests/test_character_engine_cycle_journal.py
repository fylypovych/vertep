from datetime import datetime, timedelta, timezone
import os
from pathlib import Path

import pytest

from modules.character_engine.cycle_journal import CycleJournal
from modules.character_engine.memory import Scope
from modules.character_engine.modes import CharacterModes
from modules.character_engine.simulation import SimulationCheckpoint, SimulationPolicy
from modules.character_engine.simulation_runtime import SimulationCommand
from modules.character_engine.store import Conflict, NotFound
from tests.module_postgres import module_postgres  # noqa: F401

DAY = datetime(2030, 1, 1, tzinfo=timezone.utc)
EMPTY = {"traits": {}, "values": {}, "preferences": {}, "relationships": {}, "applied_events": []}


@pytest.mark.skipif(os.getenv("VERTEP_CE5_DISPATCH_POSTGRES") != "1", reason="opt in to disposable PostgreSQL")
def test_cycle_journals_only_persisted_scoped_due_simulation(module_postgres):
    import psycopg
    with psycopg.connect(module_postgres) as conn:
        conn.execute("CREATE SCHEMA mod_character_engine")
        conn.execute("SET search_path=mod_character_engine")
        migrations = Path(__file__).resolve().parents[1] / "modules/character_engine/migrations"
        for path in sorted(migrations.glob("m00[1-9]*.sql")):
            conn.execute(path.read_text())
    connect = lambda: psycopg.connect(module_postgres, options="-c search_path=mod_character_engine")
    def ledger(principal):
        return CycleJournal(connect, brand_id="brand", character_id="hero",
                            scope=Scope("instance", "timeline", principal, "actor"), mode_aware=True)
    for principal in ("one", "two"):
        ledger(principal).create(EMPTY, policy_revision=0, budget_day=DAY.date())
    modes = CharacterModes(connect)
    modes.set("brand", "hero", "advanced", expected_epoch=0)
    one = ledger("one")
    one.initialize_simulation(SimulationCheckpoint(DAY))
    later = DAY + timedelta(days=1, hours=2)
    simulation = one.commit_simulation(SimulationCommand("batch", 0, later, SimulationPolicy("v1")))
    draft = next(cycle for cycle in simulation.due_cycles if cycle.kind == "daily_consolidation")
    with pytest.raises(NotFound):
        ledger("two").record_cycle("batch", draft.draft_id, now=later)
    with pytest.raises(NotFound):
        one.record_cycle("batch", "unknown", now=later)
    with pytest.raises(Conflict, match="not due"):
        one.record_cycle("batch", draft.draft_id, now=DAY)
    receipt = one.record_cycle("batch", draft.draft_id, now=later)
    assert receipt.coverage == "fictional_simulation_source_batch_only"
    assert sum(value for _, value in receipt.activity_microseconds) == 86400 * 1000000
    assert receipt == ledger("one").record_cycle("batch", draft.draft_id, now=later)
    assert one.snapshot().state == EMPTY
    modes.set("brand", "hero", "simple", expected_epoch=1)
    with pytest.raises(Conflict, match="simple mode"):
        one.record_cycle("batch", draft.draft_id, now=later)
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ce5_cycle_journal").fetchone()[0] == 1
