#!/usr/bin/env bash
# Read from the official component source and output only verified bytes.
set -euo pipefail

revision=${1:?expected runtime release SHA}
destination=${2:?expected output directory}
[[ "$revision" =~ ^[0-9a-f]{40}$ ]]
repo=fylypovych/vertep
tag=character_engine.0.0.0.2
ref="refs/tags/$tag"

refs=$(git ls-remote origin "$ref" "$ref^{}")
owner=$(awk -v ref="$ref" '
  $2 == (ref "^{}") { peeled=$1 }
  $2 == ref { plain=$1 }
  END { if (peeled) print peeled; else if (plain) print plain }
' <<<"$refs")
[[ "$owner" == "$revision" ]] ||
  { echo "The qualified Character Engine component must be staged at $revision" >&2; exit 1; }

release=$(gh api "repos/$repo/releases/tags/$tag")
jq -e --arg tag "$tag" '
  .tag_name == $tag and .draft == false and .prerelease == false and
  ([.assets[] | select(.state == "uploaded")
    | select(.name == "package.json" or .name == "package.json.sha256" or .name == "qualification.json") | .name]
    | sort == ["package.json", "package.json.sha256", "qualification.json"])
' >/dev/null <<<"$release"
latest=$(gh api "repos/$repo/releases/latest" --jq .tag_name)
[[ "$latest" != "$tag" ]] || { echo "Character Engine component cannot be the latest runtime" >&2; exit 1; }

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
gh release download "$tag" --repo "$repo" --dir "$work" \
  --pattern package.json --pattern package.json.sha256 --pattern qualification.json
python -m modules.character_engine.packaging.transition_input \
  --package "$work/package.json" --checksum "$work/package.json.sha256" \
  --report "$work/qualification.json" --revision "$revision"
mkdir -p "$destination"
test ! -e "$destination/character_engine.json"
install -m 0644 "$work/package.json" "$destination/character_engine.json"
