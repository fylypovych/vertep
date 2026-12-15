from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path

import pytest

from modules.character_engine.condition import ConditionLedger, Indicator
from modules.character_engine.memory import Scope
from modules.character_engine.modes import CharacterModes
from modules.character_engine.store import Conflict, NotFound
from tests.module_postgres import module_postgres  # noqa: F401

BASE = datetime(2030, 1, 1, tzinfo=timezone.utc)
EMPTY = {"traits": {}, "values": {}, "preferences": {}, "relationships": {}, "applied_events": []}
JOY = ("emotion", "joy")
ANGER = ("emotion", "anger")
ENERGY = ("physical", "energy")
D = Decimal
PROFILE = {
    JOY: Indicator(D(80), D(20), D(2)),
    ANGER: Indicator(D(90), D(30), D(1)),
    ENERGY: Indicator(D(20), D(60), D(2)),
}


@pytest.fixture
def database(request):
    if os.getenv("VERTEP_CE5_DISPATCH_POSTGRES") != "1":
        pytest.skip("opt in to disposable PostgreSQL condition integration")
    import psycopg
    url = request.getfixturevalue("module_postgres")
    with psycopg.connect(url) as conn:
        conn.execute("CREATE SCHEMA mod_character_engine")
        conn.execute("SET search_path=mod_character_engine")
        path = Path(__file__).resolve().parents[1] / "modules/character_engine/migrations"
        for migration in sorted(path.glob("m00[1-8]*.sql")):
            conn.execute(migration.read_text())
    return lambda: psycopg.connect(url, options="-c search_path=mod_character_engine")


def _scoped(db, principal):
    scope = Scope("instance", "timeline", principal, "actor")
    return ConditionLedger(db, brand_id="brand", character_id="hero", scope=scope)


def test_independent_condition_validation():
    for value in (D(-1), D(101), D("NaN"), 80):
        with pytest.raises(ValueError):
            Indicator(value, D(0), D(1))
    with pytest.raises(ValueError):
        Indicator(D(0), D(0), D(0))


def test_condition_is_scoped_persistent_and_decays_independently(database):
    led = _scoped(database, "one")
    for principal in ("one", "two"):
        _scoped(database, principal).create(EMPTY, policy_revision=0, budget_day=BASE.date())
    with pytest.raises(Conflict, match="simple mode"):
        led.initialize_condition(PROFILE, now=BASE)
    CharacterModes(database).set("brand", "hero", "advanced", expected_epoch=0)
    initial = led.initialize_condition(PROFILE, now=BASE)
    assert initial.revision == 0
    with pytest.raises(NotFound):
        _scoped(database, "two").snapshot_condition()

    first = led.advance_condition(expected_revision=0, now=BASE + timedelta(hours=1))
    assert first.indicators[ANGER].value == D(60)
    # A non-UTC timestamp for the same instant maps to the same trusted clock.
    time2 = (BASE + timedelta(hours=2)).astimezone(timezone(timedelta(hours=2)))
    reopened = _scoped(database, "one")
    result = reopened.advance_condition(expected_revision=1, now=time2, impulses={ENERGY: D(80)})
    assert result.indicators[JOY].value == D(50)
    assert result.indicators[ANGER].value == D(45)
    assert result.indicators[ENERGY].value == D(100)
    assert result == reopened.snapshot_condition()
    assert reopened.snapshot().state == EMPTY
    with pytest.raises(Conflict, match="stale"):
        reopened.advance_condition(expected_revision=1, now=time2)
    with pytest.raises(Conflict, match="stale"):
        reopened.advance_condition(expected_revision=2, now=BASE)
    with pytest.raises(ValueError, match="unknown"):
        reopened.advance_condition(expected_revision=2, now=time2, impulses={("emotion", "unspecified"): D(1)})
    assert reopened.snapshot_condition() == result


def test_simple_preserves_state_and_resume_skips_paused_elapsed_time(database):
    led = _scoped(database, "one")
    led.create(EMPTY, policy_revision=0, budget_day=BASE.date())
    modes = CharacterModes(database)
    modes.set("brand", "hero", "advanced", expected_epoch=0)
    baseline = led.initialize_condition(PROFILE, now=BASE)
    modes.set("brand", "hero", "simple", expected_epoch=1)
    resume = BASE + timedelta(days=14)
    with pytest.raises(Conflict, match="simple mode"):
        led.advance_condition(expected_revision=0, now=resume)
    assert led.snapshot_condition() == baseline
    modes.set("brand", "hero", "advanced", expected_epoch=2)
    with database() as conn:
        conn.execute("UPDATE ce6_character_mode SET advanced_since=%s", (resume,))
    changed = led.advance_condition(expected_revision=0, now=resume + timedelta(hours=2))
    assert changed.mode_epoch == 3 and changed.revision == 1
    assert changed.indicators[JOY].value == D(50)  # two hours, not fourteen days
