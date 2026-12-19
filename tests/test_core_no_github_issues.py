"""#561: CORE does not talk to GitHub Issues; the LAB runs real tests through the CORE runner API."""

from pathlib import Path
import re

from fastapi.testclient import TestClient

from core.app import app

ROOT = Path(__file__).resolve().parents[1]
# CORE reads signed GitHub Releases for updates (AGENTS.md §15); nothing else of GitHub.
RELEASES_ONLY = {"core/update_protocol.py", "core/module/sources.py"}


def _core_sources():
    for path in sorted((ROOT / "core").rglob("*.py")):
        yield path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")


def test_core_has_no_github_issue_calls():
    assert not (ROOT / "modules/real_tests/github.py").exists()
    for name, text in _core_sources():
        assert not re.search(r"""["'/]issues\b|/comments\b|\bgh\b["']|GitHubReporter|comment_issue""", text), name
        # The token name may appear only in the secret-redaction patterns.
        for line in text.splitlines():
            if "github_pat" in line:
                assert "ghp_" in line, f"{name}: {line.strip()}"
        if "api.github.com" in text:
            assert name in RELEASES_ONLY, name


def test_core_web_ui_has_no_real_tests_page():
    web = ROOT / "web-v2/src/app"
    assert not (web / "real-tests").exists()
    for path in web.rglob("*.ts"):
        assert "real-tests" not in path.read_text(encoding="utf-8"), path


def test_ir_registry_and_ci_job_removed():
    script = (ROOT / "scripts/qualify_infrastructure.py").read_text(encoding="utf-8")
    assert "IR_COVERAGE" not in script and "--check-open-ir" not in script and '"rt_issue"' not in script
    assert "open-ir-catalog" not in (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")


def test_lab_token_opens_only_the_runner_api(tmp_path, monkeypatch):
    monkeypatch.setenv("REAL_TESTS_STORAGE_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("ADMIN_USER", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "secret123")
    monkeypatch.setenv("USERS_JSON", "")
    monkeypatch.setenv("LAB_LEASE_TOKEN", "lab-secret")
    client = TestClient(app)
    lab = {"X-Vertep-Lab-Token": "lab-secret"}
    from core.workflow.runtime import module_runtime
    lifecycle = module_runtime().lifecycle
    assert client.get("/api/real-tests/scenarios", headers=lab).status_code == 503
    lifecycle.install_bundled("real_tests")
    lifecycle.activate("real_tests")
    answer = client.get("/api/real-tests/scenarios", headers=lab)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["source"] == "local_catalog" and "issues" not in body
    assert {item["rt_id"] for item in body["scenarios"]} >= {"rt::S01", "rt::S03"}
    assert all("rt_issue" not in item for item in body["scenarios"])
    assert client.get("/api/real-tests/runs", headers=lab).status_code == 200
    assert client.get("/api/real-tests/runs", headers={"X-Vertep-Lab-Token": "wrong"}).status_code == 401
    assert client.get("/api/settings", headers=lab).status_code == 401  # nothing else opens
    assert client.post("/api/real-tests/runs/x/retry-report", headers=lab).status_code in {404, 405}
    lifecycle.deactivate("real_tests")
    assert client.get("/api/real-tests/runs", headers=lab).status_code == 503
    from core.lab_connection import lab_token_valid
    assert lab_token_valid("lab-secret")
