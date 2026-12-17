#!/usr/bin/env python3
"""Print the newest commit in HEAD's history whose CI run is green (owner decision 17.12.2026).

Once a version passed every test, the next one tests only what changed since it: CI,
Component releases and the Vertep Release workflow compare HEAD with this commit. A green
CI run that itself tested only a change still counts, because its own base was green.

Prints nothing when no green commit is found; the callers then run everything.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

# Only runs of the exact commit count: a pull_request run tests a merge ref, not the commit.
EVENTS = {"push", "workflow_dispatch"}


def green_shas(repo: str) -> set[str]:
    """Head SHAs of recent successful CI runs; empty when the API is unavailable."""
    result = subprocess.run(
        ["gh", "api", f"repos/{repo}/actions/workflows/ci.yml/runs?status=success&per_page=100"],
        capture_output=True, text=True)
    if result.returncode:
        print(f"CI runs unavailable: {result.stderr.strip()}", file=sys.stderr)
        return set()
    return {run["head_sha"] for run in json.loads(result.stdout).get("workflow_runs", [])
            if run.get("event") in EVENTS}


def green_base(history: list[str], green: set[str]) -> str:
    return next((sha for sha in history if sha in green), "")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "fylypovych/vertep"))
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--include-head", action="store_true",
                        help="HEAD itself counts when its CI is already green")
    args = parser.parse_args(argv)
    history = subprocess.run(["git", "rev-list", "--max-count=300", args.head],
                             capture_output=True, text=True, check=True).stdout.split()
    if not args.include_head:
        history = history[1:]
    print(green_base(history, green_shas(args.repo)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
