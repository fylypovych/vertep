"""Simulate push/PR impact against the actual CI job conditions (#611)."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
JOBS = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
FLEET = {
    "fleet-persistence-runtime-acceptance", "fleet-rollout-acceptance",
    "fleet-cancel-path-acceptance",
}
SELECTIVE = FLEET | {"runtime-identity", "local-contracts", "web-ui-tests"}


@pytest.mark.parametrize(("event", "paths", "expected"), [
    ("push", ["docs/testing.md"], set()),
    ("pull_request", ["tests/test_browser_e2e.py"], set()),
    ("push", ["web-v2/src/app/mc/mc-nav-rail.component.ts"],
     {"local-contracts", "web-ui-tests", "fleet-persistence-runtime-acceptance"}),
    ("pull_request", ["modules/backup/manifest.yaml"], FLEET | {"local-contracts"}),
    ("push", ["core/models.py"], SELECTIVE),
    ("pull_request", ["unclassified.py"], SELECTIVE),
    ("workflow_dispatch", ["docs/testing.md"], SELECTIVE),
])
def test_heavy_jobs_follow_component_impact(tmp_path, event, paths, expected):
    step = next(s for s in JOBS["changes"]["steps"] if s.get("id") == "filter")
    assert step["env"]["BASE_SHA"] == "${{ github.event.pull_request.base.sha || github.event.before }}"
    assert '--base "$BASE_SHA" --head HEAD' in step["run"]
    impact = subprocess.check_output([
        sys.executable, str(ROOT / "scripts/component-release.py"), "impact", "--files", *paths
    ])
    (tmp_path / "impact.json").write_bytes(impact)
    snippet = step["run"].split("<<'PY'", 1)[1].split("\n", 1)[1].rsplit("\nPY", 1)[0]
    outputs = dict(line.split("=", 1) for line in subprocess.check_output(
        [sys.executable, "-c", snippet], cwd=tmp_path, text=True
    ).splitlines())
    selected = set()
    for name in SELECTIVE:
        assert JOBS[name]["needs"] == "changes"
        clauses = JOBS[name]["if"].split(" || ")
        assert clauses.pop(0) == "github.event_name == 'workflow_dispatch'"
        keys = [re.fullmatch(r"needs\.changes\.outputs\.([\w-]+) == 'true'", term)
                for term in clauses]
        assert keys and all(keys)
        assert all(key[1] in JOBS["changes"]["outputs"] for key in keys)
        if event == "workflow_dispatch" or any(outputs[key[1]] == "true" for key in keys):
            selected.add(name)
    assert selected == expected


def test_all_skipped_producers_can_still_write_exact_sha_report(tmp_path):
    report_job = JOBS["criterion-390-report"]
    assert report_job["if"] == "always()"
    download = next(step for step in report_job["steps"] if "download-artifact" in step.get("uses", ""))
    assert download["if"] == "contains(needs.*.result, 'success') || contains(needs.*.result, 'failure')"
    step = next(step for step in report_job["steps"] if "Criterion report" in step.get("name", ""))
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    subprocess.run(["bash", "-e", "-c", step["run"]], cwd=ROOT,
                   env={**os.environ, "RUNNER_TEMP": str(tmp_path), "GITHUB_SHA": sha},
                   check=True)
    report = json.loads((tmp_path / "criterion-390-all.json").read_text())
    assert report["run_sha"] == sha
    assert not report["junit"]
    assert report["summary"]["PASS"] == 0
    assert report["summary"]["NOT_RUN"] > 0
