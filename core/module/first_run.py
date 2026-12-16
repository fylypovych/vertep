"""Install the official modules authorized in the First Run Wizard."""

import asyncio
import hashlib
import json
import logging
import re
from pathlib import Path

from core.first_run import _read, _write
from core.logging_config import secret_redact
from core.release_identity import load_release_identity

from .lifecycle import BUNDLED, INSTALLED, LifecycleError, bundled_manifest, migration_sources


PROGRESS_FILE = "first-run-modules.json"
TERMINAL = {"complete", "skipped", "failed"}
logger = logging.getLogger(__name__)


CHARACTER_ENGINE = "character_engine"
CHARACTER_DEPENDENCIES = ("text", "characters")
CHARACTER_PACKAGE = Path(__file__).resolve().parents[2] / "config/first-run-packages/character_engine.json"
MAX_OFFER_BYTES = 16 * 1024 * 1024


def _package_digest(package: dict) -> str:
    return hashlib.sha256(json.dumps(package, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


def _character_engine_package(lifecycle):
    """Read only the release-supplied path, using the current platform trust store."""
    try:
        with CHARACTER_PACKAGE.open("rb") as source:
            raw = source.read(MAX_OFFER_BYTES + 1)
        if len(raw) > MAX_OFFER_BYTES:
            return None
        package = json.loads(raw)
        if not isinstance(package, dict) or set(package) != {"manifest", "files", "signature", "signer"}:
            return None
        manifest = lifecycle.verify(package)
        identity = load_release_identity() or {}
        release_sha = identity.get("commit_sha", "")
        if not re.fullmatch(r"[a-f0-9]{40}", release_sha):
            return None
        if (manifest.module_id != CHARACTER_ENGINE or manifest.kind != "application"
                or not manifest.core_compatible(lifecycle.system_versions.get("core_runtime"))
                or manifest.placement["target"] == "isolated_lab"
                or manifest.publisher != "vertep"
                or (manifest.provenance or {}).get("repository", "").lower() != "github.com/fylypovych/vertep"
                or (manifest.provenance or {}).get("revision") != release_sha
                or (manifest.provenance or {}).get("forked_from")):
            return None
        migration_sources(package, manifest)
        return package, manifest.to_dict(), _package_digest(package)
    except (OSError, ValueError, LifecycleError, TypeError, KeyError, AttributeError):
        return None


def first_run_character_engine_offer() -> dict | None:
    if not CHARACTER_PACKAGE.is_file():
        return None
    from core.workflow.runtime import module_runtime

    result = _character_engine_package(module_runtime().lifecycle)
    return {"manifest": result[1], "package_sha256": result[2]} if result else None


def first_run_character_engine_manifest() -> dict | None:
    offer = first_run_character_engine_offer()
    return offer["manifest"] if offer else None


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

    for name, approved in sorted(permissions.items(), key=lambda item: item[0] == CHARACTER_ENGINE):
        state = progress[name]["state"]
        if state in TERMINAL or (name not in BUNDLED and name != CHARACTER_ENGINE) or name == "web-ui":
            continue
        try:
            with lifecycle._lock(name):
                record = lifecycle.record(name)
                placement = registry.placement.placement.get(name)
                grants = registry.placement.approvals.get(name)
                if record is None and (lifecycle._tombstones() / f"{name}.json").exists():
                    save(name, "skipped")
                    continue
                signed = name == CHARACTER_ENGINE
                expected_digest = (selection.get("signed_package_sha256") or {}).get(name)
                same_package = (not record or
                                (_package_digest(record["package"]) == expected_digest if signed
                                 else record["package"].get("bundled") == name))
                if state != "pending" and record and record["state"] == "ACTIVE" and same_package:
                    if signed:
                        if placement != [node_id] or set(grants or []) != set(approved):
                            save(name, "skipped")
                            continue
                        if not any(instance.node_id == node_id for instance in registry.ready_instances(name)):
                            continue
                    save(name, "complete")
                    continue
                if state == "pending" and (record or placement is not None or grants is not None):
                    save(name, "skipped")
                    continue
                if state == "waiting" and (not record or record["state"] != INSTALLED
                                           or not same_package or placement != [node_id] or set(grants or []) != set(approved)):
                    save(name, "skipped")
                    continue
                if state in {"installing", "installed"} and (placement not in (None, [node_id])
                                             or (grants is not None and set(grants) != set(approved))
                                             or (record and (record["state"] != INSTALLED
                                                             or not same_package))):
                    save(name, "skipped")
                    continue
                if signed:
                    if ((installation.get("ai_backend") or {}).get("type") == "skip"
                            or not expected_digest or not set(CHARACTER_DEPENDENCIES) <= permissions.keys()):
                        raise LifecycleError("Character Engine requires explicit Text and Characters selection")
                    offered = _character_engine_package(lifecycle)
                    if offered is None or offered[2] != expected_digest:
                        raise LifecycleError("Підписаний пакет Character Engine змінився після вибору")
                    package, manifest, _ = offered
                    if any(progress[dep]["state"] in {"failed", "skipped"}
                           and not registry.ready_instances(dep) for dep in CHARACTER_DEPENDENCIES):
                        raise LifecycleError("Text or Characters could not be made ready")
                    if not node_ready or not all(registry.ready_instances(dep) for dep in CHARACTER_DEPENDENCIES):
                        continue
                else:
                    manifest = bundled_manifest(name)
                if set(manifest.get("permissions", [])) != set(approved):
                    raise LifecycleError("Дозволи модуля змінилися після першого запуску")
                if state == "pending":
                    save(name, "installing")
                if record is None:
                    if signed:
                        lifecycle.install(package)
                    else:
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
                    if not signed or any(i.node_id == node_id for i in registry.ready_instances(name)):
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
