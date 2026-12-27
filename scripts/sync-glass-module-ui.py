#!/usr/bin/env python3
"""Embed a single audited Glass material in independently deployable offline modules.

No runtime CSS transfer or network dependencies. Run before build-monitoring-ui.mjs.
--check verifies the committed snapshots and explicit module manifest hashes.
"""
from __future__ import annotations

import argparse
import hashlib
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    expected = material()
    stale: list[Path] = []
    for path in TARGETS:
        old = path.read_text()
        if old.count(START) != 1 or old.count(END) != 1:
            raise ValueError(f"{path}: missing or duplicate generated section")
        new = old[:old.index(START)] + expected + old[old.index(END) + len(END):]
        if new != old:
            stale.append(path)
            if not args.check:
                path.write_text(new)
        manifest = path.parent.parent / "manifest.yaml"
        if path.parent.name == "ui" and manifest.is_file():
            source = manifest.read_text()
            digest = hashlib.sha256(new.encode()).hexdigest()
            updated = re.sub(r'(\n {4}index\.html: ")[0-9a-f]{64}(")', rf"\g<1>{digest}\2", source)
            if source != updated:
                stale.append(manifest)
                if not args.check:
                    manifest.write_text(updated)
    if args.check and stale:
        print("Stale Aurora module UI: " + ", ".join(str(p.relative_to(ROOT)) for p in stale), file=sys.stderr)
        return 1
    print(f"Glass module UI: {len(TARGETS)} snapshots; {'checked' if args.check else 'synchronized'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
