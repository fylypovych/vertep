"""Build the signed, exact-CORE Character Engine qualification candidate."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from core.components import sign_package
from core.module.packages import verify_package
from core.module.trust import TrustStore

from . import bundle_source as ce

ROOT = Path(__file__).resolve().parents[3]
MODULE_ROOT = ROOT / "modules/character_engine"
CORE_VERSION = "0.0.5.97"
MODULE_VERSION = "0.0.0.2"
PUBLISHER = "vertep"
KEY_ID = "vertep-modules-1"
SQL_PATHS = (ce.SQL, ce.RUNTIME_SQL, ce.SUPPORT_SQL, ce.DISPATCH_SQL, ce.SESSION_SQL,
             ce.BOT_SQL, ce.MODE_SQL, ce.CONDITION_SQL, ce.CYCLE_SQL, ce.GOAL_SQL, ce.REFLECTION_SQL)


def unsigned_package(image: str, revision: str, core_version: str) -> dict:
    if core_version != CORE_VERSION:
        raise ValueError(f"Character Engine package is qualified only for CORE {CORE_VERSION}")
    ce.validate_characters_dependency(
        ce._read(ROOT / "modules/characters/manifest.yaml", ce.MANIFEST_LIMIT), core_version
    )
    files = {path: ce._read(MODULE_ROOT / path, ce.SQL_LIMIT) for path in SQL_PATHS}
    files[ce.UI] = ce._read(MODULE_ROOT / "extension" / ce.UI, ce.UI_LIMIT)
    hashes = {path: hashlib.sha256(data).hexdigest() for path, data in files.items()}
    qualified = ce.Qualification(
        image=image, source_revision=revision, core_version=core_version, ui_sha256=hashes[ce.UI],
        migration_sha256=hashes[ce.SQL], runtime_migration_sha256=hashes[ce.RUNTIME_SQL],
        support_migration_sha256=hashes[ce.SUPPORT_SQL], character_profile=True,
        dispatch_migration_sha256=hashes[ce.DISPATCH_SQL], session_migration_sha256=hashes[ce.SESSION_SQL],
        bot_migration_sha256=hashes[ce.BOT_SQL], mode_migration_sha256=hashes[ce.MODE_SQL],
        unified_memory=True, condition_migration_sha256=hashes[ce.CONDITION_SQL],
        cycle_migration_sha256=hashes[ce.CYCLE_SQL], goal_migration_sha256=hashes[ce.GOAL_SQL],
        reflection_migration_sha256=hashes[ce.REFLECTION_SQL],
    )
    manifest = {
        **{key: [] for key in ce.EMPTY},
        "schema_version": "2.0", "name": ce.MODULE, "module_id": ce.MODULE, "kind": "application",
        "description": "Character Engine for Vertep", "version": MODULE_VERSION,
        "core_compatibility": {"min": core_version, "max": core_version},
        "placement": {"target": "any", "scaling": "single_owner", "requires_gpu": False},
        "resource_requirements": {"min_vram_mb": 0},
        "api": {"namespace": ce.MODULE, "version": "1.0", "routes": [
            "/status", ce.RUNTIME_ROUTE, ce.CHARACTER_ROUTE, ce.MODE_ROUTE,
        ]},
        "ui": {"entry": ce.UI, "files": {ce.UI: hashes[ce.UI]}, "navigation": [
            {"id": ce.MODULE, "label": "Рушій персонажа", "admin_only": True},
        ]},
        "migrations": [{"id": Path(path).stem, "version": MODULE_VERSION} for path in SQL_PATHS],
        "health": {"self_test": "health", "timeout_seconds": 30},
        "publisher": PUBLISHER, "provenance": {"repository": ce.REPOSITORY, "revision": revision},
        "container": {"image": image, "port": 8080},
        "permissions": [ce.CHARACTER_PERMISSION, ce.PRIVATE_TEXT_PERMISSION, ce.BOT_PERMISSION, ce.MEMORY_PERMISSION],
        "requires": [ce.TEXT_REQUIREMENT, ce.MEMORY_REQUIREMENT],
    }
    raw = ce.build_unsigned(ce.canonical(manifest), files, qualified)
    ce.validate_unsigned(raw, qualified)
    return json.loads(raw)


def verify_candidate(package: dict, trust: TrustStore, image: str, revision: str, core_version: str) -> None:
    """Reject any staging package not tied to these exact source bytes and release."""
    if set(package) != {"manifest", "files", "signature", "signer"} or package.get("signer") != KEY_ID:
        raise ValueError("unexpected Character Engine candidate package or signer")
    verify_package(package, trust)
    expected = unsigned_package(image, revision, core_version)
    if {key: package[key] for key in ("manifest", "files")} != expected:
        raise ValueError("signed Character Engine candidate does not match the exact sources or CORE")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--core-version", required=True)
    parser.add_argument("--signing-key", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        package = unsigned_package(args.image, args.revision, args.core_version)
        package = sign_package(package, ce._read(args.signing_key, 8192), KEY_ID)
        verify_candidate(package, TrustStore.from_root(ROOT / "config/module-trust"),
                         args.image, args.revision, args.core_version)
        with args.out.open("xb") as output:
            output.write(ce.canonical(package) + b"\n")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
