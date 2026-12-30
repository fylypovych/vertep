"""`тест` runs the tests affected by a change; an unknown non-Python file runs the full suite."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("pytest_affected", ROOT / "scripts" / "pytest-affected.py")
affected = importlib.util.module_from_spec(spec)
spec.loader.exec_module(affected)


def test_python_and_docs_changes_use_testmon():
    assert affected.needs_full_suite(["core/api/auth.py", "tests/test_x.py", "docs/testing.md",
                                      "VERSION", "CHANGELOG.md", "releases/0.0.4.81.md"]) == []


def test_any_other_change_forces_the_full_suite():
    paths = ["core/a.py", "deploy/docker-compose.yml", ".github/workflows/release.yml",
             "docker/redis/Dockerfile", "bootstrap.sh", "web-v2/src/app/x.ts", "config/node_roles.json"]
    assert affected.needs_full_suite(paths) == paths[1:]


def test_testmon_data_is_not_committed():
    assert "/.testmondata" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_only_documentation_paths_ignore_textual_changes():
    meaningful = ["requirements.txt", "requirements-dev.txt", "characters/test/system_prompt.txt",
                  "lab/task_contract.md", "deploy/lab/requirements.txt", "docker/readme.txt"]
    docs = ["docs/notes.txt", "docs/nested/design.md", "releases/0.0.5.62.md", "README.md"]
    assert affected.needs_full_suite(meaningful + docs) == meaningful


def test_rename_checks_both_exact_paths(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(affected.subprocess, "run",
                        lambda *args, **kwargs: SimpleNamespace(stdout="R  docs/new name.txt\x00characters/test/system_prompt.txt\x00"))
    assert affected.needs_full_suite(affected.changed_files()) == ["characters/test/system_prompt.txt"]


def _runs(monkeypatch, *, changed, codes=(0, 0)):
    """Capture the pytest commands of one pytest-affected run."""
    from types import SimpleNamespace
    calls, results = [], iter(codes)

    def run(command, **kwargs):
        if command[:2] == ["git", "diff"]:
            return SimpleNamespace(stdout="\n".join(changed))
        calls.append(command)
        return SimpleNamespace(returncode=next(results))

    monkeypatch.setattr(affected.subprocess, "run", run)
    return calls


def test_green_base_python_change_runs_only_testmon(monkeypatch):
    calls = _runs(monkeypatch, changed=["core/api/jobs.py", "VERSION"])
    assert affected.main(["--base", "abc", "--workers", "2", "-v"]) == 0
    assert len(calls) == 1 and "--testmon" in calls[0] and calls[0][-1] == "-v"
    assert calls[0][calls[0].index("-n") + 1] == "2"


def test_component_files_add_that_components_tests(monkeypatch):
    calls = _runs(monkeypatch, changed=["web-v2/src/app/x.ts"], codes=(5, 0))
    assert affected.main(["--base", "abc", "--junitxml=r.xml"]) == 0
    assert "--testmon" in calls[0] and "--junitxml=r.xml" in calls[0]
    assert "--testmon-noselect" in calls[1] and "tests/test_web_ui_contracts.py" in calls[1]
    assert "--junitxml=r.xml.components.xml" in calls[1]


def test_core_non_python_change_or_no_green_base_runs_everything(monkeypatch):
    calls = _runs(monkeypatch, changed=[".github/workflows/ci.yml"])
    assert affected.main(["--base", "abc"]) == 0
    assert "--testmon" not in calls[0] and "--testmon-noselect" in calls[0]
    calls = _runs(monkeypatch, changed=["core/a.py"])
    assert affected.main(["--base", ""]) == 0
    assert "--testmon" not in calls[0] and "--testmon-noselect" in calls[0]


def test_a_failure_stops_before_component_tests(monkeypatch):
    calls = _runs(monkeypatch, changed=["web-v2/src/app/x.ts"], codes=(1,))
    assert affected.main(["--base", "abc"]) == 1 and len(calls) == 1


def test_green_base_is_the_newest_commit_with_green_ci():
    spec = importlib.util.spec_from_file_location("ci_green_base", ROOT / "scripts" / "ci-green-base.py")
    green = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(green)
    assert green.green_base(["c3", "c2", "c1"], {"c1", "c2"}) == "c2"
    assert green.green_base(["c3"], {"c1"}) == ""


def test_an_unavailable_base_runs_everything(monkeypatch):
    """CI 0.0.5.99: a shallow checkout had no base commit and the job crashed."""
    from types import SimpleNamespace
    calls = []

    def run(command, **kwargs):
        if command[:2] == ["git", "diff"]:
            raise affected.subprocess.CalledProcessError(128, command)
        calls.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(affected.subprocess, "run", run)
    assert affected.main(["--base", "abc"]) == 0
    assert len(calls) == 1 and "--testmon-noselect" in calls[0]


def test_local_contracts_has_the_history_for_its_base():
    import yaml
    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["local-contracts"]
    checkout = next(step for step in job["steps"] if "checkout" in step.get("uses", ""))
    assert checkout["with"]["fetch-depth"] == 0


def test_ignored_files_are_not_run_as_explicit_tests(monkeypatch):
    """CI 0.0.6.33: the ignored Docker tests ran anyway and left directories the upload cannot read."""
    ignored = "tests/test_standard_host_consumer_docker.py"
    calls = _runs(monkeypatch, changed=["scripts/vertep"])
    assert affected.main(["--base", "abc", f"--ignore={ignored}"]) == 0
    assert ignored not in calls[-1] and "tests/test_vertep_update_cli.py" in calls[-1]


def test_exact_deployment_paths_skip_global_collection_only_without_python(monkeypatch):
    from core import components

    registry = components.load_registry()["deployment_path_tests"]
    for path, explicit in registry.items():
        calls = _runs(monkeypatch, changed=[path])
        assert affected.main(["--base", "abc", "--junitxml=r.xml"]) == 0
        assert len(calls) == 1
        assert "--testmon-noselect" in calls[0] and "--junitxml=r.xml" in calls[0]
        assert calls[0][-len(explicit):] == sorted(explicit)
        calls = _runs(monkeypatch, changed=[path, "core/api/jobs.py"])
        assert affected.main(["--base", "abc"]) == 0
        assert len(calls) == 2 and "--testmon" in calls[0]
        assert calls[1][-len(explicit):] == sorted(explicit)


def test_unknown_non_python_still_forces_full_even_with_deployment_override(monkeypatch):
    calls = _runs(monkeypatch, changed=["bootstrap.sh", "deploy/unknown.toml"])
    assert affected.main(["--base", "abc"]) == 0
    assert len(calls) == 1 and calls[0][-1] == "--testmon-noselect"


UPDATE = ["tests/test_standard_host_consumer_docker.py", "tests/test_standard_core_consumer_docker.py"]


def _local(monkeypatch, changed, codes=(0, 0)):
    calls = _runs(monkeypatch, changed=[], codes=codes)
    monkeypatch.setattr(affected, "changed_files", lambda: changed)
    assert affected.main([]) == 0
    return calls


def test_a_local_run_always_leaves_the_update_tests_to_ci(monkeypatch):
    for changed in (["core/rolling_update.py"], ["config/unknown.json"], ["deploy/docker-compose.yml"]):
        for call in _local(monkeypatch, changed):
            assert not set(UPDATE) & set(call)
            assert all(f"--ignore={test}" in call for test in UPDATE)


def test_pictures_and_reports_run_no_full_suite(monkeypatch):
    calls = _local(monkeypatch, ["docs/assets/banner.svg", "reports/x.md"])
    assert len(calls) == 1 and "--testmon" in calls[0]


def test_a_listed_shared_file_runs_its_tests_locally_and_everything_in_ci(monkeypatch):
    from core import components

    for path, tests in components.load_registry()["local_tests"]["path_tests"].items():
        calls = _local(monkeypatch, [path])
        assert "--testmon" in calls[0] and calls[1][-len(tests):] == sorted(tests)
        # Together with an unlisted file the full suite still runs.
        assert "--testmon-noselect" in _local(monkeypatch, [path, "config/unknown.json"])[0]
        ci = _runs(monkeypatch, changed=[path])
        assert affected.main(["--base", "abc"]) == 0
        assert len(ci) == 1 and ci[0][-1] == "--testmon-noselect"


def test_every_local_rule_names_existing_files():
    from core import components

    registry = components.load_registry()
    rules = registry["local_tests"]
    assert rules["left_to_ci"] == UPDATE
    for path, tests in rules["path_tests"].items():
        assert (ROOT / path).is_file() and tests and all((ROOT / test).is_file() for test in tests)


def test_ci_runs_every_test_that_a_local_run_leaves_out():
    import re
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    fleet = ("fleet-persistence-runtime-acceptance", "fleet-rollout-acceptance", "fleet-cancel-path-acceptance")
    text = {name: " ".join(str(step.get("run", "")) for step in jobs[name]["steps"])
            + str(jobs[name].get("strategy", "")) for name in fleet}
    whole = text[fleet[0]]
    deselected = set(re.findall(r"--deselect (\S+)", whole))
    assert all(re.search(rf"(?<!--deselect )\b{re.escape(test)}(?!::)", whole) for test in UPDATE)
    others = text[fleet[1]] + text[fleet[2]]
    assert deselected and all(re.search(re.escape(test) + r"\b", others) for test in deselected)


def test_a_local_run_leaves_the_sequential_lane_to_ci(monkeypatch):
    for call in _local(monkeypatch, ["core/a.py", "web-v2/src/app/x.ts"]):
        assert "--lane=rest" in call
    calls = _runs(monkeypatch, changed=["core/a.py"])
    assert affected.main(["--base", "abc"]) == 0
    assert "--lane=rest" not in calls[0]


def test_ci_runs_both_lanes_and_keeps_whole_records_for_the_release():
    import yaml

    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["local-contracts"]
    assert job["strategy"] == {"fail-fast": False, "matrix": {"lane": ["together", "rest"]}}
    run = next(step["run"] for step in job["steps"] if "pytest-affected" in str(step.get("run", "")))
    assert "--lane=${{ matrix.lane }}" in run
    keys = [step["with"]["key"] for step in job["steps"] if "actions/cache" in step.get("uses", "")]
    assert len(keys) == 2 and all(key.startswith("affected-${{ matrix.lane }}-") for key in keys)


def test_files_left_to_the_media_job_run_there():
    import re
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    step = next(step for step in jobs["local-contracts"]["steps"] if "pytest-affected" in str(step.get("run", "")))
    assert step["env"]["MEDIA_JOB"] == "${{ " + jobs["media-acceptance"]["if"] + " }}"
    names = re.search(r"for name in (.*?); do", step["run"], re.S)[1].replace("\\", " ").split()
    media = " ".join(str(item.get("run", "")) for item in jobs["media-acceptance"]["steps"])
    assert names and all(f"tests/test_{name}.py" in media for name in names)


def test_no_change_since_the_green_commit_runs_nothing(monkeypatch):
    calls = _runs(monkeypatch, changed=[])
    assert affected.main(["--base", "abc"]) == 0 and not calls


def test_the_lanes_split_the_suite_without_loss():
    import subprocess
    import sys

    def collected(*lane):
        out = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", *lane,
                              "tests/test_pytest_affected.py", "tests/test_prune_images.py"],
                             cwd=ROOT, capture_output=True, text=True).stdout
        return {line.split("@")[0] for line in out.splitlines() if "::" in line}

    together, rest = collected("--lane=together"), collected("--lane=rest")
    assert together and rest and not together & rest
    assert together | rest == collected()
