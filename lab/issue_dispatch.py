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
from .orchestrator import RunState, Task
from .policy import Action
from .real_tests import RealTestsError
from .state_store import read_json, read_jsonl, write_json
from .task_contract import TaskContractError, requires_task_contract, validate_task_contract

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

    @staticmethod
    def _resolve_contracts(wanted: set[int], *, task_contract=None, task_contracts=None, contracts=None) -> dict[int, object]:
        resolved: dict[int, object] = {}

        def _put_map(mapping: dict) -> None:
            for key, val in mapping.items():
                if val is None or key == "__all__":
                    continue
                try:
                    num = int(key)
                except (TypeError, ValueError) as error:
                    raise DispatchError(f"некоректний номер Issue у task_contracts: {key!r}") from error
                resolved[num] = val

        if isinstance(task_contracts, dict):
            _put_map(task_contracts)
        if isinstance(contracts, dict):
            _put_map(contracts)
        if task_contract is not None:
            is_single_contract = not isinstance(task_contract, dict)
            if isinstance(task_contract, dict):
                known_contract_keys = {"files_to_change", "files", "invariants", "no_gpu_verification",
                                       "verification_no_gpu", "proof_artifact", "evidence_artifact", "format",
                                       "що змінюємо", "що змінюємо (файли)", "інваріанти",
                                       "які інваріанти не можна зламати", "як перевіряємо без gpu",
                                       "який артефакт буде доказом", "артефакт"}
                lowered = {str(k).strip().lower() for k in task_contract}
                is_single_contract = bool(lowered & known_contract_keys) or not all(
                    str(k).strip().isdigit() for k in task_contract
                )
            if is_single_contract:
                for number in wanted:
                    resolved.setdefault(number, task_contract)
            else:
                _put_map(task_contract)
        return resolved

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
        merged = self._resolve_contracts(
            wanted, task_contract=task_contract, task_contracts=task_contracts, contracts=contracts
        )
        # Validate any supplied Task Contract fail-closed before mutating queue or state.
        validated_contracts: dict[int, dict] = {}
        for number in sorted(wanted):
            raw_contract = merged.get(number)
            if raw_contract is not None and rows[number]["kind"] == "i":
                try:
                    validated_contracts[number] = validate_task_contract(raw_contract).as_dict()
                except TaskContractError as error:
                    raise DispatchError(f"Issue #{number}: {error}") from error
        records = self.records()
        handed = []
        for number in sorted(wanted):
            record = self._hand_over(rows[number], actor=actor, task_contract=validated_contracts.get(number))
            records[str(number)] = record
            handed.append(record)
            self.gate.trail.append(actor=actor, action="issues:dispatch", subject=record["identifier"],
                                   decision="DISPATCHED" if not record["reason"] else "BLOCKED",
                                   rule="owner_selection", reason=record["reason"] or record["kind"])
        write_json(self.path, records)
        return handed

    def _enqueue_or_refresh(self, kind: str, role: str, *, payload: dict, task_id: str, task_contract=None) -> Task:
        normalized_payload = dict(payload)
        if task_contract is not None:
            normalized_payload["task_contract"] = validate_task_contract(task_contract).as_dict()
        # Allow an authenticated owner re-dispatch to attach or update the Task Contract
        # for a previously queued/blocked issue-<number>-implement task.
        for idx, existing in enumerate(self.orchestrator.queue):
            if existing.task_id == task_id and existing.state != RunState.RUNNING.value:
                candidate = Task(task_id=task_id, kind=kind, role=role, payload=normalized_payload,
                                 created_at=existing.created_at)
                if existing.approval_scope != candidate.approval_scope:
                    self.orchestrator.queue[idx] = candidate
                    self.orchestrator._save_queue()
                    return candidate
                if existing.state in {RunState.BLOCKED.value, RunState.PAUSED.value} and self.gate.active_grant(
                        self.orchestrator.actor, Action.EXECUTE_APPROVED_TASK, candidate.task_id,
                        scope=candidate.approval_scope):
                    existing.state = RunState.PENDING.value
                    self.orchestrator._save_queue()
                return existing
        return self.orchestrator.enqueue(
            kind,
            role,
            payload=payload,
            task_id=task_id,
            task_contract=task_contract,
        )

    def _hand_over(self, row: dict, *, actor: str, task_contract=None) -> dict:
        issue = {key: row[key] for key in ("number", "identifier", "title", "url")}
        record = {**issue, "kind": row["kind"], "scenarios": row["scenarios"], "dispatched_by": actor,
                  "dispatched_at": datetime.now(timezone.utc).isoformat(), "tasks": [], "runs": [], "reason": "",
                  "approval_scopes": {}}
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
            contract_for_step = task_contract if requires_task_contract(kind) else None
            task = self._enqueue_or_refresh(
                kind,
                role,
                payload={"issue": issue},
                task_id=f"issue-{row['number']}-{kind}",
                task_contract=contract_for_step,
            )
            record["tasks"].append(task.task_id)
            if requires_task_contract(kind):
                record["approval_scopes"][task.task_id] = task.approval_scope
                record["task_contract_attached"] = "task_contract" in task.payload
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
