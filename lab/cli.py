"""Command-line surface of the laboratory.

The CLI is a thin client of the same policy gate, state and audit trail the Web
panel and the agents use — there is no permission logic in the interface, so
bypassing the gate through the CLI is impossible by construction
(``AGENTS.md`` §4.6).
"""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .budget import BudgetLedger
from .eval_runner import LabEvalRunner, default_configs_dir
from .executor import executor_from_environment
from . import issue_catalog
from .governance import Governance, default_transport
from .issue_dispatch import DispatchError, IssueDispatch
from .real_tests import RealTests, RealTestsError
from .gpu_lease import FakeResourceProvider, LeaseManager, ResourceRequirement
from .notifications import NotificationSettings
from .orchestrator import Orchestrator
from .policy import Action, PolicyDenied, PolicyGate
from .reports import ReportBuilder, ReportError
from .settings import LabSettings, SettingsError, apply_environment
from .task_contract import (
    FIELD_LABELS_UK,
    REQUIRED_FIELDS,
    TASK_CONTRACT_FORMAT,
    TaskContractError,
    load_task_contract_file,
    load_task_contract_template,
)
from .workspace import Workspace


def default_state_dir() -> Path:
    return Path(os.getenv("LAB_STATE_DIR", "/var/lib/vertep-lab"))


def default_workspace() -> Workspace:
    return Workspace(Path(os.getenv("LAB_WORKSPACE", "/srv/vertep-lab/repo")),
                     repository_url=os.getenv("LAB_REPOSITORY_URL", ""),
                     branch=os.getenv("LAB_BRANCH", "main"))


def build_context(args) -> dict:
    """Wire workspace, gate, budget and (optionally) GPU lease + governance."""
    state_dir = Path(getattr(args, "state_dir", None) or default_state_dir())
    workspace = Workspace(getattr(args, "workspace", None) or
                          Path(os.getenv("LAB_WORKSPACE", "/srv/vertep-lab/repo")))
    workspace.prepare()
    state_dir.mkdir(parents=True, exist_ok=True)
    apply_environment(state_dir)  # the same stored settings the API reads (#491 L4)
    gate = PolicyGate(state_dir)
    budget = BudgetLedger(state_dir / "budget")
    provider = None
    if getattr(args, "gpu", False):
        if os.getenv("LAB_RESOURCE_URL"):
            from .gpu_lease import VertepResourceClient
            provider = VertepResourceClient(os.environ["LAB_RESOURCE_URL"], token=os.getenv("LAB_RESOURCE_TOKEN", ""),
                enabled=os.getenv("LAB_IDLE_SHARING_ENABLED", "false").lower() in {"true", "1", "yes"})
        elif os.getenv("LAB_GPU_FAKE", "0").lower() in {"1", "true", "yes"} and os.getenv("LAB_DEMO_MODE") == "1":
            provider = FakeResourceProvider()
        else:
            raise RuntimeError("GPU lease requires configured LAB_RESOURCE_URL; fake resource mode requires explicit LAB_DEMO_MODE=1")
    # Fail-closed: without an owner-configured endpoint no run can report
    # COMPLETED (Issue i.0.0.2.50, L1); an explicit CLI URL opts in for demos.
    executor_url = getattr(args, "role_executor_url", None)
    executor = (executor_from_environment(executor_url, enabled=True)
                if executor_url
                else executor_from_environment(os.getenv("LAB_ROLE_EXECUTOR_URL", "")))
    orchestrator = Orchestrator(workspace, gate, budget, provider=provider,
                                executor=executor)
    governance = Governance(gate, default_transport(), state_dir=state_dir / "governance")
    notifications = NotificationSettings(gate, state_dir=state_dir)
    reports = ReportBuilder(orchestrator, gate, governance, notifications)
    eval_runner = LabEvalRunner(state_dir, gate, budget)
    real_tests = RealTests(gate, state_dir)
    return {"state_dir": state_dir, "workspace": workspace, "gate": gate,
            "budget": budget, "orchestrator": orchestrator, "governance": governance,
            "leases": orchestrator.leases, "executor": executor,
            "notifications": notifications, "reports": reports,
            "evals": eval_runner,
            "settings": LabSettings(gate, state_dir),
            "real_tests": real_tests,
            "dispatcher": IssueDispatch(gate, orchestrator, real_tests, state_dir)}


def _print(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _owner_identity(context) -> str | None:
    """Authenticate the owner act of the CLI, or return ``None``.

    The CLI and the API share one authorisation model, so an owner act needs
    the owner secret here exactly as it needs the ``X-Lab-Owner-Token`` header
    there (Issue i.0.0.2.50, L4).  The identity is taken from the
    authenticated configuration, never from a caller-supplied name.
    """
    args = context["args"]
    expected = os.getenv("LAB_OWNER_TOKEN", "").strip()
    supplied = str(getattr(args, "owner_token", "") or "").strip()
    if not expected or not supplied or supplied != expected:
        return None
    return os.getenv("LAB_OWNER_IDENTITY", "owner").strip() or "owner"


def command_status(context) -> int:
    _print(context["orchestrator"].status())
    return 0


def command_audit(context) -> int:
    report = context["gate"].trail.verify()
    _print(report)
    return 0 if report["valid"] else 1


def command_check(context) -> int:
    """Dry-run the gate for a privileged action without executing it."""
    gate = context["gate"]
    action = context["args"].action
    subject = context["args"].subject or ""
    decision = gate.decide(action, actor=context["args"].actor, subject=subject)
    _print(decision.as_dict())
    return 0 if decision.allowed else 1


def command_grant(context) -> int:
    """Owner-only: register a scoped, expiring grant.

    A grant is an owner act, so the owner secret has to be presented and the
    approving identity is taken from the authenticated configuration — never
    from a self-asserted argument (Issue i.0.0.2.50, L4).  The API enforces
    the very same rule through the ``X-Lab-Owner-Token`` header, so a grant
    cannot be minted by naming an owner.
    """
    args = context["args"]
    if not os.getenv("LAB_OWNER_TOKEN", "").strip():
        _print({"granted": False, "reason": "owner authentication is not configured"})
        return 1
    owner_identity = _owner_identity(context)
    if owner_identity is None:
        _print({"granted": False, "reason": "owner authentication required"})
        return 1
    asserted = str(getattr(args, "approved_by", "") or "").strip()
    if asserted and asserted != owner_identity:
        _print({"granted": False,
                "reason": "the approving identity comes from the authenticated "
                          "owner, not from the command line"})
        return 1
    expires = args.expires_at or (datetime.now(timezone.utc)
                                  + timedelta(hours=args.hours)).isoformat()
    try:
        grant = context["gate"].register_grant(actor=args.actor, action=args.action,
                                               subject=args.subject or "",
                                               approved_by=owner_identity,
                                               expires_at=expires,
                                               environment=args.environment,
                                               scope_version=args.scope_version or "")
    except ValueError as error:
        _print({"granted": False, "reason": str(error)})
        return 1
    _print({"granted": True, "grant": grant.as_dict()})
    return 0


def command_revoke(context) -> int:
    """Owner-only: cancel a grant — the revocation is effective immediately."""
    identity = _owner_identity(context)
    if identity is None:
        _print({"revoked": False, "reason": "owner authentication required"})
        return 1
    revoked = context["gate"].revoke_grant(context["args"].grant_id, actor=identity)
    _print({"revoked": revoked})
    return 0 if revoked else 1


def command_run(context) -> int:
    outcome = context["orchestrator"].run_once()
    _print(outcome)
    return 0 if outcome.get("state") == "COMPLETED" else 2


def command_enqueue(context) -> int:
    args = context["args"]
    contract_arg = str(getattr(args, "contract", "") or "").strip()
    try:
        contract = load_task_contract_file(contract_arg) if contract_arg else None
        task = context["orchestrator"].enqueue(
            args.kind,
            role=args.role,
            payload={"detail": args.detail or ""},
            task_contract=contract,
            require_contract=True,
        )
    except ValueError as error:
        _print({"enqueued": False, "reason": str(error)})
        return 1
    _print(task.as_dict())
    return 0


def command_contract(context) -> int:
    """Display the canonical Task Contract template or validate a filled contract."""
    args = context["args"]
    if args.contract_action == "template":
        _print({
            "format": TASK_CONTRACT_FORMAT,
            "required_fields": list(REQUIRED_FIELDS),
            "labels_uk": dict(FIELD_LABELS_UK),
            "template_markdown": load_task_contract_template(),
        })
        return 0
    if args.contract_action == "validate":
        if not args.file:
            _print({"valid": False, "reason": "expected path to contract .md or .json file"})
            return 1
        try:
            contract = load_task_contract_file(args.file)
        except TaskContractError as error:
            _print({"valid": False, "reason": str(error)})
            return 1
        _print({"valid": True, "contract": contract.as_dict()})
        return 0
    return 2


def command_gpu(context) -> int:
    """GPU lease lifecycle: status, request, heartbeat, release."""
    leases: LeaseManager | None = context["leases"]
    args = context["args"]
    if leases is None:
        _print({"error": "no resource provider configured; use --gpu with LAB_RESOURCE_URL"})
        return 1
    if args.gpu_command == "status":
        _print(leases.status())
        return 0
    if args.gpu_command == "request":
        # Same single authorisation model as the API: the gate decides before
        # the lease effect and audits the decision (Issue i.0.0.2.50, L4).
        context["gate"].require(Action.REQUEST_GPU_LEASE, actor=args.actor,
                                subject=args.model)
        try:
            lease = leases.acquire(ResourceRequirement(model=args.model,
                                                       vram_mb=args.vram_mb))
        except Exception as error:
            _print({"granted": False, "reason": str(error)})
            return 1
        _print({"granted": True, "lease": lease.as_dict()})
        return 0
    if args.gpu_command == "heartbeat":
        try:
            leases.heartbeat()
        except Exception as error:
            _print({"active": False, "reason": str(error)})
            return 1
        _print({"active": True, "lease": leases.lease.as_dict() if leases.lease else None})
        return 0
    if args.gpu_command == "release":
        if leases.lease is None and leases.reconciled_release is not None:
            # A lease from an earlier CLI call is released when this process starts
            # (an unverified lease is never reused); report that release (#520).
            _print({**leases.reconciled_release, "reason": "released at start: lease of a previous call"})
            return 0 if leases.reconciled_release.get("released") else 1
        _print(leases.release(reason="cli release"))
        return 0
    _print({"error": f"unknown gpu command {args.gpu_command}"})
    return 1


def command_lab_issue(context) -> int:
    args = context["args"]
    finding = json.loads(Path(args.finding).read_text(encoding="utf-8")) \
        if args.finding else json.loads(sys.stdin.read() or "{}")
    try:
        outcome = context["governance"].propose_lab_issue(finding, key=args.key or "")
    except Exception as error:
        _print({"created": False, "reason": str(error)})
        return 1
    _print(outcome)
    return 0 if outcome.get("created") else 1


def command_create_issue(context) -> int:
    """Create an approved ``i``/``ir``/``var`` issue — gate first, transport after."""
    args = context["args"]
    metadata = json.loads(Path(args.metadata).read_text(encoding="utf-8")) \
        if args.metadata else {}
    try:
        outcome = context["governance"].create_issue(args.kind, args.title,
                                                     identifier=args.identifier or "",
                                                     metadata=metadata,
                                                     key=args.key or "")
    except Exception as error:
        _print({"created": False, "reason": str(error)})
        return 1
    _print(outcome)
    if outcome.get("created") or outcome.get("reason") == "already created":
        return 0
    return 1


def command_rights_request(context) -> int:
    """Ask the owner for a temporary right — recorded, never granted here."""
    args = context["args"]
    try:
        record = context["gate"].request_rights(actor=args.actor, action=args.action,
                                                subject=args.subject or "",
                                                reason=args.reason or "",
                                                ttl_hours=args.ttl_hours)
    except ValueError as error:
        _print({"requested": False, "reason": str(error)})
        return 1
    _print({"requested": True, "request": record})
    return 0


def command_notify_settings(context) -> int:
    """Read the shared Web/Telegram importance settings (same store as the panel)."""
    _print(context["notifications"].load())
    return 0


def command_settings(context) -> int:
    """``settings show`` / ``settings set key=value …`` — the same store and rules as the API.

    ``key=@path`` reads the value from a file (secrets and the CA PEM stay out of
    the shell history); ``idle_sharing_enabled`` takes true/false.  ``set`` is an
    owner act exactly as ``PUT /api/lab/settings``.
    """
    args = context["args"]
    settings = context["settings"]
    if args.settings_action == "show":
        _print(settings.show())
        return 0
    owner_identity = _owner_identity(context)
    if owner_identity is None:
        _print({"updated": False, "reason": "owner authentication required"})
        return 1
    values: dict = {}
    for item in args.values:
        key, sep, value = item.partition("=")
        if not sep:
            _print({"updated": False, "reason": f"expected key=value: {item}"})
            return 1
        if value.startswith("@"):
            value = Path(value[1:]).read_text(encoding="utf-8")
        values[key] = value.strip().lower() in {"true", "1", "yes"} if key == "idle_sharing_enabled" else value
    try:
        _print(settings.update(values, actor=owner_identity))
    except SettingsError as error:
        _print({"updated": False, "reason": str(error)})
        return 1
    return 0


def command_report(context) -> int:
    """Combined configurable report — the same builder the panel uses."""
    sections = [item.strip() for item in (context["args"].sections or "").split(",")
                if item.strip()] or None
    try:
        _print(context["reports"].build(sections))
    except ReportError as error:
        _print({"error": str(error)})
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vertep-lab",
        description="Керування автономною лабораторією розробки Vertep (Issue #107).")
    parser.add_argument("--state-dir", default=None)
    parser.add_argument("--workspace", default=None)
    parser.add_argument("--actor", default=os.getenv("LAB_ACTOR", "lab"))
    parser.add_argument("--gpu", action="store_true",
                        help="увімкнути керування lease через LAB_RESOURCE_URL")
    parser.add_argument("--role-executor-url", default=None,
                        help="явний endpoint role executor (для демо/скриптів; "
                             "інакше LAB_ROLE_EXECUTOR_URL + LAB_ROLE_EXECUTOR_ENABLED)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status").set_defaults(handler=command_status)
    sub.add_parser("audit").set_defaults(handler=command_audit)
    sub.add_parser("run").set_defaults(handler=command_run)

    check = sub.add_parser("check")
    check.add_argument("action")
    check.add_argument("--subject", default="")
    check.set_defaults(handler=command_check)

    grant = sub.add_parser("grant")
    grant.add_argument("action")
    grant.add_argument("--subject", default="")
    grant.add_argument("--owner-token", default="",
                       help="owner secret; must match LAB_OWNER_TOKEN")
    grant.add_argument("--approved-by", default="",
                       help="deprecated: the identity comes from the "
                            "authenticated owner, not from the command line")
    grant.add_argument("--hours", type=int, default=8)
    grant.add_argument("--expires-at", default="")
    grant.add_argument("--environment", default="lab")
    grant.add_argument("--scope-version", default="")
    grant.set_defaults(handler=command_grant)

    revoke = sub.add_parser("revoke")
    revoke.add_argument("grant_id")
    revoke.add_argument("--owner-token", default="",
                        help="owner secret; must match LAB_OWNER_TOKEN")
    revoke.set_defaults(handler=command_revoke)

    enqueue = sub.add_parser("enqueue")
    enqueue.add_argument("kind")
    enqueue.add_argument("--role", default="reviewer")
    enqueue.add_argument("--detail", default="")
    enqueue.add_argument("--contract", default="",
                         help="шлях до заповненого Task Contract (.md або .json; обов'язково для задач зміни коду)")
    enqueue.set_defaults(handler=command_enqueue)

    contract_cmd = sub.add_parser("contract",
                                  help="шаблон та валідація Task Contract (4 обов'язкові пункти перед кодом)")
    contract_cmd.add_argument("contract_action", choices=["template", "validate"])
    contract_cmd.add_argument("file", nargs="?", default="", help="шлях до файлу контракту (.md або .json)")
    contract_cmd.set_defaults(handler=command_contract)

    gpu = sub.add_parser("gpu")
    gpu.add_argument("gpu_command", choices=["status", "request", "heartbeat", "release"])
    gpu.add_argument("--model", default="qwen2.5-coder:7b")
    gpu.add_argument("--vram-mb", type=int, default=8192)
    gpu.set_defaults(handler=command_gpu)

    issue = sub.add_parser("lab-issue")
    issue.add_argument("--finding", default="", help="шлях до JSON або stdin")
    issue.add_argument("--key", default="")
    issue.set_defaults(handler=command_lab_issue)

    create = sub.add_parser("create-issue",
                            help="створити погоджений i/ir/var issue через policy gate")
    create.add_argument("kind", choices=["i", "ir", "var"])
    create.add_argument("title")
    create.add_argument("--identifier", default="")
    create.add_argument("--metadata", default="", help="шлях до JSON")
    create.add_argument("--key", default="")
    create.set_defaults(handler=command_create_issue)

    rights = sub.add_parser("rights-request",
                            help="запит тимчасового права для власника (без надання прав)")
    rights.add_argument("action")
    rights.add_argument("--subject", default="")
    rights.add_argument("--reason", default="")
    rights.add_argument("--ttl-hours", type=int, default=8)
    rights.set_defaults(handler=command_rights_request)

    notify = sub.add_parser("notify-settings",
                            help="налаштування важливості повідомлень Web/Telegram")
    notify.set_defaults(handler=command_notify_settings)

    lab_settings = sub.add_parser("settings", help="налаштування LAB (те саме сховище, що й API)")
    lab_settings.add_argument("settings_action", choices=["show", "set"])
    lab_settings.add_argument("values", nargs="*", help="key=value або key=@файл")
    lab_settings.add_argument("--owner-token", default="", help="службовий токен власника LAB для set")
    lab_settings.set_defaults(handler=command_settings)

    report = sub.add_parser("report",
                            help="комбінований налаштовуваний звіт (секції через кому)")
    report.add_argument("--sections", default="",
                        help="перелік секцій; порожньо — всі доступні")
    report.set_defaults(handler=command_report)

    issues = sub.add_parser("issues", help="живий список i/ir/var з GitHub, передача обраних і їх стан (#561)")
    issues.add_argument("issues_action", choices=["list", "dispatch", "status"])
    issues.add_argument("numbers", nargs="*", type=int, help="номери Issues для dispatch")
    issues.add_argument("--kind", default="", help="фільтр типу: i, ir, var (через кому)")
    issues.add_argument("--contract", default="",
                        help="шлях до Task Contract (.md/.json) або number=@path (можна кілька через кому) для i Issues")
    issues.add_argument("--owner-token", default="", help="службовий токен власника LAB для dispatch")
    issues.set_defaults(handler=command_issues)

    real = sub.add_parser("real-tests", help="«Реальні тести»: сценарії, запуск, історія (#561)")
    real.add_argument("real_action", choices=["scenarios", "run", "runs"])
    real.add_argument("rt_id", nargs="?", default="", help="наприклад rt::S01 для run")
    real.add_argument("--issue", type=int, default=None, help="ir Issue, у який LAB напише звіт")
    real.add_argument("--owner-token", default="", help="службовий токен власника LAB для run")
    real.set_defaults(handler=command_real_tests)

    eval_cmd = sub.add_parser("eval", help="ізольована оцінка якості LLM/RAG (Promptfoo / lm-eval)")
    eval_cmd.add_argument("eval_action", choices=["list", "promptfoo", "lm-eval"])
    eval_cmd.add_argument("--config", default="", help="шлях до конфігу Promptfoo")
    eval_cmd.add_argument("--tasks", default="global_mmlu_uk", help="задачі lm-evaluation-harness через кому")
    eval_cmd.add_argument("--provider", default="ollama")
    eval_cmd.add_argument("--model", default="llama3.2")
    eval_cmd.add_argument("--endpoint", default="")
    eval_cmd.add_argument("--limit", type=int, default=0)
    eval_cmd.add_argument("--commit", default="0" * 40)
    eval_cmd.set_defaults(handler=command_eval)
    return parser


def command_issues(context) -> int:
    args = context["args"]
    if args.issues_action == "list":
        kinds = [item for item in args.kind.split(",") if item in issue_catalog.KINDS] or None
        answer = issue_catalog.fetch(kinds=kinds)
        _print(answer)
        return 0 if answer["available"] else 1
    if args.issues_action == "status":
        context["real_tests"].refresh()
        _print({"dispatched": context["dispatcher"].status()})
        return 0
    owner = _owner_identity(context)
    if owner is None:
        _print({"dispatched": [], "reason": "owner authentication required"})
        return 1
    contract_arg = str(getattr(args, "contract", "") or "").strip()
    single_contract = None
    per_issue_contracts: dict[int, dict] = {}
    try:
        if contract_arg:
            if "=" in contract_arg and not Path(contract_arg).exists():
                for part in contract_arg.split(","):
                    part = part.strip()
                    if not part:
                        continue
                    num_str, sep, cpath = part.partition("=")
                    if not sep:
                        raise DispatchError(f"expected <number>=<path> in --contract, got {part!r}")
                    cpath = cpath[1:] if cpath.startswith("@") else cpath
                    per_issue_contracts[int(num_str.strip())] = load_task_contract_file(cpath).as_dict()
            else:
                cpath = contract_arg[1:] if contract_arg.startswith("@") else contract_arg
                single_contract = load_task_contract_file(cpath).as_dict()
        _print({"dispatched": context["dispatcher"].dispatch(
            args.numbers,
            actor=owner,
            task_contract=single_contract,
            task_contracts=per_issue_contracts or None,
        )})
    except (DispatchError, TaskContractError, ValueError) as error:
        _print({"dispatched": [], "reason": str(error)})
        return 1
    return 0


def command_real_tests(context) -> int:
    args = context["args"]
    real_tests = context["real_tests"]
    try:
        if args.real_action == "scenarios":
            _print(real_tests.core.scenarios())
            return 0
        if args.real_action == "runs":
            _print({"runs": real_tests.refresh()})
            return 0
        owner = _owner_identity(context)
        if owner is None or not args.rt_id:
            _print({"started": False, "reason": "owner authentication and rt_id required"})
            return 1
        issue = None
        if args.issue is not None:
            issue, reason = issue_catalog.open_issue(args.issue)
            if issue is None:
                _print({"started": False, "reason": reason})
                return 1
        _print(real_tests.start(args.rt_id, actor=owner, issue=issue))
        return 0
    except RealTestsError as error:
        _print({"error": str(error)})
        return 1


def command_eval(context) -> int:
    """Run or list isolated LAB AI quality evaluations (#546)."""
    args = context["args"]
    runner: LabEvalRunner = context["evals"]
    action = args.eval_action
    if action == "list":
        _print({"evals": runner.list_runs()})
        return 0
    if action == "promptfoo":
        config = Path(args.config) if args.config else default_configs_dir() / "promptfoo-uk-rag.yaml"
        report = runner.run_promptfoo(
            config_path=config,
            provider=args.provider,
            model=args.model,
            endpoint=args.endpoint or None,
            commit=args.commit,
            actor=args.actor,
        )
        _print(report)
        return 0
    if action == "lm-eval":
        tasks = [t.strip() for t in args.tasks.split(",") if t.strip()]
        report = runner.run_lm_eval(
            tasks=tasks,
            provider=args.provider,
            model=args.model,
            endpoint=args.endpoint or None,
            limit=args.limit or None,
            commit=args.commit,
            actor=args.actor,
        )
        _print(report)
        return 0
    return 2


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    context = build_context(args)
    context["args"] = args
    try:
        return int(args.handler(context))
    except PolicyDenied as error:
        _print({"allowed": False, "reason": str(error), "decision": error.decision.as_dict()})
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

