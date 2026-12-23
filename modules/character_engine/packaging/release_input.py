"""Build the signed Character Engine module package for its independent module release."""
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
# An independent module like Brands and Characters: one package serves this CORE range.
# Not older than the paired Characters candidate supports (its usage endpoint in CORE).
CORE_MIN = "0.0.6.41"
CORE_MAX = "0.0.9.99"
MODULE_VERSION = (MODULE_ROOT / "VERSION").read_text(encoding="utf-8").strip()
PUBLISHER = "vertep"
KEY_ID = "vertep-modules-1"
SQL_PATHS = (ce.SQL, ce.RUNTIME_SQL, ce.SUPPORT_SQL, ce.DISPATCH_SQL, ce.SESSION_SQL,
             ce.BOT_SQL, ce.MODE_SQL, ce.CONDITION_SQL, ce.CYCLE_SQL, ce.GOAL_SQL, ce.REFLECTION_SQL,
             ce.ENGINE_MODE_SQL, ce.CE1_SQL, ce.APPROVAL_SQL)


def unsigned_package(image: str, revision: str) -> dict:
    ce.validate_characters_dependency(
        ce._read(ROOT / "modules/characters/manifest.yaml", ce.MANIFEST_LIMIT), CORE_MIN, CORE_MAX
    )
    ce.validate_text_dependency(
        ce._read(ROOT / "modules/text/manifest.yaml", ce.MANIFEST_LIMIT),
        (ROOT / "VERSION").read_text(encoding="utf-8").strip(),
    )
    files = {path: ce._read(MODULE_ROOT / path, ce.SQL_LIMIT) for path in SQL_PATHS}
    files[ce.UI] = ce._read(MODULE_ROOT / "extension" / ce.UI, ce.UI_LIMIT)
    hashes = {path: hashlib.sha256(data).hexdigest() for path, data in files.items()}
    qualified = ce.Qualification(
        image=image, source_revision=revision, core_version=CORE_MIN, core_max=CORE_MAX, ui_sha256=hashes[ce.UI],
        migration_sha256=hashes[ce.SQL], runtime_migration_sha256=hashes[ce.RUNTIME_SQL],
        support_migration_sha256=hashes[ce.SUPPORT_SQL], character_profile=True,
        dispatch_migration_sha256=hashes[ce.DISPATCH_SQL], session_migration_sha256=hashes[ce.SESSION_SQL],
        bot_migration_sha256=hashes[ce.BOT_SQL], mode_migration_sha256=hashes[ce.MODE_SQL],
        unified_memory=True, condition_migration_sha256=hashes[ce.CONDITION_SQL],
        cycle_migration_sha256=hashes[ce.CYCLE_SQL], goal_migration_sha256=hashes[ce.GOAL_SQL],
        reflection_migration_sha256=hashes[ce.REFLECTION_SQL], engine_mode_migration_sha256=hashes[ce.ENGINE_MODE_SQL],
        ce1_migration_sha256=hashes[ce.CE1_SQL], approval_migration_sha256=hashes[ce.APPROVAL_SQL],
    )
    manifest = {
        **{key: [] for key in ce.EMPTY},
        "schema_version": "2.0", "name": ce.MODULE, "module_id": ce.MODULE, "kind": "application",
        "description": "Character Engine for Vertep", "version": MODULE_VERSION,
        "core_compatibility": {"min": CORE_MIN, "max": CORE_MAX},
        "placement": {"target": "any", "scaling": "single_owner", "requires_gpu": False},
        "resource_requirements": ce.CE1_RESOURCES,
        "api": {"namespace": ce.MODULE, "version": ce.ENGINE_API["version"], "routes": ce.qualified_routes(qualified)},
        "ui": {"entry": ce.UI, "files": {ce.UI: hashes[ce.UI]}, "navigation": [
            {"id": ce.MODULE, "label": "Рушій персонажа", "admin_only": True},
        ]},
        "migrations": [{"id": Path(path).stem, "version": MODULE_VERSION} for path in SQL_PATHS],
        "health": {"self_test": "health", "timeout_seconds": 30},
        "publisher": PUBLISHER, "provenance": {"repository": ce.REPOSITORY, "revision": revision},
        "container": {"image": image, "port": 8080},
        "permissions": [ce.CHARACTER_PERMISSION, ce.PRIVATE_TEXT_PERMISSION, ce.BOT_PERMISSION, ce.MEMORY_PERMISSION],
        "dependencies": [ce.CHARACTERS_DEPENDENCY],
        "provides": [ce.ENGINE_API],
        # Declaring the generic Characters API in "requires" would also
        # authorize direct Gateway invocation. Keep the approved brokers only.
        "requires": [ce.TEXT_REQUIREMENT, ce.MEMORY_REQUIREMENT],
    }
    raw = ce.build_unsigned(ce.canonical(manifest), files, qualified)
    ce.validate_unsigned(raw, qualified)
    return json.loads(raw)


def verify_candidate(package: dict, trust: TrustStore, image: str, revision: str) -> None:
    """Reject any package not tied to these exact source bytes, image and revision."""
    if set(package) != {"manifest", "files", "signature", "signer"} or package.get("signer") != KEY_ID:
        raise ValueError("unexpected Character Engine candidate package or signer")
    verify_package(package, trust)
    expected = unsigned_package(image, revision)
    if {key: package[key] for key in ("manifest", "files")} != expected:
        raise ValueError("signed Character Engine package does not match the exact sources")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--signing-key", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        package = unsigned_package(args.image, args.revision)
        package = sign_package(package, ce._read(args.signing_key, 8192), KEY_ID)
        verify_candidate(package, TrustStore.from_root(ROOT / "config/module-trust"),
                         args.image, args.revision)
        with args.out.open("xb") as output:
            output.write(ce.canonical(package) + b"\n")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
