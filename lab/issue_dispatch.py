"""Hand the Issues the owner ticked over to the LAB (#561; owner decision 01.12.2026).

The selection is checked against the live GitHub catalog, never trusted from the
client. Behaviour by type (AGENTS.md §4.6–4.7):

* ``i``   — implementation in the isolated copy under ``lab/task_contract.md``,
  then QA and an independent review: three queued tasks for the orchestrator,
  which rules on every one through the policy gate (no push/PR/release);
* ``ir``  — the real-test scenarios bound by ``rt::Sxx`` markers run on the stand
  through the CORE runner API, the LAB collects the evidence and reports it;
  «ready to close» stays the evidence flow's decision, the owner closes;
* ``var`` — analysis and an architecture report only, no code before approval.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from . import issue_catalog
from .orchestrator import RunState
from .real_tests import RealTestsError
from .state_store import read_json, read_jsonl, write_json

PLAN = {
    "i": (("implement", "backend"), ("verify", "qa"), ("review", "reviewer")),
    "var": (("report", "architect"),),
}


class DispatchError(ValueError):
    pass


def _aggregate(states: list[str]) -> str:
    if not states:
        return RunState.BLOCKED.value
    for state in (RunState.FAILED.value, RunState.BLOCKED.value, RunState.RUNNING.value, RunState.PAUSED.value):
        if state in states:
            return state
    if all(state == RunState.COMPLETED.value for state in states):
        return RunState.COMPLETED.value
    return RunState.RUNNING.value if RunState.COMPLETED.value in states else "QUEUED"


class IssueDispatch:
    def __init__(self, gate, orchestrator, real_tests, state_dir, *, catalog=issue_catalog.fetch):
        self.gate = gate
        self.orchestrator = orchestrator
        self.real_tests = real_tests
        self.catalog = catalog
        self.path = Path(state_dir) / "issue-dispatch.json"

    def records(self) -> dict:
        value = read_json(self.path, default={})
        return value if isinstance(value, dict) else {}

    def dispatch(self, numbers, *, actor: str, task_contract=None, task_contracts=None, contracts=None) -> list:
        wanted = {int(number) for number in numbers or []}
        if not wanted:
            raise DispatchError("не обрано жодного Issue")
        live = self.catalog()
        if not live["available"]:
            raise DispatchError(live["reason"])
        rows = {row["number"]: row for row in live["issues"]}
        unknown = sorted(wanted - set(rows))
        if unknown:
            raise DispatchError(f"не є відкритими i/ir/var Issues: {', '.join(map(str, unknown))}")
        merged = {}
        if isinstance(task_contracts, dict):
            merged.update(task_contracts)
        if isinstance(contracts, dict):
            merged.update(contracts)
        if task_contract is not None and not isinstance(task_contract, dict):
            for number in wanted:
                merged.setdefault(number, task_contract)
        elif isinstance(task_contract, dict):
            # allow either {issue_number: contract} or a single contract dict
            if all(isinstance(v, (str, dict, list, tuple, type(None))) and not isinstance(v, (int,)) for v in task_contract.values()) if task_contract else False:
                merged.update(task_contract)
            else:
                # treat as a single contract for all selected issues
                for number in wanted:
                    merged.setdefault(number, task_contract)
        records = self.records()
        handed = []
        for number in sorted(wanted):
            record = self._hand_over(rows[number], actor=actor, task_contract=merged.get(number) or merged.get(str(number)))
            records[str(number)] = record
            handed.append(record)
            self.gate.trail.append(actor=actor, action="issues:dispatch", subject=record["identifier"],
                                   decision="DISPATCHED" if not record["reason"] else "BLOCKED",
                                   rule="owner_selection", reason=record["reason"] or record["kind"])
        write_json(self.path, records)
        return handed

    def _hand_over(self, row: dict, *, actor: str, task_contract=None) -> dict:
        issue = {key: row[key] for key in ("number", "identifier", "title", "url")}
        record = {**issue, "kind": row["kind"], "scenarios": row["scenarios"], "dispatched_by": actor,
                  "dispatched_at": datetime.now(timezone.utc).isoformat(), "tasks": [], "runs": [], "reason": ""}
        if row["kind"] == "ir":
            if not row["scenarios"]:
                record["reason"] = "в Issue немає позначок rt::Sxx"
            for rt_id in row["scenarios"]:
                try:
                    record["runs"].append(self.real_tests.start(rt_id, actor=actor, issue=issue)["test_run_id"])
                except RealTestsError as error:
                    record["reason"] = f"{rt_id}: {error}"
            return record
        for kind, role in PLAN[row["kind"]]:
            task = self.orchestrator.enqueue(kind, role, payload={"issue": issue},
                                             task_id=f"issue-{row['number']}-{kind}")
            record["tasks"].append(task.task_id)
        return record

    def status(self) -> list:
        queue = {item.get("task_id"): item for item in read_json(self.orchestrator._queue_path, default=[]) or []
                 if isinstance(item, dict)}
        reasons = {item.get("task_id"): item.get("reason") for item in read_jsonl(self.orchestrator._results_path)}
        runs = {item.get("test_run_id"): item for item in self.real_tests.history()}
        result = []
        for record in sorted(self.records().values(), key=lambda item: item.get("number", 0)):
            if record["kind"] == "ir":
                parts = [{"id": run_id, "rt_id": (runs.get(run_id) or {}).get("rt_id"),
                          "state": (runs.get(run_id) or {}).get("status") or "UNKNOWN",
                          "result": (runs.get(run_id) or {}).get("result")} for run_id in record["runs"]]
                states = [RunState.COMPLETED.value if part["state"] in {"PASS", "FAIL", "REPORTED", "REPORT_PENDING"}
                          else RunState.RUNNING.value for part in parts]
            else:
                parts = [{"id": task_id, "state": (queue.get(task_id) or {}).get("state", "UNKNOWN"),
                          "role": (queue.get(task_id) or {}).get("role"), "reason": reasons.get(task_id) or ""}
                         for task_id in record["tasks"]]
                states = ["QUEUED" if part["state"] == RunState.PENDING.value else part["state"] for part in parts]
            state = RunState.BLOCKED.value if record["reason"] and not parts else _aggregate(states)
            result.append({**record, "state": state, "parts": parts})
        return result
