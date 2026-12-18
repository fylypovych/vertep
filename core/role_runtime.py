"""Measured runtime readiness of system components and active modules."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path


class _LazyStore:
    def __getattr__(self, name: str):
        from .state import store as real_store

        return getattr(real_store, name)


store = _LazyStore()
_LIVE = {"ONLINE", "READY", "FREE", "BUSY"}


def locally_deployed_modules() -> set[str]:
    from .first_run import _read

    plan = _read("deployment-plan.json")
    if plan.get("schema") != 2:
        return set()
    modules = set(plan.get("selected_modules") or [])
    if (_read("hardware.json").get("gpu") or {}).get("vendor") == "none":
        modules.discard("image")
    return modules


def _local_evidence(module_id: str) -> dict | None:
    from .deployment_plan import deployment_services
    from .first_run import config_root
    from .health_checks import health_status, run_checks

    catalog = deployment_services() or {}
    component = "worker" if module_id == "worker" else "core"
    services = set(catalog.get(module_id, []) if module_id in {"core", "worker"}
                   else (catalog.get("modules") or {}).get(module_id, []))
    if module_id not in {"core", "worker"} and module_id not in locally_deployed_modules():
        return None
    checks = run_checks(component, selected_modules=[] if module_id in {"core", "worker"} else [module_id])
    inventory_path = Path(os.getenv("RUNTIME_INVENTORY_PATH", str(config_root() / "runtime-inventory.json")))
    try:
        raw = json.loads(inventory_path.read_text(encoding="utf-8"))
        containers = {item["service"]: item for item in raw.get("containers", []) if isinstance(item, dict) and item.get("service")}
    except (OSError, ValueError, AttributeError):
        containers = None
    return {"checked_at": checks.get("checked_at"), "checks_ok": health_status(checks) == "HEALTHY",
            "inventory_required": module_id not in {"core", "worker"},
            "failed_checks": [name for name in checks.get("required", []) if not (
                isinstance(checks.get(name), (list, tuple)) and checks[name][0] is True)],
            "services_total": len(services) if containers is not None else None,
            "services_missing": sorted(services - containers.keys()) if containers is not None else [],
            "services_unhealthy": sorted(name for name in services & containers.keys() - {"migrate"}
                                         if containers[name].get("state") != "running") if containers is not None else []}


def _local_status(evidence: dict | None) -> str:
    if evidence is None:
        return "UNKNOWN"
    if evidence["failed_checks"] or evidence["services_missing"] or evidence["services_unhealthy"]:
        return "DEGRADED"
    if evidence.get("inventory_required") and evidence["services_total"] is None:
        return "UNKNOWN"
    return "READY" if evidence["checks_ok"] else "UNKNOWN"


def _remote_status(module_id: str) -> tuple[str, list[dict]]:
    from .dispatcher import worker_self_test_fresh
    from .node_registry import registered_nodes

    now = datetime.now(timezone.utc)
    timeout = int(os.getenv("HEARTBEAT_TIMEOUT", "45"))
    try:
        records = registered_nodes()
        workers = {worker.get("node_id") or worker.get("node_name"): worker for worker in store.load_workers()}
    except Exception:
        return "UNKNOWN", []
    nodes = []
    for record in records:
        node_id = record["node_id"]
        worker = workers.get(node_id)
        if not worker:
            continue
        test = worker.get("self_test") or {}
        result = (test.get("module_results") or {}).get(module_id)
        if module_id != "worker" and not isinstance(result, dict):
            continue
        revoked = record.get("revoked_at") or record.get("status") == "REVOKED"
        online = not revoked and _heartbeat_fresh(worker, now, timeout)
        runtime_status = record.get("runtime_status") or "PENDING_SELF_TEST"
        live = (not revoked and online and runtime_status in _LIVE and worker_self_test_fresh(worker, now)
                and (module_id == "worker" or result.get("status") == "PASSED"))
        nodes.append({"node_id": node_id, "runtime_status": "REVOKED" if revoked else runtime_status,
                      "heartbeat": "ONLINE" if online else "OFFLINE", "live": bool(live),
                      "last_self_test_at": record.get("last_self_test_at")})
    if any(item["live"] for item in nodes):
        return "READY", nodes
    if not nodes:
        return "UNKNOWN", nodes
    return ("DEGRADED" if any(item["heartbeat"] == "ONLINE" for item in nodes) else "OFFLINE"), nodes


def module_runtime_status(module_id: str) -> dict:
    if module_id == "core" or module_id in locally_deployed_modules():
        local = _local_evidence(module_id)
        return {"runtime_status": _local_status(local), "evidence": {"source": "local", "local": local, "nodes": []}}
    status, nodes = _remote_status(module_id)
    return {"runtime_status": status, "evidence": {"source": "nodes", "local": None, "nodes": nodes}}


def module_runtime_matrix() -> list[dict]:
    from .deployment_plan import deployment_services

    modules = (deployment_services() or {}).get("modules") or {}
    return [{"module_id": module_id, **module_runtime_status(module_id)}
            for module_id in ("core", "worker", *modules)]


def module_runtime_index() -> dict[str, str]:
    return {entry["module_id"]: entry["runtime_status"] for entry in module_runtime_matrix()}


def module_blocks_dispatch(module_id: str, node_id: str | None = None) -> bool:
    """A local module probe can restrict local work, not an independent executor."""
    if module_id not in locally_deployed_modules():
        return False
    if node_id and any(node["node_id"] == node_id and node["live"] for node in _remote_status(module_id)[1]):
        return False
    return module_runtime_status(module_id)["runtime_status"] != "READY"


def _heartbeat_fresh(worker: dict | None, now: datetime, timeout: int) -> bool:
    if not worker or worker.get("status") not in _LIVE:
        return False
    try:
        last_seen = datetime.fromisoformat(str(worker["last_seen"]).replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError):
        return False
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)
    age = (now - last_seen).total_seconds()
    return -int(os.getenv("WORKER_CLOCK_SKEW_SECONDS", "300")) <= age <= timeout
