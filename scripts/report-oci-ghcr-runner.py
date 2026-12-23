#!/usr/bin/env python3
"""Summarize GHCR-only BuildKit progress without claiming registry wire bytes."""
import hashlib
import json
import os
from pathlib import Path
import sys


def summarize(report, phase, elapsed, environment, runner_boot_id):
    report = Path(report)
    metadata = json.loads((report / "metadata.json").read_text())
    index = json.loads((report / "index.json").read_text())
    digest = metadata["containerimage.digest"]
    if index["manifests"][0]["digest"] != digest:
        raise ValueError("BuildKit and OCI output digests differ")
    vertices = {}
    transfers = {}
    cache_imports = set()
    for line in (report / "build.rawjson").read_text().splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        for vertex in record.get("vertexes", record.get("vertices", [])):
            key = vertex["digest"]
            previous = vertices.get(key, {})
            vertex = {**previous, **vertex}
            vertices[key] = vertex
            name = vertex.get("name", "")
            if "importing cache manifest" in name and environment["OCI_BENCH_CACHE_REF"] in name:
                if vertex.get("completed") and not vertex.get("error"):
                    cache_imports.add(key)
        for status in record.get("statuses", []):
            # BuildKit progress counters are observations, not HTTP payload
            # meters. Keep maxima across repeated progress updates.
            key = (status["vertex"], status["id"])
            item = transfers.setdefault(key, {"vertex": key[0], "id": key[1],
                "name": status.get("name"), "max_current": None, "total": None,
                "started": None, "completed": None})
            for field in ("current", "total"):
                if field in status:
                    target = "max_current" if field == "current" else field
                    item[target] = max(item[target] or 0, status[field])
            for field in ("started", "completed"):
                if status.get(field):
                    item[field] = status[field]
    if not vertices:
        raise ValueError("Missing BuildKit progress vertices")
    cache_hits = [v.get("name", "") for v in vertices.values()
                  if v.get("cached") and v.get("completed") and not v.get("error")]
    return {"phase": phase, "source_sha": environment["GITHUB_SHA"],
            "runner_name": environment["RUNNER_NAME"],
            "runner_boot_id_sha256": hashlib.sha256(runner_boot_id.encode()).hexdigest(),
            "node_pin": environment["OCI_BENCH_NODE"], "nginx_pin": environment["OCI_BENCH_NGINX_A"],
            "cache_ref": environment["OCI_BENCH_CACHE_REF"], "cache_import_completed": bool(cache_imports),
            "oci_digest": digest, "elapsed_seconds": elapsed / 1e9,
            "cached_vertices": cache_hits, "observed_buildkit_progress": list(transfers.values()),
            "registry_wire_bytes": None,
            "progress_scope": "BuildKit counters and timestamps only; not registry payload bytes"}


def compare(cold, warm):
    common = ("source_sha", "node_pin", "nginx_pin", "cache_ref", "oci_digest")
    same_inputs = all(cold[k] == warm[k] for k in common[:-1])
    same_digest = cold["oci_digest"] == warm["oci_digest"]
    separate_runners = cold["runner_boot_id_sha256"] != warm["runner_boot_id_sha256"]
    # Cheap metadata/base operations alone do not prove the registry cache
    # reused the expensive, identical Angular build inputs on the next runner.
    important = ("RUN npm ci --silent", "RUN npm run build")
    cache_proven = (not cold["cache_import_completed"] and warm["cache_import_completed"]
                    and all(not any(step in name for name in cold["cached_vertices"]) for step in important)
                    and all(any(step in name for name in warm["cached_vertices"]) for step in important))
    passed = (cold["phase"] == "cold" and warm["phase"] == "warm" and same_inputs
              and same_digest and separate_runners and cache_proven)
    return {"ghcr_inter_runner_cache": "PASS" if passed else "FAIL", "same_inputs": same_inputs,
            "digest_expected": cold["oci_digest"], "digest_actual": warm["oci_digest"],
            "same_digest": same_digest, "separate_runners": separate_runners, "cache_proven": cache_proven,
            "cold_seconds": cold["elapsed_seconds"], "warm_seconds": warm["elapsed_seconds"],
            "cold_cached_vertices": len(cold["cached_vertices"]), "warm_cached_vertices": len(warm["cached_vertices"])}


def main(argv):
    if len(argv) == 4 and argv[0] == "compare":
        cold, warm = (json.loads(Path(p).read_text()) for p in argv[1:3])
        result = compare(cold, warm)
        Path(argv[3]).write_text(json.dumps(result, indent=2) + "\n")
        return 0 if result["ghcr_inter_runner_cache"] == "PASS" else 1
    phase, directory, elapsed = argv
    result = summarize(directory, phase, int(elapsed), os.environ,
                       Path("/proc/sys/kernel/random/boot_id").read_text().strip())
    (Path(directory) / "runner.json").write_text(json.dumps(result, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
