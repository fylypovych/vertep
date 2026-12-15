"""Real Test Runner API routes.

Provides endpoints for listing available real-test scenarios, launching
test runs and retrieving results.  CORE never talks to GitHub: the LAB calls
these routes with its connection token, keeps the history and reports to the
Issue (#561).  Every route needs an administrator or the LAB token and the
``real_test`` operation to be allowed by the current system state.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
from threading import Lock
import time
from concurrent.futures import Future, ThreadPoolExecutor

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..real_tests.runner import DESTRUCTIVE_CHECKS, RealTestRunner
from ..real_tests.scenarios import available_checks, load_scenarios
from ..real_tests.storage import get_test_run, list_test_runs, update_test_run
from ..system_state import operation_allowed
from ..version import application_version


router = APIRouter()


def lab_token_valid(supplied: str) -> bool:
    """The LAB connection token (#491) — the one credential the LAB holds for CORE."""
    import secrets
    from ..lab_connection import lease_token_valid
    token = os.getenv("LAB_LEASE_TOKEN", "")
    return bool(supplied) and ((bool(token) and secrets.compare_digest(supplied, token))
                               or lease_token_valid(supplied))
_runner: RealTestRunner | None = None
_run_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="real-test-run")
_logger = logging.getLogger(__name__)

# Shared with core.real_tests.runner (single source of truth, i.0.0.0.96).
_DESTRUCTIVE_CHECKS = DESTRUCTIVE_CHECKS


class RunRequest(BaseModel):
    rt_id: str = Field(min_length=1, max_length=128)
    check_names: list[str] | None = None
    confirm_destructive: bool = False
    confirmation_token: str | None = Field(default=None, max_length=128)

class ErrorReport(BaseModel):
    timestamp: str
    error: str
    user_agent: str | None = None
    url: str | None = None


def _get_runner() -> RealTestRunner:
    global _runner
    if _runner is None:
        _runner = RealTestRunner()
    return _runner


def _check_operation() -> None:
    if not operation_allowed("real_test"):
        raise HTTPException(
            status_code=423,
            detail="Operation 'real_test' is blocked by the current system state",
        )


def _execute_run(runner: RealTestRunner, run, check_names: list[str] | None,
                 confirmed_plan: dict | None = None) -> None:
    from ..real_tests.models import TestRunStatus, utc_now
    from ..logging_config import secret_redact

    def _terminal_failure(exc: Exception) -> None:
        try:
            run.status = TestRunStatus.FAIL
            run.final_result = "FAIL"
            run.finished_at = utc_now()
            run.progress = "failed"
            run.error_details = secret_redact(f"{type(exc).__name__}: {exc}")[:2000]
            update_test_run(run)
        except Exception:
            _logger.exception(
                "Real test run %s could not persist terminal failure", run.test_run_id
            )

    try:
        if confirmed_plan is not None:
            from ..real_tests.scenarios import find_scenario
            scenario = find_scenario(rt_id=run.rt_id)
            if scenario is None or _lab_plan(run.rt_id, scenario) != confirmed_plan:
                raise RuntimeError("The confirmed LAB plan changed before execution")
        run = runner.run_checks(run, check_names=check_names)
        run = runner.finalize(run)
    except Exception as exc:
        _terminal_failure(exc)
        _logger.exception("Real test run %s failed during execution", run.test_run_id)
        return

    update_test_run(run)


def _observe_run(future: Future, test_run_id: str) -> None:
    try:
        future.result()
    except Exception:
        _logger.exception("Real test run %s background task failed", test_run_id)
        from ..real_tests.models import TestRunStatus, utc_now
        from ..logging_config import secret_redact
        from ..real_tests.storage import get_test_run, update_test_run
        run = get_test_run(test_run_id)
        if run is not None and run.status == TestRunStatus.RUNNING:
            run.status = TestRunStatus.FAIL
            run.final_result = "FAIL"
            run.finished_at = utc_now()
            run.progress = "failed"
            run.error_details = secret_redact("background task failed")[:2000]
            update_test_run(run)


@router.get("/api/real-tests/scenarios")
def scenarios():
    _check_operation()
    loaded = load_scenarios()
    return {
        # Local catalog of runnable scenarios; the LAB binds them to Issues by rt::Sxx markers.
        "source": "local_catalog",
        "scenarios": [
            {
                "id": s["id"],
                "name": s["name"],
                "rt_id": s.get("rt", "").split()[0],
                "covers": s.get("covers", []),
                "description": s.get("description", ""),
                "checks": s.get("checks", []),
            }
            for s in loaded
        ],
        "available_checks": available_checks(),
        "version": application_version(),
    }


# LOCAL CORE process state is intentional: a restart or routing to a different
# process invalidates approval instead of accidentally allowing an old plan.
_lab_confirmations: dict[str, tuple[float, str]] = {}
_lab_confirmation_lock = Lock()
_LAB_CONFIRMATION_SECONDS = 120


def _lab_plan(rt_id: str, scenario: dict) -> dict:
    from ..real_tests import scenarios as helpers
    from ..real_tests.runner import _git_commit
    return {"rt_id": rt_id, "name": scenario.get("name", ""),
            "checks": list(scenario.get("checks") or []),
            "core_node_id": helpers.core_node_id(),
            "worker_node_ids": sorted(str(node["node_id"]) for node in helpers.nodes_list()),
            "version": helpers.current_version(), "commit": _git_commit()}


def _plan_fingerprint(plan: dict, credential: str) -> str:
    subject = {"plan": plan, "credential": hashlib.sha256(credential.encode()).hexdigest()}
    return hashlib.sha256(json.dumps(subject, sort_keys=True).encode()).hexdigest()


@router.get("/api/real-tests/scenarios/{rt_id}/lab-confirmation")
def lab_confirmation(rt_id: str, request: Request):
    _check_operation()
    from ..real_tests.scenarios import find_scenario
    credential = request.headers.get("x-vertep-lab-token", "")
    if not lab_token_valid(credential):
        raise HTTPException(403, "LAB connection is required")
    scenario = find_scenario(rt_id=rt_id)
    if scenario is None:
        raise HTTPException(404, "Unknown rt_id")
    if not _DESTRUCTIVE_CHECKS.intersection(scenario.get("checks") or []):
        return {"requires_confirmation": False}
    plan = _lab_plan(rt_id, scenario)
    if not plan["core_node_id"]:
        raise HTTPException(409, "Cannot identify the target CORE")
    now = time.monotonic()
    with _lab_confirmation_lock:
        for key in [key for key, row in _lab_confirmations.items() if row[0] <= now]:
            del _lab_confirmations[key]
        if len(_lab_confirmations) >= 128:
            raise HTTPException(429, "Too many pending confirmations")
        token = secrets.token_urlsafe(32)
        _lab_confirmations[token] = (now + _LAB_CONFIRMATION_SECONDS, _plan_fingerprint(plan, credential))
    return {"requires_confirmation": True, "confirmation_token": token,
            "expires_in": _LAB_CONFIRMATION_SECONDS, "plan": plan}


@router.post("/api/real-tests/run")
def run_test(payload: RunRequest, request: Request):
    _check_operation()
    from ..real_tests.scenarios import find_scenario

    scenario = find_scenario(rt_id=payload.rt_id)
    requires_confirmation = bool(
        scenario and any(c in _DESTRUCTIVE_CHECKS for c in scenario.get("checks", []))
    )
    lab_credential = request.headers.get("x-vertep-lab-token", "")
    is_lab = lab_token_valid(lab_credential)
    confirmed_plan = None
    if requires_confirmation:
        if is_lab:
            # The LAB confirmation displays the complete ordered check list.
            if not payload.confirm_destructive or not payload.confirmation_token or payload.check_names is not None:
                raise HTTPException(403, "Confirm the current complete LAB test plan")
            confirmed_plan = _lab_plan(payload.rt_id, scenario)
            expected = _plan_fingerprint(confirmed_plan, lab_credential)
            with _lab_confirmation_lock:
                grant = _lab_confirmations.pop(payload.confirmation_token, None)
            if grant is None or grant[0] <= time.monotonic() or not secrets.compare_digest(grant[1], expected):
                raise HTTPException(403, "LAB test plan confirmation expired or no longer matches")
        elif not payload.confirm_destructive:
            raise HTTPException(403, "Destructive confirmation required; set confirm_destructive=true")
    import base64 as _b64
    import binascii as _binascii
    from core.security import _authenticate_user as _auth_user, _valid_session as _valid_sess
    actor = "unknown"
    _identity = _valid_sess(request.cookies.get("vertep_session", ""))
    if is_lab:
        actor = "lab"
    elif _identity:
        actor = _identity[0]
    else:
        try:
            _scheme, _encoded = (request.headers.get("authorization", "") or "").split(" ", 1)
            _user, _supplied = _b64.b64decode(_encoded).decode().split(":", 1)
            if _scheme.lower() == "basic" and _auth_user(_user, _supplied):
                actor = _user
        except (ValueError, UnicodeError, _binascii.Error):
            pass
    runner = _get_runner()
    try:
        run = runner.start(payload.rt_id, initiator=actor)
    except ValueError as exc:
        # Issue #84: a Runner error may embed provider credentials, so the API
        # response must not echo the raw exception text.
        from ..logging_config import redact_payload, secret_redact

        raise HTTPException(status_code=404, detail=secret_redact(str(exc))) from exc
    # i.0.0.0.96: persist the pre-execution confirmation with the run.
    from ..real_tests.models import utc_now as _utc_now
    from ..real_tests.storage import audit_entry as _audit
    run.destructive_confirmation = bool(payload.confirm_destructive)
    run.confirmation_timestamp = _utc_now()
    update_test_run(run)
    _audit(run.test_run_id, "confirmed",
           "pre-execution confirmation by {}".format(actor), actor)
    if confirmed_plan is None:
        future = _run_executor.submit(_execute_run, runner, run, payload.check_names)
    else:
        future = _run_executor.submit(_execute_run, runner, run, confirmed_plan["checks"], confirmed_plan)
    future.add_done_callback(lambda completed: _observe_run(completed, run.test_run_id))
    return {"test_run_id": run.test_run_id, "status": "RUNNING",
            "result": None, "rt_id": run.rt_id, "progress": run.progress}


@router.get("/api/real-tests/runs")
def list_runs(limit: int = 50):
    _check_operation()
    runs = list_test_runs(limit=max(1, min(limit, 500)))
    return {"runs": [
        {"test_run_id": r.test_run_id, "rt_id": r.rt_id, "rt_issue_number": r.rt_issue_number,
         "version": r.version, "commit_sha": r.commit_sha, "status": r.status.value,
         "final_result": r.final_result, "started_at": r.started_at,
         "finished_at": r.finished_at, "initiator": r.initiator,
         "progress": r.progress, "prerequisites": r.prerequisites,
         "destructive_confirmation": r.destructive_confirmation,
         "confirmation_timestamp": r.confirmation_timestamp}
        for r in runs
    ]}


@router.get("/api/real-tests/scenarios/{rt_id}/prerequisites")
def scenario_prerequisites(rt_id: str):
    """i.0.0.0.96: describe what a run will actually execute before the user
    confirms it, so destructive checks are visible up front."""
    _check_operation()
    from ..real_tests.scenarios import find_scenario
    scenario = find_scenario(rt_id=rt_id)
    if scenario is None:
        raise HTTPException(status_code=404, detail="Unknown rt_id")
    checks = scenario.get("checks", [])
    destructive = [c for c in checks if c in _DESTRUCTIVE_CHECKS]
    return {
        "rt_id": rt_id,
        "name": scenario.get("name", ""),
        "description": scenario.get("description", ""),
        "checks": checks,
        "mandatory_checks": checks,
        "destructive_checks": destructive,
        "requires_confirmation": bool(destructive),
    }


@router.get("/api/real-tests/runs/{test_run_id}")
def get_run(test_run_id: str):
    _check_operation()
    run = get_test_run(test_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Test run not found")
    return _get_runner().get_report(test_run_id)


@router.get("/api/real-tests/runs/{test_run_id}/progress")
def get_run_progress(test_run_id: str):
    """Issue #188.2: provide live progress for Runner Web UI polling."""
    _check_operation()
    run = get_test_run(test_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Test run not found")
    return {
        "test_run_id": run.test_run_id,
        "rt_id": run.rt_id,
        "status": run.status.value,
        "progress": run.progress,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
    }


@router.post("/api/errors/collect")
def collect_errors(report: ErrorReport):
    """Collect page errors from Web UI for diagnostics."""
    # Fail closed: store error metadata, do not expose secrets
    import logging
    logger = logging.getLogger("vertep.errors")
    logger.warning("Collected page error", extra={
        "timestamp": report.timestamp,
        "user_agent": report.user_agent,
        "url": report.url,
        "error": str(report.error)[:500],
    })
    return {"accepted": True}
