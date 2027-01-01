#!/usr/bin/env python3
"""Застосування плану розгортання на appliance-хості."""

import argparse
import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from adapters.comfyui_runtime import (build_expected_inventory, write_expected_inventory)
from core.deployment_plan import ENGINE_RUNTIME_SERVICES, ENGINE_RUNTIMES, create_modular_plan, deployment_request_fields, deployment_services, stt_selection_from_env_file, verify_plan
from core.deployment_state import previous_selection_fields, selection_fields
from core.persistent_data import (
    LEGACY_EPHEMERAL_ROOTS,
    ensure_persistent_user_data_legacy_migration,
    migrate_staged_legacy_roots,
)


BOOTSTRAP_SERVICES = {"proxy", "core", "license-manager",
                      "certificate-manager", "migrate", "postgres", "redis", "update-agent"}
SAFE_VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z._+-]{0,63}")
SAFE_MODEL = re.compile(r"[0-9A-Za-z][0-9A-Za-z._:/+-]{0,127}")
MODULE_TASKS = {"image": {"image", "video", "assembly"}, "text": {"text", "assembly"},
                "audio": {"voice"}, "publisher": {"publish"}, "backup": {"backup"}}


def env_value(value: object, name: str) -> str:
    if not isinstance(value, str) or any(character in value for character in "\r\n\0"):
        raise ValueError(f"Некоректне значення {name}")
    return value


def current_version(path: Path) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("VERTEP_VERSION="):
            return line.split("=", 1)[1]
    raise ValueError("У .env відсутня встановлена версія Vertep")


def environment_value(path: Path, name: str, default: str = "") -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith(name + "="):
            return line.split("=", 1)[1]
    return default


def update_env(path: Path, values: dict[str, str], *, obsolete: frozenset[str] = frozenset()) -> None:
    values = {key: env_value(value, key) for key, value in values.items()}
    rows, seen = [], set()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            key = line.split("=", 1)[0] if "=" in line and not line.lstrip().startswith("#") else None
            if key in obsolete:
                continue
            if key in values:
                rows.append(f"{key}={values[key]}")
                seen.add(key)
            else:
                rows.append(line)
    rows.extend(f"{key}={value}" for key, value in values.items() if key not in seen)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text("\n".join(rows) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    with temporary.open("r+b") as stream:
        os.fsync(stream.fileno())
    temporary.replace(path)


def _atomic_write_text(path: Path, content: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(content, encoding="utf-8")
    os.chmod(temporary, mode)
    with temporary.open("r+b") as stream:
        os.fsync(stream.fileno())
    temporary.replace(path)


def atomic_json(path: Path, value: dict) -> None:
    _atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n", 0o600)


def runtime_inventory(root: Path, compose: list[str], selected: set[str], plan: dict,
                      version: str, runner=subprocess.run) -> dict:
    result = runner([*compose, "ps", "--all", "--format", "json", "--no-trunc"], check=True, timeout=120,
                    capture_output=True, text=True)
    rows = []
    output = getattr(result, "stdout", "") or ""
    for line in output.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if item.get("Service") in selected:
            digest = None
            container_id = item.get("ID")
            if container_id:
                inspected = runner(["docker", "inspect", "-f", "{{.Image}}", container_id],
                                   check=True, timeout=30, capture_output=True, text=True)
                digest = (getattr(inspected, "stdout", "") or "").strip() or None
            rows.append({"service": item.get("Service"), "image": item.get("Image"),
                         "image_digest": digest, "state": item.get("State"),
                         "health": item.get("Health") or ""})
    inventory = {"schema": 2, "version": version, **selection_fields(plan),
                 "generated_at": datetime.now(timezone.utc).isoformat(),
                 "services": sorted(selected), "containers": rows}
    atomic_json(root / "config/runtime-inventory.json", inventory)
    return inventory


def gpu_runtime_inventory(root: Path) -> dict | None:
    """Write the expected ComfyUI runtime inventory of the GPU-capable Worker.

    The immutable component pins travel with the runtime bundle; the workflow and
    model digests are taken from the roots this deployment serves.  The Worker
    verifies the document against the build report the ComfyUI image publishes,
    so a missing, drifted or tampered runtime can never become ready
    (Issue #120/#178.1).  A bundle without the pins document leaves the node
    without an inventory, which the production readiness then refuses.
    """
    pins_path = root / "config/comfyui-runtime-pins.json"
    if not pins_path.is_file():
        return None
    try:
        pins = json.loads(pins_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    components = pins.get("components") if isinstance(pins, dict) else None
    if not components:
        return None
    inventory = build_expected_inventory(
        components=components,
        workflows_root=share_root() / "ai" / "workflows",  # #573
        models_root=share_root() / "ai" / "models" / "comfyui",
    )
    write_expected_inventory(root / "config/comfyui-runtime-inventory.json", inventory)
    return inventory


def compose_rows(compose: list[str], selected: set[str], runner=subprocess.run) -> list[dict]:
    """Return the raw compose inventory rows for the selected services."""
    result = runner([*compose, "ps", "--all", "--format", "json", "--no-trunc"], check=True, timeout=120,
                    capture_output=True, text=True)
    rows = []
    output = getattr(result, "stdout", "") or ""
    for line in output.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if item.get("Service") in selected:
            rows.append(item)
    return rows


def _running_container_ids(compose: list[str], selected: set[str], runner=subprocess.run) -> list[str]:
    rows = compose_rows(compose, selected, runner)
    return [row.get("ID") for row in rows
            if row.get("ID") and row.get("State") == "running"]


def _container_path_exists(container_id: str, path: str, runner=subprocess.run) -> bool:
    probe = runner(["docker", "exec", container_id, "test", "-e", path],
                   check=False, timeout=60, capture_output=True, text=True)
    return getattr(probe, "returncode", 1) == 0


def rescue_legacy_ephemeral_roots(compose: list[str], selected: set[str], staging_root: Path,
                                  runner=subprocess.run) -> dict:
    """Copy legacy ephemeral roots out of the live containers into staging.

    Must run *before* ``compose up`` recreates/removes the containers: the old
    container filesystem is otherwise lost and only the new image's ``/app``
    remains (i.0.0.1.34).  The copy is staged (never in-place) and fail-closed:
    if a root exists in a container but cannot be copied, the apply aborts
    before touching the container so the only copy is never destroyed.

    Returns ``{"<container_id>": ["characters", ...]}``.
    """
    staging_root.mkdir(parents=True, exist_ok=True)
    rescued: dict[str, list[str]] = {}
    for container_id in _running_container_ids(compose, selected, runner):
        for label in LEGACY_EPHEMERAL_ROOTS:
            source = f"/app/{label}"
            if not _container_path_exists(container_id, source, runner):
                continue
            destination = staging_root / label / container_id
            destination.parent.mkdir(parents=True, exist_ok=True)
            result = runner(["docker", "cp", f"{container_id}:{source}", str(destination)],
                            check=False, timeout=600, capture_output=True, text=True)
            if getattr(result, "returncode", 1) != 0:
                raise RuntimeError(
                    f"Не вдалося врятувати legacy root {source} з контейнера {container_id}: "
                    f"{getattr(result, 'stderr', '') or 'docker cp failed'}")
            rescued.setdefault(container_id, []).append(label)
    return rescued


def _pull_images(compose: list[str], selected: set[str], runner=subprocess.run,
                 attempts: int = 3, retry_delay: float = 5.0) -> None:
    """Pull only missing images for the selected services, retrying transient failures."""
    command = [*compose, "pull", "--policy", "missing", *sorted(selected)]
    for attempt in range(1, max(1, attempts) + 1):
        try:
            runner(command, check=True, timeout=3600)
            return
        except subprocess.CalledProcessError:
            if attempt >= attempts:
                raise
            time.sleep(retry_delay)


def share_root() -> Path:
    """The shared Vertep tree (#573); containers mount it at the same absolute path."""
    return Path(os.getenv("VERTEP_SHARE_ROOT", "/vertep_share"))


@contextlib.contextmanager
def _host_storage_env(root: Path):
    """Point persistent_data helpers at ``/vertep_share/system/storage`` when running on the host.

    ``vertep-deployment.service`` runs outside containers with
    ``ProtectSystem=strict`` and ``ReadWritePaths=<root>``, so defaulting to
    ``/data/storage`` fails with ``EROFS`` and never merges rescued legacy roots.
    Explicit ``STORAGE_ROOT`` / ``JOB_ROOT`` overrides are preserved.
    """
    if os.getenv("STORAGE_ROOT") or os.getenv("JOB_ROOT"):
        yield
        return
    # #573: user data lives in /vertep_share, the same absolute path the containers mount.
    assets = share_root() / "assets"
    shared = {"STORAGE_ROOT": str(share_root() / "system" / "storage"),
              "CHARACTERS_ROOT": str(assets / "characters"),
              "BRANDS_ROOT": str(assets / "brands"),
              "WORKFLOWS_ROOT": str(share_root() / "ai" / "workflows")}
    added = [key for key in shared if key not in os.environ]
    os.environ.update({key: shared[key] for key in added})
    try:
        yield
    finally:
        for key in added:
            os.environ.pop(key, None)


def assert_migrate_evidence(rows: list[dict]) -> None:
    """Require a present ``migrate`` record before a deployment may be called healthy.

    An absent ``migrate`` container is *not* evidence of success: the migration
    either never ran or its record was lost.  A present record is then judged on
    its exit state by the regular health checks.
    """
    if not any(item.get("Service") == "migrate" for item in rows):
        raise RuntimeError("Немає підтвердження міграції: сервіс 'migrate' не запускався")


def wait_for_healthy(compose: list[str], selected: set[str], runner=subprocess.run,
                     timeout_seconds: int = 600) -> None:
    deadline = time.monotonic() + timeout_seconds
    required_running = selected - {"migrate", "license-manager"}
    migrate_confirmed = False
    while True:
        rows = compose_rows(compose, selected, runner)
        if not rows:
            raise RuntimeError("Перелік сервісів Compose порожній або пошкоджений")
        found_services = {item.get("Service") for item in rows}
        missing = required_running - found_services
        if missing:
            raise RuntimeError("У переліку бракує сервісів: " + ", ".join(sorted(missing)))
        if "migrate" in selected and not migrate_confirmed:
            # Fail-closed: no successful migration record means the deployment
            # is not proven, regardless of how healthy the long-running services
            # look.  Roles that do not run migrations (GPU/Text/Voice) are not
            # required to publish one.
            assert_migrate_evidence(rows)
            migrate_confirmed = True
        ready = {item.get("Service") for item in rows
                 if ((item.get("State") == "running" and item.get("Health") == "healthy")
                     or (item.get("Service") == "migrate" and item.get("State") == "exited" and item.get("ExitCode", 0) == 0))}
        failed = [item.get("Service") for item in rows
                  if item.get("Service") != "license-manager"
                  if item.get("Health") == "unhealthy"
                  or (item.get("State") == "exited" and item.get("Service") != "migrate")
                  or (item.get("Service") == "migrate" and item.get("State") == "exited" and item.get("ExitCode", 0) != 0)]
        if failed:
            raise RuntimeError("Вибрані сервіси не пройшли перевірку стану: " + ", ".join(sorted(failed)))
        if required_running <= ready:
            return
        if time.monotonic() >= deadline:
            # Name them: without the list the failure could not be diagnosed from the panel.
            raise RuntimeError("Вибрані сервіси не стали робочими до завершення часу очікування: "
                               + ", ".join(sorted(required_running - ready)))
        time.sleep(5)


def _restore_runtime(compose: list[str], previous_services: set[str], new_services: set[str],
                     runner=subprocess.run) -> dict:
    """Restore the previously-working service/runtime set after a partial compose apply.

    On a failed deployment the caller has already restored the ``.env`` and
    ``deployment-plan.json`` configuration, but the containers may have been
    partially started, stopped or replaced for the *new* service set.  This
    helper brings the previous services back up and removes any service that was
    only introduced by the failed apply, so the appliance returns to the last
    known-good runtime instead of a half-applied one.  Rollback failures must
    never mask the original deployment error.

    The returned record always describes what was attempted and whether the
    restored runtime set was explicitly re-verified healthy *and* confirmed to
    match the previous set.  It never raises: the caller decides how to surface
    rollback problems alongside the original deployment failure.
    """
    superseded = sorted(new_services - previous_services)
    result = {"restored": False, "health_verified": False, "runtime_set_verified": False,
              "expected_services": sorted(previous_services),
              "observed_services": [], "missing_services": [],
              "restarted": sorted(previous_services), "removed": superseded, "errors": []}
    try:
        if previous_services:
            runner([*compose, "up", "-d", *sorted(previous_services)],
                   check=False, timeout=900)
        # Superseded services are removed *before* verification so the observed
        # runtime set can be compared against the previous one.
        if superseded:
            runner([*compose, "stop", *superseded], check=False, timeout=600)
            runner([*compose, "rm", "-f", *superseded], check=False, timeout=600)
        if not previous_services:
            # Nothing was running before the failed apply: the honest proof is
            # that the leftover new set is gone, not a health check.
            observed = {item.get("Service") for item in compose_rows(compose, set(new_services), runner)}
            result["observed_services"] = sorted(observed)
            still_running = sorted(observed & set(superseded))
            result["runtime_set_verified"] = not still_running
            if still_running:
                raise RuntimeError("Після відкату лишилися запущені сервіси: " + ", ".join(still_running))
            result["health_verified"] = True
            result["restored"] = True
            return result
        observed = {item.get("Service") for item in compose_rows(compose, set(previous_services), runner)}
        result["observed_services"] = sorted(observed)
        result["missing_services"] = sorted(previous_services - observed)
        if result["missing_services"]:
            raise RuntimeError("Відновлений набір сервісів неповний: "
                               + ", ".join(result["missing_services"]))
        wait_for_healthy(compose, previous_services, runner, timeout_seconds=120)
        result["health_verified"] = True
        result["runtime_set_verified"] = True
        result["restored"] = True
    except Exception as error:
        result["errors"].append(str(error))
    return result


def _module_status(containers: list[dict], modules: list[str]) -> dict:
    """Derive per-module status from the observed containers, never from the plan.

    A module is ``DEGRADED`` when the service backing it is not running/healthy,
    or when any observed container of the deployment is unhealthy.  It is
    ``HEALTHY`` when its own service is running and healthy, or when the whole
    observed runtime is healthy.  A module with no observed evidence is reported
    as ``UNKNOWN`` instead of a fabricated ``HEALTHY``.
    """
    running = {item.get("service") for item in containers
               if item.get("state") == "running" and item.get("health") in {"", "healthy"}}
    degraded = {item.get("service") for item in containers
                if item.get("health") == "unhealthy"
                or (item.get("state") != "running" and item.get("service") != "migrate")}
    runtime_ok = bool(running) and not degraded
    status = {}
    for module in modules:
        if module in degraded:
            status[module] = "DEGRADED"
        elif module in running or runtime_ok:
            status[module] = "HEALTHY"
        else:
            status[module] = "UNKNOWN"
    return status


def _refresh_inventory_after_rollback(root: Path, compose: list[str], selected: set[str],
                                      plan: dict, version: str, runner=subprocess.run) -> None:
    """Rewrite runtime-inventory.json from the runtime that is actually present."""
    # Probe every service involved in the apply/rollback so the inventory
    # describes the real runtime set instead of the failed new plan.
    rows = compose_rows(compose, selected, runner)
    containers = [{"service": item.get("Service"), "image": item.get("Image"),
                   "state": item.get("State"), "health": item.get("Health") or ""}
                  for item in rows]
    previous = sorted(item.get("service") for item in containers if item.get("service"))
    inventory = {"schema": 2, "version": version, **selection_fields(plan),
                 "generated_at": datetime.now(timezone.utc).isoformat(),
                 "services": previous, "containers": containers,
                 "runtime_set_verified": True, "after_rollback": True}
    atomic_json(root / "config/runtime-inventory.json", inventory)
    installation_path = root / "config/installation.json"
    if installation_path.is_file():
        installation = json.loads(installation_path.read_text(encoding="utf-8"))
        installation["runtime"] = inventory
        atomic_json(installation_path, installation)


def apply(root: Path, runner=subprocess.run) -> dict:
    from core.update_lease import UpdateLease
    # A competing deployment/update must never consume the current owner's request.
    with UpdateLease(root / "config/update", "deployment"):
        return _consume_request(root, runner)


def _consume_request(root: Path, runner=subprocess.run) -> dict:
    request_path = root / "config/deployment-request.json"
    original_request = request_path.read_bytes()
    try:
        return _apply(root, runner)
    except Exception as error:
        # Validation and prerequisite failures happen before the inner rollback block.
        try:
            request = json.loads(original_request)
            if not isinstance(request, dict):
                request = {}
        except ValueError:
            request = {}
        status_path = root / "config/deployment-status.json"
        try:
            status = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            status = {}
        if (status.get("state") != "FAILED" or status.get("request_id") != request.get("request_id")
                or status.get("error") != str(error)):
            atomic_json(status_path, {"state": "FAILED", "phase": "VALIDATING",
                "request_id": request.get("request_id"), **selection_fields(request),
                "plan_sha256": request.get("plan_sha256"),
                # The version the failed request was made for: after an update CORE treats a
                # failure of an older version as history, not as the current state.
                "version": request.get("version"),
                "error": str(error), "updated_at": datetime.now(timezone.utc).isoformat()})
        # PathExists otherwise immediately retries the failed request, repeatedly
        # applying and rolling back the same runtime. Preserve it for diagnosis,
        # without consuming a replacement request submitted during this attempt.
        if request_path.is_file() and request_path.read_bytes() == original_request:
            failed = root / "config/deployment-failed"
            failed.mkdir(parents=True, exist_ok=True)
            request_path.replace(failed / f"request-{time.time_ns()}.json")
        raise


def _apply(root: Path, runner=subprocess.run) -> dict:
    request_path = root / "config/deployment-request.json"
    original_request = request_path.read_bytes()
    request = json.loads(original_request)
    if not isinstance(request, dict) or request.get("schema") != 2:
        raise ValueError("Непідтримуваний формат запиту розгортання: потрібна схема 2")
    inventory = deployment_services(root / "config/deployment-services.json")
    modules = request.get("selected_modules")
    components = request.get("system_components")
    if (inventory is None or {"role", "additional_roles"} & request.keys()
            or components not in (["core", "worker"], ["worker"])
            or not isinstance(modules, list)
            or any(not isinstance(module, str) or module not in inventory["modules"] for module in modules)):
        raise ValueError("Некоректний вибір системних компонентів або модулів")
    node_kind = components[0]
    version = request.get("version")
    if not isinstance(version, str) or not SAFE_VERSION.fullmatch(version):
        raise ValueError("Deployment request містить некоректну версію")
    if version != current_version(root / ".env"):
        raise RuntimeError("Запит на розгортання створено для іншої версії Vertep")
    engine_runtimes = request.get("engine_runtimes", [])
    if not isinstance(engine_runtimes, list) or any(not isinstance(item, str) for item in engine_runtimes):
        raise ValueError("Некоректний список runtime движків")
    plan = create_modular_plan(inventory, node_kind, version, modules, engine_runtimes,
                               stt=stt_selection_from_env_file(root / ".env"))
    active_modules = [name for name in modules if name != "image"
                      or environment_value(root / ".env", "GPU_VENDOR") != "none"]
    executions = [inventory["execution"][name] for name in active_modules]
    tasks = {task for module in active_modules for task in MODULE_TASKS.get(module, ())}
    if "speech_recognition" in plan["capabilities"]:
        tasks.add("stt")
    if any(request.get(key) != value for key, value in deployment_request_fields(plan).items()):
        raise RuntimeError("Запит на розгортання не відповідає підписаному плану")
    core_url = request.get("core_url") or ""
    if node_kind == "worker":
        core_url = env_value(core_url, "CORE_URL").rstrip("/")
        parsed = urlsplit(core_url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or not re.fullmatch(
                    r"https://(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?", core_url)):
            raise ValueError("Вузол Worker потребує коректний HTTPS CORE URL")
    worker_env = {}
    if node_kind == "worker":
        credentials = json.loads((root / "config/node-credentials.json").read_text(encoding="utf-8"))
        worker_id = env_value(credentials.get("worker_id"), "NODE_NAME")
        if not worker_id or not credentials.get("jwt"):
            raise ValueError("Вузол має пройти реєстрацію перед розгортанням")
        worker_env = {"NODE_NAME": worker_id, "CORE_CA_PATH": "/data/config/core-onboarding.crt"}
    model = request.get("ollama_model", "llama3.2")
    managed_ollama = request.get("ai_backend") == "ollama" and "ollama" in plan["services"]
    if managed_ollama and (not isinstance(model, str) or not SAFE_MODEL.fullmatch(model)):
        raise ValueError("Некоректна назва Ollama model")

    env_path = root / ".env"
    plan_path = root / "config/deployment-plan.json"
    previous_env = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    previous_plan = plan_path.read_text(encoding="utf-8") if plan_path.exists() else ""
    applied = json.loads(previous_plan) if previous_plan else {}
    if previous_plan and (not isinstance(applied, dict) or not verify_plan(applied)):
        raise ValueError("Попередній план не підтримується: потрібен валідний план схеми 2")
    previous_services = set(applied.get("services") or [])
    new_services = set(plan["services"])
    if environment_value(env_path, "GPU_VENDOR") == "none":
        previous_services.discard("comfyui")
        new_services.discard("comfyui")
    status = {"state": "APPLYING", "phase": "PREPARING", "version": version,
              "request_id": request.get("request_id"), "plan_sha256": plan["sha256"],
              **selection_fields(plan),
              **previous_selection_fields(applied), "services": sorted(new_services),
              "updated_at": datetime.now(timezone.utc).isoformat()}

    def phase(name):
        status.update(phase=name, updated_at=datetime.now(timezone.utc).isoformat())
        atomic_json(root / "config/deployment-status.json", status)

    phase("PREPARING")

    def compose_command() -> list[str]:
        command = ["docker", "compose", "--env-file", str(root / ".env"),
                   "-f", str(root / "docker-compose.yml")]
        gpu_vendor = environment_value(root / ".env", "GPU_VENDOR")
        if gpu_vendor == "amd" and (root / "docker-compose.amd.yml").is_file():
            command.extend(["-f", str(root / "docker-compose.amd.yml")])
        elif gpu_vendor == "nvidia" and (root / "docker-compose.nvidia.yml").is_file():
            command.extend(["-f", str(root / "docker-compose.nvidia.yml")])
        return command

    rescue_staging = root / "config/legacy-rescue"

    def restore() -> dict:
        if previous_env:
            _atomic_write_text(env_path, previous_env, 0o600)
        else:
            env_path.unlink(missing_ok=True)
        if previous_plan:
            _atomic_write_text(plan_path, previous_plan, 0o600)
        else:
            plan_path.unlink(missing_ok=True)
        # Migrate legacy ephemeral roots from old container filesystem before
        # restarting the previous runtime set. This ensures user data created
        # in /app/{characters,brands,workflows} during a previous version is
        # copied to persistent storage before the old containers are recreated.
        with _host_storage_env(root):
            try:
                ensure_persistent_user_data_legacy_migration()
            except Exception as error:  # noqa: BLE001 - never block restore on migration
                print(f"WARNING: legacy migration failed: {error}", file=sys.stderr)
            # Merge the roots rescued before the containers were recreated so a
            # failed apply does not lose the only copy of legacy user data.
            try:
                migrate_staged_legacy_roots(rescue_staging)
            except Exception as error:  # noqa: BLE001
                print(f"WARNING: staged legacy migration failed: {error}", file=sys.stderr)
        # A failed apply may have partially started/stopped the new service set;
        # restore the previously-working runtime so the host is not left half-applied.
        return _restore_runtime(compose_command(), previous_services, new_services, runner)

    runtimes = [ENGINE_RUNTIMES[runtime] for runtime in plan.get("engine_runtimes", [])]
    update_env(env_path, {
        # The local Worker executes the assembly of an engine runtime in the plan (#456).
        "NODE_ENGINE_RUNTIMES": ",".join(plan.get("engine_runtimes", [])),
        "NODE_CAPABILITIES": ",".join(sorted({capability
                                               for definition in executions
                                               for capability in definition.get("capabilities", [])}
                                              | {capability for runtime in runtimes for capability in runtime["capabilities"]}
                                              | ({"speech_recognition"} & set(plan["capabilities"])))),
        "SUPPORTED_TASKS": ",".join(sorted(tasks
                                           | {task for runtime in runtimes for task in runtime["tasks"]})),
        "WORKER_REQUIRE_GPU": "true" if node_kind == "worker" and "image" in active_modules else "false",
        "CORE_URL": core_url,
        "CORE_ADDRESS": core_url,
        "REGISTRATION_TOKEN": "",
        **worker_env,
    }, obsolete=frozenset({"NODE_ADDITIONAL_ROLES", "NODE_ROLE"}))
    atomic_json(plan_path, plan)
    compose = compose_command()
    selected = new_services
    # Engine runtimes are managed too, so removing one from the plan stops it (#456).
    packaged_services = {*inventory["core"], *inventory["worker"],
                         *(service for services in inventory["modules"].values() for service in services)}
    all_services = BOOTSTRAP_SERVICES | ENGINE_RUNTIME_SERVICES | packaged_services
    # Stop an STT runtime that was explicitly managed by the previous plan.
    if "stt" in previous_services:
        all_services.add("stt")
    unwanted = sorted(all_services - selected)
    # Rescue legacy ephemeral roots from the live containers before any
    # recreate (i.0.0.1.34).  Non-destructive and fail-closed: on failure the
    # config is restored and the apply aborts before any container is touched,
    # so the only copy of legacy user data is never destroyed.
    try:
        rescue_legacy_ephemeral_roots(compose, selected, rescue_staging, runner)
    except Exception:
        if previous_env:
            _atomic_write_text(env_path, previous_env, 0o600)
        else:
            env_path.unlink(missing_ok=True)
        if previous_plan:
            _atomic_write_text(plan_path, previous_plan, 0o600)
        else:
            plan_path.unlink(missing_ok=True)
        raise
    try:
        phase("PULLING")
        _pull_images(compose, selected, runner)
        # Worker verifies the expected inventory before it can become ready.
        # Publishing it after wait_for_healthy creates a readiness dependency cycle.
        gpu_runtime_inventory(root)
        phase("STARTING")
        runner([*compose, "up", "-d", "--remove-orphans", *sorted(selected)],
               check=True, timeout=1800)
        if managed_ollama:
            wait_for_healthy(compose, {"ollama"}, runner)
            runner([*compose, "exec", "-T", "ollama", "ollama", "pull", model],
                   check=True, timeout=3600)
        phase("VERIFYING")
        # The CORE host's own Worker can enroll only after the First Run Wizard completes
        # (CORE answers 503 until then), so waiting for it here would roll the wizard's own
        # deployment back. After completion its readiness is the required local_worker check.
        awaiting_enrollment = ({"worker"} if node_kind == "core" and "worker" in selected
                               and not (root / "config/installation.json").is_file() else set())
        wait_for_healthy(compose, selected - awaiting_enrollment, runner)
        inventory = runtime_inventory(root, compose, selected, plan, version, runner)
        # Set-equality: the observed runtime set must match the intended plan.
        observed = {item["service"] for item in inventory["containers"]}
        missing = selected - observed
        if missing:
            raise RuntimeError("Набір сервісів не відповідає плану; бракує: "
                               + ", ".join(sorted(missing)))
        inventory["missing_services"] = sorted(missing)
        inventory["runtime_set_verified"] = True
        unhealthy = [item["service"] for item in inventory["containers"]
                     if item["service"] not in awaiting_enrollment | {"license-manager"}
                     and ((item["state"] != "running" and item["service"] != "migrate")
                          or item["health"] not in {"", "healthy"})]
        if unhealthy:
            raise RuntimeError("Вибрані сервіси не в робочому стані: " + ", ".join(unhealthy))
        inventory["modules"] = _module_status(inventory["containers"], plan["modules"])
        atomic_json(root / "config/runtime-inventory.json", inventory)
        installation_path = root / "config/installation.json"
        if installation_path.is_file():
            installation = json.loads(installation_path.read_text(encoding="utf-8"))
            installation["runtime"] = inventory
            atomic_json(installation_path, installation)
            public_manifest = {key: value for key, value in installation.items()
                               if key != "administrator"}
            public_manifest["administrator"] = {
                "username": installation.get("administrator", {}).get("username"), "role": "admin"}
            public_manifest["manifest_sha256"] = hashlib.sha256(json.dumps(
                {key: value for key, value in installation.items() if key != "administrator"},
                sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            atomic_json(root / "config/installation-manifest.json", public_manifest)
        if unwanted:
            phase("STOPPING")
            runner([*compose, "stop", *unwanted], check=True, timeout=600)
            runner([*compose, "rm", "-f", *unwanted], check=True, timeout=600)
            remaining = [item.get("Service") for item in compose_rows(compose, set(unwanted), runner)
                         if item.get("State") == "running"]
            if remaining:
                raise RuntimeError("Не вдалося вимкнути служби: " + ", ".join(sorted(remaining)))
        # Migrate legacy ephemeral roots from old container filesystem after
        # successful apply, so user data from previous versions is preserved.
        with _host_storage_env(root):
            try:
                ensure_persistent_user_data_legacy_migration()
            except Exception as error:  # noqa: BLE001
                print(f"WARNING: legacy migration failed: {error}", file=sys.stderr)
            # Merge the roots rescued from the pre-recreate containers.
            try:
                migrate_staged_legacy_roots(rescue_staging)
            except Exception as error:  # noqa: BLE001
                print(f"WARNING: staged legacy migration failed: {error}", file=sys.stderr)
        status.update({"state": "SUCCEEDED", "phase": "COMPLETED", "updated_at": datetime.now(timezone.utc).isoformat(),
                       "runtime_set_verified": True, "observed_services": sorted(observed)})
        atomic_json(root / "config/deployment-status.json", status)
        if request_path.is_file() and request_path.read_bytes() == original_request:
            request_path.unlink()
        return status
    except Exception as error:
        rollback_result = restore()
        # The on-disk inventory still describes the failed new service set, so
        # it is regenerated from the restored runtime instead of being left to
        # claim services that no longer exist.
        if rollback_result.get("runtime_set_verified"):
            try:
                _refresh_inventory_after_rollback(
                    root, compose, selected | set(rollback_result.get("expected_services", [])),
                    applied, version, runner)
                rollback_result["inventory_refreshed"] = True
            except Exception as inventory_error:  # pragma: no cover - defensive
                rollback_result["inventory_refreshed"] = False
                rollback_result["errors"].append(f"inventory refresh failed: {inventory_error}")
        status.update({"state": "FAILED", "error": str(error),
                       "updated_at": datetime.now(timezone.utc).isoformat()})
        status["rollback"] = rollback_result
        atomic_json(root / "config/deployment-status.json", status)
        raise


MODULE_REQUEST = "config/application-modules/request.json"
MODULE_STATE = "config/application-modules/state.json"
MODULE_RECONCILE = "config/application-modules/reconcile-request.json"
MODULE_CORE_URL = "http://core:8080"


def _compose_container(root: Path, service: str, runner=subprocess.run) -> str:
    result = runner(["docker", "compose", "--env-file", str(root / ".env"), "-f", str((root / "current" if (root / "current").is_symlink() else root) / "docker-compose.yml"),
                     "ps", "-q", service], capture_output=True, text=True, timeout=120, check=False)
    return (result.stdout or "").strip().splitlines()[0] if (result.stdout or "").strip() else ""


def _connect_module_network(network: str, container: str, alias: str | None, runner) -> None:
    options = ["--alias", alias] if alias else []
    result = runner(["docker", "network", "connect", *options, network, container],
                    capture_output=True, text=True, timeout=120, check=False)
    if result.returncode == 0:
        return
    # Docker also reports failure for a container already connected to this network.
    inspected = runner(["docker", "inspect", "-f", f'{{{{json (index .NetworkSettings.Networks "{network}")}}}}',
                        container], capture_output=True, text=True, timeout=120, check=False)
    try:
        attached = json.loads(inspected.stdout)
    except (TypeError, ValueError):
        attached = None
    if inspected.returncode == 0 and isinstance(attached, dict) and attached.get("EndpointID"):
        if not alias or alias in (attached.get("Aliases") or []):
            return
        # Only the already-authorized caller on this owned module network is
        # reconnected. Docker cannot change aliases in-place.
        disconnected = runner(["docker", "network", "disconnect", network, container],
                              capture_output=True, text=True, timeout=120, check=False)
        if disconnected.returncode == 0:
            repaired = runner(["docker", "network", "connect", *options, network, container],
                              capture_output=True, text=True, timeout=120, check=False)
            if repaired.returncode == 0:
                return
            result = repaired
    detail = (result.stderr or "").strip() or f"docker network connect завершився з кодом {result.returncode}"
    raise ValueError(f"Не вдалося підключити контейнер до мережі {network}: {detail}")


def _attach_module_network(root: Path, module_id: str, runner=subprocess.run,
                           database: bool = False) -> None:
    """Only CORE (alias ``core``) and the Worker join the module's own network: the module
    reaches CORE's module gateway, CORE and the Worker reach the module. PostgreSQL joins
    only for a module with its own schema, and only after pg_hba lets nothing but that
    module's own role log in from the module's network (fail closed)."""
    from worker.application_container import resource_name
    network = resource_name(module_id)
    for service, alias in (("core", "core"), ("worker", None)):
        container = _compose_container(root, service, runner)
        if container:
            _connect_module_network(network, container, alias, runner)
    if not database:
        return
    postgres = _compose_container(root, "postgres", runner)
    if postgres:
        _limit_module_database(postgres, module_id, network, runner)
        # Not "postgres": CORE is on this network too and must keep resolving that name
        # to its own network, where pg_hba does not reject it.
        aliases = runner(["docker", "inspect", "-f", f'{{{{json (index .NetworkSettings.Networks "{network}")}}}}',
                          postgres], capture_output=True, text=True, timeout=120, check=False)
        if '"postgres"' in (aliases.stdout or ""):  # joined by an older release under the CORE name
            runner(["docker", "network", "disconnect", network, postgres],
                   capture_output=True, text=True, timeout=120, check=False)
        _connect_module_network(network, postgres, MODULE_DATABASE_ALIAS, runner)


MODULE_DATABASE_ALIAS = "module-postgres"  # = VERTEP_MODULE_DATABASE_HOST of core in deploy/docker-compose.yml


HBA_TAG = "# vertep-module="


def _checked(runner, command: list[str], **options) -> str:
    result = runner(command, capture_output=True, text=True, timeout=120, check=False, **options)
    if result.returncode != 0:
        raise ValueError(f"{' '.join(command[:4])}: {(result.stderr or result.stdout or '').strip()[-300:]}")
    return result.stdout or ""


def _module_hba_lines(module_id: str, role: str, subnets: list[str]) -> list[str]:
    """From the module network only the module's own role logs in (password); every other
    role there, the CORE owner/superuser included, is rejected before the generic rules."""
    lines = []
    for subnet in subnets:
        lines.append(f"host all {role} {subnet} scram-sha-256 {HBA_TAG}{module_id}")
        lines.append(f"host all all {subnet} reject {HBA_TAG}{module_id}")
    return lines


def _merge_hba(current: str, module_id: str, lines: list[str], subnets: list[str]) -> str:
    """Module rules go first; earlier rules of this module or for the same (reused) subnet go."""
    kept = []
    for line in current.splitlines():
        if HBA_TAG in line:
            fields = line.split()
            if line.split(HBA_TAG, 1)[1].strip() == module_id or (len(fields) > 3 and fields[3] in subnets):
                continue
        kept.append(line)
    return "\n".join(lines + kept) + "\n"


def _limit_module_database(container: str, module_id: str, network: str, runner=subprocess.run) -> None:
    import hashlib
    from core.module.data import schema_name
    subnets = _checked(runner, ["docker", "network", "inspect", "-f",
                                "{{range .IPAM.Config}}{{.Subnet}} {{end}}", network]).split()
    if not subnets or not all(re.fullmatch(r"[0-9A-Fa-f:.]+/\d{1,3}", subnet) for subnet in subnets):
        raise ValueError(f"Мережа {network} не має підмережі для обмеження доступу до БД")
    psql = ["docker", "exec", "-u", "postgres", container, "sh", "-c",
            'psql -v ON_ERROR_STOP=1 -AtX -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$0"']
    hba_file, database = _checked(runner, [*psql, "SELECT current_setting('hba_file'), current_database()"]
                                  ).strip().split("|", 1)
    # Same role name as core.module.data.ModuleDatabase.role_name.
    role = f"{schema_name(module_id)[:50]}_{hashlib.sha256(database.encode()).hexdigest()[:8]}"
    current = _checked(runner, ["docker", "exec", "-u", "postgres", container, "cat", hba_file])
    updated = _merge_hba(current, module_id, _module_hba_lines(module_id, role, subnets), subnets)
    write = ["docker", "exec", "-i", "-u", "postgres", container, "sh", "-c", 'cat > "$0.vertep" && mv "$0.vertep" "$0"',
             hba_file]
    _checked(runner, write, input=updated)
    if _checked(runner, [*psql, "SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL"]).strip() != "0":
        _checked(runner, write, input=current)  # never leave a broken pg_hba behind
        raise ValueError("pg_hba.conf з правилами модуля не пройшов перевірку")
    _checked(runner, [*psql, "SELECT pg_reload_conf()"])


def _private_json(path: Path, value: dict, *, mode: int = 0o600) -> None:
    """Like atomic_json, for a directory the Worker can write: the temporary file is
    created exclusively (O_EXCL, 0600, unpredictable name) and replace() swaps a
    planted link instead of writing through it."""
    import tempfile
    if path.parent.is_symlink():
        raise ValueError("Каталог стану модулів є символьним посиланням")
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fchmod(stream.fileno(), mode)
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _module_metadata_root(root: Path) -> Path:
    """The host must use the active bundle, not stale files left by the flat installer."""
    current = root / "current"
    if not current.is_symlink():
        if current.exists():
            raise ValueError("Активний реліз Vertep має бути посиланням")
        return root / "runtime"  # legacy mutable installation
    active = current.resolve(strict=True)
    if (active.parent != root.resolve() / "releases"
            or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}(?:[-+][A-Za-z0-9.-]+)?", active.name)
            or not (active / "manifest.json").is_file()):
        raise ValueError("Активний реліз Vertep не належить до встановлених пакетів")
    # The update/rollback path verifies and switches this immutable directory.
    # Do not silently fall back to the previous install's trust or module pins.
    return active / "runtime"


def apply_modules(root: Path, runner=subprocess.run) -> dict:
    """Run the application module containers the local Worker asked for.

    The Worker has no Docker access; it writes the signed packages and module tokens
    CORE gave it. Every package is verified again here against the host's own trust
    root and started with the fixed hardened argument list (no host port)."""
    from core.logging_config import secret_redact
    request_path = root / MODULE_REQUEST
    # The Worker can write this directory: never follow a link it planted (root writes here).
    if request_path.parent.is_symlink() or request_path.is_symlink():
        raise ValueError("Каталог запиту модулів або сам запит є символьним посиланням")
    original = request_path.read_bytes()
    state = {"modules": {}, "errors": {}, "requested": {}}
    try:
        from core.module.packages import verify_package
        from core.module.trust import TrustStore
        from worker import application_container as containers

        request = json.loads(original)
        metadata_root = _module_metadata_root(root)
        trust_root = metadata_root / "module-trust"
        if metadata_root != root / "runtime" and not (trust_root / "publishers.json").is_file():
            raise ValueError("Активний пакет Vertep не містить довірених видавців модулів")
        trust = TrustStore.from_root(trust_root)
        try:  # manifests (with pinned images) of the modules shipped inside this signed release
            release_manifests = json.loads((metadata_root / "module-manifests.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if (metadata_root != root / "runtime" and isinstance(request, dict)
                    and any(isinstance(item, dict) and isinstance(item.get("package"), dict)
                            and "bundled" in item["package"] for item in request.get("modules", []))):
                raise ValueError("Активний пакет Vertep не містить придатних маніфестів вбудованих модулів")
            release_manifests = {}
        try:
            previous_modules = json.loads((root / MODULE_STATE).read_text(encoding="utf-8")).get("modules", {})
        except (OSError, ValueError, AttributeError):
            previous_modules = {}
        if not isinstance(previous_modules, dict):
            previous_modules = {}
        desired = {}
        for item in request.get("modules", []) if isinstance(request, dict) else []:
            module_id = str(item.get("module_id", "")) if isinstance(item, dict) else ""
            try:
                package = item["package"]
                if "bundled" in package:
                    # No package signature: the manifest and image come only from this signed
                    # release; the copy in the (Worker-written) request is ignored.
                    from core.module.manifest import ModuleManifest
                    shipped = release_manifests.get(module_id) if isinstance(release_manifests, dict) else None
                    if package["bundled"] != module_id or not isinstance(shipped, dict):
                        raise ValueError("Модуль не входить до цього релізу")
                    manifest = ModuleManifest.from_dict(shipped)
                else:
                    manifest = verify_package(package, trust)
                if manifest.kind != "application" or manifest.module_id != module_id or not manifest.container:
                    raise ValueError("Пакет не є application-модулем із цим ідентифікатором")
                desired[module_id] = (manifest, env_value(item.get("token"), "module token"))
                state["requested"][module_id] = manifest.version
            except Exception as error:
                state["errors"][module_id or "?"] = str(error)
        existing = containers.module_inventory(runner)
        for module_id in set(existing) - set(desired):
            containers.stop(module_id)
        for module_id, (manifest, token) in sorted(desired.items()):
            try:
                endpoint = containers.host_endpoint(module_id, manifest.container["port"])
                previous = previous_modules.get(module_id)
                needs_alias = containers.network_alias(module_id) and (
                    not isinstance(previous, dict) or previous.get("endpoint") != endpoint)
                if existing.get(module_id) != (manifest.version, True) or needs_alias:
                    containers.stop(module_id)
                    containers.start(manifest, core_url=MODULE_CORE_URL, module_token=token, host_port=None)
                else:
                    containers.ensure_restart_policy(module_id, runner)
                _attach_module_network(root, module_id, runner, database=bool(manifest.migrations))
            except (subprocess.SubprocessError, OSError, ValueError) as error:
                # Subprocess exceptions can include the Docker argv and module token.
                if isinstance(error, subprocess.SubprocessError):
                    detail = getattr(error, "stderr", "") or type(error).__name__
                else:
                    detail = str(error)
                detail = str(detail).replace(token, "[REDACTED]") if token else str(detail)
                state["errors"][module_id] = secret_redact(detail).strip()[-500:]
                continue
            state["modules"][module_id] = {
                "version": manifest.version, "database": bool(manifest.migrations),
                "endpoint": endpoint}
        return state
    except Exception as error:
        detail = type(error).__name__ if isinstance(error, subprocess.SubprocessError) else str(error)
        state["errors"]["*"] = secret_redact(detail).strip()[-500:]
        raise
    finally:
        state["updated_at"] = datetime.now(timezone.utc).isoformat()
        _private_json(root / MODULE_STATE, state, mode=0o644)
        # Consumed even on failure: PathExists would otherwise rerun it at once; the Worker
        # asks again later. A newer request written meanwhile is kept.
        if request_path.is_file() and request_path.read_bytes() == original:
            request_path.unlink()


def existing_modules(root: Path) -> dict:
    """Snapshot modules successfully deployed by the host executor."""
    path = root / MODULE_STATE
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Invalid application module state path")
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    modules = state.get("modules")
    if not isinstance(modules, dict):
        raise ValueError("Invalid application module state")
    return modules


def _module_probe(container: str, endpoint: str, runner) -> None:
    code = ("import json,sys,urllib.request; "
            "opener=urllib.request.build_opener(urllib.request.ProxyHandler({})); "
            "response=opener.open(sys.argv[1]+'/health',timeout=3); "
            "assert 200 <= response.status < 300 and json.load(response).get('ready') is True")
    result = runner(["docker", "exec", container, "python", "-c", code, endpoint],
                    capture_output=True, text=True, timeout=10, check=False)
    if result.returncode:
        raise ValueError("Module /health unavailable")


def _module_registry_ready(container: str, modules: dict, runner) -> None:
    code = """import json, os, sys, urllib.request
request = urllib.request.Request('http://127.0.0.1:8080/api/nodes/module-registry',
    headers={'X-Vertep-Internal-Key': os.environ.get('INTERNAL_API_KEY', '')})
data = json.load(urllib.request.urlopen(request, timeout=4))
expected = json.loads(sys.argv[1])
ready = {(item['module_id'], item.get('endpoint')) for item in data['instances']
         if item.get('state') == 'READY'}
missing = sorted(mid for mid, endpoint in expected.items() if (mid, endpoint) not in ready)
if missing:
    print('Registry not READY: ' + ', '.join(missing))
    sys.exit(1)
"""
    expected = {mid: info["endpoint"] for mid, info in modules.items()}
    result = runner(["docker", "exec", container, "python", "-c", code, json.dumps(expected)],
                    capture_output=True, text=True, timeout=10, check=False)
    if result.returncode:
        # Only accept a known diagnostic format, never raw HTTP bodies.
        detail = (result.stdout or "").strip()
        raise ValueError(detail if re.fullmatch(r"Registry not READY: [a-z0-9_,. -]+", detail)
                         else "CORE module registry unavailable")


@contextlib.contextmanager
def _module_network_lock(root: Path):
    # All callers that mutate HBA/network state share this host-only lock.
    # The update owns its broader lease, but a legacy update's VERIFYING
    # phase must permit network-only repair to satisfy the target CORE gate.
    import fcntl
    from core.update_lease import open_lock
    with open_lock(root / "config/update/module-network.lock") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def reconcile_existing_modules(root: Path, modules: dict, runner=subprocess.run, *, registry=False) -> None:
    with _module_network_lock(root):
        _reconcile_existing_modules(root, modules, runner, registry=registry)


def _reconcile_existing_modules(root: Path, modules: dict, runner=subprocess.run, *, registry=False) -> None:
    """Repair only host-owned application networks and prove both callers reach them."""
    from worker.application_container import resource_name, network_alias, ensure_restart_policy
    if not modules:
        return
    callers = {name: _compose_container(root, name, runner) for name in ("core", "worker")}
    errors = []
    for module_id, info in sorted(modules.items()):
        try:
            if not isinstance(module_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", module_id):
                raise ValueError("Invalid module ID")
            network = resource_name(module_id)
            label = _checked(runner, ["docker", "network", "inspect", "-f",
                                     '{{index .Labels "vertep.module"}}', network]).strip()
            identity = _checked(runner, ["docker", "inspect", "--type", "container", "-f",
                                        '{{index .Config.Labels "vertep.module"}}', network]).strip()
            if label != module_id or identity != module_id:
                raise ValueError("Network/container ownership mismatch")
            endpoint = info.get("endpoint", "")
            parsed = urlsplit(endpoint)
            if (parsed.scheme != "http" or parsed.hostname != (network_alias(module_id) or network)
                    or parsed.port is None or parsed.netloc != f"{parsed.hostname}:{parsed.port}"
                    or parsed.path or parsed.query or parsed.fragment):
                raise ValueError("Invalid module endpoint")
            if not all(callers.values()):
                raise ValueError("CORE or local Worker container missing")
            if info.get("database") and not _compose_container(root, "postgres", runner):
                raise ValueError("PostgreSQL container missing")
            ensure_restart_policy(module_id, runner)
            required = [(callers["core"], "core"), (callers["worker"], None)]
            if info.get("database"):
                required.append((_compose_container(root, "postgres", runner), MODULE_DATABASE_ALIAS))
            for container, alias in required:
                attached = _checked(runner, ["docker", "inspect", "-f",
                    f'{{{{json (index .NetworkSettings.Networks "{network}")}}}}', container])
                attachment = json.loads(attached)
                if (not attachment or not attachment.get("EndpointID")
                        or alias and alias not in (attachment.get("Aliases") or [])):
                    _attach_module_network(root, module_id, runner, database=bool(info.get("database")))
                    break
            for service, container in callers.items():
                try:
                    _module_probe(container, endpoint, runner)
                except (ValueError, OSError, subprocess.SubprocessError) as error:
                    raise ValueError(f"{service}: {error}") from None
        except (ValueError, AttributeError, OSError, subprocess.SubprocessError) as error:
            errors.append(f"{module_id}: {str(error) if isinstance(error, ValueError) else type(error).__name__}")
    if errors:
        raise ValueError("Application modules not ready: " + "; ".join(errors))
    if registry:
        _module_registry_ready(callers["core"], modules, runner)


def reattach_modules(root: Path, runner=subprocess.run) -> None:
    try:
        reconcile_existing_modules(root, existing_modules(root), runner)
    except (subprocess.SubprocessError, OSError, ValueError) as error:
        print(str(error), file=sys.stderr)


def main() -> None:
    parser = argparse.ArgumentParser(description="Застосувати роль Vertep із Web Wizard")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--snapshot-modules", action="store_true")
    parser.add_argument("--reconcile-modules", action="store_true")
    # Rollback: releases before 0.0.6.76 keep no module registry for a drained node.
    parser.add_argument("--skip-registry", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    if args.snapshot_modules:
        print(json.dumps(existing_modules(root)))
        return
    if args.reconcile_modules:
        modules = json.load(sys.stdin)
        try:
            reconcile_existing_modules(root, modules, registry=not args.skip_registry)
        except (subprocess.SubprocessError, OSError, ValueError) as error:
            sys.exit(str(error))  # Callers poll this command: a module still starting is not a crash.
        return
    from core.update_lease import local_update_lock
    modules_requested = (root / MODULE_REQUEST).is_file()
    repair_path = root / MODULE_RECONCILE
    repair_requested = repair_path.is_file()
    had_module_work = modules_requested or repair_requested
    if had_module_work:
        # The path trigger may fire while the update owns the local lock. Wait
        # rather than changing HBA/network membership during its health gate.
        while True:
            try:
                repair_requested = repair_path.is_file()
                # Old update consumer has no synchronous reconcile. In its
                # post-recreation verification phase, repair only existing
                # application networks while it waits on new CORE readiness.
                if repair_requested:
                    try:
                        status = json.loads((root / "config/update/status.json").read_text())
                    except (OSError, ValueError):
                        status = {}
                    if (status.get("state") == "RUNNING"
                            and status.get("phase") in {"VERIFYING", "RECOVERING"}
                            and status.get("progress", 0) >= 90):
                        reattach_modules(root)
                        if not repair_path.parent.is_symlink():
                            repair_path.unlink(missing_ok=True)
                        repair_requested = False
                        if not modules_requested:
                            break
                with local_update_lock(root / "config/update"):
                    if modules_requested and (root / MODULE_REQUEST).is_file():
                        try:
                            with _module_network_lock(root):
                                apply_modules(root)
                        except Exception as error:
                            print(type(error).__name__, file=sys.stderr)
                    if repair_requested:
                        try:
                            reattach_modules(root)
                        finally:
                            if not repair_path.parent.is_symlink():
                                repair_path.unlink(missing_ok=True)
                break
            except BlockingIOError:
                time.sleep(2)
    if (root / "config/deployment-request.json").is_file() or not had_module_work:
        try:
            apply(root)
        finally:
            try:
                with local_update_lock(root / "config/update"):
                    reattach_modules(root)
            except BlockingIOError:
                pass  # The update owner will reconcile synchronously.


if __name__ == "__main__":
    main()
