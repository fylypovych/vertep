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
