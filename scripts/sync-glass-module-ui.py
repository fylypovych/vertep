#!/usr/bin/env python3
"""Embed a single audited Glass material in independently deployable offline modules.

No runtime CSS transfer or network dependencies. Run before build-monitoring-ui.mjs.
--check verifies the committed snapshots, signed package digests and matching role/package versions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
MODULES = ROOT / "modules"
TARGETS = [
    *(MODULES / module / "ui/index.html" for module in
      ("brands", "characters", "publisher", "storyboard", "web-ui")),
    MODULES / "character_engine/extension/index.html",
    MODULES / "monitoring/ui-src/index.html",
]
START = "  /* vertep:glass-module:start (generated; do not edit) */"
END = "  /* vertep:glass-module:end */"


def material() -> str:
    css = (ROOT / "web-v2/src/styles.css").read_text()
    tokens = []
    for palette, selector in [
        ("light", ':root[data-mc-layout="glass"]'),
        ("void", ':root[data-mc-layout="glass"][data-mc-palette="void"]'),
    ]:
        section = css.split(f"/* glass-tokens:{palette}:start */", 1)[1].split(
            f"/* glass-tokens:{palette}:end */", 1
        )[0]
        declarations = section[section.index("{"):section.rindex("}") + 1]
        tokens.append(f"{selector} {declarations}")
    rules = (ROOT / "web-v2/src/glass-module-material.css").read_text().strip()
    body = "\n".join([*tokens, rules])
    return START + "\n" + "\n".join("  " + line for line in body.splitlines()) + "\n" + END


def module_manifests(path: Path, registry: dict) -> tuple[Path, Path, bool]:
    """The package manifest can differ from the bundled execution-role manifest."""
    spec = registry[path.parent.parent.name]
    source = ROOT / spec["version_source"]
    package = ROOT / spec.get("package_manifest", spec["version_source"])
    return source, package, bool(spec.get("image"))


def manifest_version(source: str) -> str:
    match = re.search(r'^version:\s*"(\d+\.\d+\.\d+\.\d+)"\s*$', source, re.M)
    if not match:
        raise ValueError("Missing canonical component version")
    return match.group(1)


def updated_digest(source: str, digest: str, *, required: bool) -> str:
    updated, count = re.subn(r'(\n {4}index\.html: ")[0-9a-f]{64}(")', rf"\g<1>{digest}\2", source)
    if count > 1 or (required and count != 1):
        raise ValueError("Expected exactly one signed UI/index.html digest")
    return updated


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    expected = material()
    registry = json.loads((ROOT / "config/components.json").read_text())["components"]
    pending: dict[Path, str] = {}
    for path in TARGETS:
        old = path.read_text()
        if old.count(START) != 1 or old.count(END) != 1:
            raise ValueError(f"{path}: missing or duplicate generated section")
        new = old[:old.index(START)] + expected + old[old.index(END) + len(END):]
        if new != old:
            pending[path] = new
        if path.parent.name == "ui":
            version_manifest, package_manifest, signed = module_manifests(path, registry)
            if version_manifest != package_manifest:
                role_version = manifest_version(version_manifest.read_text())
                package_version = manifest_version(package_manifest.read_text())
                if role_version != package_version:
                    raise ValueError(f"{path}: role {role_version} differs from package {package_version}; bump both manifests together")
            digest = hashlib.sha256(new.encode()).hexdigest()
            for manifest in dict.fromkeys((version_manifest, package_manifest)):
                source = manifest.read_text()
                updated = updated_digest(source, digest, required=signed and manifest == package_manifest)
                if source != updated:
                    pending[manifest] = updated
    if args.check and pending:
        print("Stale Aurora module UI: " + ", ".join(str(p.relative_to(ROOT)) for p in pending), file=sys.stderr)
        return 1
    if not args.check:
        for path, content in pending.items():
            path.write_text(content)
    print(f"Glass module UI: {len(TARGETS)} snapshots; {'checked' if args.check else 'synchronized'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
