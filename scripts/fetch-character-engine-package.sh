#!/usr/bin/env bash
# The CORE image offers Character Engine in the first-run wizard from its own published
# module release (character_engine.<version>), like any independent module. Output only
# a signed package that supports this CORE version; print available=true|false.
set -euo pipefail

core_version=${1:?expected CORE version}
destination=${2:?expected output directory}
repo=${GITHUB_REPOSITORY:-fylypovych/vertep}

tag=$(gh api --paginate "repos/$repo/releases?per_page=100" \
  --jq '.[] | select(.draft == false and .prerelease == false) | .tag_name' |
  grep -E '^character_engine\.[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' | sort -t. -k2,2n -k3,3n -k4,4n -k5,5n | tail -n 1 || true)
if [[ -z "$tag" ]]; then
  echo "::notice::No published Character Engine module release; the wizard will not offer it" >&2
  echo "available=false"
  exit 0
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
gh release download "$tag" --repo "$repo" --dir "$work" --pattern package.json --pattern package.json.sha256
(cd "$work" && sha256sum --check --strict package.json.sha256 >&2)
status=0
python - "$work/package.json" "$core_version" <<'PY' || status=$?
import json, sys
from pathlib import Path
from core.module.packages import verify_package
from core.module.trust import TrustStore

package = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
manifest = verify_package(package, TrustStore.from_root(Path("config/module-trust")))
if manifest.module_id != "character_engine" or manifest.publisher != "vertep":
    raise SystemExit("the published package is not the official Character Engine")
if not manifest.core_compatible(sys.argv[2]):
    print(f"::notice::Character Engine {manifest.version} does not support CORE {sys.argv[2]}", file=sys.stderr)
    sys.exit(3)
PY
if [[ $status -eq 3 ]]; then
  echo "available=false"  # CORE does not wait for the module: the wizard just does not offer it
  exit 0
fi
[[ $status -eq 0 ]]
mkdir -p "$destination"
install -m 0644 "$work/package.json" "$destination/character_engine.json"
echo "::notice::First-run wizard offers $tag" >&2
echo "available=true"
