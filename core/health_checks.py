"""Health checks for Vertep system components and deployed modules."""

import json
import os
import socket
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent

COMPONENT_HEALTH_CHECKS = {
    "core": frozenset({"docker", "postgres", "redis", "core_api"}),
    "worker": frozenset({"docker"}),
}

MODULE_HEALTH_CHECKS = {
    "image": {"gpu", "cuda", "comfyui"}, "text": {"ollama"}, "audio": {"tts"},
    "publisher": {"publisher"}, "backup": {"backup"}, "monitoring": {"monitoring"},
}


def health_selection(component: str, backend: str | None = None, *,
                     selected_modules: list[str] | None = None) -> tuple[set[str], set[str]]:
    """Select required checks using the native deployment plan or staged Wizard choice."""
    from .first_run import _read

    if component not in COMPONENT_HEALTH_CHECKS:
        raise ValueError("Unsupported health component")
    plan = _read("deployment-plan.json")
    installation = _read("installation.json")
    selection = {} if installation.get("completed_at") else _read("setup-selection.json")
    staged = selection.get("setup_action") == ("install_core" if component == "core" else "join_worker")
    current = plan.get("selected_modules") or [] if plan.get("schema") == 2 else []
    modules = set(selected_modules if selected_modules is not None
                  else selection.get("selected_modules", current) if staged else current)
    if selected_modules is None and (_read("hardware.json").get("gpu") or {}).get("vendor") == "none":
        modules.discard("image")
    if not modules <= MODULE_HEALTH_CHECKS.keys():
        raise ValueError("Unsupported health module")
    required = set(COMPONENT_HEALTH_CHECKS[component]).union(*(MODULE_HEALTH_CHECKS[item] for item in modules))
    saved = installation.get("ai_backend") or {}
    explicit_backend = backend is not None
    backend = backend if explicit_backend else saved.get("type", selection.get("ai_backend", "skip"))
    if backend not in {"skip", "ollama", "external", "openai"}:
        raise ValueError("Unsupported AI backend")
    if component == "core" and backend == "ollama":
        # A completed installation with local managed Ollama (no external URL)
        # only runs the Ollama container when the applied deployment plan
        # actually includes the ollama service (for example, not after a
        # deployment rollback or after disabling the local Text module).
        plan_services = plan.get("services") if isinstance(plan.get("services"), list) else None
        local_managed_absent = (
            not explicit_backend
            and bool(installation.get("completed_at"))
            and not saved.get("url")
            and plan_services is not None
            and "ollama" not in plan_services
        )
        if not local_managed_absent:
            required.add("ollama")
    return modules, required


def _http_get(url: str, timeout: int = 5) -> tuple[bool, str]:
    try:
        import urllib.request
        request = urllib.request.Request(url)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status < 400, f"HTTP {response.status}"
    except Exception:
        return False, "health_endpoint_unavailable"


def check_tcp(host: str, port: int, timeout: int = 5) -> tuple[bool, str]:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, "open"
    except Exception:
        return False, "health_connection_unavailable"


def check_docker() -> tuple[bool, str]:
    path = os.getenv("HOST_HEALTH_OBSERVATION")
    if path:
        from .health_observation import read_observation
        return read_observation(Path(path), "docker")
    if Path('/.dockerenv').exists() or Path('/run/.containerenv').exists():
        return False, "health_observation_unavailable"
    try:
        subprocess.run(["docker", "info"], check=True, capture_output=True, timeout=10)
        return True, "ok"
    except Exception as error:
        return False, "health_docker_unavailable"


def check_postgres(database_url: str | None = None) -> tuple[bool | None, str]:
    url = database_url or os.getenv("DATABASE_URL", "")
    if not url:
        return None, "not-applicable: DATABASE_URL is not configured"
    try:
        import psycopg
        with psycopg.connect(url, connect_timeout=5) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                if cursor.fetchone() != (1,):
                    return False, "SELECT 1 did not return 1"
        return True, "SELECT 1 = 1"
    except Exception:
        return False, "health_postgres_unavailable"


def check_redis(redis_url: str | None = None) -> tuple[bool | None, str]:
    url = redis_url or os.getenv("REDIS_URL", "")
    if not url:
        return None, "not-applicable: REDIS_URL is not configured"
    try:
        import redis
        client = redis.Redis.from_url(url, socket_timeout=5)
        if client.ping() is not True:
            return False, "Redis did not acknowledge PING"
        return True, "PING = PONG"
    except Exception:
        return False, "health_redis_unavailable"


def check_core_api(core_url: str) -> tuple[bool | None, str]:
    if not core_url:
        return None, "not-applicable: CORE_ADDRESS is not configured"
    return _http_get(core_url.rstrip("/") + "/api/health/ready")


def check_gpu() -> tuple[bool | None, str]:
    if os.getenv("HOST_HEALTH_OBSERVATION"):
        from .health_observation import read_observation
        return read_observation(Path(os.environ["HOST_HEALTH_OBSERVATION"]), "gpu")
    try:
        if os.getenv("GPU_VENDOR") == "amd":
            output = subprocess.run(["rocminfo"], check=True, capture_output=True,
                                    text=True, timeout=20).stdout
            name = next((line.strip() for line in output.splitlines() if "Name:" in line), "")
            return (True, name) if name else (None, "not-applicable: no GPU detected")
        output = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                                check=True, capture_output=True, text=True, timeout=10).stdout.strip()
        if not output:
            return None, "not-applicable: no GPU detected"
        return True, output.splitlines()[0]
    except Exception as error:
        return False, str(error)[:200]


def check_cuda() -> tuple[bool, str]:
    if os.getenv("HOST_HEALTH_OBSERVATION"):
        from .health_observation import read_observation
        return read_observation(Path(os.environ["HOST_HEALTH_OBSERVATION"]), "cuda")
    try:
        import torch
        if not torch.cuda.is_available():
            return False, "health_gpu_unavailable"
        a = torch.ones((16, 16), device="cuda")
        result = a @ a
        torch.cuda.synchronize()
        return bool((result == 16).all().item()), "health_gpu_compute"
    except Exception:
        return False, "health_gpu_runtime_failed"


def check_ollama(url: str | None = None) -> tuple[bool, str]:
    target = url or os.getenv("OLLAMA_URL", "http://localhost:11434")
    return _http_get(target.rstrip("/") + "/api/tags", timeout=10)


def check_comfyui(url: str | None = None) -> tuple[bool, str]:
    target = url or os.getenv("COMFYUI_URL", "http://localhost:8188")
    return _http_get(target.rstrip("/") + "/system_stats", timeout=10)


def check_gpu_worker() -> tuple[bool, str]:
    # The hardware/runtime and a current Worker module probe are separate checks.
    try:
        from .state import store
        from .dispatcher import worker_self_test_fresh
        from .node_registry import registered_nodes
        from .role_runtime import _heartbeat_fresh
        from .local_node import local_node_id

        name = local_node_id()
        worker = next((item for item in store.load_workers() if item.get("node_name") == name), None)
        if not worker:
            return False, "health_worker_not_ready"
        record = next((item for item in registered_nodes() if item.get("node_id") == name), None)
        if (record and (record.get("revoked_at") or record.get("status") == "REVOKED")) or (
                os.getenv("NODE_MTLS_REQUIRED", "false").lower() == "true" and not record):
            return False, "health_worker_not_ready"
        now = datetime.now(timezone.utc)
        test = worker.get("self_test") or {}
        result = (test.get("module_results") or {}).get("image") or {}
        evidence = result.get("evidence") or {}
        active = (worker.get("status") in {"READY", "ONLINE", "FREE", "BUSY"}
                  and worker.get("desired_state") in {None, ""}
                  and _heartbeat_fresh(worker, now, int(os.getenv("HEARTBEAT_TIMEOUT", "45")))
                  and worker_self_test_fresh(worker, now))
        if active and result.get("reason") == "image_model_missing":
            return False, "health_gpu_model_missing"
        ready = (active and result.get("status") == "PASSED" and evidence.get("kind") == "image"
                 and isinstance(evidence.get("bytes"), int) and evidence["bytes"] >= 16
                 and isinstance(evidence.get("sha256"), str) and len(evidence["sha256"]) == 64)
        return bool(ready), "health_worker_ready" if ready else "health_worker_not_ready"
    except Exception:
        return False, "health_worker_not_ready"


def check_tts(url: str | None = None) -> tuple[bool, str]:
    backend = os.getenv("TTS_PROVIDER", "").strip().lower()
    if backend in {"none", "disabled", "off"}:
        return False, f"tts_backend_disabled: TTS_PROVIDER={backend}"
    target = url or os.getenv("TTS_HEALTH_URL", "http://localhost:8090/health")
    if not target:
        return True, "skipped"
    return _http_get(target, timeout=10)


def check_publisher(url: str | None = None) -> tuple[bool, str]:
    target = url or os.getenv("PUBLISHER_HEALTH_URL", "http://localhost:8091/health")
    if not target:
        return True, "skipped"
    return _http_get(target, timeout=10)


def check_backup(root: str | None = None, service_url: str | None = None) -> tuple[bool, str]:
    """#553 AC2: the local directory is not enough — the Backup Service must report healthy.

    A configured ``BACKUP_URL`` whose ``/health`` is not 200 (503, timeout, unreachable)
    makes Backup not ready even when CORE can write to its own ``backups`` directory.
    """
    target = root or os.getenv("BACKUP_ROOT", str(_PROJECT_ROOT / "backups"))
    try:
        Path(target).mkdir(parents=True, exist_ok=True)
    except Exception as error:
        return False, str(error)[:200]
    url = (service_url if service_url is not None else os.getenv("BACKUP_URL", "")).strip()
    if url.startswith(("http://", "https://")):
        ok, detail = _http_get(url.rstrip("/") + "/health", timeout=5)
        if not ok:
            return False, "health_backup_service_unavailable"
        return True, f"writable: {target}; service: {detail}"
    return True, f"writable: {target}"


def check_monitoring(prometheus_url: str | None = None) -> tuple[bool | None, str]:
    target = prometheus_url or os.getenv("PROMETHEUS_URL", "")
    if not target:
        return None, "not-applicable: PROMETHEUS_URL is not configured"
    return _http_get(target, timeout=10)


def _update_drained_worker_ready(worker: dict, now: datetime) -> bool:
    # Only a matching system update/rollback may treat a measured, idle drain
    # as health readiness; task dispatch continues to reject DRAINING.
    from .first_run import default_update_state_dir
    from .system_state import get_system_state
    from .update_drain_readiness import active_operation, drain_idle, drained_worker_ready, read_status
    from .version import application_version
    from .node_registry import registered_nodes
    from .api.system import update_readiness

    if worker.get("status") != "DRAINING":
        return False
    system = get_system_state()
    status = read_status(default_update_state_dir() / "status.json")
    operation_id = active_operation(system, status)
    if not operation_id or not drained_worker_ready(worker, system, status, application_version(), now):
        return False
    node = worker.get("node_id") or worker.get("node_name")
    record = next((item for item in registered_nodes() if item.get("node_id") == node), None)
    if (record and (record.get("revoked_at") or record.get("status") == "REVOKED"
                    or record.get("runtime_status") not in {None, "ONLINE", "READY", "FREE"})) or (
            os.getenv("NODE_MTLS_REQUIRED", "false").lower() == "true" and not record):
        return False
    return (drain_idle(update_readiness(), node, operation_id)
            and active_operation(get_system_state(), status) == operation_id)


def check_local_worker() -> tuple[bool, str]:
    """#442 D13: the Worker on the CORE host runs the selected modules; without its heartbeat no
    task assigned to it runs, so health is not HEALTHY (the stand reported it for 9 h)."""
    try:
        from .dispatcher import worker_self_test_fresh
        from .local_node import local_node_id
        from .state import store
        from .role_runtime import _heartbeat_fresh
        name = local_node_id() or "local-worker"
        worker = next((item for item in store.load_workers() if item.get("node_name") == name), None)
        now = datetime.now(timezone.utc)
        ready = bool(worker and (
            (_heartbeat_fresh(worker, now, int(os.getenv("HEARTBEAT_TIMEOUT", "45")))
             and worker_self_test_fresh(worker, now))
            or _update_drained_worker_ready(worker, now)))
        return ready, "health_worker_ready" if ready else "health_worker_not_ready"
    except Exception:
        return False, "health_worker_not_ready"


def effective_health_component() -> str:
    from .first_run import _read

    plan = _read("deployment-plan.json")
    components = plan.get("system_components") or [] if plan.get("schema") == 2 else []
    return "worker" if "core" not in components and (
        "worker" in components or _read("setup-selection.json").get("setup_action") == "join_worker"
    ) else "core"


def run_checks(component: str | None = None, *, backend: str | None = None,
               backend_url: str | None = None, selected_modules: list[str] | None = None) -> dict:
    component = component or effective_health_component()
    modules, required = health_selection(component, backend, selected_modules=selected_modules)
    checks = {"component": component, "selected_modules": sorted(modules),
              "checked_at": datetime.now(timezone.utc).isoformat(), "required": sorted(required)}
    checks["docker"] = check_docker()
    if component == "core":
        checks["postgres"] = check_postgres()
        checks["redis"] = check_redis()
        checks["core_api"] = (True, "local")
        checks["ollama"] = (None, "not-applicable")
        checks["monitoring"] = (None, "not-applicable")
    if "gpu" in required:
        checks["gpu"] = check_gpu()
        checks["cuda"] = check_cuda()
        checks["comfyui"] = check_comfyui()
        from .first_run import is_configured
        if component == "core" and is_configured():
            required.add("gpu_worker")
            checks["required"] = sorted(required)
            checks["gpu_worker"] = check_gpu_worker()
        else:
            checks["gpu_worker"] = (None, "health_worker_pending_enrollment")
    if "ollama" in required:
        if backend_url is None:
            from .first_run import _read
            installation = _read("installation.json")
            selected_backend = installation.get("ai_backend") or {}
            pending = {} if installation.get("completed_at") else _read("setup-selection.json")
            provider = backend if backend is not None else selected_backend.get("type", pending.get("ai_backend"))
            if provider == "ollama":
                backend_url = selected_backend.get("url") or pending.get("backend_url")
        checks["ollama"] = check_ollama(backend_url)
    if component == "core" and "gpu_worker" not in checks:
        from .first_run import _read, is_configured
        plan = _read("deployment-plan.json")
        runs_worker = plan.get("schema") == 2 and "worker" in plan.get("system_components", [])
        if is_configured() and (modules or runs_worker):
            required.add("local_worker")
            checks["required"] = sorted(required)
            checks["local_worker"] = check_local_worker()
    if "tts" in required:
        checks["tts"] = check_tts()
    if "publisher" in modules:
        checks["publisher"] = check_publisher()
    if "backup" in modules:
        checks["backup"] = check_backup()
    if "monitoring" in modules:
        checks["monitoring"] = check_monitoring()
    core_url = os.getenv("CORE_ADDRESS", "")
    if core_url:
        checks["core_api"] = check_core_api(core_url)
    from .first_run import default_update_state_dir
    from .health_history import record as record_history
    try:
        # Only unhealthy events are kept; the call also performs the daily rotation.
        record_history(default_update_state_dir(), {"timestamp": checks["checked_at"], "component": component,
                                                    "status": health_status(checks), "checks": checks})
    except (OSError, ValueError):
        pass
    return checks



def check_application_modules() -> tuple[bool, str] | None:
    """Target CORE gate also protects upgrades started by the older host CLI."""
    from .first_run import config_root
    from .workflow.runtime import module_runtime
    import re
    from urllib.parse import urlsplit
    from concurrent.futures import ThreadPoolExecutor
    import httpx

    path = config_root() / "application-modules/state.json"
    try:
        if path.is_symlink() or path.parent.is_symlink():
            return False, "Invalid application module state"
        modules = json.loads(path.read_text(encoding="utf-8")).get("modules")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError):
        return False, "Invalid application module state"
    if not isinstance(modules, dict):
        return False, "Invalid application module state"
    if not modules:
        return None

    def reachable(item):
        module_id, info = item
        try:
            if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", module_id):
                return module_id
            endpoint = info["endpoint"]
            host = "vertep-mod-" + ("character-engine" if module_id == "character_engine" else module_id)
            url = urlsplit(endpoint)
            if (url.scheme != "http" or url.hostname != host or url.port is None
                    or url.netloc != f"{host}:{url.port}" or url.path or url.query or url.fragment):
                return module_id
            response = httpx.get(endpoint + "/health", timeout=2, trust_env=False)
            if response.is_success and response.json().get("ready") is True:
                return None
        except (ValueError, KeyError, TypeError, AttributeError, httpx.HTTPError):
            pass
        return module_id

    with ThreadPoolExecutor(max_workers=8) as pool:
        missing = [mid for mid in pool.map(reachable, modules.items()) if mid is not None]
    runtime = module_runtime()
    if runtime is None:
        missing = list(modules)
    else:
        ready = {(i["module_id"], i.get("endpoint")) for i in runtime.modules.snapshot()["instances"]
                 if i.get("state") == "READY"}
        missing += [mid for mid, info in modules.items()
                    if not isinstance(info, dict) or (mid, info.get("endpoint")) not in ready]
    if not missing:
        return True, "Application modules ready"
    # The host path unit consumes this marker, not a mutable deployment plan.
    try:
        descriptor = os.open(path.with_name("reconcile-request.json"),
                             os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
    except OSError:
        pass
    return False, "Application modules not ready: " + ", ".join(sorted(set(missing)))

def run_control_checks() -> dict:
    """CORE management must remain reachable to repair unavailable module services."""
    return {"component": "core", "scope": "control",
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "required": sorted(COMPONENT_HEALTH_CHECKS["core"]),
            "docker": check_docker(), "postgres": check_postgres(),
            "redis": check_redis(), "core_api": (True, "local")}


def _check_passes(value) -> bool:
    # A GPU that only waits for an image model blocks images and video, not the system:
    # installs and updates must not fail or roll back on it (the UI names the missing model).
    return isinstance(value, (tuple, list)) and len(value) == 2 and (
        value[0] is True or tuple(value) == (False, "health_gpu_model_missing"))


def health_status(checks: dict) -> str:
    required = checks.get("required", COMPONENT_HEALTH_CHECKS.get(checks.get("component")))
    if required is not None:
        return "HEALTHY" if all(_check_passes(checks.get(name)) for name in required) else "UNHEALTHY"
    failures = [name for name, value in checks.items() if isinstance(value, (tuple, list)) and len(value) == 2 and value[0] is False]
    return "UNHEALTHY" if failures else "HEALTHY"
