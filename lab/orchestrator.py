"""Hybrid laboratory orchestrator (Issue #107).

The orchestrator is deliberately split in two halves, exactly as the issue
requires:

* **Software half (this module):** schedule, queue, run and token limits, state
  and checkpoints, GPU availability, permissions, timeouts, restart recovery.
* **AI half (pluggable):** task decomposition, delegation, result analysis and
  context hand-off.  It is invoked only when needed — never for a purely
  technical operation, and never before the cheap static checks have run.

This is a *development* orchestrator, separate from Vertep's production Job
Orchestrator; it does not own any production state.
"""

import json
import hashlib
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from .audit import AuditTrail
from .budget import BudgetLedger, LabPaused, QuotaExceeded
from .gpu_lease import (LeaseDenied, LeaseLost, LeaseManager, ResourceRequirement,
                        ResourceUnavailable)
from .policy import ROLE_PROFILES, Action, PolicyDenied, PolicyGate
from .state_store import append_jsonl, read_json, read_jsonl, write_json, exclusive
from .task_contract import TaskContractError, requires_task_contract, validate_task_contract
from functools import wraps


def serialized_queue(function):
    @wraps(function)
    def invoke(self, *args, **kwargs):
        with exclusive(self.workspace.state_dir / ".queue.lock"):
            self._load_queue()
            return function(self, *args, **kwargs)
    return invoke
from .workspace import IsolationViolation, Workspace, check_command

#: Roles approved in the issue; parsed from ``lab/role_profiles.md`` through the
#: policy gate, never hard-coded here (Issue i.0.0.2.50, L1).
ROLES: tuple = tuple(ROLE_PROFILES)

#: Task kinds whose product is a written observation: they run under the role's
#: ``write_report`` standing permission instead of ``local_fix``.  Everything
#: else is change work, so the gate rules on ``local_fix`` *as the task's role*,
#: which is what keeps a read-only reviewer from ever executing a fix.
_REPORT_KINDS = frozenset({"audit", "review", "report"})


class RunState(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    PAUSED = "PAUSED"


@dataclass
class Task:
    """One unit of laboratory work (audit slice, local fix, verification)."""

    task_id: str
    kind: str
    role: str
    payload: dict = field(default_factory=dict)
    state: str = RunState.PENDING.value
    created_at: str = ""
    attempts: int = 0

    def as_dict(self) -> dict:
        return {"task_id": self.task_id, "kind": self.kind, "role": self.role,
                "payload": self.payload, "state": self.state,
                "created_at": self.created_at, "attempts": self.attempts}

    @property
    def approval_scope(self):
        return hashlib.sha256(json.dumps({"task_id": self.task_id, "kind": self.kind,
            "role": self.role, "payload": self.payload}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass
class StaticChecks:
    """Cheap static checks that must pass *before* any AI call."""

    root: Path
    timeout_seconds: int = 300
    commands: tuple = (("compileall",), ("pytest_collect",))

    def run(self) -> dict:
        root = Path(self.root)
        results: list[dict] = []
        compileall = subprocess.run(
            [sys.executable, "-m", "compileall", "-q", "core", "adapters", "worker",
             "lab", "scripts", "installer", "tests"],
            cwd=root, capture_output=True, text=True, timeout=self.timeout_seconds)
        results.append({"name": "compileall", "passed": compileall.returncode == 0,
                        "detail": compileall.stderr.strip()[-2000:]})
        collection = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "--collect-only"],
            cwd=root, capture_output=True, text=True, timeout=self.timeout_seconds)
        results.append({"name": "pytest_collect", "passed": collection.returncode == 0,
                        "detail": collection.stdout.strip()[-2000:]})
        return {"passed": all(item["passed"] for item in results), "checks": results}


class Orchestrator:
    """Schedules, gates and records laboratory work.

    Every privileged step goes through the policy gate, every GPU use goes
    through the lease manager and every decision lands in the audit trail.  A
    run is fail-closed: if isolation, quota, permissions or the lease are not
    satisfied, the run is blocked and reported instead of attempted.
    """

    def __init__(self, workspace: Workspace, gate: PolicyGate, budget: BudgetLedger,
                 trail=None, *, provider=None, actor: str = "lab",
                 timeout_seconds: int = 1800, executor=None):
        self.workspace = workspace
        self.gate = gate
        self.budget = budget
        self.actor = actor
        self.timeout_seconds = timeout_seconds
        self.trail = trail or gate.trail
        self.executor = executor
        self.leases = (LeaseManager(provider, state_dir=workspace.state_dir, actor=actor)
                       if provider is not None else None)
        self.queue: list[Task] = []
        self._load_queue()

    # -- state -----------------------------------------------------------
    @property
    def _queue_path(self) -> Path:
        return self.workspace.state_dir / "queue.json"

    @property
    def _handoff_path(self) -> Path:
        return self.workspace.state_dir / "handoff.json"

    @property
    def _results_path(self) -> Path:
        return self.workspace.state_dir / "results.jsonl"

    def _record_result(self, task: Task, state: str, *, result=None,
                       reason: str = "") -> dict:
        """Persist one durable, per-role result so every role keeps its own."""
        record = {"at": datetime.now(timezone.utc).isoformat(),
                  "task_id": task.task_id, "kind": task.kind, "role": task.role,
                  "state": state, "result": result, "reason": reason}
        append_jsonl(self._results_path, record)
        return record

    def results(self) -> list:
        """Every recorded run result, oldest first, with its role."""
        return read_jsonl(self._results_path)

    def _load_queue(self) -> None:
        payload = read_json(self._queue_path, default=[]) or []
        tasks = []
        for item in payload:
            if isinstance(item, dict) and {"task_id", "kind", "role"} <= item.keys():
                task = Task(**item)
                if task.state == RunState.RUNNING.value:
                    task.state = RunState.PAUSED.value
                tasks.append(task)
        self.queue = tasks

    def _save_queue(self) -> None:
        write_json(self._queue_path, [task.as_dict() for task in self.queue])

    @serialized_queue
    def enqueue(self, kind: str, role: str = "reviewer", payload: dict | None = None,
                task_id: str = "", *, task_contract=None,
                require_contract: bool = False) -> Task:
        if role not in ROLES:
            raise ValueError(f"unknown role {role}; expected one of {ROLES}")
        self.gate.require(Action.READ_STATE, actor=self.actor)
        normalized_payload = dict(payload or {})
        raw_contract = (
            task_contract
            if task_contract is not None
            else normalized_payload.get("task_contract")
        )
        if raw_contract is not None:
            normalized_payload["task_contract"] = validate_task_contract(raw_contract).as_dict()
        elif require_contract and requires_task_contract(kind):
            validate_task_contract(None)
        task = Task(task_id=task_id or f"t-{len(self.queue) + 1:04d}", kind=kind, role=role,
                    payload=normalized_payload,
                    created_at=datetime.now(timezone.utc).isoformat())
        for existing in self.queue:
            if existing.task_id == task.task_id:
                if existing.approval_scope != task.approval_scope:
                    raise ValueError("Task identity reused for a different scope")
                if existing.state in {RunState.BLOCKED.value, RunState.PAUSED.value} and self.gate.active_grant(
                        self.actor, Action.EXECUTE_APPROVED_TASK, task.task_id, scope=task.approval_scope):
                    existing.state = RunState.PENDING.value
                    self._save_queue()
                return existing
        self.queue.append(task)
        self._save_queue()
        return task

    # -- hand-off --------------------------------------------------------
    def write_handoff(self, summary: str, *, next_steps=None, model: str = "") -> dict:
        """Short hand-off so the next model does not re-read the whole repo."""
        self.gate.require(Action.HANDOFF, actor=self.actor)
        payload = {"at": datetime.now(timezone.utc).isoformat(), "summary": summary,
                   "next_steps": list(next_steps or []), "model": model,
                   "pending_tasks": [task.task_id for task in self.queue
                                     if task.state == RunState.PENDING.value]}
        write_json(self._handoff_path, payload)
        return payload

    def read_handoff(self) -> dict:
        return read_json(self._handoff_path, default={}) or {}

    # -- run -------------------------------------------------------------
    def _dependencies_met(self, task: Task) -> bool:
        issue = task.payload.get("issue") or {}
        number = issue.get("number")
        prerequisites = {"verify": ("implement",), "review": ("implement", "verify")}
        required = prerequisites.get(task.kind, ())
        if number is None or task.task_id != f"issue-{number}-{task.kind}":
            return True
        completed = {item.task_id for item in self.queue if item.state == RunState.COMPLETED.value}
        return all(f"issue-{number}-{kind}" in completed for kind in required)

    def _next_task(self) -> Task | None:
        return next((task for task in self.queue
                     if task.state == RunState.PENDING.value and self._dependencies_met(task)), None)

    def status(self) -> dict:
        report = {"workspace": self.workspace.as_dict(), "policy": self.gate.status(),
                  "budget": self.budget.usage(), "roles": list(ROLES),
                  "executor": {"configured": self.executor is not None,
                               "supported_task_kinds": sorted(self.executor.supported_task_kinds)
                               if getattr(self.executor, "supported_task_kinds", None) is not None else None},
                  "queue": [task.as_dict() for task in self.queue],
                  "handoff": self.read_handoff()}
        if self.leases is not None:
            report["gpu"] = self.leases.status()
            report["lease"] = self.leases.lease.as_dict() if self.leases.lease else None
        return report

    @serialized_queue
    def run_once(self, *, model: str = "ollama:qwen2.5-coder",
                 provider: str = "ollama", executor=None) -> dict:
        """Execute one queued task end-to-end, fail-closed at every gate."""
        result: dict = {"state": RunState.BLOCKED.value, "checks": None, "reason": ""}
        deadline = time.monotonic() + self.timeout_seconds
        active_executor = self.executor if executor is None else executor
        try:
            self.workspace.require_isolated()
        except IsolationViolation as error:
            return {**result, "reason": f"isolation: {error}"}

        try:
            self.budget.reserve_run()
        except (QuotaExceeded, LabPaused) as error:
            self.trail.append(actor=self.actor, action="run_once", subject="",
                              decision="SKIPPED", rule="budget", reason=str(error))
            return {**result, "state": RunState.PAUSED.value, "reason": str(error)}

        try:
            self.budget.require_model(provider, model)
        except Exception as error:
            self.budget.record_run(status="failed", detail=str(error))
            return {**result, "state": RunState.FAILED.value, "reason": str(error)}

        checks = StaticChecks(self.workspace.root).run()
        result["checks"] = checks
        self.gate.require(Action.STATIC_CHECKS, actor=self.actor)
        if not checks["passed"]:
            self.budget.record_run(status="failed", detail="static checks failed")
            return {**result, "state": RunState.FAILED.value,
                    "reason": "static checks failed before any AI call"}

        # A run may only complete after a *real* role invocation: without an
        # enabled executor nothing executes, so the run is reported, never
        # pretended (Issue i.0.0.2.50, L1/L2 — no silent fake provider).
        if active_executor is None:
            reason = ("no role executor configured: COMPLETED requires a real "
                      "role invocation (LAB_ROLE_EXECUTOR_URL)")
            self.budget.record_run(status="blocked", detail=reason)
            self.trail.append(actor=self.actor, action="run_once", subject="",
                              decision="BLOCKED", rule="executor_required",
                              reason=reason)
            return {**result, "state": RunState.BLOCKED.value, "reason": reason}

        if time.monotonic() >= deadline:
            self.budget.record_run(status="blocked", detail="run timeout")
            return {**result, "state": RunState.BLOCKED.value, "reason": "run timeout"}

        task = self._next_task()
        if task is None and any(item.state == RunState.PENDING.value for item in self.queue):
            reason = "queued tasks are waiting for successful prerequisite stages"
            self.budget.record_run(status="blocked", detail=reason)
            return {**result, "reason": reason}
        supported = getattr(active_executor, "supported_task_kinds", None)
        if task is not None and supported is not None and task.kind not in supported:
            reason = f"configured role executor does not support task kind {task.kind!r}"
            task.state = RunState.BLOCKED.value
            self._save_queue()
            self.budget.record_run(status="blocked", detail=reason)
            self._record_result(task, task.state, reason=reason)
            return {**result, "task": task.as_dict(), "reason": reason}

        # GPU only under a production lease (Issue #107, rule 3): a denial
        # blocks the run before any task — and therefore before any AI call —
        # is executed.
        if self.leases is not None:
            try:
                self.leases.acquire(ResourceRequirement(model=model))
            except (LeaseDenied, ResourceUnavailable) as error:
                self.budget.record_run(status="blocked", detail=str(error))
                return {**result, "state": RunState.BLOCKED.value,
                        "reason": f"gpu lease denied: {error}"}

        standing = task is None
        if standing:
            # The laboratory always has one standing unit of work (the code
            # audit of its own copy), even while the explicit queue is empty.
            task = Task(task_id="audit", kind="audit", role="reviewer",
                        created_at=datetime.now(timezone.utc).isoformat())
        task.state = RunState.RUNNING.value
        task.attempts += 1
        invoked = False
        executor_timeout = getattr(active_executor, "timeout", None)
        try:
            if not standing:
                self._save_queue()
            if self.leases is not None and self.leases.lease is not None:
                self.leases.heartbeat()
                self.leases.assert_usable()
            # The gate rules *as the task's role*, so a read-only reviewer can
            # never execute change work and a QA result stays separate from the
            # independent review (Issue i.0.0.2.50, L1).
            execution_action = (Action.WRITE_REPORT if task.kind in _REPORT_KINDS else
                                Action.RUN_TESTS if task.kind in {"test", "verify"} else Action.LOCAL_FIX)
            self.gate.require(execution_action, actor=task.role, subject=task.task_id)
            if execution_action == Action.LOCAL_FIX:
                try:
                    contract = validate_task_contract(task.payload.get("task_contract"))
                except TaskContractError as error:
                    self.trail.append(
                        actor=task.role,
                        action="task_contract",
                        subject=task.task_id,
                        decision="DENIED",
                        rule="task_contract_required",
                        reason=str(error),
                    )
                    raise
                task.payload["task_contract"] = contract.as_dict()
                self.gate.require(Action.EXECUTE_APPROVED_TASK, actor=self.actor,
                                  subject=task.task_id, scope=task.approval_scope)
            if time.monotonic() >= deadline:
                raise TimeoutError("Laboratory run timeout exceeded")
            if executor_timeout is not None:
                active_executor.timeout = min(executor_timeout, max(.01, deadline - time.monotonic()))
            if hasattr(active_executor, "resource_lease"):
                active_executor.resource_lease = self.leases.assert_usable().as_dict() if self.leases is not None else None
            remaining_tokens = self.budget.max_tokens_per_day - self.budget.usage()["known_tokens_last_day"]
            if hasattr(active_executor, "max_tokens"):
                active_executor.max_tokens = remaining_tokens
            invoked = True
            task_result = active_executor(task, model=model, provider=provider,
                                          workspace=self.workspace)
            if self.leases is not None and self.leases.lease is not None:
                self.leases.heartbeat()
                self.leases.assert_usable()
            if time.monotonic() >= deadline:
                raise TimeoutError("Laboratory run timeout exceeded")
            task.state = RunState.COMPLETED.value
            tokens_used = task_result.get("tokens_used")
            if tokens_used is None and isinstance(task_result.get("result"), dict):
                tokens_used = task_result["result"].get("tokens_used")
            if type(tokens_used) is not int or tokens_used < 0:
                tokens_used = None
            exceeded = tokens_used is not None and tokens_used > remaining_tokens
            self.budget.record_run(tokens=tokens_used, status="failed" if exceeded else "completed", detail=task.task_id)
            if exceeded:
                raise QuotaExceeded("Role executor exceeded the requested token budget")
            self._record_result(task, RunState.COMPLETED.value, result=task_result)
            result.update({"state": RunState.COMPLETED.value, "task": task.as_dict(),
                           "reason": f"task {task.task_id} executed by role "
                                     f"{task.role} through the role executor",
                           "result": task_result})
        except (PolicyDenied, TaskContractError) as error:
            task.state = RunState.BLOCKED.value
            self.budget.record_run(status="blocked", detail=str(error))
            self._record_result(task, RunState.BLOCKED.value, reason=str(error))
            result.update({"state": RunState.BLOCKED.value, "task": task.as_dict(),
                           "reason": str(error)})
        except Exception as error:
            task.state = RunState.FAILED.value
            self.budget.record_run(tokens=None if invoked else 0, status="failed", detail=str(error))
            self._record_result(task, RunState.FAILED.value, reason=str(error))
            result.update({"state": RunState.FAILED.value, "task": task.as_dict(),
                           "reason": str(error)})
        finally:
            if executor_timeout is not None:
                active_executor.timeout = executor_timeout
            try:
                if not standing:
                    self._save_queue()
            finally:
                if self.leases is not None and self.leases.lease is not None:
                    self.leases.release(reason="run finished")

        # Keep the next agent's context small: one-line hand-off after every run.
        try:
            self.write_handoff(summary=f"task {task.task_id}: {task.state}, "
                                         f"{task.kind} checked",
                               next_steps=[], model="")
        except Exception:
            pass
        return result

    def run_cycle(self, max_runs: int = 1, **kwargs) -> list:
        """Run until the queue drains, a limit is hit or a run is blocked."""
        outcomes = []
        for _ in range(max(1, max_runs)):
            outcome = self.run_once(**kwargs)
            outcomes.append(outcome)
            if outcome["state"] != RunState.COMPLETED.value:
                break
            if self._next_task() is None:
                break
        return outcomes


