"""«Реальні тести» in the LAB (#561): scenarios, runs, progress, history, GitHub report.

The checks still execute on the stand through the CORE runner API
(``/api/real-tests/*``, authorised by the LAB connection token); CORE no longer
talks to GitHub. The LAB keeps its own history of the runs it started and writes
the result to the Issue the run was started for. The report is a comment only:
the Issue state is never changed, only the owner closes Issues (AGENTS.md §4.5).
"""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from .state_store import read_json, write_json

TOKEN_HEADER = "X-Vertep-Lab-Token"
TERMINAL = {"PASS", "FAIL", "REPORTED", "REPORT_PENDING"}
_lock = threading.RLock()


class RealTestsError(RuntimeError):
    pass


class CoreRealTests:
    """The CORE runner API as the LAB sees it; nothing else of CORE is reachable."""

    def __init__(self, base_url: str = "", *, token: str = "", timeout: float = 30.0, opener=None):
        self._base_url, self._token = base_url, token
        self.timeout = timeout
        if opener is None:
            from .tls import resource_context
            opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=resource_context()))
        self._opener = opener

    @property
    def base_url(self) -> str:  # read per call: a settings change applies without a restart
        return (self._base_url or os.getenv("LAB_VERTEP_URL", "")).rstrip("/")

    @property
    def token(self) -> str:
        return self._token or os.getenv("LAB_RESOURCE_TOKEN", "")

    def _call(self, method: str, path: str, payload: dict | None = None) -> dict:
        if not self.base_url or not self.token:
            raise RealTestsError("адресу Vertep або токен підключення LAB не налаштовано")
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(f"{self.base_url}{path}", data=data, method=method)
        request.add_header("Content-Type", "application/json")
        request.add_header(TOKEN_HEADER, self.token)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as error:
            raise RealTestsError(f"CORE відхилив запит: HTTP {error.code}") from error
        except (urllib.error.URLError, OSError, ValueError) as error:
            raise RealTestsError(f"CORE недоступний: {error}") from error
        if not isinstance(body, dict):
            raise RealTestsError("CORE повернув не об'єкт")
        return body

    def scenarios(self) -> dict:
        return self._call("GET", "/api/real-tests/scenarios")

    def confirmation(self, rt_id: str) -> dict:
        from urllib.parse import quote
        return self._call("GET", f"/api/real-tests/scenarios/{quote(rt_id, safe='')}/lab-confirmation")

    def start(self, rt_id: str, *, confirmation_token: str | None = None) -> dict:
        payload = {"rt_id": rt_id}
        if confirmation_token:
            payload.update(confirm_destructive=True, confirmation_token=confirmation_token)
        return self._call("POST", "/api/real-tests/run", payload)

    def report(self, test_run_id: str) -> dict:
        return self._call("GET", f"/api/real-tests/runs/{test_run_id}")


def comment_body(report: dict, issue: dict) -> str:
    checks = "\n".join(f"- {check.get('name')}: {check.get('status')}" for check in report.get("checks") or [])
    return (f"REAL TEST RESULT: {report.get('result')}\n\n"
            f"rt: {report.get('rt_id')}\n"
            f"GitHub Issue: #{issue.get('number')} {issue.get('identifier', '')}\n"
            f"Test Run: {report.get('test_run_id')}\n"
            f"Vertep: {report.get('version')}\n"
            f"Commit: {report.get('commit')}\n"
            f"CORE: {report.get('core_node_id') or 'unknown'}\n\n"
            f"Checks:\n{checks or '- none'}\n\n"
            f"Started: {report.get('started_at')}\n"
            f"Finished: {report.get('finished_at') or 'in progress'}\n"
            f"Result: {report.get('result')}\n\n"
            "Звіт LAB; стан Issue не змінено — закриває власник.")


class RealTests:
    """LAB-side history of runs and the GitHub report for each finished run."""

    def __init__(self, gate, state_dir, *, core=None, transport=None):
        self.gate = gate
        self.path = Path(state_dir) / "real-tests.json"
        self.core = core if core is not None else CoreRealTests()
        self._transport = transport

    @property
    def transport(self):
        if self._transport is not None:
            return self._transport
        from .governance import default_transport
        return default_transport()

    def history(self) -> list:
        value = read_json(self.path, default=[])
        return value if isinstance(value, list) else []

    def _save(self, runs: list) -> None:
        write_json(self.path, runs)

    def start(self, rt_id: str, *, actor: str, issue: dict | None = None,
              confirmation_token: str | None = None) -> dict:
        """Start one scenario on the stand for ``issue`` (an owner act, audited)."""
        try:
            answer = (self.core.start(rt_id, confirmation_token=confirmation_token)
                      if confirmation_token else self.core.start(rt_id))
        except RealTestsError as error:
            self.gate.trail.append(actor=actor, action="real_test:start", subject=rt_id,
                                   decision="FAILED", rule="core_runner", reason=str(error))
            raise
        record = {"test_run_id": str(answer.get("test_run_id") or ""), "rt_id": rt_id,
                  "issue": issue or {}, "started_by": actor,
                  "started_at": datetime.now(timezone.utc).isoformat(),
                  "status": answer.get("status") or "RUNNING", "result": None,
                  "progress": answer.get("progress") or "", "github_report": None}
        if not record["test_run_id"]:
            raise RealTestsError("CORE не повернув test_run_id")
        with _lock:
            self._save([record, *self.history()])
        self.gate.trail.append(actor=actor, action="real_test:start", subject=rt_id,
                               decision="STARTED", rule="owner_request",
                               reason=f"run {record['test_run_id']} issue #{(issue or {}).get('number')}")
        return record

    def refresh(self) -> list:
        """Update unfinished runs from CORE and report finished ones to their Issue."""
        with _lock:
            runs = self.history()
            for record in runs:
                if record.get("github_report", {}) and record["github_report"].get("commented"):
                    continue
                try:
                    report = self.core.report(record["test_run_id"])
                except RealTestsError as error:
                    record["error"] = str(error)
                    continue
                record.update(status=report.get("status"), result=report.get("result"),
                              progress=report.get("progress"), checks=report.get("checks") or [],
                              version=report.get("version"), commit=report.get("commit"),
                              finished_at=report.get("finished_at"))
                record.pop("error", None)
                if record["status"] in TERMINAL and record.get("issue", {}).get("number"):
                    record["github_report"] = self._report(record, report)
            self._save(runs)
            return runs

    def _report(self, record: dict, report: dict) -> dict:
        """Write the result once to the Issue the owner started the run for."""
        issue = record["issue"]
        try:
            result = self.transport.comment_issue(issue["number"], comment_body(report, issue))
        except Exception as error:
            result = {"commented": False, "error": str(error)}
        self.gate.trail.append(actor=record.get("started_by", "owner"), action="real_test:report",
                               subject=str(issue["number"]),
                               decision="REPORTED" if result.get("commented") else "REPORT_PENDING",
                               rule="owner_request", reason=f"run {record['test_run_id']}")
        return result
