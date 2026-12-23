"""CORE wiring of the module lifecycle (core/module/lifecycle.py).

* package verification - the CORE trust root (signature, issuer, provenance);
* data - ``VERTEP_MODULE_DATABASE_URL`` (or ``DATABASE_URL``); the role needs
  CREATEROLE to provision per-module roles/schemas;
* self-test - a Worker on a placed node reports the new version ready;
* drain - running workflow tasks of the module finish or are revoked;
* database credentials - stored in the encrypted platform secret store;
* startup - ``recover()`` finishes or undoes every unfinished operation.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from .lifecycle import ModuleLifecycle

_lock = threading.Lock()
DATABASE_SECRET = "__database__"


def lifecycle_root() -> Path:
    configured = os.getenv("VERTEP_MODULE_LIFECYCLE_ROOT")
    if configured:
        return Path(configured)
    from core.first_run import config_root
    return config_root() / "module-lifecycle"


def _trust():
    from .trust import TrustStore
    project = Path(__file__).resolve().parents[2]
    return TrustStore.from_root(Path(os.getenv("VERTEP_MODULE_TRUST_ROOT", str(project / "config/module-trust"))))


def store_credentials(module_id: str, credentials: dict) -> None:
    from core.first_run import _secret_lock, _write_encrypted_secrets, ensure_secret_store
    from .gateway import secret_key
    with _secret_lock:
        stored = ensure_secret_store()
        stored[secret_key(module_id, DATABASE_SECRET)] = json.dumps(credentials)
        _write_encrypted_secrets(stored)


def _notify_administrator(message: str, details: dict) -> None:
    """#513: a stopped automatic update becomes a CORE alert the administrator sees."""
    try:
        from core.alert_store import get_alert_store
        get_alert_store().record({"severity": "critical", "type": "MODULE_UPDATE_STOPPED", "message": message,
                                  "details": details, "operation_id": details.get("operation")})
    except Exception:  # noqa: BLE001 - notification never breaks recovery
        pass


# A host deployment can take 300 s in docker run (including a cold pull),
# plus two default 15 s Worker reconciliation intervals and startup margin.
# This is a rollout wait, not the timeout of a module's own /health request.
APPLICATION_ROLLOUT_WAIT_SECONDS = 360


class ModuleReadiness:
    def __init__(self, registry, wait_for_rollout=lambda: True):
        self.registry = registry
        self.wait_for_rollout = wait_for_rollout
        self._diagnostic = threading.local()

    @property
    def reason(self) -> str:
        return getattr(self._diagnostic, "reason", "")

    def __call__(self, manifest) -> bool:
        if manifest.module_id == "telegram":
            from .lifecycle import bundled_manifest
            from .gateway import telegram_route
            from modules.telegram.bot import run
            ready = (manifest.version == bundled_manifest("telegram")["version"]
                     and callable(run) and telegram_route({"text": "/start"}) == "/messages/welcome")
            self._diagnostic.reason = "" if ready else "Telegram polling version mismatch"
            return ready
        if manifest.module_id == "real_tests":
            # The bundled runner is local to the stand; no Worker executes its checks.
            from .lifecycle import bundled_manifest
            from modules.real_tests.scenarios import CHECK_REGISTRY, load_scenarios
            scenarios = load_scenarios()
            ready = (manifest.version == bundled_manifest("real_tests")["version"] and bool(scenarios)
                     and all(callable(CHECK_REGISTRY.get(check))
                             for scenario in scenarios for check in scenario["checks"]))
            self._diagnostic.reason = "" if ready else "Real tests catalog or version mismatch"
            return ready
        timeout = manifest.health["timeout_seconds"]
        if manifest.kind == "application" and self.wait_for_rollout():
            timeout = max(timeout, APPLICATION_ROLLOUT_WAIT_SECONDS)
        deadline = time.monotonic() + timeout
        self._diagnostic.reason = ""
        while True:
            seen = []
            for instance in self.registry.instances(manifest.module_id):
                others = [r for r in instance.reasons if not r.startswith("lifecycle_")]
                if (instance.manifest.version == manifest.version
                        and instance.manifest.kind == manifest.kind
                        and (manifest.kind != "application" or bool(instance.endpoint))
                        and instance.reported_ready and not others):
                    if (manifest.module_id == "characters"
                            and manifest.health.get("self_test") == "shared-storage-v1"):
                        from .gateway import migrate_character_files
                        try:
                            migrate_character_files(instance)
                        except Exception:
                            self._diagnostic.reason = "Characters shared storage migration did not verify"
                            return False
                    return True
                seen.append(f"{instance.node_id}: {instance.manifest.version} ({instance.manifest.kind}), "
                            f"{'ready' if instance.reported_ready else 'not ready'}{', ' + ', '.join(others) if others else ''}"
                            f"{': ' + instance.health_error if instance.health_error else ''}")
            left = deadline - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(0.5, left))
        detail = "; ".join(seen) or "no online node reported this module (check the Worker and placement)"
        self._diagnostic.reason = f"{detail} (waited {timeout}s for version {manifest.version})"
        return False


def attach(runtime) -> ModuleLifecycle:
    """Create the lifecycle for a WorkflowRuntime and recover unfinished operations."""
    from .data import ModuleDatabase
    from .packages import verify_package
    dsn = os.getenv("VERTEP_MODULE_DATABASE_URL") or os.getenv("DATABASE_URL")
    registry = runtime.modules

    # During lazy runtime construction no node can finish a new registry
    # exchange yet. Do not extend the synchronous recovery wait on that path.
    recovering = True
    self_test = ModuleReadiness(registry, lambda: not recovering)

    def running(module_id):
        engine = runtime.engine
        with engine._lock:
            result = []
            for job in engine._jobs.values():
                definitions = {task["id"]: task for task in job.get("definition", {}).get("tasks", [])}
                for task_id, task in job.get("tasks", {}).items():
                    if task.get("status") == "RUNNING" and definitions.get(task_id, {}).get("module") == module_id:
                        result.append(task.get("dispatch_id"))
            return result

    def cancel(module_id):
        for dispatch_id in running(module_id):
            if dispatch_id:
                runtime.dispatcher.revoke_task(dispatch_id)

    lifecycle = ModuleLifecycle(lifecycle_root(), lambda package: verify_package(package, _trust()),
                                database=ModuleDatabase(dsn) if dsn else None, registry=registry,
                                self_test=self_test, active_tasks=running, cancel_tasks=cancel,
                                store_credentials=store_credentials, system_versions=registry.system_versions,
                                drain_timeout=float(os.getenv("VERTEP_MODULE_DRAIN_SECONDS", "60")),
                                notify=_notify_administrator)
    recovered = lifecycle.recover()
    recovering = False
    if recovered:
        from .gateway import audit
        for item in recovered:
            audit("module.lifecycle.recover", item["outcome"], module=item["module_id"], op=item["op"])
    return lifecycle
