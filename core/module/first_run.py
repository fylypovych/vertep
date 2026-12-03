"""Install the official modules authorized in the First Run Wizard."""

import asyncio
import logging

from core.first_run import _read, _write
from core.logging_config import secret_redact

from .lifecycle import BUNDLED, INSTALLED, LifecycleError, bundled_manifest


PROGRESS_FILE = "first-run-modules.json"
TERMINAL = {"complete", "skipped", "failed"}
logger = logging.getLogger(__name__)


def module_setup_progress() -> dict:
    installation = _read("installation.json")
    selection = installation.get("initial_modules") or {}
    progress = _read(PROGRESS_FILE)
    states = progress.get("modules", {}) if progress.get("installation_id") == installation.get("installation_id") else {}
    default = {"state": "pending"}
    if selection:
        deployment = _read("deployment-status.json")
        if deployment.get("request_id") == selection.get("deployment_request_id") and deployment.get("state") == "FAILED":
            default = {"state": "failed", "error": secret_redact(deployment.get("error") or "Не вдалося розгорнути служби")}
    return {
        name: (default if default["state"] == "failed" and states.get(name, {}).get("state") not in TERMINAL
               else states.get(name, default))
        for name in selection.get("permissions", {})
    }


def reconcile_initial_modules() -> None:
    from core.local_node import local_node_id
    from core.node_registry import registered_nodes
    from core.health_checks import check_local_worker
    from core.system_state import dispatch_allowed
    from core.workflow.runtime import module_runtime
    from .catalog import check_placement

    installation = _read("installation.json")
    selection = installation.get("initial_modules") or {}
    permissions = selection.get("permissions", {})
    if not installation.get("completed_at") or installation.get("node_role") != "core" or not permissions:
        return
    progress = module_setup_progress()
    if all(item["state"] in TERMINAL for item in progress.values()) or not dispatch_allowed():
        return

    deployment = _read("deployment-status.json")
    deployed = (deployment.get("state") == "SUCCEEDED" and deployment.get("runtime_set_verified")
                and deployment.get("request_id") == selection.get("deployment_request_id"))
    node_id = local_node_id()
    node_ready = (deployed and node_id
                  and any(node["node_id"] == node_id and node.get("role") == "core"
                          and not node.get("revoked_at") for node in registered_nodes())
                  and check_local_worker()[0])

    runtime = module_runtime()
    lifecycle, registry = runtime.lifecycle, runtime.modules

    def save(name: str, state: str, error: str | None = None) -> None:
        progress[name] = {"state": state, **({"error": error} if error else {})}
        _write(PROGRESS_FILE, {"installation_id": installation["installation_id"], "modules": progress})

    for name, approved in permissions.items():
        state = progress[name]["state"]
        if state in TERMINAL or name not in BUNDLED or name == "web-ui":
            continue
        try:
            with lifecycle._lock(name):
                record = lifecycle.record(name)
                placement = registry.placement.placement.get(name)
                grants = registry.placement.approvals.get(name)
                if record is None and (lifecycle._tombstones() / f"{name}.json").exists():
                    save(name, "skipped")
                    continue
                if state != "pending" and record and record["state"] == "ACTIVE":
                    save(name, "complete")
                    continue
                if state == "pending" and (record or placement is not None or grants is not None):
                    save(name, "skipped")
                    continue
                if state == "waiting" and (not record or record["state"] != INSTALLED
                                           or placement != [node_id] or set(grants or []) != set(approved)):
                    save(name, "skipped")
                    continue
                if state in {"installing", "installed"} and (placement not in (None, [node_id])
                                             or (grants is not None and set(grants) != set(approved))
                                             or (record and (record["state"] != INSTALLED
                                                             or record["package"].get("bundled") != name))):
                    save(name, "skipped")
                    continue
                manifest = bundled_manifest(name)
                if set(manifest.get("permissions", [])) != set(approved):
                    raise LifecycleError("Дозволи модуля змінилися після першого запуску")
                if state == "pending":
                    save(name, "installing")
                if record is None:
                    lifecycle.install_bundled(name)
                if not node_ready:
                    if state in {"pending", "installing"}:
                        save(name, "installed")
                    continue
                if state != "waiting":
                    check_placement(registry, name, [node_id])
                    if placement is None:
                        registry.set_placement(name, [node_id])
                    if grants is None:
                        registry.approve_permissions(name, approved)
                    save(name, "waiting")
                    continue
                instances = [instance for instance in registry.instances(name) if instance.node_id == node_id]
                if any(instance.manifest.version == manifest["version"] and instance.reported_ready
                       and all(reason.startswith("lifecycle_") for reason in instance.reasons)
                       for instance in instances):
                    lifecycle.activate(name)
                    save(name, "complete")
                else:
                    error = next((instance.health_error for instance in instances if instance.health_error), None)
                    if error != progress[name].get("error"):
                        save(name, "waiting", secret_redact(error) if error else None)
        except (LifecycleError, ValueError, OSError) as error:
            save(name, "failed", secret_redact(str(error)))


async def provision_initial_modules() -> None:
    while True:
        try:
            await asyncio.to_thread(reconcile_initial_modules)
        except Exception:
            logger.exception("First-run module provisioning failed")
        await asyncio.sleep(5)
