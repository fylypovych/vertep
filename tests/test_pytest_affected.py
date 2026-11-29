"""`тест` runs affected tests only for Python changes; anything else runs the full suite."""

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
