"""Actual runtime status for every node execution contract.

The service catalog in ``config/deployment-services.json`` only *declares* what each component provides.
Fleet control and the Web UI must instead see whether the role is actually
running right now, so every role contract carries a measured ``runtime_status``
derived from real evidence:

* the local role, from its own health checks (and the local deployment
  inventory when the role is applied on this installation);
* remote roles, from the durable self-test outcome of every enrolled node with
  that role plus live heartbeat state.

The derivation is fail-closed: no evidence means ``UNKNOWN``/``OFFLINE`` and
never ``READY``.  ``READY`` requires at least one verified runtime.
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path

from .node_registry import node_roles, registered_nodes

class _LazyStore:
    def __getattr__(self, name: str):
        from .state import store as _real_store

        return getattr(_real_store, name)


store = _LazyStore()

ROLE_RUNTIME_STATUSES = ("READY", "DEGRADED", "OFFLINE", "UNKNOWN")

# A runtime_status reported by a node self-test or heartbeat that proves the
# node is live and able to serve work.
_LIVE = {"ONLINE", "READY", "FREE", "BUSY"}


def role_runtime_status(role: str) -> dict:
    """Return the measured runtime status of a single role contract."""
    evidence: dict = {"source": None, "nodes": [], "local": None}
    if role == _local_role():
        evidence["source"] = "local"
        evidence["local"] = _local_evidence()
        return {"runtime_status": _local_status(evidence["local"]), "evidence": evidence}
    if role in _additional_roles():
        evidence["source"] = "local"
        evidence["local"] = _additional_role_evidence(role)
        return {"runtime_status": _local_status(evidence["local"]), "evidence": evidence}

    status, nodes = _remote_status(role)
    evidence["source"] = "nodes"
    evidence["nodes"] = nodes
    return {"runtime_status": status, "evidence": evidence}


def role_runtime_matrix() -> list[dict]:
    """Runtime status for every declared role contract, including ``core``."""
    matrix = []
    for role in node_roles():
        measured = role_runtime_status(role)
        matrix.append({"role": role, **measured})
    return matrix


def role_runtime_index() -> dict[str, str]:
    """Compact ``{role: runtime_status}`` map used by dispatch and the API."""
    return {item["role"]: item["runtime_status"] for item in role_runtime_matrix()}


def locally_deployed_roles() -> set[str]:
    """Roles this installation actually runs, from the applied deployment plan."""
    from .first_run import config_root

    try:
        plan = json.loads((Path(config_root()) / "deployment-plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(plan, dict):
        return set()
    if plan.get("schema") == 2:
        return set(plan.get("system_components") or []) | set(plan.get("selected_modules") or [])
    from .deployment_plan import plan_scope
    role, extras = plan_scope(plan)
    return {role, *extras} if role else set()


def role_blocks_dispatch(role: str, node_id: str | None = None) -> bool:
    """True when a locally deployed role contract is measured as not ready.

    Dispatch stays capability-driven, but a role that this installation claims
    to run through an additional role while its own runtime is measured
    ``OFFLINE``/``DEGRADED`` must not keep attracting work.  Fail-open for
    unmeasured roles: a role with no evidence is not treated as broken here,
    because the per-node self-test guard is the authoritative runtime gate.
    """
    if role not in locally_deployed_roles():
        return False
    if node_id:
        # A failed local deployment does not invalidate an independently
        # enrolled remote executor with fresh heartbeat and self-test evidence.
        _, nodes = _remote_status(role)
        if any(node.get("node_id") == node_id and node.get("live") for node in nodes):
            return False
    return role_runtime_status(role)["runtime_status"] != "READY"


def _local_role() -> str:
    from .deployment_plan import deployed_node_kind
    from .first_run import config_root

    return deployed_node_kind(config_root()) or str(os.getenv("NODE_ROLE", "core"))


def _additional_roles() -> set[str]:
    deployed = locally_deployed_roles()
    if deployed:
        return deployed - {_local_role()}
    return set()


def _additional_role_evidence(role: str) -> dict | None:
    """An additional role runs on this node, so its own containers are the evidence."""
    inventory = _deployment_inventory()
    if inventory is None:
        return None
    from .deployment_plan import deployment_services
    from .first_run import config_root

    try:
        plan = json.loads((config_root() / "deployment-plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        plan = {}
    modular = isinstance(plan, dict) and plan.get("schema") == 2
    module_services = (deployment_services() or {}).get("modules", {}) if modular else {}
    required = set(module_services.get(role, (node_roles().get(role) or {}).get("services") or []))
    containers = {item.get("service"): item for item in inventory.get("containers") or []}
    from .health_checks import run_checks, health_status
    checks = run_checks(_local_role(), selected_modules=[role]) if role in module_services else run_checks(role)
    return {"services_total": len(required),
            "services_missing": sorted(required - set(containers)),
            "services_unhealthy": sorted(name for name in required & set(containers)
                                         if name != "migrate" and (containers[name].get("state") != "running"
                                             or containers[name].get("health") != "healthy")),
            "failed_checks": [name for name in checks.get("required", [])
                              if not isinstance(checks.get(name), (tuple, list)) or checks[name][0] is not True],
            "checks_ok": health_status(checks) == "HEALTHY"}


def _local_status(local: dict | None) -> str:
    if not local:
        return "UNKNOWN"
    if local.get("failed_checks"):
        return "DEGRADED"
    if local.get("services_total") is None:
        return "UNKNOWN"
    if not local.get("services_total"):
        # Core-only modules (PostgreSQL/Redis/web UI) are checked directly; a
        # non-Compose runtime still has a verified API surface.
        return "READY" if local.get("checks_ok") else "DEGRADED"
    if local.get("services_missing") or local.get("services_unhealthy"):
        return "DEGRADED"
    return "READY"


def _local_evidence() -> dict | None:
    """Health checks of the local role plus, when present, its container set."""
    from .health_checks import health_status, run_checks

    try:
        checks = run_checks(_local_role())
    except Exception:
        return None
    names = [name for name, value in checks.items() if isinstance(value, tuple)]
    from .api.setup import REQUIRED_HEALTH_CHECKS
    required = checks.get("required", REQUIRED_HEALTH_CHECKS.get(_local_role(), frozenset(names)))
    evidence = {
        "checked_at": checks.get("checked_at"),
        "checks_ok": health_status(checks) == "HEALTHY",
        "failed_checks": [name for name in required if not isinstance(checks.get(name), tuple) or checks[name][0] is not True],
        "services_total": 0,
        "services_missing": [],
        "services_unhealthy": [],
    }
    inventory = _deployment_inventory()
    if inventory is not None:
        containers = inventory.get("containers") or []
        # Containers left from a role no longer selected say nothing about this deployment.
        planned = set(inventory.get("services") or [])
        containers = [item for item in containers if not planned or item.get("service") in planned]
        evidence["services_total"] = len(containers)
        evidence["services_missing"] = sorted(
            set(inventory.get("services") or []) - {item.get("service") for item in containers})
        evidence["services_unhealthy"] = sorted(
            item.get("service", "?") for item in containers
            if item.get("state") != "running" and item.get("service") != "migrate")
    return evidence


def _deployment_inventory() -> dict | None:
    from .first_run import config_root

    path = Path(os.getenv("RUNTIME_INVENTORY_PATH", str(Path(config_root()) / "runtime-inventory.json")))
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _remote_status(role: str) -> tuple[str, list[dict]]:
    """Aggregate the durable runtime status of every node enrolled for a role."""
    try:
        records = registered_nodes()
    except Exception:
        return "UNKNOWN", []
    now = datetime.now(timezone.utc)
    timeout = int(os.getenv("HEARTBEAT_TIMEOUT", "45"))
    workers = {}
    try:
        for worker in store.load_workers():
            workers[worker.get("node_id") or worker.get("node_name")] = worker
    except Exception:
        workers = {}

    nodes: list[dict] = []
    live = 0
    revoked = 0
    from .deployment_plan import ROLE_MODULES

    for record in records:
        enrolled_role = record.get("role")
        if enrolled_role != role and ROLE_MODULES.get(enrolled_role) != role:
            continue
        node_id = record.get("node_id")
        if record.get("revoked_at") or record.get("status") == "REVOKED":
            revoked += 1
            nodes.append({"node_id": node_id, "runtime_status": "REVOKED", "live": False})
            continue
        runtime_status = record.get("runtime_status") or "PENDING_SELF_TEST"
        heartbeat = workers.get(node_id)
        online = _heartbeat_fresh(heartbeat, now, timeout)
        from .dispatcher import current_tested_capabilities
        node_live = runtime_status in _LIVE and online and bool(current_tested_capabilities(heartbeat or {}, now))
        if node_live:
            live += 1
        nodes.append({
            "node_id": node_id,
            "runtime_status": runtime_status,
            "heartbeat": "ONLINE" if online else "OFFLINE",
            "live": node_live,
            "last_self_test_at": record.get("last_self_test_at"),
        })
    if live:
        return "READY", nodes
    if not nodes or (live == 0 and revoked == len(nodes)):
        return "OFFLINE" if nodes else "UNKNOWN", nodes
    return "DEGRADED", nodes


def _heartbeat_fresh(worker: dict | None, now: datetime, timeout: int) -> bool:
    if not worker or worker.get("status") in {"OFFLINE", "ERROR", "REVOKED"}:
        return False
    try:
        last_seen = datetime.fromisoformat(str(worker["last_seen"]).replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError):
        return False
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)
    return (now - last_seen).total_seconds() <= timeout
