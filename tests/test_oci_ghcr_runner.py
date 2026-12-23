"""Offline verification of the explicitly dispatched #630 GHCR-only benchmark."""
import importlib.util
import json
from pathlib import Path
import subprocess

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/report-oci-ghcr-runner.py"
SPEC = importlib.util.spec_from_file_location("oci_ghcr_runner", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_manual_workflow_isolates_cold_warm_and_ghcr_namespace():
    workflow = yaml.safe_load((ROOT / ".github/workflows/oci-ghcr-benchmark.yml").read_text())
    triggers = workflow.get("on") or workflow[True]  # PyYAML YAML 1.1 on key
    assert set(triggers) == {"workflow_dispatch"}
    assert triggers["workflow_dispatch"]["inputs"]["publish_test_cache"]["default"] is False
    jobs = workflow["jobs"]
    assert jobs["cold"]["if"] == "inputs.publish_test_cache"
    assert jobs["warm"]["needs"] == "cold"
    assert jobs["cold"]["permissions"]["packages"] == "write"
    assert jobs["warm"]["permissions"]["packages"] == "read"
    for job in jobs.values():
        assert job["runs-on"] == "ubuntu-24.04"
        assert all("actions/cache" not in step.get("uses", "") for step in job["steps"])
    shell = ROOT / "scripts/test-oci-ghcr-runner.sh"
    subprocess.run(["bash", "-n", str(shell)], check=True)
    text = shell.read_text()
    assert "type=gha" not in text
    assert 'docker buildx create --name "$name" --driver docker-container' in text
    assert "vertep-oci-bench-630:run-" in text
    assert '--output "type=oci,' in text and ' --push ' not in text
    assert '--cache-to "type=registry,' in text and '--cache-from "type=registry,' in text


def test_ghcr_evidence_requires_same_digest_and_expensive_cached_steps(tmp_path):
    digest = "sha256:" + "a" * 64
    for name in ("metadata.json", "index.json"):
        obj = {"containerimage.digest": digest} if name == "metadata.json" else {"manifests": [{"digest": digest}]}
        (tmp_path / name).write_text(json.dumps(obj))
    env = {"GITHUB_SHA": "a" * 40, "RUNNER_NAME": "cold-runner",
           "OCI_BENCH_NODE": "node-pin", "OCI_BENCH_NGINX_A": "nginx-pin",
           "OCI_BENCH_CACHE_REF": "ghcr.io/test/vertep-oci-bench-630:run-1-1"}
    def progress(warm):
        nodes = [{"digest": "npm-ci", "name": "[build 3/5] RUN npm ci --silent", "completed": "t2", "cached": warm},
                 {"digest": "npm-build", "name": "[build 5/5] RUN npm run build", "completed": "t3", "cached": warm}]
        if warm:
            nodes.append({"digest": "import", "name": f"importing cache manifest from {env['OCI_BENCH_CACHE_REF']}", "completed": "t1"})
        status = {"vertex": "npm-ci", "id": "layer", "name": "downloading", "started": "t0", "total": 50}
        rows = [{"vertexes": nodes, "statuses": [{**status, "current": 10}]},
                {"statuses": [{**status, "current": 50, "completed": "t1"}]}]
        (tmp_path / "build.rawjson").write_text("\n".join(json.dumps(row) for row in rows))
    progress(False)
    cold = MODULE.summarize(tmp_path, "cold", 20e9, env, "boot-cold")
    progress(True)
    warm = MODULE.summarize(tmp_path, "warm", 10e9, {**env, "RUNNER_NAME": "warm-runner"}, "boot-warm")
    assert warm["observed_buildkit_progress"][0]["max_current"] == 50
    assert warm["registry_wire_bytes"] is None
    assert MODULE.compare(cold, warm)["ghcr_inter_runner_cache"] == "PASS"
    for changes in ({"oci_digest": "sha256:" + "b" * 64}, {"cache_ref": "wrong"},
                    {"runner_boot_id_sha256": cold["runner_boot_id_sha256"]},
                    {"cached_vertices": ["metadata"]}, {"cache_import_completed": False}):
        assert MODULE.compare(cold, {**warm, **changes})["ghcr_inter_runner_cache"] == "FAIL"
    assert MODULE.compare({**cold, "cache_import_completed": True}, warm)["ghcr_inter_runner_cache"] == "FAIL"
