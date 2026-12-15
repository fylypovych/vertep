"""Ephemeral signed two-module lifecycle qualification; no OCI pulls."""
import base64
from dataclasses import replace
import hashlib
import json
import os

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
import pytest

from core.module.data import ModuleDatabase
from core.module.lifecycle import ModuleLifecycle, migration_sources
from core.module.manifest import ModuleManifest
from core.module.packages import ModulePackages
from core.module.trust import Publisher, TrustStore
from modules.character_engine.packaging import bundle_source as bundle
from modules.character_engine.condition import ConditionLedger, Indicator
from modules.character_engine.memory import Scope
from modules.character_engine.cycle_journal import CycleJournal
from modules.character_engine.goals import GoalLedger
from modules.character_engine.simulation import SimulationCheckpoint, SimulationPolicy
from modules.character_engine.simulation_runtime import SimulationCommand
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from runpy import run_path

CHARACTERS = Path(__file__).resolve().parents[1] / "modules/characters"
characters_package = run_path(str(CHARACTERS / "build.py"))["package"]
from tests.test_character_engine_bundle_source import manifest, qualification

pytest_plugins = ("tests.module_postgres",)


@pytest.mark.skipif(os.getenv("VERTEP_CE5_DISPATCH_POSTGRES") != "1", reason="requires disposable PostgreSQL")
def test_signed_two_mode_packages_and_restore(module_postgres, tmp_path):
    import psycopg
    root = CHARACTERS.parent / "character_engine"
    ui = (root / "extension/index.html").read_bytes()
    migration_ids = [bundle.MIGRATION_ID, bundle.RUNTIME_MIGRATION_ID, bundle.SUPPORT_MIGRATION_ID,
                     bundle.DISPATCH_MIGRATION_ID, bundle.SESSION_MIGRATION_ID, bundle.BOT_MIGRATION_ID,
                     bundle.MODE_MIGRATION_ID, bundle.CONDITION_MIGRATION_ID, bundle.CYCLE_MIGRATION_ID, bundle.GOAL_MIGRATION_ID,
                     bundle.REFLECTION_MIGRATION_ID]
    paths = [f"migrations/{name}.sql" for name in migration_ids]
    files = {bundle.UI: ui, **{path: (root / path).read_bytes() for path in paths}}
    digests = [hashlib.sha256(files[path]).hexdigest() for path in paths]
    q = replace(qualification(), ui_sha256=hashlib.sha256(ui).hexdigest(),
                migration_sha256=digests[0], runtime_migration_sha256=digests[1],
                support_migration_sha256=digests[2], dispatch_migration_sha256=digests[3],
                session_migration_sha256=digests[4], bot_migration_sha256=digests[5],
                mode_migration_sha256=digests[6], unified_memory=True, condition_migration_sha256=digests[7], cycle_migration_sha256=digests[8], goal_migration_sha256=digests[9],
                reflection_migration_sha256=digests[10])
    data = manifest(q)
    data["api"]["routes"] += [bundle.RUNTIME_ROUTE, bundle.MODE_ROUTE]
    data["migrations"] = [{"id": name, "version": data["version"]} for name in migration_ids]
    data["requires"] = [dict(bundle.TEXT_REQUIREMENT), dict(bundle.MEMORY_REQUIREMENT)]
    data["permissions"] = [bundle.PRIVATE_TEXT_PERMISSION, bundle.BOT_PERMISSION, bundle.MEMORY_PERMISSION]
    raw = bundle.build_unsigned(bundle.canonical(data), files, q)
    key = Ed25519PrivateKey.generate()
    signer = "synthetic-539-staging"
    pub = key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    trust = TrustStore({"fixture": Publisher("fixture", {signer: pub}, [bundle.REPOSITORY])})
    store = ModulePackages(tmp_path / "trust", trust, {"core_runtime": q.core_version})
    engine = {**json.loads(raw), "signer": signer, "signature": base64.b64encode(key.sign(raw)).decode()}
    characters = characters_package("0.0.4.24", q.image, key, signer, "fixture", bundle.REPOSITORY)
    db = ModuleDatabase(module_postgres)
    life = ModuleLifecycle(tmp_path / "lifecycle", store.verify, database=db,
                           system_versions={"core_runtime": q.core_version})
    for module, package in (("characters", characters), ("character_engine", engine)):
        assert life.install(package)["state"] == "INSTALLED"
        assert life.activate(module)["state"] == "ACTIVE"
    with psycopg.connect(module_postgres) as conn:
        conn.execute("INSERT INTO mod_characters.characters(id,name,owner_brand_id) VALUES ('hero','Hero','brand')")
        conn.execute("""INSERT INTO mod_characters.character_conversation_memory
            (character_id,owner_brand_id,conversation_digest,item_id,body,occurred_at)
            VALUES ('hero','brand',repeat('a',64),repeat('b',64),'synthetic note',NOW())""")
        conn.execute("""INSERT INTO mod_character_engine.ce6_character_mode
            (brand_id,character_id,mode,epoch,advanced_since) VALUES ('brand','hero','advanced',3,NOW())""")
    condition = ConditionLedger(lambda: psycopg.connect(module_postgres, options="-c search_path=mod_character_engine"),
                                brand_id="brand", character_id="hero",
                                scope=Scope("engine", "fixture-context", "person", "hero"))
    now = datetime.now(timezone.utc)
    condition.create({"traits": {}, "values": {}, "preferences": {}, "relationships": {}, "applied_events": []},
                     policy_revision=0, budget_day=now.date())
    condition.initialize_condition({("physical", "energy"): Indicator(Decimal(70), Decimal(50), Decimal(2))}, now=now)
    cycles = CycleJournal(lambda: psycopg.connect(module_postgres, options="-c search_path=mod_character_engine"),
                          brand_id="brand", character_id="hero",
                          scope=Scope("engine", "fixture-context", "person", "hero"), mode_aware=True)
    cycles.initialize_simulation(SimulationCheckpoint(now))
    future = now + timedelta(days=2)
    receipt = cycles.commit_simulation(SimulationCommand("test-cycle", 0, future, SimulationPolicy("fixture")))
    for cycle in receipt.due_cycles:
        cycles.record_cycle(receipt.request_id, cycle.draft_id, now=future)
    goals = GoalLedger(lambda: psycopg.connect(module_postgres, options="-c search_path=mod_character_engine"),
                       brand_id="brand", character_id="hero",
                       scope=Scope("engine", "fixture-context", "person", "hero"))
    goals.create_goal("fictional", title="Learn a fictional song", horizon="short", priority=25)
    for module, package in (("characters", characters), ("character_engine", engine)):
        before = db.export(module)
        manifest_data = ModuleManifest.from_dict(package["manifest"])
        db.restore(module, before, migration_sources(package, manifest_data),
                   schema=f"restore_{module}")
        assert db.export(module, f"restore_{module}")["tables"] == before["tables"]
