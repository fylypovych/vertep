#!/usr/bin/env python3
"""Create and verify an immutable module-to-service deployment plan."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core.deployment_plan import create_modular_plan


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("catalog", type=Path)
    parser.add_argument("--node-kind", choices=("core", "worker"), required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--modules", nargs="*", default=[])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    inventory = json.loads(args.catalog.read_text(encoding="utf-8"))
    value = create_modular_plan(inventory, args.node_kind, args.version, args.modules)
    args.output.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
