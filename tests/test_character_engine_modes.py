"""One real Engine database, two character modes, no live bots or model provider."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
from threading import Thread
import time

import httpx
import pytest

from modules.character_engine.ce5_postgres import TurnLedger
from modules.character_engine.ce5_runtime import TurnProjection, _fingerprint, _scope_key
from modules.character_engine.ce5_support_postgres import SupportLedger
from modules.character_engine.memory import Memory, Scope, SourceRef
from modules.character_engine.modes import CharacterModes, Mode
from modules.character_engine.module_app import Runtime, Server
from modules.character_engine.simulation import SimulationCheckpoint, SimulationPolicy
from modules.character_engine.simulation_runtime import SimulationCommand, SimulationConflict
from modules.character_engine.store import Conflict
from modules.character_engine.turn_service import DispatchClaim, TurnKey

pytest_plugins = ("tests.module_postgres",)
ROOT = Path(__file__).resolve().parents[1]
SKIP = pytest.mark.skipif(os.getenv("VERTEP_CE5_DISPATCH_POSTGRES") != "1",
                         reason="opt in to disposable PostgreSQL mode integration")
START = datetime(2030, 1, 1, tzinfo=timezone.utc)
STATE = {"traits": {"sociability": {"value": "80", "min": "0", "max": "100",
                                    "stability": "50", "protected": False}},
         "values": {}, "preferences": {}, "relationships": {}, "applied_events": []}


@pytest.fixture
def modes_db(request):
    if os.getenv("VERTEP_CE5_DISPATCH_POSTGRES") != "1":
        pytest.skip("opt in to disposable PostgreSQL modes integration")
    import psycopg
    url = request.getfixturevalue("module_postgres")
    with psycopg.connect(url) as conn:
        conn.execute("CREATE SCHEMA mod_character_engine")
        conn.execute("SET search_path=mod_character_engine")
        for path in sorted((ROOT / "modules/character_engine/migrations").glob("m00[1-7]*.sql")):
            conn.execute(path.read_text())
    def connect():
        return psycopg.connect(url, options="-c search_path=mod_character_engine")
    return connect


def test_default_simple_remembers_without_state_evolution(modes_db):
    scope = Scope("instance", "timeline", "person", "actor")
    modes = CharacterModes(modes_db)
    support = SupportLedger(modes_db, brand_id="brand", character_id="hero", scope=scope, mode_aware=True)
    support.create(STATE, policy_revision=0, budget_day=START.date())
    assert modes.current("brand", "hero") == Mode()
    record = Memory("first", scope, "semantic", "interactive", (SourceRef("source", "v1"),), START, START)
    support.put_memory(record, "an approved preference")
    assert [r.text for r in support.retrieve_memory(query="preference", now=START)] == ["an approved preference"]
    with pytest.raises(SimulationConflict, match="pauses simulation"):
        support.initialize_simulation(SimulationCheckpoint(START, aging_enabled=True))
    plan = TurnProjection(0, 0, _scope_key(scope), "hero", _fingerprint(STATE), _fingerprint({}), "op",
                          STATE, {}, (), "", (), (), Mode())
    changed = {**STATE, "traits": {"sociability": {**STATE["traits"]["sociability"], "value": "81"}}}
    with pytest.raises(Conflict, match="cannot_change_character"):
        support.commit(replace(plan, state=changed), budget_day=START.date(), request_digest="a" * 64)
    assert support.commit(plan, budget_day=START.date(), request_digest="a" * 64).revision == 1
    assert support.snapshot().state == STATE


def test_mode_switch_fences_old_dispatch_and_skips_paused_period(modes_db):
    scope = Scope("instance", "timeline", "person", "actor")
    support = SupportLedger(modes_db, brand_id="brand", character_id="hero", scope=scope, mode_aware=True)
    support.create(STATE, policy_revision=0, budget_day=START.date())
    modes = CharacterModes(modes_db)
    def resume_at(when):
        with modes_db() as conn:
            conn.execute("UPDATE ce6_character_mode SET advanced_since=%s WHERE brand_id='brand' AND character_id='hero'",
                         (when,))
    advanced = modes.set("brand", "hero", "advanced", expected_epoch=0)
    assert advanced.epoch == 1
    with pytest.raises(Conflict, match="mode_changed"):
        modes.set("brand", "hero", "simple", expected_epoch=0)
    resume_at(START)
    support.initialize_simulation(SimulationCheckpoint(START, aging_enabled=True))
    prior = support.commit_simulation(SimulationCommand("first", 0, START + timedelta(days=1), SimulationPolicy("v1")))
    assert prior.after.age_elapsed_days == Decimal(1)
    assert modes.set("brand", "hero", "simple", expected_epoch=1).epoch == 2
    with pytest.raises(SimulationConflict, match="pauses simulation"):
        support.commit_simulation(SimulationCommand("paused", prior.revision, START + timedelta(days=20),
                                                    SimulationPolicy("v1")))
    assert support.simulation_snapshot().checkpoint == prior.after
    assert modes.set("brand", "hero", "advanced", expected_epoch=2).epoch == 3
    resume = START + timedelta(days=30)
    resume_at(resume)
    out = support.commit_simulation(SimulationCommand("next", prior.revision, resume + timedelta(days=1),
                                                      SimulationPolicy("v1")))
    assert out.before.cursor == resume and out.after.age_elapsed_days == Decimal(2)
    assert all(interval.start >= resume for interval in out.intervals)
    key = TurnKey(scope, "brand", "hero", "late")
    claim = DispatchClaim(key, "a" * 64, 0, 0, int(time.time()) + 30, Mode())
    assert not support.reserve_dispatch(claim)
    assert modes.current("other", "hero") == Mode()


def test_mode_endpoint_only_accepts_scoped_admin(modes_db):
    ledger = TurnLedger(modes_db, brand_id="brand", character_id="hero",
                        scope=Scope("instance", "timeline", "person", "actor"))
    ledger.create(STATE, policy_revision=0, budget_day=START.date())
    token = b"fixture-token-abcdef123456789012345678"
    modes = CharacterModes(modes_db)
    with Server(("127.0.0.1", 0), token=token, ui=b"fixture", runtime=Runtime(connect=modes_db, modes=modes)) as server:
        listener = Thread(target=server.serve_forever)
        listener.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/modes/brand/hero"
            admin = {"x-vertep-module-token": token.decode(), "x-vertep-role": "admin",
                     "x-vertep-user": "fixture", "x-vertep-brands": "brand"}
            change = {"mode": "advanced", "expected_epoch": 0}
            assert httpx.put(url, json=change).status_code == 401
            assert httpx.put(url, json=change, headers={**admin, "x-vertep-role": "moderator"}).status_code == 403
            assert httpx.put(url, json=change, headers={**admin, "x-vertep-brands": "other"}).status_code == 403
            assert httpx.get(url, headers=admin).json() == {"mode": "simple", "epoch": 0}
            assert httpx.put(url, json=change, headers=admin).json() == {"mode": "advanced", "epoch": 1}
            assert httpx.put(url, json=change, headers=admin).status_code == 409
        finally:
            server.shutdown()
            listener.join()


def test_advanced_plain_ticks_finish_pending_aging_toggle(modes_db):
    scope = Scope("instance", "timeline", "person", "actor")
    support = SupportLedger(modes_db, brand_id="brand", character_id="hero", scope=scope, mode_aware=True)
    support.create(STATE, policy_revision=0, budget_day=START.date())
    CharacterModes(modes_db).set("brand", "hero", "advanced", expected_epoch=0)
    support.initialize_simulation(SimulationCheckpoint(START, aging_enabled=True))
    boundary = START + timedelta(hours=5)
    limited = SimulationPolicy("bounded-toggle", max_segments=1)
    first = support.commit_simulation(SimulationCommand("toggle", 0, boundary, limited, aging_enabled=False))
    assert first.pending_aging_change is not None

    with pytest.raises(SimulationConflict, match="predates pending"):
        support.commit_simulation(SimulationCommand("premature", first.revision, START, limited))
    later = boundary + timedelta(hours=2)
    result = first
    for i in range(10):
        if result.pending_aging_change is None:
            break
        result = support.commit_simulation(SimulationCommand(
            f"continue-{i}", result.revision, later, SimulationPolicy("ordinary-tick")
        ))
    assert result.pending_aging_change is None
    assert result.after.cursor == boundary and not result.after.aging_enabled
    resumed = support.commit_simulation(SimulationCommand("normal", result.revision, later, limited))
    assert resumed.after.cursor > boundary
    assert resumed.after.age_elapsed_days == result.after.age_elapsed_days
