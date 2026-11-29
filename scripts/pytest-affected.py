#!/usr/bin/env python3
"""Local test run for the owner command ``тест`` (owner decision 29.11.2026).

``тест`` runs only the tests affected by the working-tree changes; the full suite runs in
CI after the push (and ``реліз`` keeps the full local run, AGENTS.md §2.9).

* Only Python code and documentation changed -> ``pytest --testmon``: pytest-testmon
  selects the tests whose executed code changed (its data lives in ``.testmondata``;
  the first run, or a dependency change, runs everything and records the baseline).
* Anything else changed (YAML, Dockerfiles, workflows, shell, web assets, ...) -> the full
  suite: testmon only tracks executed Python code, so it cannot see such changes.

Extra arguments are passed to pytest. Exit code is pytest's.
"""

from __future__ import annotations

import subprocess
import sys

PYTEST = [sys.executable, "-m", "pytest", "-q", "-n", "8", "--dist", "loadgroup"]
# Release bookkeeping and prose never change what a test executes.
NEUTRAL_SUFFIXES = (".md", ".txt")
NEUTRAL_FILES = {"VERSION", "CHANGELOG.md"}


def changed_files() -> list[str]:
    """Modified, staged, deleted and untracked paths relative to HEAD."""
    out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"],
                         capture_output=True, text=True, check=True).stdout
    paths = []
    for line in out.splitlines():
        path = line[3:]
        if " -> " in path:  # rename: both sides count
            paths.extend(path.split(" -> "))
        else:
            paths.append(path)
    return [path.strip('"') for path in paths if path]


def needs_full_suite(paths: list[str]) -> list[str]:
    """Changed paths testmon cannot account for."""
    return [path for path in paths
            if not path.endswith(".py") and path not in NEUTRAL_FILES
            and not path.endswith(NEUTRAL_SUFFIXES)]


def main(argv: list[str]) -> int:
    untracked = needs_full_suite(changed_files())
    if untracked:
        print("Non-Python changes, running the full suite: " + ", ".join(untracked[:10])
              + (" ..." if len(untracked) > 10 else ""), flush=True)
        command = PYTEST + argv
    else:
        print("Python-only changes, running the affected tests (pytest-testmon)", flush=True)
        command = PYTEST + ["--testmon"] + argv
    return subprocess.run(command).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
