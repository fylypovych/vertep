from datetime import datetime, timedelta, timezone
import os
from pathlib import Path

import pytest

from modules.character_engine.goals import GoalLedger
from modules.character_engine.memory import Scope
from modules.character_engine.modes import CharacterModes
from modules.character_engine.store import Conflict, NotFound
from tests.module_postgres import module_postgres  # noqa: F401

DAY = datetime(2030, 1, 1, tzinfo=timezone.utc)
EMPTY = {"traits": {}, "values": {}, "preferences": {}, "relationships": {}, "applied_events": []}


@pytest.mark.skipif(os.getenv("VERTEP_CE5_DISPATCH_POSTGRES") != "1", reason="opt in to disposable PostgreSQL")
def test_owner_goals_are_scoped_monotonic_and_simple_mode_is_read_only(module_postgres):
    import psycopg
    with psycopg.connect(module_postgres) as conn:
        conn.execute("CREATE SCHEMA mod_character_engine")
        conn.execute("SET search_path=mod_character_engine")
        migrations = Path(__file__).resolve().parents[1] / "modules/character_engine/migrations"
        for path in sorted(migrations.glob("m0[01][0-9]*.sql")):
            conn.execute(path.read_text())
    connect = lambda: psycopg.connect(module_postgres, options="-c search_path=mod_character_engine")
    def ledger(principal):
        return GoalLedger(connect, brand_id="brand", character_id="hero",
                          scope=Scope("instance", "timeline", principal, "actor"))
    for principal in ("one", "two"):
        ledger(principal).create(EMPTY, policy_revision=0, budget_day=DAY.date())
    modes, owner = CharacterModes(connect), ledger("one")
    with pytest.raises(Conflict, match="simple mode"):
        owner.create_goal("routine", title="Daily routine", horizon="short", priority=60)
    modes.set("brand", "hero", "advanced", expected_epoch=0)
    deadline = DAY.astimezone(timezone(timedelta(hours=2)))
    original = owner.create_goal("routine", title="Daily routine", horizon="short", priority=60, deadline=deadline)
    assert original.deadline == DAY and original.deadline.tzinfo == timezone.utc
    with pytest.raises(NotFound):
        ledger("two").read_goal("routine")
    owner.create_goal("project", title="Finish project", horizon="long", priority=90)
    assert [g.goal_id for g in owner.list_goals()] == ["project", "routine"]
    with pytest.raises(ValueError):
        owner.create_goal("invalid", title="Invalid", horizon="long", priority=True)
    mid = owner.advance_goal("routine", expected_revision=0, progress=50, status="active")
    assert ledger("one").read_goal("routine") == mid
    with pytest.raises(Conflict, match="stale"):
        owner.advance_goal("routine", expected_revision=0, progress=75, status="active")
    with pytest.raises(Conflict, match="decreasing"):
        owner.advance_goal("routine", expected_revision=1, progress=25, status="active")
    with pytest.raises(ValueError):
        owner.advance_goal("routine", expected_revision=1, progress=90, status="completed")
    modes.set("brand", "hero", "simple", expected_epoch=1)
    assert owner.read_goal("routine") == mid
    with pytest.raises(Conflict, match="simple mode"):
        owner.advance_goal("routine", expected_revision=1, progress=100, status="completed")
    modes.set("brand", "hero", "advanced", expected_epoch=2)
    end = owner.advance_goal("routine", expected_revision=1, progress=100, status="completed")
    assert end.status == "completed" and end.revision == 2
    with pytest.raises(Conflict, match="terminal"):
        owner.advance_goal("routine", expected_revision=2, progress=100, status="completed", priority=80)
    assert owner.snapshot().state == EMPTY
