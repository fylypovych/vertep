"""Owner-facing LAB plan checks use a fake executor; no real checks are run."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Request

from modules.real_tests import api as real_tests
from modules.real_tests import scenarios


@pytest.fixture
def isolated_plan(monkeypatch):
    plan = {"rt_id": "rt::S04", "name": "Disposable scenario", "checks": ["backup_roundtrip"],
            "core_node_id": "core-local", "worker_node_ids": ["worker-local"],
            "version": "0.0.5.62", "commit": "test-sha"}
    monkeypatch.setattr(real_tests, "_lab_confirmations", {})
    monkeypatch.setattr(real_tests, "_check_operation", lambda: None)
    monkeypatch.setattr(real_tests, "lab_token_valid", lambda token: token == "lab-test-token")
    monkeypatch.setattr(scenarios, "find_scenario", lambda **_kwargs: plan)
    monkeypatch.setattr(real_tests, "_lab_plan", lambda *_args: dict(plan))
    request = Request({"type": "http", "headers": [(b"x-vertep-lab-token", b"lab-test-token")]})
    return plan, request


def test_confirmed_lab_plan_submits_exact_checks_without_running_them(monkeypatch, isolated_plan):
    plan, request = isolated_plan
    calls = []
    runner = SimpleNamespace(start=lambda *_args, **_kw: SimpleNamespace(
        test_run_id="fake-run", rt_id=plan["rt_id"], progress="queued"))
    fake_future = SimpleNamespace(add_done_callback=lambda _callback: None)
    monkeypatch.setattr(real_tests, "_get_runner", lambda: runner)
    monkeypatch.setattr(real_tests, "_run_executor", SimpleNamespace(
        submit=lambda *args: calls.append(args) or fake_future))
    monkeypatch.setattr(real_tests, "update_test_run", lambda _run: None)
    monkeypatch.setattr("modules.real_tests.storage.audit_entry", lambda *_args: None)

    offer = real_tests.lab_confirmation(plan["rt_id"], request)
    assert offer["plan"] == plan and offer["requires_confirmation"]
    payload = real_tests.RunRequest(rt_id=plan["rt_id"], confirm_destructive=True,
                                    confirmation_token=offer["confirmation_token"])
    assert real_tests.run_test(payload, request)["test_run_id"] == "fake-run"
    assert len(calls) == 1 and calls[0][-2:] == (plan["checks"], plan)
    with pytest.raises(HTTPException, match="expired"):
        real_tests.run_test(payload, request)


def test_lab_plan_requires_explicit_owner_response_and_unchanged_target(isolated_plan, monkeypatch):
    plan, request = isolated_plan
    monkeypatch.setattr(real_tests, "_get_runner", lambda: pytest.fail("No checks may be queued"))
    offer = real_tests.lab_confirmation(plan["rt_id"], request)
    with pytest.raises(HTTPException, match="Confirm the current"):
        real_tests.run_test(real_tests.RunRequest(rt_id=plan["rt_id"],
                            confirmation_token=offer["confirmation_token"]), request)
    plan["core_node_id"] = "new-core"
    with pytest.raises(HTTPException, match="no longer matches"):
        real_tests.run_test(real_tests.RunRequest(rt_id=plan["rt_id"], confirm_destructive=True,
                            confirmation_token=offer["confirmation_token"]), request)
