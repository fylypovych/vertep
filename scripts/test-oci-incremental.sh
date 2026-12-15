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
A: baseline build and seed shared daemon; B: fresh builder imports A cache; pulls share daemon state.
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
cleanup() {
    local rc=$?
    [[ -z $b ]] || "${d[@]}" buildx rm "$b" >/dev/null 2>&1 || true
    [[ -z $a ]] || "${d[@]}" buildx rm "$a" >/dev/null 2>&1 || true
    [[ -z $registry ]] || "${d[@]}" rm -f "$registry" >/dev/null 2>&1 || true
    rm -rf -- "$scratch"
    exit "$rc"
}
trap cleanup EXIT
mkdir "$scratch/base"
git -C "$root" archive "$commit" | tar -xf - -C "$scratch/base"
sed -i "s|^FROM python:3.12-slim |FROM $python_pin |" "$scratch/base/Dockerfile"
sed -i "s|^FROM python:3.12-slim$|FROM $python_pin|" "$scratch/base/modules/publisher/app/Dockerfile"
sed -i "s|^FROM node:24-slim |FROM $node_pin |; s|^FROM nginx:1.27-alpine$|FROM $nginx_a|" "$scratch/base/docker/web-ui/Dockerfile"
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
pull() {
    local variant=$1 component=$2 started
    started=$(date -u +%FT%T.%NZ)
    curl --fail-with-body --no-buffer --unix-socket /var/run/docker.sock -X POST -G \
        --data-urlencode "fromImage=$host/$component" --data-urlencode "tag=$variant" \
        --data-urlencode 'platform=linux/amd64' http://docker/images/create \
        | python3 -u -c 'import json,sys,time; failed=False
for line in sys.stdin:
    row=json.loads(line); failed |= bool(row.get("error")); print(json.dumps({"observed_ns":time.monotonic_ns(),**row}))
sys.exit(int(failed))' > "$report/$component-$variant.pull.ndjson"
    "${d[@]}" logs --since "$started" "$registry" > "$report/$component-$variant.registry.log" 2>&1
}
for component in core web publisher; do build baseline "$component" "$a" "$scratch/base" "$version" "$commit"; pull baseline "$component"; done
for variant in identity web-code dependency shared-contract base; do
    src="$scratch/$variant"
    cp -a "$scratch/base" "$src"
    test_version=$version; test_commit=$commit
    case "$variant" in
      identity) test_version=0.0.0-oci; test_commit=$(printf '%040d' 0);;
      web-code) sed -i 's|</title>| OCI probe</title>|' "$src/web-v2/src/index.html"
                grep -q 'OCI probe</title>' "$src/web-v2/src/index.html" ;;
      dependency) printf '\ncolorama==0.4.6\n' >> "$src/requirements.txt" ;;
      shared-contract) printf '\n# OCI shared-contract probe\n' >> "$src/core/logging_config.py" ;;
      base) sed -i "s|^FROM $nginx_a$|FROM $nginx_b|" "$src/docker/web-ui/Dockerfile" ;;
    esac
    diff -qr "$scratch/base" "$src" > "$report/$variant.inputs.diff" || [[ $? == 1 ]]
    # Each candidate receives a fresh builder; it has no local state from its siblings.
    for component in core web publisher; do build "$variant" "$component" "$b" "$src" "$test_version" "$test_commit"; pull "$variant" "$component"; done
    if [[ $variant != base ]]; then
        "${d[@]}" buildx rm "$b" >/dev/null
        new_builder "$b"
    fi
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

def registered_bytes(stem):
    # Distribution access log bytes, not compressed-size prediction or daemon progress.
    # An unrecognized/no corresponding access log means no reliable measurement.
    lines = (p / f"{stem}.registry.log").read_text().splitlines()
    if not any("http.request.method=GET" in line and "/manifests/" in line for line in lines):
        return None
    successful_blobs = [line for line in lines if "http.request.method=GET" in line
                        and "/blobs/" in line and re.search(r"http.response.status=20[06]\b", line)]
    sizes = [re.search(r"http.response.written=(\d+)\b", line) for line in successful_blobs]
    return None if any(size is None for size in sizes) else sum(int(size[1]) for size in sizes)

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
            observed_shared_daemon_baseline_blob_payload_bytes=registered_bytes(f"{component}-baseline"),
            observed_shared_daemon_candidate_blob_payload_bytes=registered_bytes(stem),
            observed_download_event_span_seconds=bounds(stem, {"Downloading", "Download complete"}),
            observed_extract_event_span_seconds=bounds(stem, {"Extracting", "Pull complete"}),
            buildkit_cached_log_steps=(p / f"{stem}.build.log").read_text().count(" CACHED"),
        ))
(p / "result.json").write_text(json.dumps({"digest_expectations_matched": all_matched, "pull_measurement_scope": "shared-daemon cumulative; not scenario-isolated", "rows": rows}, indent=2) + "\n")
sys.exit(0 if all_matched else 1)
PY
