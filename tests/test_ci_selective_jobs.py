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
MONEYPRINTER = {
    "moneyprinter-pinned-image", "moneyprinter-pinned-media",
    "moneyprinter-pinned-lifecycle", "moneyprinter-pinned-runtime",
}
BOOTSTRAP = {"bootstrap-lifecycle-acceptance", "ubuntu-bootstrap-lifecycle"}
SELECTIVE = FLEET | MONEYPRINTER | BOOTSTRAP | {
    "runtime-identity", "local-contracts", "web-ui-tests", "gpu-built-inventory",
    "postgres-backfill", "media-acceptance", "infrastructure-qualification",
    "persistence-trust-acceptance", "character-engine-install-acceptance",
}
WEB = {"local-contracts", "web-ui-tests", "fleet-persistence-runtime-acceptance"}


@pytest.mark.parametrize("event", ["push", "pull_request"])
@pytest.mark.parametrize(("path", "expected"), [
    ("docs/testing.md", set()),
    ("tests/test_browser_e2e.py", set()),
    ("web-v2/src/app/mc/mc-nav-rail.component.ts", WEB),
    ("modules/backup/manifest.yaml", FLEET | BOOTSTRAP | {"local-contracts", "postgres-backfill"}),
    ("modules/image/manifest.yaml", MONEYPRINTER | BOOTSTRAP | FLEET | {
        "local-contracts", "gpu-built-inventory", "media-acceptance",
    }),
    ("core/models.py", SELECTIVE),
    ("core/protocol/ci-acceptance-fixture.py", SELECTIVE),
    ("unclassified.py", SELECTIVE),
])
def test_heavy_jobs_follow_component_impact(tmp_path, event, path, expected):
    impact = _git_impact(tmp_path, path, event)
    assert _selected(tmp_path, event, impact) == expected
    # A dispatch tests the same change; only `full` runs every job (owner decision 17.12.2026).
    assert _selected(tmp_path, "workflow_dispatch", impact) == expected
    assert _selected(tmp_path, "full", impact) == SELECTIVE


def _git_impact(tmp_path, path, event):
    repo = tmp_path / "synthetic-git"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=CI fixture",
           "-c", "user.email=ci-fixture@example.invalid"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-qm", "base", "--allow-empty"], check=True)
    base = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("changed fixture\n")
    subprocess.run([*git, "add", path], check=True)
    subprocess.run([*git, "commit", "-qm", "head"], check=True)
    if event == "pull_request":
        # Model the checked-out synthetic merge SHA used for PR workflow runs.
        subprocess.run([*git, "branch", "feature"], check=True)
        subprocess.run([*git, "switch", "-q", "--detach", base], check=True)
        subprocess.run([*git, "merge", "-q", "--no-ff", "-m", "PR merge", "feature"], check=True)
    return subprocess.check_output([
        sys.executable, str(ROOT / "scripts/component-release.py"), "impact",
        "--base", base, "--head", "HEAD",
    ], env={**os.environ, "GIT_DIR": str(repo / ".git"), "GIT_WORK_TREE": str(repo)})


def _selected(tmp_path, event, impact):
    step = next(s for s in JOBS["changes"]["steps"] if s.get("id") == "filter")
    assert step["env"]["BASE_SHA"] == "${{ github.event.pull_request.base.sha || steps.base.outputs.sha }}"
    green = next(s for s in JOBS["changes"]["steps"] if s.get("id") == "base")
    assert "scripts/ci-green-base.py" in green["run"]
    assert '--base "$BASE_SHA" --head HEAD' in step["run"]
    assert {name for name, cfg in JOBS.items() if "needs.changes.outputs." in cfg.get("if", "")} == SELECTIVE
    (tmp_path / "impact.json").write_bytes(impact)
    snippet = step["run"].split("<<'PY'", 1)[1].split("\n", 1)[1].rsplit("\nPY", 1)[0]
    outputs = dict(line.split("=", 1) for line in subprocess.check_output(
        [sys.executable, "-c", snippet], cwd=tmp_path, text=True
    ).splitlines())
    selected = set()
    for name in SELECTIVE:
        deps = JOBS[name]["needs"]
        assert "changes" in ([deps] if isinstance(deps, str) else deps)
        cond = JOBS[name]["if"]
        if name == "moneyprinter-pinned-runtime":
            assert cond.startswith("always() && (") and cond.endswith(")")
            cond = cond[len("always() && ("):-1]
        clauses = cond.split(" || ")
        assert clauses.pop(0) == "inputs.full"
        keys = [re.fullmatch(r"needs\.changes\.outputs\.([\w-]+) == 'true'", term)
                for term in clauses]
        assert keys and all(keys)
        assert all(key[1] in JOBS["changes"]["outputs"] for key in keys)
        if event == "full" or any(outputs[key[1]] == "true" for key in keys):
            selected.add(name)
    return selected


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
