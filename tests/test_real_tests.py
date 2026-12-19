"""Tests for modules/real_tests module — models, storage, runner, scenarios and API (GitHub reporting moved to the LAB, #561)."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core.app import app
from modules.real_tests.models import (
    CheckResult, CheckStatus, TestRun, TestRunStatus, utc_now,
)
from modules.real_tests.runner import RealTestRunner
from modules.real_tests.scenarios import (
    CHECK_REGISTRY, available_checks, find_scenario, load_scenarios,
)
from modules.real_tests.storage import (
    append_check, audit_entry, create_test_run, delete_test_run,
    get_test_run, list_test_runs, update_test_run,
)
from tests.telegram_patching import patch_telegram


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class TestModels:
    def test_test_run_created_with_defaults(self, tmp_path):
        run = TestRun(rt_id="rt::S01")
        assert run.status is TestRunStatus.RUNNING
        assert run.final_result is None
        assert run.checks == []
        assert len(run.test_run_id) == 32
        assert run.version != ""
        assert run.commit_sha != ""
        assert run.started_at != ""

    def test_test_run_to_report_includes_version_and_checks(self, tmp_path):
        run = TestRun(rt_id="rt::S01", version="test-ver", commit_sha="deadbeef")
        report = run.to_report()
        assert report["rt_id"] == "rt::S01"
        assert report["version"] == "test-ver"
        assert report["commit_sha"] == "deadbeef"
        assert "environment" in report
        assert "checks" in report


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def isolated_storage(tmp_path, monkeypatch):
    monkeypatch.setenv("REAL_TESTS_STORAGE_DIR", str(tmp_path / "rt_storage"))


def _make_run() -> TestRun:
    """Helper to create a fully populated TestRun via the storage layer."""
    return create_test_run(
        rt_id="rt::S01", rt_issue_number=40, initiator="test",
        version="0.0.1.0", commit_sha="abc123",
        environment={"platform": "linux"}, hardware={"cpu": 4},
        core_node_id="core-001", targets=["gpu-001"],
    )


class TestStorage:
    def test_create_and_get_test_run(self):
        run = _make_run()
        loaded = get_test_run(run.test_run_id)
        assert loaded is not None
        assert loaded.test_run_id == run.test_run_id
        assert loaded.rt_id == "rt::S01"

    def test_get_nonexistent_test_run(self):
        assert get_test_run("nonexistent-id-12345678901234567890123456789012") is None

    def test_list_test_runs_empty(self):
        assert list_test_runs() == []

    def test_list_test_runs_orders_by_started(self):
        run1 = _make_run()
        run2 = _make_run()
        runs = list_test_runs()
        assert len(runs) == 2

    def test_update_test_run_persists(self):
        run = _make_run()
        run.status = TestRunStatus.PASS
        run.final_result = "PASS"
        update_test_run(run)
        loaded = get_test_run(run.test_run_id)
        assert loaded.status is TestRunStatus.PASS
        assert loaded.final_result == "PASS"

    def test_append_check_persists(self):
        run = _make_run()
        check = CheckResult(name="docker", status=CheckStatus.PASS, detail="ok",
                            duration_ms=10, evidence={}, error=None)
        append_check(run.test_run_id, check)
        loaded = get_test_run(run.test_run_id)
        assert len(loaded.checks) == 1
        assert loaded.checks[0].name == "docker"
        assert loaded.checks[0].status == CheckStatus.PASS


    def test_audit_entry_writes_to_audit_log(self, tmp_path):
        run = _make_run()
        entry = audit_entry(run.test_run_id, "test_action", "hello", "actor")
        assert entry["phase"] == "test_action"
        assert entry["message"] == "hello"
        assert entry["actor"] == "actor"

    def test_delete_test_run(self):
        run = _make_run()
        assert get_test_run(run.test_run_id) is not None
        result = delete_test_run(run.test_run_id)
        assert result is True
        assert get_test_run(run.test_run_id) is None


# ---------------------------------------------------------------------------
# GitHub Reporter
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------

class TestScenarios:
    def test_load_scenarios_returns_list(self):
        scenarios = load_scenarios()
        assert isinstance(scenarios, list)
        assert len(scenarios) == 5

    def test_find_scenario_by_rt_id(self):
        scenarios = load_scenarios()
        first_rt = scenarios[0].get("rt", "")
        rt_prefix = first_rt.split()[0] if first_rt else "rt::S01"
        found = find_scenario(rt_id=rt_prefix)
        assert found is not None
        assert found["rt"].split()[0] == rt_prefix



    def test_available_checks_returns_non_empty(self):
        checks = available_checks()
        assert isinstance(checks, list)
        assert len(checks) > 0

    def test_check_registry_has_expected_checks(self):
        names = list(CHECK_REGISTRY.keys())
        assert "docker" in names
        assert "core_api" in names
        assert "postgres" in names
        assert "redis" in names
        for func in CHECK_REGISTRY.values():
            assert callable(func), f"Check '{func}' must be callable"


class TestScenarioSpecificChecks:
    """Issue i.0.0.0.89 — scenarios must not borrow generic health probes."""

    def test_every_scenario_has_checks(self):
        for scenario_id in ("S01", "S03", "S04", "S05", "S06"):
            from modules.real_tests.scenarios import _scenario_checks
            checks = _scenario_checks(scenario_id)
            assert checks, f"{scenario_id} must declare scenario-specific checks"

    def test_no_scenario_falls_back_to_generic_probes(self):
        from modules.real_tests.scenarios import _scenario_checks
        generic = {"docker", "core_api", "health_core", "monitoring",
                   "ollama_probe", "postgres_tcp", "redis_tcp", "tts",
                   "publisher", "backup"}
        for scenario_id in ("S01", "S03", "S04", "S05", "S06"):
            checks = set(_scenario_checks(scenario_id))
            assert not checks & generic, (
                f"{scenario_id} borrows generic checks: {checks & generic}"
            )

    def test_unknown_scenario_id_has_no_checks(self):
        from modules.real_tests.scenarios import _scenario_checks
        assert _scenario_checks("S99") == []

    def test_run_rt_check_names_unknown_is_empty(self):
        from modules.real_tests.runner import run_rt_check_names
        assert run_rt_check_names("rt::NONEXISTENT") == []

    def test_run_rt_check_names_returns_scenario_checks(self):
        from modules.real_tests.runner import run_rt_check_names
        assert run_rt_check_names("rt::S04") == ["backup_roundtrip"]

    # S02, S07 and S08 were removed (modules/real_tests/scenarios.py); iterating them proved nothing.
    CURRENT_SCENARIOS = ("S01", "S03", "S04", "S05", "S06")

    def test_scenario_checks_are_registered(self):
        from modules.real_tests.scenarios import _scenario_checks
        for scenario_id in self.CURRENT_SCENARIOS:
            for name in _scenario_checks(scenario_id):
                assert name in CHECK_REGISTRY, f"{scenario_id}: '{name}' not registered"

    def test_success_policy_is_pass_only(self):
        from modules.real_tests.scenarios import get_scenario_success_policy
        for scenario_id in self.CURRENT_SCENARIOS:
            assert get_scenario_success_policy(scenario_id) == {CheckStatus.PASS}

    def test_success_policy_blocks_close_gate_statuses(self):
        from modules.real_tests.scenarios import get_scenario_success_policy
        blocked = {CheckStatus.WARNING, CheckStatus.SKIPPED,
                   CheckStatus.FAIL, CheckStatus.NOT_CONFIGURED}
        for scenario_id in self.CURRENT_SCENARIOS:
            policy = get_scenario_success_policy(scenario_id)
            assert not policy & blocked
            assert policy <= {CheckStatus.PASS}


class TestProcedureChecks:
    """Procedure checks report not-executed instead of a borrowed PASS."""

    PROCEDURE_NAMES = ["bootstrap_first_run", "backup_roundtrip",
                       "migration_artifacts", "update_interrupt",
                       "release_signature", "publisher_receipt"]

    def test_registered_and_return_none(self):
        for name in self.PROCEDURE_NAMES:
            fn = CHECK_REGISTRY[name]
            passed, detail = fn()
            assert passed is None, f"{name} must be not-executed, got {passed}"
            assert "procedure not executed" in detail

    def test_runner_records_skipped_for_none(self, runner):
        run = runner.start("rt::S01", initiator="test")
        executed = runner.run_checks(run, check_names=[])
        assert len(executed.checks) == 1
        check = executed.checks[0]
        assert check.name == "bootstrap_first_run"
        assert check.status is CheckStatus.SKIPPED

    def test_finalize_procedure_when_only_skipped_failures(self, runner):
        run = runner.start("rt::S01", initiator="test")
        run.checks.append(CheckResult(name="bootstrap_first_run",
                                      status=CheckStatus.SKIPPED,
                                      detail="procedure not executed"))
        run = runner.finalize(run)
        assert run.final_result == "PROCEDURE"
        assert run.final_result != "PASS"

    def test_finalize_fail_when_warning_present(self, runner):
        run = runner.start("rt::S01", initiator="test")
        run.checks.append(CheckResult(name="a", status=CheckStatus.PASS, detail="ok"))
        run.checks.append(CheckResult(name="b", status=CheckStatus.WARNING,
                                      detail="warn"))
        run = runner.finalize(run)
        assert run.final_result == "FAIL"

    def test_finalize_fail_when_mixed_failure_and_skipped(self, runner):
        run = runner.start("rt::S01", initiator="test")
        run.checks.append(CheckResult(name="a", status=CheckStatus.FAIL,
                                      detail="broken"))
        run.checks.append(CheckResult(name="b", status=CheckStatus.SKIPPED,
                                      detail="procedure not executed"))
        run = runner.finalize(run)
        assert run.final_result == "FAIL"

    def test_finalize_pass_requires_every_mandatory_pass(self, runner):
        run = runner.start("rt::S01", initiator="test")
        run.checks.append(CheckResult(name="a", status=CheckStatus.PASS, detail="ok"))
        run.checks.append(CheckResult(name="b", status=CheckStatus.PASS, detail="ok"))
        run = runner.finalize(run)
        assert run.final_result == "PASS"


class TestScenarioSourceContract:
    """Issue i.0.0.4.51 — catalog source, identifiers, aggregation, uncovered Issues."""


    def test_catalog_has_five_scenarios_after_removing_closed_issue_ones(self):
        from modules.real_tests.scenarios import load_scenarios
        scenarios = load_scenarios()
        assert [s["id"] for s in scenarios] == ["S01", "S03", "S04", "S05", "S06"]






class TestQualifyIntegration:

    def test_find_scenario_by_rt_id_from_qualify(self):
        from scripts.qualify_infrastructure import find_scenario_by_rt_id
        result = find_scenario_by_rt_id("rt::S01")
        assert result is not None
        assert result["rt"].startswith("rt::S01")




# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setenv("REAL_TESTS_STORAGE_DIR", str(tmp_path / "rt_storage"))
    return RealTestRunner()


class TestRunner:
    def test_start_creates_run(self, runner):
        run = runner.start("rt::S01", initiator="test")
        assert run.test_run_id is not None
        assert run.rt_id == "rt::S01"
        assert run.status is TestRunStatus.RUNNING

    def test_start_invalid_rt_id_raises(self, runner):
        with pytest.raises(ValueError, match="Unknown rt_id"):
            runner.start("rt::NONEXISTENT", initiator="test")

    def test_run_checks_emulates_lifecycle(self, runner, monkeypatch):
        run = runner.start("rt::S01", initiator="test")
        monkeypatch.setattr(
            "modules.real_tests.scenarios.check_docker",
            lambda: (True, "docker ok"),
        )
        monkeypatch.setattr(
            "modules.real_tests.scenarios.check_core_api",
            lambda: (True, "core_api ok"),
        )
        monkeypatch.setattr(
            "modules.real_tests.scenarios._check_health_core",
            lambda: (True, "health ok"),
        )
        run = runner.run_checks(run, check_names=["docker", "core_api"])
        assert len(run.checks) == 3

    def test_finalize_sets_result_pass(self, runner):
        run = runner.start("rt::S01", initiator="test")
        run.checks.append(CheckResult(
            name="docker", status=CheckStatus.PASS, detail="ok",
            duration_ms=10, evidence={}, error=None,
        ))
        run = runner.finalize(run)
        assert run.final_result == "PASS"

    def test_finalize_fail_when_any_check_fails(self, runner):
        run = runner.start("rt::S01", initiator="test")
        run.checks.append(CheckResult(
            name="docker", status=CheckStatus.FAIL, detail="err",
            duration_ms=10, evidence={}, error="docker not found",
        ))
        run = runner.finalize(run)
        assert run.final_result == "FAIL"
        assert run.error_details is not None

    def test_finalize_fail_when_no_mandatory_checks(self, runner):
        run = runner.start("rt::S01", initiator="test")
        run = runner.finalize(run)
        assert run.final_result == "FAIL"
        assert "No mandatory checks" in (run.error_details or "")

    def test_get_report_returns_dict(self, runner):
        run = runner.start("rt::S01", initiator="test")
        report = runner.get_report(run.test_run_id)
        assert report is not None
        assert report["test_run_id"] == run.test_run_id
        assert report["rt_id"] == "rt::S01"

    def test_get_report_nonexistent(self, runner):
        assert runner.get_report("nonexistent-id-12345678901234567890123456789012") is None




# ---------------------------------------------------------------------------
# API routes
# ---------------------------------------------------------------------------

@pytest.fixture
def admin_client(tmp_path, monkeypatch):
    from core.api.lab_lease import require_real_tests
    monkeypatch.setitem(app.dependency_overrides, require_real_tests, lambda: None)
    monkeypatch.setenv("REAL_TESTS_STORAGE_DIR", str(tmp_path / "rt_storage"))
    monkeypatch.setenv("ADMIN_USER", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "secret123")
    monkeypatch.setenv("USERS_JSON", "")
    return TestClient(app)


class TestRealTestsAPI:
    @staticmethod
    def _wait_for_terminal_status(admin_client, test_run_id, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            response = admin_client.get(
                f"/api/real-tests/runs/{test_run_id}/progress",
                auth=("admin", "secret123"),
            )
            assert response.status_code == 200, response.text
            progress = response.json()
            if progress["status"] != TestRunStatus.RUNNING.value:
                return progress
            time.sleep(0.01)
        pytest.fail(f"real test run {test_run_id} did not reach a terminal state")

    def test_scenarios_endpoint(self, admin_client):
        resp = admin_client.get("/api/real-tests/scenarios",
                                auth=("admin", "secret123"))
        assert resp.status_code == 200
        data = resp.json()
        assert "scenarios" in data
        assert "available_checks" in data
        assert "version" in data
        by_id = {scenario["id"]: scenario for scenario in data["scenarios"]}
        assert by_id["S01"]["rt_id"] == "rt::S01"
        assert all(
            scenario["rt_id"].startswith("rt::") and " " not in scenario["rt_id"]
            for scenario in data["scenarios"]
        )

    def test_scenarios_requires_auth(self, admin_client):
        resp = admin_client.get("/api/real-tests/scenarios")
        assert resp.status_code == 401



    def test_run_endpoint_persists_background_execution_failure(
        self, admin_client, monkeypatch
    ):
        from modules.real_tests import api
        from modules.real_tests.storage import get_test_run as _get_run

        monkeypatch.setattr(api, "_runner", None)

        def fail_checks(self, run, check_names=None):
            raise RuntimeError("controlled runner failure pwd=runnerpass123")

        monkeypatch.setattr(RealTestRunner, "run_checks", fail_checks)
        response = admin_client.post(
            "/api/real-tests/run",
            json={"rt_id": "rt::S01", "confirm_destructive": True},
            auth=("admin", "secret123"),
        )
        assert response.status_code == 200, response.text
        test_run_id = response.json()["test_run_id"]
        terminal = self._wait_for_terminal_status(admin_client, test_run_id)
        assert terminal["status"] == "FAIL"
        report = admin_client.get(
            f"/api/real-tests/runs/{test_run_id}",
            auth=("admin", "secret123"),
        ).json()
        persisted = _get_run(test_run_id)
        assert report["result"] == "FAIL"
        assert report["error_details"].startswith("RuntimeError: controlled runner failure ")
        assert "runnerpass123" not in report["error_details"]
        assert "***REDACTED***" in report["error_details"]
        assert persisted is not None
        assert persisted.status is TestRunStatus.FAIL
        assert persisted.finished_at

    def test_run_test_invalid_rt_id(self, admin_client):
        resp = admin_client.post("/api/real-tests/run",
                                 json={"rt_id": "rt::NONEXISTENT", "confirm_destructive": True},
                                 auth=("admin", "secret123"))
        assert resp.status_code == 404

    def test_list_runs_endpoint(self, admin_client, tmp_path, monkeypatch):
        monkeypatch.setattr("modules.real_tests.api._runner", None)
        resp = admin_client.get("/api/real-tests/runs", auth=("admin", "secret123"))
        assert resp.status_code == 200
        data = resp.json()
        assert "runs" in data

    def test_get_run_endpoint(self, admin_client, tmp_path, monkeypatch):
        monkeypatch.setattr("modules.real_tests.api._runner", None)
        r = RealTestRunner()
        def mock_start(self, *args, **kwargs):
            run = TestRun(
                rt_id="rt::S01", rt_issue_number=40, version="0.0.1.0", commit_sha="abc",
                environment={}, hardware={}, core_node_id="core-1", targets=[],
            )
            run.checks = []
            run.final_result = "PASS"
            run.status = TestRunStatus.PASS
            update_test_run(run)
            return run
        monkeypatch.setattr(RealTestRunner, "start", mock_start)
        run = r.start("rt::S01", initiator="test")
        resp = admin_client.get(f"/api/real-tests/runs/{run.test_run_id}",
                                auth=("admin", "secret123"))
        assert resp.status_code == 200
        data = resp.json()
        assert data["test_run_id"] == run.test_run_id

    def test_get_run_nonexistent(self, admin_client):
        resp = admin_client.get("/api/real-tests/runs/nonexistent-id-12345678901234567890123456789012",
                                auth=("admin", "secret123"))
        assert resp.status_code == 404



    def test_prerequisites_endpoint_marks_s04_destructive(self, admin_client):
        """i.0.0.1.50: prerequisites surface the factual destructive name
        (not a stale alias), so the Web confirmation actually triggers."""
        resp = admin_client.get("/api/real-tests/scenarios/rt::S04/prerequisites",
                                auth=("admin", "secret123"))
        assert resp.status_code == 200
        data = resp.json()
        assert data["checks"] == ["backup_roundtrip"]
        assert data["destructive_checks"] == ["backup_roundtrip"]
        assert data["requires_confirmation"] is True


    def test_background_future_failure_marks_run_terminal(
        self, admin_client, monkeypatch
    ):
        """#188.1: if _execute_run raises unexpectedly, _observe_run marks run FAIL,
        not RUNNING forever."""
        from modules.real_tests import api
        from modules.real_tests.storage import get_test_run as _get_run

        monkeypatch.setattr(api, "_runner", None)

        def mock_start(self, *args, **kwargs):
            run = TestRun(
                rt_id="rt::S01", rt_issue_number=40, version="0.0.1.0",
                commit_sha="abc", environment={}, hardware={},
                core_node_id="core-1", targets=[],
            )
            run.checks = []
            run.progress = "started: 0/1 checks"
            update_test_run(run)
            return run

        def mock_checks_raises_unexpected(self, run, check_names=None):
            # Simulates an exception escaping _execute_run's inner try/except
            raise RuntimeError("unexpected executor failure secret=hunter2")

        monkeypatch.setattr(RealTestRunner, "start", mock_start)
        monkeypatch.setattr(RealTestRunner, "run_checks", mock_checks_raises_unexpected)

        resp = admin_client.post("/api/real-tests/run",
                                 json={"rt_id": "rt::S01", "confirm_destructive": True},
                                 auth=("admin", "secret123"))
        assert resp.status_code == 200
        test_run_id = resp.json()["test_run_id"]

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            prog = admin_client.get(
                f"/api/real-tests/runs/{test_run_id}/progress",
                auth=("admin", "secret123"),
            ).json()
            if prog["status"] != TestRunStatus.RUNNING.value:
                break
            time.sleep(0.01)

        assert prog["status"] == TestRunStatus.FAIL.value
        persisted = _get_run(test_run_id)
        assert persisted is not None
        assert persisted.status is TestRunStatus.FAIL
        assert "hunter2" not in (persisted.error_details or "")
        assert "[REDACTED]" in (persisted.error_details or "")




# ---------------------------------------------------------------------------
# Generation gate compliance
# ---------------------------------------------------------------------------

class TestGenerationGateCompliance:
    """Verify real_tests module doesn't introduce forbidden CORE generation calls."""

    def test_models_no_generation_imports(self):
        from modules.real_tests.models import TestRun as TR
        import inspect
        src = inspect.getsource(TR)
        assert "providers.llm" not in src
        assert "ComfyUIAdapter" not in src


    def test_scenarios_reuse_health_checks(self):
        assert len(CHECK_REGISTRY) > 0
        for name, func in CHECK_REGISTRY.items():
            assert callable(func), f"Check '{name}' must be callable"

    def test_runner_no_direct_provider_calls(self):
        """Runner must dispatch via workers, not call providers directly."""
        import inspect
        src = inspect.getsource(RealTestRunner)
        forbidden = [
            "providers.llm().generate_script",
            "providers.tts().synthesize",
            "providers.compute().generate_output",
            "ComfyUIAdapter(",
            "TTSAdapter(",
        ]
        for pattern in forbidden:
            assert pattern not in src, f"Runner must not contain '{pattern}'"


class TestSecretRedaction:
    """Negative tests for secret redaction patterns."""

    def test_redact_key_value_pairs(self):
        from modules.real_tests.runner import _redact_secrets
        cases = [
            ("api_key=sk-1234567890abcdef", "api_key = ***REDACTED***"),
            ('token: g' 'hp_abcde' 'fghij123' '4567890', "token = ***REDACTED***"),
            ("password = mysecretpassword123", "password = ***REDACTED***"),
            ('AWS_ACCE' 'SS_KEY=A' 'KIAIOSFO' 'DNN7EXAM' 'PLE', "AWS_ACCESS_KEY = ***REDACTED***"),
            ("private_key:MIIEvgIBADANBg", "private_key = ***REDACTED***"),
            ("credentials: userpass12345678", "credentials = ***REDACTED***"),
        ]
        for text, expected in cases:
            result = _redact_secrets(text)
            assert "***REDACTED***" in result, f"Failed to redact: {text}"
            assert "sk-1234567890abcdef" not in result
            assert 'ghp_abcd' 'efghij12' '34567890' not in result
            assert "mysecretpassword123" not in result

    def test_redact_json_values(self):
        from modules.real_tests.runner import _redact_secrets
        text = '{"api_ke' 'y": "sk-' 'proj-123' '4567890a' 'bcdef", ' '"token":' ' "ghp_ab' 'cdefghij' '12345678' '90"}'
        result = _redact_secrets(text)
        assert "sk-proj-1234567890abcdef" not in result
        assert 'ghp_abcd' 'efghij12' '34567890' not in result
        assert "***REDACTED***" in result

    def test_redact_extended_patterns(self):
        from modules.real_tests.runner import _redact_secrets
        cases = [
            "credentials: userpass12345678",
            'access_k' 'ey=AKIAI' 'OSFODNN7' 'EXAMPLE',
            "client_secret=abcdefghijklmnopqrstuvwxyz123456",
            "jwt_secret: mysupersecretjwtkey123456",
            "encryption_key=abcdef1234567890abcdef",
            "internal_api_key: iv1234567890abcdef",
        ]
        for text in cases:
            result = _redact_secrets(text)
            assert "***REDACTED***" in result, f"Failed to redact: {text}"

    def test_redact_short_values_not_redacted(self):
        from modules.real_tests.runner import _redact_secrets
        text = "token=short"
        result = _redact_secrets(text)
        assert "short" in result
        assert "***REDACTED***" not in result

    def test_redact_clean_text_unchanged(self):
        from modules.real_tests.runner import _redact_secrets
        text = "All checks passed. Docker is running. PostgreSQL connected."
        result = _redact_secrets(text)
        assert result == text

    def test_redact_mixed_content(self):
        from modules.real_tests.runner import _redact_secrets
        text = (
            'Check do' 'cker: OK' '\napi_key' '=sk-1234' '567890ab' 'cdef1234' '5678\nChe' 'ck postg' 'res: OK\n' 'password' '=SuperSe' 'cretPass' 'word1234' '56'
        )
        result = _redact_secrets(text)
        assert "docker: OK" in result
        assert "postgres: OK" in result
        assert 'sk-12345' '67890abc' 'def12345' '678' not in result
        assert "SuperSecretPassword123456" not in result

    def test_redact_already_redacted(self):
        from modules.real_tests.runner import _redact_secrets
        text = "token = ***REDACTED***"
        result = _redact_secrets(text)
        assert result.count("***REDACTED***") == 1

    def test_redact_keeps_benign_colon_text(self):
        from modules.real_tests.runner import _redact_secrets
        text = "RuntimeError: controlled runner failure"
        assert _redact_secrets(text) == text

    def test_secret_pattern_covers_all_key_names(self):
        """Verify the regex covers all expected secret key names."""
        import re
        from modules.real_tests.runner import _SECRET_PATTERN
        # Key names that match the regex directly
        direct_keys = [
            "api_key", "apikey", "token", "secret", "password", "passwd", "pwd",
            "private_key", "access_key", "client_secret", "session_secret",
            "jwt_secret", "encryption_key", "internal_api_key", "credentials",
        ]
        for name in direct_keys:
            text = f"{name}=a1b2c3d4e5f6g7h8"
            assert _SECRET_PATTERN.search(text), f"Pattern should match key '{name}'"
        # aws_ and ghp_ are prefix-based; they match when the VALUE starts with the prefix
        assert _SECRET_PATTERN.search('token=gh' 'p_abcdef' 'ghij1234' '567890')
        assert _SECRET_PATTERN.search('token=AK' 'IAIOSFOD' 'NN7EXAMP' 'LE')


# ---------------------------------------------------------------------------
# Issue #95 — adapter, deployment identity, auto-close
# ---------------------------------------------------------------------------

class TestIssue95:
    """Regression tests for i.0.0.0.95 (zero-arg core_api, honest identity,
    strict acceptance for auto-close)."""

    def test_core_api_registry_entry_is_zero_argument_callable(self, monkeypatch):
        monkeypatch.delenv("CORE_ADDRESS", raising=False)
        result = CHECK_REGISTRY["core_api"]()
        assert isinstance(result, tuple) and len(result) == 2
        status, detail = result
        assert status is None, "unconfigured CORE must be not-applicable, not ok"
        assert "not-applicable" in detail

    def test_core_api_registry_entry_uses_core_address(self, monkeypatch):
        called = {}

        def fake_check(core_url: str):
            called["url"] = core_url
            return True, "ok"

        monkeypatch.setenv("CORE_ADDRESS", "http://core:8080")
        monkeypatch.setattr("modules.real_tests.scenarios.check_core_api", fake_check)
        assert CHECK_REGISTRY["core_api"]() == (True, "ok")
        assert called["url"] == "http://core:8080"

    def test_git_commit_has_no_version_or_unknown_fallback(self, monkeypatch, tmp_path):
        from modules.real_tests import runner as runner_mod
        from core import release_identity
        monkeypatch.delenv("GITHUB_SHA", raising=False)
        # No baked release identity in this environment.
        monkeypatch.setenv("VERTEP_RELEASE_IDENTITY_FILE",
                           str(tmp_path / "absent.json"))

        def boom(*args, **kwargs):
            raise OSError("no git")

        monkeypatch.setattr(release_identity.subprocess, "run", boom)
        assert runner_mod._git_commit() == "", "identity must fail closed, not fall back"







# ---------------------------------------------------------------------------
# Issue #96 — GitHub reporting pagination & exactly-once
# ---------------------------------------------------------------------------

class TestIssue96:
    """Regression tests for i.0.0.0.96 (pagination, exactly-once reporting)."""
















    def test_start_persists_prerequisites_and_progress(self, tmp_path, monkeypatch):
        """start() must persist prerequisites/progress for the control surface."""
        from modules.real_tests.runner import DESTRUCTIVE_CHECKS, RealTestRunner
        from modules.real_tests.storage import get_test_run as _get_run

        monkeypatch.setenv("REAL_TESTS_STORAGE_DIR", str(tmp_path / "rt_store2"))
        runner = RealTestRunner()
        run = runner.start("rt::S01", initiator="pytest-prereq")
        stored = _get_run(run.test_run_id)
        assert stored.prerequisites["checks"]
        assert stored.prerequisites["mandatory_checks"] == stored.prerequisites["checks"]
        assert stored.progress.startswith("started:")
        # destructive subset is consistent with the shared constant
        for name in stored.prerequisites["destructive_checks"]:
            assert name in DESTRUCTIVE_CHECKS
        assert stored.prerequisites["requires_confirmation"] == bool(
            stored.prerequisites["destructive_checks"])

    def test_destructive_checks_match_actual_catalog_ids(self):
        """i.0.0.1.50: DESTRUCTIVE_CHECKS must use the factual CHECK_REGISTRY
        IDs — legacy aliases never appear in any scenario and hid the Web
        confirmation, so factual IDs become the destructive contract."""
        from modules.real_tests.runner import DESTRUCTIVE_CHECKS
        from modules.real_tests.scenarios import CHECK_REGISTRY
        for name in DESTRUCTIVE_CHECKS:
            assert name in CHECK_REGISTRY, f"{name} is not a real check ID"

    def test_destructive_subset_requires_confirmation_for_s04(self, tmp_path, monkeypatch):
        """i.0.0.1.50: S04 (backup_roundtrip) requires the destructive confirmation."""
        from modules.real_tests.runner import DESTRUCTIVE_CHECKS, RealTestRunner
        from modules.real_tests.scenarios import find_scenario
        monkeypatch.setenv("REAL_TESTS_STORAGE_DIR", str(tmp_path / "rt_store_dc"))
        assert "backup_roundtrip" in DESTRUCTIVE_CHECKS
        assert set(find_scenario(rt_id="rt::S04")["checks"]) == {"backup_roundtrip"}
        runner = RealTestRunner()
        run = runner.start("rt::S04", initiator="pytest-destructive")
        assert run.prerequisites["requires_confirmation"] is True
        assert run.prerequisites["destructive_checks"] == ["backup_roundtrip"]

    def test_run_checks_updates_progress(self, tmp_path, monkeypatch):
        """run_checks() must advance the persisted progress string."""
        from modules.real_tests.runner import RealTestRunner
        from modules.real_tests.storage import get_test_run as _get_run

        monkeypatch.setenv("REAL_TESTS_STORAGE_DIR", str(tmp_path / "rt_store3"))
        monkeypatch.setattr(
            "modules.real_tests.scenarios.check_docker",
            lambda: (True, "docker ok"),
        )
        monkeypatch.setattr(
            "modules.real_tests.scenarios.check_core_api",
            lambda: (True, "core_api ok"),
        )
        monkeypatch.setattr(
            "modules.real_tests.scenarios._check_health_core",
            lambda: (True, "health ok"),
        )
        runner = RealTestRunner()
        run = runner.start("rt::S01", initiator="pytest-progress")
        run = runner.run_checks(run)
        stored = _get_run(run.test_run_id)
        assert stored.progress.startswith("progress:")
        assert str(len(stored.checks)) in stored.progress




# ---------------------------------------------------------------------------
# Issue #138 — deliver the verified release SHA/version/environment into the
# built runtime (i.0.0.1.38)
# ---------------------------------------------------------------------------

def _write_identity(tmp_path, *, sha, version="9.9.9.9", environment="production"):
    path = tmp_path / "RELEASE_IDENTITY.json"
    path.write_text(json.dumps({
        "version": version, "commit_sha": sha, "environment": environment,
    }), encoding="utf-8")
    return str(path)


class TestIssue138:
    """Baked release identity delivered into a runtime without .git."""


    def test_environment_carries_release_identity(self, tmp_path, monkeypatch):
        from modules.real_tests import runner as runner_mod
        sha = "b" * 40
        monkeypatch.delenv("GITHUB_SHA", raising=False)
        monkeypatch.setenv("VERTEP_RELEASE_IDENTITY_FILE",
                           _write_identity(tmp_path, sha=sha, environment="staging"))
        env = runner_mod._environment()
        assert env["release_sha"] == sha
        assert env["release_environment"] == "staging"






    def test_dockerfile_bakes_release_identity(self):
        text = Path("Dockerfile").read_text(encoding="utf-8")
        assert "ARG VERTEP_RELEASE_SHA" in text
        assert "ARG VERTEP_ENVIRONMENT" in text
        assert "RELEASE_IDENTITY.json" in text



# ---------------------------------------------------------------------------
# Issue #139 — fail-closed auto-close against the full Issue acceptance set
# (i.0.0.1.39)
# ---------------------------------------------------------------------------





def test_backup_browser_telegram_rbac(monkeypatch, tmp_path):
    """The preserved API/Telegram boundary enforces role and system-state gates."""
    import json
    from unittest.mock import Mock
    from fastapi.testclient import TestClient
    from core.app import app
    from core.api import backups
    from core.telegram import handlers
    from core.telegram_store import save_telegram_settings
    from core.security import _hash_secret
    from core.system_state import set_system_state, get_system_state

    config = tmp_path / "config"
    config.mkdir()
    (config / "installation.json").write_text('{"completed_at":"2026-01-01"}')
    (config / "users.json").write_text('{}')
    monkeypatch.setenv("CONFIG_ROOT", str(config))
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path / "update"))
    monkeypatch.setenv("SYSTEM_STATE_BACKEND", "file")
    monkeypatch.setenv("INTERNAL_API_KEY", "disposable-backup-rbac-key")
    monkeypatch.setenv("USERS_JSON", json.dumps({"reader": {
        "password_hash": _hash_secret("backup-reader-password"), "role": "moderator"}}))
    save_telegram_settings(allowed_chat_ids="42,99", admin_chat_ids="42")
    calls = []
    async def backup_service(method, environment, path, payload=None, params=None):
        calls.append((method, environment, path, payload))
        return {"snapshot_id": "rbac-proof"}
    # Only the external Backup Service is controlled; CORE guards remain real.
    monkeypatch.setattr(backups, "_internal_api", backup_service)
    client = TestClient(app)
    assert client.post("/api/system/backups", auth=("reader", "backup-reader-password")).status_code == 403
    assert calls == []
    set_system_state("READ_ONLY", "backup guard proof")
    assert client.post("/api/system/backups").status_code == 423
    assert calls == [] and get_system_state()["state"] == "READ_ONLY"
    set_system_state("NORMAL", "backup positive proof")
    assert client.post("/api/system/backups").json()["snapshot_id"] == "rbac-proof"
    assert len(calls) == 1

    adapter = Mock()
    patch_telegram(monkeypatch, "TelegramAdapter", lambda: adapter)
    def internal_http(method, path, payload=None, timeout=30):
        response = client.request(method, path, json=payload, headers={"Authorization": "",
            "x-vertep-internal-key": "disposable-backup-rbac-key"})
        return response.json() if response.status_code < 400 else {"_error": f"HTTP {response.status_code}"}
    patch_telegram(monkeypatch, "_call_core_api", internal_http)
    def callback(identifier, chat):
        return {"id": identifier, "data": "sys_backup_confirm", "from": {"id": int(chat)},
                "message": {"chat": {"id": chat}}}
    handlers._handle_telegram_callback(callback("backup-moderator", "99"))
    assert "заборонено" in adapter.answer_callback.call_args.args[1].lower()
    assert len(calls) == 1
    handlers._handle_telegram_callback(callback("backup-admin", "42"))
    assert "Backup створено" in adapter.answer_callback.call_args.args[1]
    assert len(calls) == 2
    set_system_state("READ_ONLY", "backup Telegram guard proof")
    handlers._handle_telegram_callback(callback("backup-admin-read-only", "42"))
    assert "HTTP 423" in adapter.answer_callback.call_args.args[1]
    assert len(calls) == 2 and get_system_state()["state"] == "READ_ONLY"


    # MPT lifecycle is implemented elsewhere, check persistent data module exists


def test_error_collection_endpoint_exists(admin_client, monkeypatch):
    """Backend error collection endpoint exists."""
    resp = admin_client.post("/api/errors/collect", json={
        "timestamp": "2026-01-01T00:00:00Z",
        "error": "test",
        "user_agent": "test",
        "url": "http://test"
    }, auth=("admin", "secret123"))
    assert resp.status_code == 200
    assert resp.json()["accepted"] is True


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


# ---------------------------------------------------------------------------
# Issue #451 — local catalog vs open real-server Issues
# ---------------------------------------------------------------------------







def test_gpu_scenario_is_not_applicable_on_a_stand_without_gpu(monkeypatch, tmp_path):
    """S03 on a NOGPU stand failed with health_probe_failed; the stand simply has no GPU."""
    from modules.real_tests import scenarios
    from modules.real_tests.models import CheckStatus
    monkeypatch.setattr("core.first_run.runtime_hardware", lambda: {"gpu": {"vendor": "none"}})
    monkeypatch.setattr("core.first_run.config_root", lambda: tmp_path)
    (tmp_path / "deployment-plan.json").write_text(json.dumps({"schema": 2, "system_components": ["core", "worker"], "selected_modules": ["text"]}))
    passed, detail = scenarios._check_gpu_probe()
    assert passed is None and detail.startswith(scenarios.NOT_APPLICABLE)
    (tmp_path / "deployment-plan.json").write_text(json.dumps({"schema": 2, "system_components": ["core", "worker"], "selected_modules": ["image"]}))
    assert scenarios._gpu_stand() is True
    assert CheckStatus.NOT_APPLICABLE.value == "NOT_APPLICABLE"


# ---------------------------------------------------------------------------
# Runner and API without GitHub reporting (#561): the LAB reports, CORE only runs.
# ---------------------------------------------------------------------------

class TestRunnerWithoutGitHub:
    @staticmethod
    def _wait_for_terminal_status(admin_client, test_run_id, timeout=5):
        return TestRealTestsAPI._wait_for_terminal_status(admin_client, test_run_id, timeout)

    def test_find_scenario_not_found(self):
        assert find_scenario(rt_id="rt::NONEXISTENT") is None

    def test_run_full_lifecycle(self, runner, monkeypatch):
        monkeypatch.setitem(CHECK_REGISTRY, "docker", lambda: (True, "docker ok"))
        monkeypatch.setitem(CHECK_REGISTRY, "bootstrap_first_run",
                            lambda: (None, "procedure not executed in-process"))
        result = runner.run("rt::S01", initiator="test", check_names=["docker"])
        assert result.final_result == "PROCEDURE"

    def test_run_full_lifecycle_pass_when_all_checks_pass(self, runner, monkeypatch):
        monkeypatch.setitem(CHECK_REGISTRY, "docker", lambda: (True, "docker ok"))
        monkeypatch.setitem(CHECK_REGISTRY, "bootstrap_first_run", lambda: (True, "ok"))
        result = runner.run("rt::S01", initiator="test", check_names=["docker"])
        assert result.final_result == "PASS"

    def test_run_test_endpoint(self, admin_client, monkeypatch):
        def mock_start(self, *args, **kwargs):
            run = TestRun(
                rt_id="rt::S01",
                version="0.0.1.0", commit_sha="abc",
                environment={}, hardware={}, core_node_id="core-1", targets=[],
            )
            run.checks = []
            run.final_result = "PASS"
            run.status = TestRunStatus.PASS
            return run

        def mock_checks(self, run, check_names=None):
            return run

        def mock_finalize(self, run):
            run.status = TestRunStatus.PASS
            run.final_result = "PASS"
            return run


        monkeypatch.setattr(RealTestRunner, "start", mock_start)
        monkeypatch.setattr(RealTestRunner, "run_checks", mock_checks)
        monkeypatch.setattr(RealTestRunner, "finalize", mock_finalize)

        resp = admin_client.post("/api/real-tests/run",
                                 json={"rt_id": "rt::S01", "confirm_destructive": True},
                                 auth=("admin", "secret123"))
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "RUNNING"
        terminal = self._wait_for_terminal_status(admin_client, data["test_run_id"])
        assert terminal["status"] == "PASS"

    def test_run_endpoint_executes_checks_and_persists_terminal_progress(
        self, admin_client, monkeypatch
    ):
        from modules.real_tests import api
        from modules.real_tests.storage import get_test_run as _get_run

        monkeypatch.setattr(api, "_runner", None)
        entered_check = threading.Event()
        continue_check = threading.Event()

        def controlled_check():
            entered_check.set()
            assert continue_check.wait(5), "controlled check was not released"
            return True, "controlled check passed"

        monkeypatch.setitem(CHECK_REGISTRY, "bootstrap_first_run", controlled_check)

        response = admin_client.post(
            "/api/real-tests/run",
            json={"rt_id": "rt::S01", "confirm_destructive": True},
            auth=("admin", "secret123"),
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["status"] == "RUNNING"
        assert data["progress"] == "started: 0/1 checks"
        assert entered_check.wait(5), "background Runner did not enter the real check loop"

        progress = admin_client.get(
            f"/api/real-tests/runs/{data['test_run_id']}/progress",
            auth=("admin", "secret123"),
        ).json()
        assert progress["status"] == "RUNNING"
        assert progress["progress"] == "started: 0/1 checks"

        continue_check.set()
        terminal = self._wait_for_terminal_status(admin_client, data["test_run_id"])
        assert terminal["status"] == "PASS"
        persisted = _get_run(data["test_run_id"])
        assert persisted is not None
        assert persisted.final_result == "PASS"
        assert persisted.progress == "progress: 1/1 - bootstrap_first_run"
        assert [check.name for check in persisted.checks] == ["bootstrap_first_run"]

    def test_green_web_run_flow_full_lifecycle(self, admin_client, monkeypatch):
        """#188.2: green Web list→prerequisites→confirmation→run→progress→report/history."""
        from modules.real_tests import api
        from modules.real_tests.storage import get_test_run as _get_run

        monkeypatch.setattr(api, "_runner", None)

        # Mock the runner to execute checks and report successfully
        def mock_start(self, *args, **kwargs):
            run = TestRun(
                rt_id="rt::S01", version="0.0.1.0",
                commit_sha="abc", environment={}, hardware={},
                core_node_id="core-1", targets=[],
            )
            run.checks = []
            run.progress = "started: 0/1 checks"
            update_test_run(run)
            return run

        def mock_checks(self, run, check_names=None):
            run.checks.append(CheckResult(
                name="bootstrap_first_run", status=CheckStatus.PASS, detail="ok",
                duration_ms=10, evidence={}, error=None,
            ))
            run.progress = "progress: 1/1 - bootstrap_first_run"
            update_test_run(run)
            return run

        def mock_finalize(self, run):
            run.status = TestRunStatus.PASS
            run.final_result = "PASS"
            run.finished_at = utc_now()
            update_test_run(run)
            return run


        monkeypatch.setattr(RealTestRunner, "start", mock_start)
        monkeypatch.setattr(RealTestRunner, "run_checks", mock_checks)
        monkeypatch.setattr(RealTestRunner, "finalize", mock_finalize)

        # 1) List scenarios
        resp = admin_client.get("/api/real-tests/scenarios",
                                auth=("admin", "secret123"))
        assert resp.status_code == 200

        # 2) Prerequisites for destructive scenario
        resp = admin_client.get("/api/real-tests/scenarios/rt::S01/prerequisites",
                                auth=("admin", "secret123"))
        assert resp.status_code == 200
        pre = resp.json()
        assert pre["requires_confirmation"] is True

        # 3) Run (confirm destructive)
        resp = admin_client.post("/api/real-tests/run",
                                 json={"rt_id": "rt::S01", "confirm_destructive": True},
                                 auth=("admin", "secret123"))
        assert resp.status_code == 200
        data = resp.json()
        test_run_id = data["test_run_id"]
        assert data["status"] == "RUNNING"

        # 4) Progress polling reaches terminal PASS
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            prog = admin_client.get(
                f"/api/real-tests/runs/{test_run_id}/progress",
                auth=("admin", "secret123"),
            ).json()
            if prog["status"] != TestRunStatus.RUNNING.value:
                break
            time.sleep(0.01)
        assert prog["status"] == TestRunStatus.PASS.value

        # 5) Get run report
        resp = admin_client.get(f"/api/real-tests/runs/{test_run_id}",
                                auth=("admin", "secret123"))
        assert resp.status_code == 200
        report = resp.json()
        assert report["result"] == "PASS"

        # 6) Persisted run has terminal state
        persisted = _get_run(test_run_id)
        assert persisted is not None
        assert persisted.status is TestRunStatus.PASS
        assert persisted.final_result == "PASS"


    def test_run_endpoint_records_factual_initiator(self, admin_client, monkeypatch):
        """POST /api/real-tests/run must store the authenticated actor."""
        from fastapi.testclient import TestClient as _TC
        from core.app import app as _app

        captured = {}

        def mock_start(self, rt_id, initiator="api", **kwargs):
            captured["initiator"] = initiator
            run = TestRun(rt_id="rt::S01",
                          version="0.0.1.0", commit_sha="abc",
                          environment={}, hardware={}, core_node_id="core-1",
                          targets=[], initiator=initiator)
            run.checks = []
            run.final_result = "PASS"
            run.status = TestRunStatus.PASS
            return run

        monkeypatch.setattr(RealTestRunner, "start", mock_start)
        monkeypatch.setattr(RealTestRunner, "run_checks", lambda self, run, check_names=None: run)
        monkeypatch.setattr(RealTestRunner, "finalize", lambda self, run: run)
        resp = admin_client.post("/api/real-tests/run",
                                 json={"rt_id": "rt::S01", "confirm_destructive": True},
                                 auth=("admin", "secret123"))
        assert resp.status_code == 200
        assert captured.get("initiator") == "admin"

    def test_run_endpoint_persists_confirmation(self, admin_client, monkeypatch):
        """POST /api/real-tests/run must persist confirmation + actor."""
        from modules.real_tests.runner import RealTestRunner
        from modules.real_tests.storage import get_test_run as _get_run

        real_start = RealTestRunner.start

        def spy_start(self, rt_id, initiator="api", **kwargs):
            run = real_start(self, rt_id, initiator=initiator)
            assert initiator == "admin"
            return run

        monkeypatch.setattr(RealTestRunner, "start", spy_start)
        monkeypatch.setattr(RealTestRunner, "run_checks", lambda self, run, check_names=None: run)
        monkeypatch.setattr(RealTestRunner, "finalize", lambda self, run: run)
        resp = admin_client.post("/api/real-tests/run",
                                 json={"rt_id": "rt::S01", "confirm_destructive": True},
                                 auth=("admin", "secret123"))
        assert resp.status_code == 200
        stored = _get_run(resp.json()["test_run_id"])
        assert stored.initiator == "admin"
        assert stored.destructive_confirmation is True
        assert stored.confirmation_timestamp

    def test_list_runs_exposes_progress_and_initiator(self, admin_client, monkeypatch):
        """GET /api/real-tests/runs must expose progress/initiator/confirmation."""
        from modules.real_tests.runner import RealTestRunner

        monkeypatch.setattr(RealTestRunner, "run_checks", lambda self, run, check_names=None: run)
        monkeypatch.setattr(RealTestRunner, "finalize", lambda self, run: run)
        created = admin_client.post("/api/real-tests/run",
                                    json={"rt_id": "rt::S01", "confirm_destructive": True},
                                    auth=("admin", "secret123"))
        assert created.status_code == 200
        listed = admin_client.get("/api/real-tests/runs", auth=("admin", "secret123"))
        assert listed.status_code == 200
        rows = [r for r in listed.json()["runs"]
                if r["test_run_id"] == created.json()["test_run_id"]]
        assert rows
        row = rows[0]
        assert row["initiator"] == "admin"
        assert row["progress"]
        assert row["destructive_confirmation"] is True
        assert row["confirmation_timestamp"]

    def test_baked_identity_used_without_git(self, tmp_path, monkeypatch):
        from core import release_identity
        sha = "a" * 40
        monkeypatch.delenv("GITHUB_SHA", raising=False)
        monkeypatch.setenv("VERTEP_RELEASE_IDENTITY_FILE",
                           _write_identity(tmp_path, sha=sha, environment="production"))
        monkeypatch.setattr(release_identity.subprocess, "run",
                            lambda *a, **k: (_ for _ in ()).throw(OSError("no git")))

        assert release_identity.resolve_release_sha() == sha
        assert release_identity.resolve_release_version() == "9.9.9.9"
        assert release_identity.resolve_release_environment() == "production"

    def test_missing_identity_fails_closed_without_git(self, tmp_path, monkeypatch):
        from core import release_identity
        monkeypatch.delenv("GITHUB_SHA", raising=False)
        monkeypatch.setenv("VERTEP_RELEASE_IDENTITY_FILE",
                           str(tmp_path / "absent.json"))
        monkeypatch.setattr(release_identity.subprocess, "run",
                            lambda *a, **k: (_ for _ in ()).throw(OSError("no git")))
        assert release_identity.resolve_release_sha() == ""

    def test_release_workflow_passes_release_sha(self):
        text = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
        assert "VERTEP_RELEASE_SHA=${{ github.sha }}" in text
        assert "VERTEP_ENVIRONMENT=production" in text


class TestS03PrerequisitesAlignment:
    """Contract test: verify alignment between prerequisites.requires_confirmation
    and POST /api/real-tests/run guard for rt::S03.

    S03 checks (comfyui_probe, gpu) are NOT destructive — they must not be in
    DESTRUCTIVE_CHECKS, the prerequisites endpoint must return
    requires_confirmation=false, and the run endpoint must accept S03 without
    confirm_destructive.  Conversely, S04 (backup_roundtrip) IS destructive
    and must require confirmation."""

    def test_s03_checks_not_in_destructive_checks(self):
        """S03 scenario checks (comfyui_probe, gpu) are NOT in DESTRUCTIVE_CHECKS."""
        from modules.real_tests.runner import DESTRUCTIVE_CHECKS
        from modules.real_tests.scenarios import find_scenario

        scenario = find_scenario(rt_id="rt::S03")
        assert scenario is not None, "S03 scenario must exist"
        s03_checks = set(scenario.get("checks", []))
        assert s03_checks == {"comfyui_probe", "gpu"}, f"S03 checks: {s03_checks}"

        # Verify none of S03 checks are in DESTRUCTIVE_CHECKS
        for check in s03_checks:
            assert check not in DESTRUCTIVE_CHECKS, f"{check} must not be destructive"

    def test_s04_checks_in_destructive_checks(self):
        """S04 scenario check (backup_roundtrip) IS in DESTRUCTIVE_CHECKS."""
        from modules.real_tests.runner import DESTRUCTIVE_CHECKS
        from modules.real_tests.scenarios import find_scenario

        scenario = find_scenario(rt_id="rt::S04")
        assert scenario is not None, "S04 scenario must exist"
        s04_checks = set(scenario.get("checks", []))
        assert s04_checks == {"backup_roundtrip"}, f"S04 checks: {s04_checks}"

        # Verify S04 check IS in DESTRUCTIVE_CHECKS
        for check in s04_checks:
            assert check in DESTRUCTIVE_CHECKS, f"{check} must be destructive"

    def test_prerequisites_endpoint_returns_requires_confirmation_false_for_s03(self, admin_client):
        """GET /api/real-tests/scenarios/rt::S03/prerequisites returns requires_confirmation: false."""
        resp = admin_client.get(
            "/api/real-tests/scenarios/rt::S03/prerequisites",
            auth=("admin", "secret123"),
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["checks"] == ["comfyui_probe", "gpu"]
        assert data["destructive_checks"] == []
        assert data["requires_confirmation"] is False

    def test_prerequisites_endpoint_returns_requires_confirmation_true_for_s04(self, admin_client):
        """GET /api/real-tests/scenarios/rt::S04/prerequisites returns requires_confirmation: true."""
        resp = admin_client.get(
            "/api/real-tests/scenarios/rt::S04/prerequisites",
            auth=("admin", "secret123"),
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["checks"] == ["backup_roundtrip"]
        assert data["destructive_checks"] == ["backup_roundtrip"]
        assert data["requires_confirmation"] is True

    def test_run_endpoint_allows_s03_without_confirm_destructive(self, admin_client, monkeypatch):
        """POST /api/real-tests/run allows S03 without confirm_destructive."""
        from modules.real_tests.runner import RealTestRunner
        from modules.real_tests.models import TestRun, TestRunStatus, CheckResult, CheckStatus
        from modules.real_tests.storage import get_test_run as _get_run
        import time

        # Mock runner to complete immediately
        def mock_start(self, rt_id, initiator="api", **kwargs):
            run = TestRun(
                rt_id=rt_id, version="0.0.1.0", commit_sha="abc",
                environment={}, hardware={}, core_node_id="core-1", targets=[],
                initiator=initiator
            )
            run.checks = []
            run.progress = "started: 0/2 checks"
            return run

        def mock_checks(self, run, check_names=None):
            run.checks.extend([
                CheckResult(
                    name="comfyui_probe", status=CheckStatus.PASS,
                    detail="ok", duration_ms=10, evidence={}, error=None
                ),
                CheckResult(
                    name="gpu", status=CheckStatus.PASS,
                    detail="ok", duration_ms=10, evidence={}, error=None
                ),
            ])
            run.progress = "progress: 2/2 - gpu"
            return run

        def mock_finalize(self, run):
            run.status = TestRunStatus.PASS
            run.final_result = "PASS"
            return run

        monkeypatch.setattr(RealTestRunner, "start", mock_start)
        monkeypatch.setattr(RealTestRunner, "run_checks", mock_checks)
        monkeypatch.setattr(RealTestRunner, "finalize", mock_finalize)

        # Call WITHOUT confirm_destructive — should succeed for S03
        resp = admin_client.post(
            "/api/real-tests/run",
            json={"rt_id": "rt::S03", "confirm_destructive": False},
            auth=("admin", "secret123"),
        )
        assert resp.status_code == 200, f"S03 should not require confirm_destructive: {resp.text}"
        data = resp.json()
        assert data["status"] == "RUNNING"

        # Wait for completion
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            prog = admin_client.get(
                f"/api/real-tests/runs/{data['test_run_id']}/progress",
                auth=("admin", "secret123"),
            ).json()
            if prog["status"] != TestRunStatus.RUNNING.value:
                break
            time.sleep(0.01)
        assert prog["status"] == "PASS"

    def test_run_endpoint_rejects_s04_without_confirm_destructive(self, admin_client):
        """POST /api/real-tests/run rejects S04 without confirm_destructive."""
        resp = admin_client.post(
            "/api/real-tests/run",
            json={"rt_id": "rt::S04", "confirm_destructive": False},
            auth=("admin", "secret123"),
        )
        assert resp.status_code == 403, f"S04 must require confirm_destructive: {resp.text}"
        assert "Destructive confirmation required" in resp.json()["detail"]

    def test_run_endpoint_accepts_s04_with_confirm_destructive(self, admin_client, monkeypatch):
        """POST /api/real-tests/run accepts S04 WITH confirm_destructive."""
        from modules.real_tests.runner import RealTestRunner
        from modules.real_tests.models import TestRun, TestRunStatus, CheckResult, CheckStatus
        import time

        def mock_start(self, rt_id, initiator="api", **kwargs):
            run = TestRun(
                rt_id=rt_id, version="0.0.1.0", commit_sha="abc",
                environment={}, hardware={}, core_node_id="core-1", targets=[],
                initiator=initiator
            )
            run.checks = []
            run.progress = "started: 0/1 checks"
            return run

        def mock_checks(self, run, check_names=None):
            run.checks.append(
                CheckResult(
                    name="backup_roundtrip", status=CheckStatus.SKIPPED,
                    detail="procedure not executed", duration_ms=10, evidence={}, error=None
                )
            )
            run.progress = "progress: 1/1 - backup_roundtrip"
            return run

        def mock_finalize(self, run):
            run.status = TestRunStatus.PASS
            run.final_result = "PROCEDURE"
            return run

        monkeypatch.setattr(RealTestRunner, "start", mock_start)
        monkeypatch.setattr(RealTestRunner, "run_checks", mock_checks)
        monkeypatch.setattr(RealTestRunner, "finalize", mock_finalize)

        resp = admin_client.post(
            "/api/real-tests/run",
            json={"rt_id": "rt::S04", "confirm_destructive": True},
            auth=("admin", "secret123"),
        )
        assert resp.status_code == 200, f"S04 with confirm_destructive should succeed: {resp.text}"
        data = resp.json()
        assert data["status"] == "RUNNING"

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            prog = admin_client.get(
                f"/api/real-tests/runs/{data['test_run_id']}/progress",
                auth=("admin", "secret123"),
            ).json()
            if prog["status"] != TestRunStatus.RUNNING.value:
                break
            time.sleep(0.01)
        assert prog["status"] == "PASS"
