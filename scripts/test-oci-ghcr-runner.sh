#!/usr/bin/env bash
# #630: one fresh GitHub-hosted runner per phase; only the cold phase writes
# the disposable GHCR build cache. Never publishes a production image.
set -euo pipefail
[[ $# == 2 && ( $1 == cold || $1 == warm ) ]] || {
    echo "Usage: $0 cold|warm NEW_REPORT_DIRECTORY" >&2; exit 2;
}
phase=$1
root=$(cd "$(dirname "$0")/.." && pwd)
: "${GITHUB_SHA:?Run against a fixed GitHub SHA}"
: "${GITHUB_RUN_ID:?Run in the dedicated benchmark workflow}"
: "${GITHUB_RUN_ATTEMPT:?Run in the dedicated benchmark workflow}"
: "${RUNNER_NAME:?Run in a fresh hosted runner}"
: "${OCI_BENCH_NODE:?Pinned Node image required}"
: "${OCI_BENCH_NGINX_A:?Pinned nginx image required}"
: "${OCI_BENCH_CACHE_REF:?Disposable GHCR cache ref required}"
[[ ${GITHUB_SHA} =~ ^[a-f0-9]{40}$ && $GITHUB_RUN_ID =~ ^[0-9]+$ && $GITHUB_RUN_ATTEMPT =~ ^[0-9]+$ ]]
[[ $OCI_BENCH_NODE =~ ^node:24-slim@sha256:[a-f0-9]{64}$ ]]
[[ $OCI_BENCH_NGINX_A =~ ^nginx:1\.27-alpine@sha256:[a-f0-9]{64}$ ]]
[[ $OCI_BENCH_CACHE_REF =~ ^ghcr\.io/[a-z0-9][a-z0-9-]*/vertep-oci-bench-630:run-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT$ ]]
[[ $(git -C "$root" rev-parse HEAD) == "$GITHUB_SHA" ]]
mkdir -- "$2"
report=$(cd "$2" && pwd)
scratch=$(mktemp -d)
name="vertep-oci-630-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT-$phase"
cleanup() {
    local rc=$?
    docker buildx rm "$name" >/dev/null 2>&1 || true
    rm -rf -- "$scratch"
    exit "$rc"
}
trap cleanup EXIT
mkdir "$scratch/source"
git -C "$root" archive "$GITHUB_SHA" | tar -xf - -C "$scratch/source"
source_epoch=$(git -C "$root" show -s --format=%ct "$GITHUB_SHA")
version=$(cat "$scratch/source/VERSION")
sed -i "s|^FROM node:24-slim |FROM $OCI_BENCH_NODE |; s|^FROM nginx:1.27-alpine$|FROM $OCI_BENCH_NGINX_A|" "$scratch/source/docker/web-ui/Dockerfile"
# New docker-container builder, no inherited local stores / no GHA cache.
docker buildx create --name "$name" --driver docker-container > "$report/builder.txt"
docker buildx inspect "$name" --bootstrap >> "$report/builder.txt"
docker buildx version > "$report/buildx-version.txt"
docker version > "$report/docker-version.txt"
if [[ $phase == cold ]]; then
    cache=(--cache-to "type=registry,ref=$OCI_BENCH_CACHE_REF,mode=max,oci-mediatypes=true,image-manifest=true")
else
    cache=(--cache-from "type=registry,ref=$OCI_BENCH_CACHE_REF")
fi
command=(docker buildx build --builder "$name" --platform linux/amd64
    --progress rawjson --provenance=false --sbom=false
    --build-arg "VERTEP_VERSION=$version" --build-arg "VERTEP_RELEASE_SHA=$GITHUB_SHA"
    --build-arg "SOURCE_DATE_EPOCH=$source_epoch"
    --metadata-file "$report/metadata.json" --output "type=oci,dest=$scratch/image.tar,rewrite-timestamp=true"
    "${cache[@]}" -f "$scratch/source/docker/web-ui/Dockerfile" "$scratch/source")
printf '%q ' "${command[@]}" > "$report/build-command.txt"
printf '\n' >> "$report/build-command.txt"
started=$(date +%s%N)
"${command[@]}" > "$report/build.stdout.log" 2> "$report/build.rawjson"
elapsed=$(( $(date +%s%N) - started ))
tar -xOf "$scratch/image.tar" index.json > "$report/index.json"
python3 "$root/scripts/report-oci-ghcr-runner.py" "$phase" "$report" "$elapsed"
