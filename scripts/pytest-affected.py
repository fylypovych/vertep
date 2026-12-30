#!/usr/bin/env python3
"""Run only the tests affected by a change (owner decisions 29.11 and 17.12.2026).

Once a version passed every test, the next one runs only what its change affects:
locally for ``тест``/``реліз`` (the working-tree changes) and in CI, Component releases
and the Vertep Release workflow (``--base``: the changes since the last green commit,
``scripts/ci-green-base.py``).

* Python code -> ``pytest --testmon``: pytest-testmon selects the tests whose executed
  code changed since its recorded run (``.testmondata``; CI keeps it in the Actions cache;
  without data, or after a dependency change, it runs everything and records it).
* Other files of a component (web assets, manifests, Dockerfiles, ...) -> that component's
  tests from ``config/components.json``: testmon only tracks executed Python code.
* Any other non-Python change (CORE/unclassified YAML, workflows, shell, config, ...) ->
  the full suite.

A local run (no ``--base``) is shorter by ``local_tests`` of the registry: a listed shared file
runs its own tests instead of the full suite. The sequential tests always stay for CI, which runs
them in parallel jobs: the Docker update tests and the browser/container lane (``--lane``, tests/conftest.py).

Extra arguments are passed to pytest. Exit code is pytest's; "no tests selected" is success.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NO_TESTS_COLLECTED = 5
# Release bookkeeping and prose never change what a test executes.
NEUTRAL_FILES = {"VERSION", "README.md", "CHANGELOG.md"}
DOCUMENTATION_DIRS = ("docs/", "releases/")


def pytest_command(workers: int) -> list[str]:
    # The full suite also runs with --testmon-noselect: it records data for the next run.
    return [sys.executable, "-m", "pytest", "-q", "-n", str(workers), "--dist", "loadgroup"]


def changed_files() -> list[str]:
    """Modified, staged, deleted and untracked paths relative to HEAD."""
    out = subprocess.run(["git", "status", "--porcelain", "-z", "--untracked-files=all"],
                         capture_output=True, text=True, check=True).stdout
    items = iter(out.split("\0"))
    paths = []
    for item in items:
        if not item:
            break
        paths.append(item[3:])
        if any(code in item[:2] for code in ("R", "C")):
            paths.append(next(items))
    return paths


def changed_since(base: str) -> list[str]:
    """Paths changed between *base* and the working tree (a rename counts both sides)."""
    out = subprocess.run(["git", "diff", "--no-renames", "--name-only", base],
                         capture_output=True, text=True, check=True).stdout
    return [path for path in out.splitlines() if path]


def needs_full_suite(paths: list[str]) -> list[str]:
    """Changed paths testmon cannot account for."""
    return [path for path in paths
            if not path.endswith(".py") and path not in NEUTRAL_FILES
            and not (path.startswith(DOCUMENTATION_DIRS) and path.endswith((".md", ".txt")))]


def non_python_impact(paths: list[str]):
    """Use the same registry used to route the CI jobs."""
    sys.path.insert(0, str(ROOT))
    from core import components

    return components.impact(paths)


def local_tests(paths: list[str]) -> tuple[set[str], set[str], list[str]]:
    """Local run only: (paths with their own tests, tests to add, tests left to CI)."""
    sys.path.insert(0, str(ROOT))
    from core import components

    rules = components.load_registry()["local_tests"]
    mapped = rules["path_tests"].keys() & set(paths)
    tests = {test for path in mapped for test in rules["path_tests"][path]}
    return mapped, tests, rules["left_to_ci"]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--base", default=None,
                        help="compare with this commit; an empty value (no green commit) runs everything")
    parser.add_argument("--workers", type=int, default=8)
    args, pytest_args = parser.parse_known_args(argv)
    pytest = pytest_command(args.workers)
    if args.base == "":
        print("No green base commit, running the full suite", flush=True)
        return subprocess.run(pytest + ["--testmon-noselect"] + pytest_args).returncode
    try:
        paths = changed_since(args.base) if args.base else changed_files()
    except subprocess.CalledProcessError:
        print(f"Base {args.base} is not available, running the full suite", flush=True)
        return subprocess.run(pytest + ["--testmon-noselect"] + pytest_args).returncode
    mapped, added, left_to_ci = local_tests(paths) if args.base is None else (set(), set(), [])
    if left_to_ci:
        print("Left to CI: " + " ".join(left_to_ci), flush=True)
        pytest_args += [f"--ignore={test}" for test in left_to_ci]
    if args.base is None:
        print("Left to CI: the sequential browser/container lane", flush=True)
        pytest_args.append("--lane=rest")
    elif not paths:
        print(f"Nothing changed since the green commit {args.base}", flush=True)
        return 0
    untracked = [path for path in needs_full_suite(paths) if path not in mapped]
    impact = non_python_impact(untracked) if untracked else None
    if impact and impact.full_suite:
        print("Non-Python changes outside components, running the full suite: " + ", ".join(untracked[:10])
              + (" ..." if len(untracked) > 10 else ""), flush=True)
        return subprocess.run(pytest + ["--testmon-noselect"] + pytest_args).returncode
    # For exact deployment paths with no Python changes, collecting the entire
    # testmon suite first would negate the narrow rule, particularly on a cold runner.
    # pytest runs an explicitly named file even when --ignore excludes it; CI runs those in their own jobs.
    extra = [test for test in sorted(added.union(impact.tests if impact else [])) if f"--ignore={test}" not in pytest_args]
    deployment_only = bool(extra and impact and impact.deployment_lifecycle) and (
        set(untracked) == set(impact.reasons["deployment"])
    ) and not any(path.endswith(".py") for path in paths)
    code = 0
    if not deployment_only:
        print("Running the affected tests (pytest-testmon)", flush=True)
        # The added tests run once, in the explicit run below.
        once = [f"--ignore={test}" for test in sorted(added)]
        code = subprocess.run(pytest + ["--testmon"] + pytest_args + once).returncode
        if code not in (0, NO_TESTS_COLLECTED):
            return code
    if extra:
        print("Explicit tests for non-Python changes: " + " ".join(extra), flush=True)
        # A second report must not overwrite the first one.
        args_again = [
            f"{arg}.components.xml" if not deployment_only and arg.startswith("--junitxml=") else arg
            for arg in pytest_args
        ]
        code = subprocess.run(pytest + ["--testmon-noselect"] + args_again + extra).returncode
    return 0 if code == NO_TESTS_COLLECTED else code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
