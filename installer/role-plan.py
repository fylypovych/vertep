"""Read the installer package and service inventory for components and modules."""

import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("component", choices=("core", "worker"))
    parser.add_argument("field", choices=("packages", "services"))
    parser.add_argument("--modules", nargs="*", default=[])
    args = parser.parse_args()
    inventory = json.loads(args.manifest.read_text(encoding="utf-8"))
    definitions = inventory["modules"]
    if unknown := set(args.modules) - definitions.keys():
        parser.error(f"unknown deployment module(s): {', '.join(sorted(unknown))}")
    components = ["core", "worker"] if args.component == "core" else ["worker"]
    choices = ([inventory["system_components"][component] for component in components]
               + [definitions[module] for module in args.modules])
    values = inventory.get(args.field, []) + [value for definition in choices for value in definition.get(args.field, [])]
    print("\n".join(dict.fromkeys(values)))


if __name__ == "__main__":
    main()
