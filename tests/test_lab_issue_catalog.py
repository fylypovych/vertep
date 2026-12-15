"""#561: live GitHub Issue catalog in the LAB, hand-over of the ticked Issues, «Реальні тести»."""

import io
import json
import urllib.error

import pytest

from lab import issue_catalog
from lab.api import create_app
from lab.budget import BudgetLedger
from lab.cli import main as cli_main
from lab.governance import GitHubApiTransport, IssueTransport
from lab.issue_dispatch import DispatchError, IssueDispatch
from lab.orchestrator import Orchestrator, RunState
from lab.policy import PolicyGate
from lab.real_tests import CoreRealTests, RealTests, RealTestsError
from lab.task_contract import TASK_CONTRACT_FORMAT
from lab.workspace import FORBIDDEN_ENVIRONMENT, Workspace
from fastapi.testclient import TestClient


class _Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _github(issues, comments=None, fail=False):
    calls = []

    def opener(request, timeout=0):
        calls.append((request.get_method(), request.full_url, request.data))
        if fail:
            raise urllib.error.URLError("offline")
        if request.full_url.endswith("/comments") and request.get_method() == "POST":
            (comments if comments is not None else []).append(json.loads(request.data))
            return _Answer(b'{"id": 1}')
        if "/comments" in request.full_url:
            return _Answer(json.dumps(comments or []).encode())
        if "/issues/" in request.full_url:
            number = int(request.full_url.rsplit("/", 1)[1])
            return _Answer(json.dumps(next(i for i in issues if i["number"] == number)).encode())
        return _Answer(json.dumps(issues).encode())

    return GitHubApiTransport("owner/repo", token="t", opener=opener), calls


ISSUES = [
    {"number": 559, "title": "ir.0.0.5.59 NOGPU — встановлення", "body": "Сценарії:\nrt::S01\nrt::S04 rt::S01",
     "html_url": "https://github.com/owner/repo/issues/559"},
    {"number": 560, "title": "ir.0.0.5.60 GPU — медіаконвеєр", "body": "без позначок"},
    {"number": 561, "title": "i.0.0.5.61 — LAB: живий список", "body": "rt::S03 не для i"},
    {"number": 562, "title": "var.0.0.5.62 — концепція", "body": ""},
    {"number": 563, "title": "lab.0.0.5.63 — знахідка", "body": ""},
    {"number": 564, "title": "Без ідентифікатора", "body": ""},
    {"number": 565, "title": "i.0.0.5.65 PR", "body": "", "pull_request": {}},
    {"number": 42, "title": "rt.0.0.0.42 — історичний аліас", "body": ""},
]


def test_live_catalog_types_gpu_and_markers():
    transport, calls = _github(ISSUES)
    answer = issue_catalog.fetch(transport)
    assert answer["available"] is True and answer["reason"] == ""
    rows = {row["number"]: row for row in answer["issues"]}
    assert sorted(rows) == [42, 559, 560, 561, 562]  # lab, untyped and PRs are not in the list
    assert (rows[559]["kind"], rows[559]["identifier"], rows[559]["gpu"]) == ("ir", "ir.0.0.5.59", "NOGPU")
    assert rows[559]["scenarios"] == ["rt::S01", "rt::S04"]
    assert rows[560]["gpu"] == "GPU" and rows[560]["scenarios"] == []  # no marker: no scenarios
    assert rows[42]["kind"] == "ir" and rows[42]["identifier"] == "ir.0.0.0.42"
    assert rows[561]["kind"] == "i" and rows[561]["gpu"] == ""
    assert rows[562]["kind"] == "var"
    assert "state=open" in calls[0][1]


def test_catalog_follows_github_without_code_change():
    issues = [dict(ISSUES[0])]
    transport, _ = _github(issues)
    assert [row["number"] for row in issue_catalog.fetch(transport)["issues"]] == [559]
    issues.append(dict(ISSUES[3]))
    issues.pop(0)  # #559 closed, #562 opened
    assert [row["number"] for row in issue_catalog.fetch(transport)["issues"]] == [562]


def test_kind_filter():
    transport, _ = _github(ISSUES)
    assert {row["kind"] for row in issue_catalog.fetch(transport, kinds=["var"])["issues"]} == {"var"}


@pytest.mark.parametrize("transport", [IssueTransport(dry_run=True), _github(ISSUES, fail=True)[0]])
def test_unavailable_github_shows_no_data(transport):
    answer = issue_catalog.fetch(transport)
    assert answer["available"] is False
    assert answer["reason"].startswith("GitHub недоступний")
    assert answer["issues"] == []


class _Core:
    def __init__(self, fail=False):
        self.started, self.fail, self.reports = [], fail, {}

    def start(self, rt_id):
        if self.fail:
            raise RealTestsError("CORE недоступний: offline")
        run_id = f"run-{len(self.started) + 1}"
        self.started.append(rt_id)
        self.reports[run_id] = {"test_run_id": run_id, "rt_id": rt_id, "status": "RUNNING", "result": None}
        return {"test_run_id": run_id, "status": "RUNNING", "progress": "started"}

    def report(self, run_id):
        return self.reports[run_id]

    def scenarios(self):
        return {"scenarios": []}


@pytest.fixture
def lab(tmp_path):
    gate = PolicyGate(tmp_path / "state")
    workspace = Workspace(tmp_path / "repo")
    workspace.prepare()
    orchestrator = Orchestrator(workspace, gate, BudgetLedger(tmp_path / "budget"))
    comments = []
    transport, _ = _github(ISSUES, comments)
    core = _Core()
    real_tests = RealTests(gate, tmp_path / "state", core=core, transport=transport)
    dispatch = IssueDispatch(gate, orchestrator, real_tests, tmp_path / "state",
                             catalog=lambda: issue_catalog.fetch(transport))
    return {"gate": gate, "orchestrator": orchestrator, "core": core, "dispatch": dispatch,
            "real_tests": real_tests, "comments": comments}


def test_dispatch_by_type(lab):
    handed = {item["number"]: item for item in lab["dispatch"].dispatch([559, 560, 561, 562], actor="owner")}
    # i: implementation under the task contract, then QA and an independent review
    assert [(t.task_id, t.kind, t.role) for t in lab["orchestrator"].queue if "561" in t.task_id] == [
        ("issue-561-implement", "implement", "backend"), ("issue-561-verify", "verify", "qa"),
        ("issue-561-review", "review", "reviewer")]
    # var: analysis/report only, never change work
    assert [(t.kind, t.role) for t in lab["orchestrator"].queue if "562" in t.task_id] == [("report", "architect")]
    # ir: the bound scenarios on the stand; no marker -> blocked with the reason
    assert lab["core"].started == ["rt::S01", "rt::S04"]
    assert handed[560]["reason"] == "в Issue немає позначок rt::Sxx" and handed[560]["runs"] == []
    states = {item["number"]: item["state"] for item in lab["dispatch"].status()}
    assert states == {559: "RUNNING", 560: "BLOCKED", 561: "QUEUED", 562: "QUEUED"}
    audit = [record for record in lab["gate"].trail.records() if record["action"] == "issues:dispatch"]
    assert {record["subject"] for record in audit} == {"ir.0.0.5.59", "ir.0.0.5.60", "i.0.0.5.61", "var.0.0.5.62"}
    assert all(record["actor"] == "owner" for record in audit)


def test_dispatch_checks_selection_against_live_github(lab):
    with pytest.raises(DispatchError, match="563"):
        lab["dispatch"].dispatch([563], actor="owner")  # lab Issue is not selectable
    with pytest.raises(DispatchError):
        lab["dispatch"].dispatch([], actor="owner")
    assert lab["orchestrator"].queue == []


def test_dispatch_refused_when_github_unavailable(tmp_path, lab):
    dispatch = IssueDispatch(lab["gate"], lab["orchestrator"], lab["real_tests"], tmp_path,
                             catalog=lambda: issue_catalog.fetch(IssueTransport(dry_run=True)))
    with pytest.raises(DispatchError, match="GitHub недоступний"):
        dispatch.dispatch([561], actor="owner")


def test_real_test_report_written_by_lab_once(lab):
    lab["dispatch"].dispatch([559], actor="owner")
    lab["real_tests"].refresh()
    assert lab["comments"] == []  # still running: nothing reported
    for report in lab["core"].reports.values():
        report.update(status="PASS", result="PASS", checks=[{"name": "c", "status": "PASS"}])
    runs = lab["real_tests"].refresh()
    assert len(lab["comments"]) == 2 and all("REAL TEST RESULT: PASS" in c["body"] for c in lab["comments"])
    assert all("закриває власник" in c["body"] for c in lab["comments"])
    assert all(run["github_report"]["commented"] for run in runs)
    lab["real_tests"].refresh()
    assert len(lab["comments"]) == 2  # idempotent
    assert {item["state"] for item in lab["dispatch"].status()} == {"COMPLETED"}


def test_core_unavailable_blocks_ir(tmp_path, lab):
    lab["real_tests"].core = _Core(fail=True)
    handed = lab["dispatch"].dispatch([559], actor="owner")[0]
    assert handed["runs"] == [] and "CORE недоступний" in handed["reason"]


def test_core_client_uses_lab_token(monkeypatch):
    seen = []

    class _Opener:
        def open(self, request, timeout=0):
            seen.append(request)
            return _Answer(b'{"test_run_id": "r1", "status": "RUNNING"}')

    client = CoreRealTests("https://core:8443", token="lab-token", opener=_Opener())
    assert client.start("rt::S01")["test_run_id"] == "r1"
    assert seen[0].full_url == "https://core:8443/api/real-tests/run"
    assert seen[0].get_header("X-vertep-lab-token") == "lab-token"
    assert json.loads(seen[0].data) == {"rt_id": "rt::S01"}
    client.start("rt::S04", confirmation_token="explicit-plan-token")
    assert json.loads(seen[1].data) == {
        "rt_id": "rt::S04", "confirm_destructive": True, "confirmation_token": "explicit-plan-token"
    }
    monkeypatch.delenv("LAB_VERTEP_URL", raising=False)
    monkeypatch.delenv("LAB_RESOURCE_TOKEN", raising=False)
    with pytest.raises(RealTestsError, match="не налаштовано"):
        CoreRealTests(opener=_Opener()).scenarios()


VALID_CONTRACT_MD = """# Task Contract

## 1. Що змінюємо (файли)
- `lab/issue_dispatch.py`
- `tests/test_lab_issue_catalog.py`

## 2. Які інваріанти не можна зламати
- Без автоматичного push/PR/release та закриття Issues
- Policy gate перевіряє кожну дію й записує audit trail

## 3. Як перевіряємо без GPU
- `.venv/bin/python -m pytest -q tests/test_lab_issue_catalog.py`

## 4. Який артефакт буде доказом
- Запис у `results.jsonl` та `audit.jsonl` ізольованої LAB
"""


def test_i_dispatch_end_to_end_contract_approval_qa_and_review(tmp_path):
    """End-to-end proof for selected `i` Issue: contract -> owner grant -> implement -> QA verify -> independent review."""
    root = tmp_path / "repo"
    for d in ("core", "adapters", "worker", "lab", "scripts", "installer", "tests"):
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "tests" / "test_smoke.py").write_text("def test_smoke():\n    assert True\n", encoding="utf-8")

    workspace = Workspace(root, environ={})
    workspace.prepare()
    gate = PolicyGate(tmp_path / "state", activated=True)
    budget = BudgetLedger(tmp_path / "state" / "budget", max_runs_per_hour=10)
    executed_steps: list[tuple[str, str, str, bool]] = []

    def role_executor(task, *, model, provider, workspace):
        executed_steps.append((
            task.task_id,
            task.kind,
            task.role,
            "task_contract" in task.payload,
        ))
        return {"status": "ok", "tokens_used": 100, "result": {"step": task.kind, "role": task.role}}

    orchestrator = Orchestrator(workspace, gate, budget, executor=role_executor)
    transport, _ = _github(ISSUES)
    real_tests = RealTests(gate, tmp_path / "state", core=_Core(), transport=transport)
    dispatch = IssueDispatch(
        gate, orchestrator, real_tests, tmp_path / "state",
        catalog=lambda: issue_catalog.fetch(transport),
    )

    # 1. Invalid Task Contract is rejected fail-closed at dispatch.
    with pytest.raises(DispatchError, match="Task Contract"):
        dispatch.dispatch([561], actor="owner", task_contract={"files_to_change": []})
    assert orchestrator.queue == []

    # 2. Dispatch without contract queues tasks, but implement is BLOCKED before role executor runs.
    dispatch.dispatch([561], actor="owner")
    blocked = orchestrator.run_once()
    assert blocked["state"] == RunState.BLOCKED.value
    assert "Task Contract" in blocked["reason"]
    assert executed_steps == []
    assert {item["number"]: item["state"] for item in dispatch.status()}[561] == RunState.BLOCKED.value

    # 3. Re-dispatch with valid Task Contract attaches normalized contract and returns approval_scope.
    handed = dispatch.dispatch([561], actor="owner", task_contract=VALID_CONTRACT_MD)[0]
    assert handed["task_contract_attached"] is True
    impl_scope = handed["approval_scopes"]["issue-561-implement"]
    impl_task = next(t for t in orchestrator.queue if t.task_id == "issue-561-implement")
    assert impl_task.payload["task_contract"]["format"] == TASK_CONTRACT_FORMAT
    assert impl_task.approval_scope == impl_scope

    # Still blocked without owner grant for EXECUTE_APPROVED_TASK.
    no_grant = orchestrator.run_once()
    assert no_grant["state"] == RunState.BLOCKED.value
    assert "execute_approved_task" in no_grant["reason"]
    assert executed_steps == []

    # 4. Owner registers scoped grant -> re-dispatch/enqueue unblocks -> implement + QA verify + independent review all COMPLETE.
    gate.register_grant(
        actor="lab",
        action="execute_approved_task",
        subject="issue-561-implement",
        scope_version=impl_scope,
        approved_by="owner",
        expires_at="2099-01-01T00:00:00+00:00",
    )
    dispatch.dispatch([561], actor="owner", task_contract=VALID_CONTRACT_MD)

    outcomes = orchestrator.run_cycle(max_runs=3)
    assert [o["state"] for o in outcomes] == [
        RunState.COMPLETED.value,
        RunState.COMPLETED.value,
        RunState.COMPLETED.value,
    ]
    assert executed_steps == [
        ("issue-561-implement", "implement", "backend", True),
        ("issue-561-verify", "verify", "qa", False),
        ("issue-561-review", "review", "reviewer", False),
    ]
    st = {item["number"]: item for item in dispatch.status()}[561]
    assert st["state"] == RunState.COMPLETED.value
    assert [(p["role"], p["state"]) for p in st["parts"]] == [
        ("backend", "COMPLETED"),
        ("qa", "COMPLETED"),
        ("reviewer", "COMPLETED"),
    ]


def test_api_and_cli_issues_dispatch_pass_task_contract(tmp_path, monkeypatch, capsys):
    for name in FORBIDDEN_ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LAB_OWNER_TOKEN", "secret-owner")
    monkeypatch.setenv("LAB_OWNER_IDENTITY", "owner-admin")

    transport, _ = _github(ISSUES)
    monkeypatch.setattr(issue_catalog, "default_transport", lambda: transport)

    # CLI: `lab issues dispatch 561 --contract <file> --owner-token ...`
    contract_file = tmp_path / "c561.md"
    contract_file.write_text(VALID_CONTRACT_MD, encoding="utf-8")
    state_cli = tmp_path / "state-cli"
    ws_cli = tmp_path / "ws-cli"
    rc = cli_main([
        "--state-dir", str(state_cli),
        "--workspace", str(ws_cli),
        "issues", "dispatch", "561",
        "--contract", f"561=@{contract_file}",
        "--owner-token", "secret-owner",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dispatched"][0]["task_contract_attached"] is True
    assert "issue-561-implement" in out["dispatched"][0]["approval_scopes"]

    assert cli_main(["--state-dir", str(state_cli), "--workspace", str(ws_cli), "status"]) == 0
    queue_cli = json.loads(capsys.readouterr().out)["queue"]
    impl_cli = next(item for item in queue_cli if item["task_id"] == "issue-561-implement")
    assert impl_cli["payload"]["task_contract"]["format"] == TASK_CONTRACT_FORMAT

    # API: `POST /api/lab/github/issues/dispatch` with task_contract
    app = create_app(state_dir=tmp_path / "state-api", workspace_root=tmp_path / "ws-api")
    client = TestClient(app)
    headers = {"X-Lab-Owner-Token": "secret-owner"}

    bad_resp = client.post(
        "/api/lab/github/issues/dispatch",
        headers=headers,
        json={"numbers": [561], "task_contract": {"files_to_change": []}},
    )
    assert bad_resp.status_code == 422

    ok_resp = client.post(
        "/api/lab/github/issues/dispatch",
        headers=headers,
        json={"numbers": [561], "task_contracts": {"561": VALID_CONTRACT_MD}},
    )
    assert ok_resp.status_code == 200, ok_resp.text
    handed_api = ok_resp.json()["dispatched"][0]
    assert handed_api["task_contract_attached"] is True
    status_api = client.get("/api/lab/status", headers=headers).json()
    impl_api = next(item for item in status_api["queue"] if item["task_id"] == "issue-561-implement")
    assert impl_api["payload"]["task_contract"]["format"] == TASK_CONTRACT_FORMAT
