"""Check the local Character Engine package source, never build a release."""

import argparse
import json
from pathlib import Path

from core.module.manifest import ModuleManifest

SOURCE = Path(__file__).with_name("module-manifest.source.json")
CONTRACT_COMMIT = "41c59596fa50acd76331b90a804075e5ab1d2826"
PENDING_FIELDS = {
    "version", "core_compatibility", "api", "ui", "permissions",
    "health", "publisher", "provenance", "container",
}
EMPTY_FIELDS = {
    "capabilities", "dependencies", "provides", "requires",
    "secret_refs", "migrations", "services",
}
FIXED_FIELDS = {
    "schema_version": "2.0",
    "name": "character_engine",
    "module_id": "character_engine",
    "kind": "application",
    "placement": {"target": "any", "scaling": "single_owner", "requires_gpu": False},
    "resource_requirements": {"min_vram_mb": 0},
}
BLOCKER = (
    "package blocked: no qualified Gateway adapter/image/UI/permissions, "
    "lifecycle evidence, compatibility range or signing identity"
)


def check_source() -> None:
    document = json.loads(SOURCE.read_text(encoding="utf-8"))
    if (
        set(document) != {"status", "contract_commit", "manifest"}
        or document["status"] != "blocked_not_installable"
        or document["contract_commit"] != CONTRACT_COMMIT
    ):
        raise ValueError("invalid blocked source metadata")
    manifest = document["manifest"]
    if (
        set(manifest) != PENDING_FIELDS | EMPTY_FIELDS | FIXED_FIELDS.keys() | {"description"}
        or any(manifest[key] is not None for key in PENDING_FIELDS)
        or any(manifest[key] != [] for key in EMPTY_FIELDS)
        or any(manifest[key] != value for key, value in FIXED_FIELDS.items())
    ):
        raise ValueError("unexpected source fields or release input in blocked packaging source")
    # Use a synthetic version solely in memory: prove the platform still rejects
    # a containerless application even if a version is accidentally supplied.
    try:
        ModuleManifest.from_dict({**manifest, "version": "0.0.0"})
    except ValueError as exc:
        if str(exc) != "Application modules run in their own container; container.image is required":
            raise ValueError(f"platform rejected the probe for an unexpected reason: {exc}") from exc
    else:
        raise ValueError("platform unexpectedly accepted the incomplete application manifest")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "package"))
    args = parser.parse_args(argv)
    if args.command == "package":
        parser.error(BLOCKER)
    try:
        check_source()
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(str(exc))
    print("Schema 2.0 source checked; deliberately not an installable package")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
