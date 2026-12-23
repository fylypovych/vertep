#!/usr/bin/env bash
# #612: isolated single-platform OCI experiment. Never targets a real registry.
set -Eeuo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
if [[ ${1:-} == --plan ]]; then
    cat <<'PLAN'
identity: same context; change only VERTEP_VERSION/VERTEP_RELEASE_SHA
web-code: change rendered title in web-v2/src/index.html; freeze identity
dependency: add colorama==0.4.6 to root requirements.txt; freeze identity
shared-contract: change copied core/logging_config.py; freeze identity
base: replace only the Web UI nginx pin with a different digest; freeze identity
A: baseline build; B: fresh builder imports A cache. Per scenario × component: isolated warm A→B and isolated cold B Docker stores.
Pull stores: provision locally with OCI_BENCH_PULL_PROVIDER (acquire/release protocol); Docker runtime and GHCR lifecycle remain separate gates.
Software pins: CORE/Python, Web UI/Node and nginx A/B. No public push or production operation.
PLAN
    exit 0
fi
if [[ ${1:-} != --disposable || $# != 2 ]]; then
    echo "Usage: $0 --plan | --disposable NEW_REPORT_DIRECTORY" >&2
    exit 2
fi
for tool in git docker jq curl python3; do command -v "$tool" >/dev/null || { echo "Missing $tool" >&2; exit 2; }; done
[[ ${DOCKER_HOST:-unix:///var/run/docker.sock} == unix:///var/run/docker.sock && -z ${DOCKER_CONTEXT:-} ]]
docker --context default info >/dev/null
provider=${OCI_BENCH_PULL_PROVIDER:?Set OCI_BENCH_PULL_PROVIDER to an executable with acquire/release support}
[[ $provider == /* && -x $provider ]]
python_pin=${OCI_BENCH_PYTHON:?Set OCI_BENCH_PYTHON (python:3.12-slim@sha256:...)}
node_pin=${OCI_BENCH_NODE:?Set OCI_BENCH_NODE (node:24-slim@sha256:...)}
nginx_a=${OCI_BENCH_NGINX_A:?Set OCI_BENCH_NGINX_A (nginx:1.27-alpine@sha256:...)}
nginx_b=${OCI_BENCH_NGINX_B:?Set a different OCI_BENCH_NGINX_B (nginx:1.27-alpine@sha256:...)}
[[ $python_pin =~ ^python:3\.12-slim@sha256:[a-f0-9]{64}$ ]]
[[ $node_pin =~ ^node:24-slim@sha256:[a-f0-9]{64}$ ]]
[[ $nginx_a =~ ^nginx:1\.27-alpine@sha256:[a-f0-9]{64}$ && $nginx_b =~ ^nginx:1\.27-alpine@sha256:[a-f0-9]{64}$ && $nginx_a != "$nginx_b" ]]
mkdir -- "$2"
report=$(cd "$2" && pwd)
commit=$(git -C "$root" rev-parse HEAD)
version=$(git -C "$root" show "$commit:VERSION")
scratch=$(mktemp -d)
id="vert-oci-$(basename "$scratch" | tr '[:upper:].' '[:lower:]-')"
registry=""
a=""
b=""
d=(docker --context default)
declare -a active_stores=()
declare -A used_ids=() used_roots=()
build_id=$("${d[@]}" info --format '{{.ID}}')
build_root=$("${d[@]}" info --format '{{.DockerRootDir}}')
[[ -n $build_id && $build_root == /* ]]
used_ids[$build_id]=1
used_roots[$build_root]=1
cleanup() {
    local rc=$? store
    for store in "${active_stores[@]}"; do "$provider" release "$store" >/dev/null 2>&1 || true; done
    [[ -z $b ]] || "${d[@]}" buildx rm "$b" >/dev/null 2>&1 || true
    [[ -z $a ]] || "${d[@]}" buildx rm "$a" >/dev/null 2>&1 || true
    [[ -z $registry ]] || "${d[@]}" rm -f "$registry" >/dev/null 2>&1 || true
    rm -rf -- "$scratch"
    exit "$rc"
}
trap cleanup EXIT
mkdir "$scratch/baseline"
git -C "$root" archive "$commit" | tar -xf - -C "$scratch/baseline"
sed -i "s|^FROM python:3.12-slim |FROM $python_pin |" "$scratch/baseline/Dockerfile"
sed -i "s|^FROM python:3.12-slim$|FROM $python_pin|" "$scratch/baseline/modules/publisher/app/Dockerfile"
sed -i "s|^FROM node:24-slim |FROM $node_pin |; s|^FROM nginx:1.27-alpine$|FROM $nginx_a|" "$scratch/baseline/docker/web-ui/Dockerfile"
printf 'source=%s\nversion=%s\npython=%s\nnode=%s\nnginx_a=%s\nnginx_b=%s\n' "$commit" "$version" "$python_pin" "$node_pin" "$nginx_a" "$nginx_b" > "$report/environment.txt"
"${d[@]}" version >> "$report/environment.txt"
"${d[@]}" buildx version >> "$report/environment.txt"
registry=$("${d[@]}" run -d --name "$id" -p 127.0.0.1::5000 registry:2.8)
host=$("${d[@]}" port "$registry" 5000/tcp)
for _ in {1..30}; do curl -fsS "http://$host/v2/" >/dev/null && break; sleep 1; done
curl -fsS "http://$host/v2/" >/dev/null
printf '[registry."%s"]\n  http = true\n' "$host" > "$scratch/buildkit.toml"
new_builder() {
    "${d[@]}" buildx create --name "$1" --driver docker-container \
        --driver-opt network=host --buildkitd-config "$scratch/buildkit.toml" >/dev/null
}
a="$id-a"; new_builder "$a"
b="$id-b"; new_builder "$b"
declare -A files=([core]=Dockerfile [web]=docker/web-ui/Dockerfile [publisher]=modules/publisher/app/Dockerfile)
build() {
    local variant=$1 component=$2 builder=$3 src=$4 v=$5 sha=$6
    local -a cache
    if [[ $variant == baseline ]]; then
        cache=(--cache-to "type=registry,ref=$host/$component:cache,mode=max,oci-mediatypes=true,image-manifest=true")
    else
        cache=(--cache-from "type=registry,ref=$host/$component:cache")
    fi
    local -a command=("${d[@]}" buildx build --builder "$builder" --platform linux/amd64 --provenance=false --sbom=false
        --progress plain --push -t "$host/$component:$variant" -f "$src/${files[$component]}"
        --build-arg "VERTEP_VERSION=$v" --build-arg "VERTEP_RELEASE_SHA=$sha" "${cache[@]}" "$src")
    { printf '%q ' "${command[@]}"; printf '\n'; "${command[@]}"; } > "$report/$component-$variant.build.log" 2>&1
    curl -fsS -D "$report/$component-$variant.headers" \
        -H 'Accept: application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' \
        "http://$host/v2/$component/manifests/$variant" > "$report/$component-$variant.manifest.json"
    jq -e '.layers | length > 0' "$report/$component-$variant.manifest.json" >/dev/null
}
acquire_store() {
    local store=$1 identity store_id store_root
    active_stores+=("$store")
    socket=$("$provider" acquire "$store")
    [[ $socket == /* && -S $socket && $socket != /var/run/docker.sock ]]
    local -a isolated=(docker --host "unix://$socket")
    identity=$("${isolated[@]}" info --format '{{.ID}} {{.DockerRootDir}}')
    read -r store_id store_root <<< "$identity"
    [[ -n $store_id && $store_root == /* && ! ${used_ids[$store_id]+seen} && ! ${used_roots[$store_root]+seen} ]]
    [[ -z $("${isolated[@]}" image ls -aq) && -z $("${isolated[@]}" container ls -aq) ]]
    used_ids[$store_id]=1
    used_roots[$store_root]=1
    printf '%s\t%s\t%s\n' "$store" "$store_id" "$store_root" >> "$report/pull-stores.tsv"
}
release_store() {
    "$provider" release "$1"
    unset "active_stores[${#active_stores[@]}-1]"
}
pull() {
    local variant=$1 component=$2 stem=$3 started
    started=$(date -u +%FT%T.%NZ)
    curl --fail-with-body --no-buffer --unix-socket "$socket" -X POST -G \
        --data-urlencode "fromImage=$host/$component" --data-urlencode "tag=$variant" \
        --data-urlencode 'platform=linux/amd64' http://docker/images/create \
        | python3 -u -c 'import json,sys,time; failed=False
for line in sys.stdin:
    row=json.loads(line); failed |= bool(row.get("error")); print(json.dumps({"observed_ns":time.monotonic_ns(),**row}))
sys.exit(int(failed))' > "$report/$stem.pull.ndjson"
    "${d[@]}" logs --since "$started" "$registry" > "$report/$stem.registry.log" 2>&1
    docker --host "unix://$socket" image inspect "$host/$component:$variant" > "$report/$stem.inspect.json"
    local digest
    digest=$(awk 'tolower($1)=="docker-content-digest:" {gsub(/\r/, "", $2); print $2}' "$report/$component-$variant.headers")
    [[ $digest =~ ^sha256:[a-f0-9]{64}$ ]]
    jq -e --arg ref "$host/$component@$digest" 'any(.[0].RepoDigests[]; . == $ref)' "$report/$stem.inspect.json" >/dev/null
}
measure_pair() {
    local variant=$1 component=$2 stem="$2-$1" warm="$id-$2-$1-warm" cold="$id-$2-$1-cold"
    acquire_store "$warm"
    pull baseline "$component" "$stem-seed"
    pull "$variant" "$component" "$stem-warm"
    release_store "$warm"
    acquire_store "$cold"
    pull "$variant" "$component" "$stem-cold"
    release_store "$cold"
}
for component in core web publisher; do build baseline "$component" "$a" "$scratch/baseline" "$version" "$commit"; done
for variant in identity web-code dependency shared-contract base; do
    src="$scratch/$variant"
    cp -a "$scratch/baseline" "$src"
    test_version=$version; test_commit=$commit
    case "$variant" in
      identity) test_version=0.0.0-oci; test_commit=$(printf '%040d' 0);;
      web-code) sed -i 's|</title>| OCI probe</title>|' "$src/web-v2/src/index.html"
                grep -q 'OCI probe</title>' "$src/web-v2/src/index.html" ;;
      dependency) printf '\ncolorama==0.4.6\n' >> "$src/requirements.txt" ;;
      shared-contract) printf '\n# OCI shared-contract probe\n' >> "$src/core/logging_config.py" ;;
      base) sed -i "s|^FROM $nginx_a$|FROM $nginx_b|" "$src/docker/web-ui/Dockerfile" ;;
    esac
    diff -qr "$scratch/baseline" "$src" > "$report/$variant.inputs.diff" || [[ $? == 1 ]]
    # Each candidate receives a fresh builder; it has no local state from its siblings.
    for component in core web publisher; do build "$variant" "$component" "$b" "$src" "$test_version" "$test_commit"; done
    if [[ $variant != base ]]; then
        "${d[@]}" buildx rm "$b" >/dev/null
        new_builder "$b"
    fi
done
for variant in identity web-code dependency shared-contract base; do
    for component in core web publisher; do measure_pair "$variant" "$component"; done
done
python3 - "$report" <<'PY'
import json
import pathlib
import re
import sys

p = pathlib.Path(sys.argv[1])
components = ("core", "web", "publisher")
expected = {
    "identity": {"core", "web"},
    "web-code": {"web"},
    "dependency": {"core"},
    "shared-contract": {"core", "publisher"},
    "base": {"web"},
}

def manifest(stem):
    obj = json.loads((p / f"{stem}.manifest.json").read_text())
    headers = (p / f"{stem}.headers").read_text()
    digest = re.search(r"^docker-content-digest:\s*(sha256:[a-f0-9]{64})", headers, re.I | re.M)
    if not digest:
        raise RuntimeError(f"No registry manifest digest: {stem}")
    return digest[1], {item["digest"]: item["size"] for item in obj["layers"]}

def registered_bytes(stem, repository, tag, digest):
    # Only access events for this pull count. Other repos, probes and errors
    # cannot prove a cache hit, even on a disposable registry.
    manifest_paths = {f"/v2/{repository}/manifests/{tag}",
                      f"/v2/{repository}/manifests/{digest}"}
    blob_prefix = f"/v2/{repository}/blobs/"
    lines = (p / f"{stem}.registry.log").read_text().splitlines()
    manifest_seen = False
    total = 0
    for line in lines:
        method = re.search(r"\bhttp\.request\.method=(GET|HEAD)(?:\s|$)", line)
        if not method:
            continue
        uri = re.search(r'\bhttp\.request\.uri=(?:"([^"]+)"|([^\s]+))', line)
        if not uri:
            continue
        path = (uri[1] or uri[2]).split("?", 1)[0]
        if path not in manifest_paths and (method[1] != "GET" or not path.startswith(blob_prefix)):
            continue
        status = re.search(r"\bhttp\.response\.status=(\d{3})\b", line)
        if not status:
            return None
        if path in manifest_paths:
            manifest_seen |= status[1] == "200"
            continue
        if status[1] not in {"200", "206"}:
            return None
        size = re.search(r"\bhttp\.response\.written=(\d+)\b", line)
        if not size:
            return None
        total += int(size[1])
    if not manifest_seen or total == 0 and not stem.endswith("-warm"):
        return None
    return total

def bounds(stem, statuses):
    rows = [json.loads(line) for line in (p / f"{stem}.pull.ndjson").read_text().splitlines()]
    times = [r["observed_ns"] for r in rows if r.get("status") in statuses]
    return round((max(times)-min(times))/1e9, 6) if len(times) > 1 else None

rows = []
all_matched = True
for variant, changed in expected.items():
    for component in components:
        stem = f"{component}-{variant}"
        before_digest, before = manifest(f"{component}-baseline")
        digest, layers = manifest(stem)
        matched = (digest != before_digest) == (component in changed)
        all_matched &= matched
        rows.append(dict(
            scenario=variant, component=component, expected_changed=component in changed,
            manifest_before=before_digest, manifest_after=digest, matches_expected=matched,
            layers_before=before, layers_after=layers,
            predicted_new_compressed_layer_bytes=sum(size for key, size in layers.items() if key not in before),
            observed_seed_a_blob_payload_bytes=registered_bytes(stem + "-seed", component, "baseline", before_digest),
            observed_warm_b_blob_payload_bytes=registered_bytes(stem + "-warm", component, variant, digest),
            observed_cold_b_blob_payload_bytes=registered_bytes(stem + "-cold", component, variant, digest),
            observed_warm_b_download_event_span_seconds=bounds(stem + "-warm", {"Downloading", "Download complete"}),
            observed_warm_b_extract_event_span_seconds=bounds(stem + "-warm", {"Extracting", "Pull complete"}),
            observed_cold_b_download_event_span_seconds=bounds(stem + "-cold", {"Downloading", "Download complete"}),
            observed_cold_b_extract_event_span_seconds=bounds(stem + "-cold", {"Extracting", "Pull complete"}),
            buildkit_cached_log_steps=(p / f"{stem}.build.log").read_text().count(" CACHED"),
        ))
metrics_complete = all(all(r[k] is not None for k in ("observed_seed_a_blob_payload_bytes",
    "observed_warm_b_blob_payload_bytes", "observed_cold_b_blob_payload_bytes")) for r in rows)
status = "FAIL" if not all_matched else "PASS" if metrics_complete else "INCOMPLETE"
(p / "result.json").write_text(json.dumps({"oci_measurement_status": status,
    "digest_expectations_matched": all_matched, "pull_measurement_scope": "fresh stores per scenario/component; warm A→B and independent cold B",
    "blob_metrics_complete": metrics_complete, "deployment_pull_recreate": "NOT_RUN",
    "ghcr_inter_runner_cache": "NOT_RUN", "rows": rows}, indent=2) + "\n")
# Keep the report, but do not report a green protocol exit without reliable bytes.
sys.exit(1 if not all_matched else 0 if metrics_complete else 2)
PY
