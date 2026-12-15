#!/usr/bin/env bash
# Called only by the authorized component release workflow after signing assets.
set -euo pipefail

tag=$1 sha=$2
shift 2
repo=${GITHUB_REPOSITORY:?}
test "$#" -gt 0

read_tag() {
    local refs
    # Bash disables errexit inside a command substitution; distinguish network
    # failure from an authoritative empty result before opening any draft.
    refs=$(git ls-remote origin "refs/tags/$tag" "refs/tags/$tag^{}") || return
    awk '$2 ~ /\^\{\}$/ {peeled=$1; next} NF {plain=$1} END {print (peeled ? peeled : plain)}' <<<"$refs"
}

read_release() {
    gh api --paginate "repos/$repo/releases?per_page=100" |
        jq -ser --arg tag "$tag" '[.[][] | select(.tag_name == $tag)] |
            if length > 1 then error("ambiguous component release") else .[0] // {} end'
}

owner=$(read_tag)
if [[ -n $owner && $owner != "$sha" ]]; then
    echo "Tag $tag belongs to $owner, not $sha" >&2
    exit 1
fi
existing=$(read_release)
id=$(jq -r '.id // empty' <<<"$existing")
if [[ -z $id ]]; then
    # GitHub draft creation does not publish a Git ref. First save the draft,
    # then upload and verify assets; the confirmed draft precedes any tag push.
    id=$(gh api -X POST "repos/$repo/releases" -f "tag_name=$tag" -f "target_commitish=$sha" \
        -f "name=$tag" -f "body=Stable signed component release $tag" -F draft=true -f make_latest=false --jq .id)
else
    draft=$(jq -r '.draft' <<<"$existing")
    target=$(jq -r '.target_commitish // empty' <<<"$existing")
    if [[ $draft != true || ( $target != "$sha" && ! ( $owner == "$sha" && ( -z $target || $target == main ) ) ) ]]; then
        echo "Refusing to overwrite published or mismatched release $tag" >&2
        exit 1
    fi
fi
[[ $id =~ ^[0-9]+$ ]]
# Address the draft by its numeric ID: a draft can exist without a Git ref.
# Replace any partial/stale asset only inside the verified draft.
for asset in "$@"; do
    name=$(basename "$asset")
    old_assets=$(gh api "repos/$repo/releases/$id" |
        jq -er --arg name "$name" 'if .draft then [.assets[] | select(.name==$name) | .id] | join(" ") else error("not a draft") end')
    for asset_id in $old_assets; do
        [[ $asset_id =~ ^[0-9]+$ ]]
        gh api -X DELETE "repos/$repo/releases/assets/$asset_id" >/dev/null
    done
    encoded=$(jq -rn --arg name "$name" '$name | @uri')
    gh api -X POST "https://uploads.github.com/repos/$repo/releases/$id/assets?name=$encoded" \
        -H 'Content-Type: application/octet-stream' --input "$asset" >/dev/null
done
uploaded=$(gh api "repos/$repo/releases/$id" \
    --jq '[.assets[] | select(.state=="uploaded") | .name] | join("\n")')
for asset in "$@"; do
    grep -Fxq -- "$(basename "$asset")" <<<"$uploaded" ||
        { echo "Draft $tag is missing asset $(basename "$asset")" >&2; exit 1; }
done
owner=$(read_tag)
if [[ -n $owner && $owner != "$sha" ]]; then
    echo "Tag $tag changed ownership before publishing" >&2
    exit 1
fi
if [[ -z $owner ]]; then
    # Non-forced creation is atomic at the server: a competing owner is refused.
    git tag -a "$tag" "$sha" -m "Vertep component $tag"
    git push origin "refs/tags/$tag"
fi
[[ $(read_tag) == "$sha" ]] || { echo "Tag $tag was not verified" >&2; exit 1; }
gh api -X PATCH "repos/$repo/releases/$id" -F draft=false -f "target_commitish=$sha" -f make_latest=false >/dev/null
