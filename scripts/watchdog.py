#!/usr/bin/env python3
"""Host-level watchdog for Vertep nodes."""

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def run(cmd: list[str], **kwargs) -> str:
    try:
        result = subprocess.run(cmd, check=True, capture_output=True, text=True, **kwargs)
        return result.stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError) as error:
        return f"ERROR: {error}"


def compose_command(root: Path) -> list[str]:
    """Same selection as scripts/vertep: the active release owns the compose files."""
    release = root / "current" if (root / "current").is_symlink() else root
    compose = ["docker", "compose", "--env-file", str(root / ".env"), "-f", str(release / "docker-compose.yml")]
    try:
        environment = (root / ".env").read_text(encoding="utf-8")
    except OSError:
        environment = ""
    if "GPU_VENDOR=amd" in environment and (release / "docker-compose.amd.yml").is_file():
        compose.extend(["-f", str(release / "docker-compose.amd.yml")])
    if "GPU_VENDOR=nvidia" in environment and (release / "docker-compose.nvidia.yml").is_file():
        compose.extend(["-f", str(release / "docker-compose.nvidia.yml")])
    return compose


def _applied_plan(root: Path) -> dict:
    try:
        plan = json.loads((root / "config" / "deployment-plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return plan if isinstance(plan, dict) and plan.get("schema") == 2 else {}


def check_node_kind() -> str:
    root = Path(os.getenv("VERTEP_ROOT", Path(__file__).resolve().parent.parent))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from core.deployment_plan import deployed_node_kind
    return deployed_node_kind(root / "config", include_pending=True) or "unknown"


def _services(root: Path, plan: dict) -> list[str]:
    try:
        lines = (root / ".env").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    vendor = next((line[11:] for line in reversed(lines) if line.startswith("GPU_VENDOR=")),
                  os.getenv("GPU_VENDOR", "none"))
    from core.deployment_plan import RETIRED_SERVICES
    return [service for service in plan.get("services", ())
            if isinstance(service, str) and service != "migrate" and service not in RETIRED_SERVICES
            and not (service == "comfyui" and vendor == "none")]


def check_containers(root: Path, required: list[str]) -> dict:
    compose = compose_command(root)
    running = set(run([*compose, "ps", "--services", "--filter", "status=running"]).splitlines())
    return {service: (service in running) for service in required}


def check_gpu() -> dict:
    if os.getenv("GPU_VENDOR") == "amd":
        return {"rocminfo": not run(["rocminfo"]).startswith("ERROR")}
    return {"nvidia_smi": not run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"]).startswith("ERROR")}


# Services of docker-compose.nvidia.yml.
GPU_SERVICES = ("worker", "comfyui", "ollama", "stt", "musetalk", "lora-trainer")
GPU_ACCESS_PROBE = "for d in /dev/dxg /dev/nvidiactl; do [ ! -c $d ] || (: <$d) 2>/dev/null || exit 42; done"


def lost_gpu_access(root: Path, services: list[str]) -> list[str]:
    """Running services that still have the GPU device but may no longer open it.

    systemd drops the device permission Docker gave a container when it reloads or re-executes
    (unattended upgrades of the host); only a restart of the container returns it.
    """
    lost = []
    for service in services:
        try:
            result = subprocess.run([*compose_command(root), "exec", "-T", service, "sh", "-c", GPU_ACCESS_PROBE],
                                    capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode == 42:
            lost.append(service)
    return lost


def check_core_api(core_url: str) -> dict:
    url = core_url.rstrip("/") + "/api/health"
    result = run(["curl", "-kfsS", "--connect-timeout", "5", url])
    return {"core_api": not result.startswith("ERROR")}


def check_update_agent() -> dict:
    # This script runs on the host; CORE and its dependencies live in Docker.
    root = Path(os.getenv("VERTEP_ROOT", Path(__file__).resolve().parent.parent))
    state_dir = Path(os.getenv("UPDATE_STATE_DIR", str(root / "config" / "update")))
    status_file = state_dir / "status.json"
    if not status_file.exists():
        return {"update_agent": False}
    try:
        status = json.loads(status_file.read_text(encoding="utf-8"))
        return {"update_agent": status.get("state") not in {"FAILED", "ROLLED_BACK"}}
    except (OSError, ValueError):
        return {"update_agent": False}


def check_agent_slot(root: Path) -> dict:
    """#514: keep a ready Update Agent slot active; local only, CORE is not needed."""
    script = root / "scripts" / "agent-slots.py"
    if not script.is_file():
        return {}
    import subprocess
    result = subprocess.run([sys.executable, str(script), "check", "--root", str(root)],
                            capture_output=True, text=True, timeout=180)
    try:
        report = json.loads(result.stdout or "{}")
    except ValueError:
        report = {}
    if report.get("reverted_from"):
        print(f"{now()} WATCHDOG: update agent slot {report['reverted_from']} failed; "
              f"returned to slot {report.get('active')}", file=sys.stderr)
    return {"agent_slot": bool(report.get("ok"))}


def update_in_progress() -> bool:
    root = Path(os.getenv("VERTEP_ROOT", Path(__file__).resolve().parent.parent))
    state_dir = Path(os.getenv("UPDATE_STATE_DIR", str(root / "config" / "update")))
    try:
        status = json.loads((state_dir / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return status.get("state") in {"PENDING", "RUNNING"}


def restart_containers(root: Path, services: list[str]) -> str:
    return run([*compose_command(root), "restart", *services], timeout=120)


def health_status(checks: dict) -> str:
    failures = [name for name, value in checks.items() if isinstance(value, tuple) and value[0] is False]
    return "UNHEALTHY" if failures else "HEALTHY"


def check_docker() -> tuple[bool, str]:
    try:
        subprocess.run(["docker", "info"], check=True, capture_output=True, timeout=10)
        return True, "ok"
    except Exception as error:
        return False, str(error)[:200]


def check_postgres(database_url: str | None = None) -> tuple[bool, str]:
    url = database_url or os.getenv("DATABASE_URL", "")
    if not url:
        return True, "skipped"
    try:
        import psycopg
        with psycopg.connect(url, connect_timeout=5) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
        return True, "ok"
    except Exception as error:
        return False, str(error)[:200]


def check_redis(redis_url: str | None = None) -> tuple[bool, str]:
    url = redis_url or os.getenv("REDIS_URL", "")
    if not url:
        return True, "skipped"
    try:
        import redis
        client = redis.Redis.from_url(url, socket_timeout=5)
        client.ping()
        return True, "ok"
    except Exception as error:
        return False, str(error)[:200]


def report_to_core(checks: dict) -> str:
    core_url = os.getenv("CORE_ADDRESS", "")
    if not core_url:
        return "skipped: no CORE_ADDRESS"
    url = core_url.rstrip("/") + "/api/watchdog/report"
    payload = json.dumps({"system_components": checks.get("system_components", []),
                          "checks": {key: value for key, value in checks.items() if isinstance(value, tuple)},
                          "restarted": checks.get("restarted", False), "timestamp": now()})
    try:
        import urllib.request
        request = urllib.request.Request(url, data=payload.encode("utf-8"),
                                        headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=10) as response:
            return f"reported: HTTP {response.status}"
    except Exception as error:
        return f"report failed: {error}"


def main() -> None:
    node_kind = check_node_kind()
    root = Path(os.getenv("VERTEP_ROOT", Path(__file__).resolve().parent.parent))
    plan = _applied_plan(root)
    required = _services(root, plan)
    core_url = (os.getenv("CORE_ADDRESS") or os.getenv("VERTEP_CORE_URL")
                or (os.getenv("CORE_URL") if node_kind == "worker" else None) or "http://localhost:8080")
    checks = {"system_components": plan.get("system_components", []),
              "selected_modules": plan.get("selected_modules", []), "checked_at": now()}
    checks.update(check_containers(root, required))
    if "comfyui" in required:
        checks.update(check_gpu())
    if node_kind == "worker":
        checks.update(check_core_api(core_url))
    checks.update(check_update_agent())
    checks.update(check_agent_slot(root))
    # A failed update is reported, not healed: restarting cannot fix it and would undo a rollback.
    # The GPU check runs on the host: restarting containers cannot repair a host driver either.
    report_only = {"update_agent", "nvidia_smi", "rocminfo"}
    if node_kind == "worker":
        # A network outage cannot be repaired by restarting a healthy Worker.
        report_only.add("core_api")
    failed = [name for name, ok in checks.items() if ok is False and name not in report_only]
    if update_in_progress():
        print(f"{now()} WATCHDOG: update in progress, no restart", file=sys.stderr)
        failed = []
    if failed and required:
        print(f"{now()} WATCHDOG: restarting {', '.join(failed)}", file=sys.stderr)
        restart_output = restart_containers(root, required)
        checks["restart_output"] = restart_output
        print(f"{now()} WATCHDOG: restart result: {restart_output}", file=sys.stderr)
    checks["restarted"] = bool(failed and required)
    if checks.get("nvidia_smi") and not checks["restarted"] and not update_in_progress():
        lost = lost_gpu_access(root, [name for name in required if name in GPU_SERVICES and checks.get(name)])
        if lost:
            print(f"{now()} WATCHDOG: GPU access lost, restarting {', '.join(lost)}", file=sys.stderr)
            checks["restart_output"] = restart_containers(root, lost)
            checks["restarted"] = True
    # CORE-only recreation does not change the Worker inventory.
    if node_kind == "core" and not update_in_progress():
        from core.update_lease import local_update_lock
        try:
            with local_update_lock(root / "config/update"):
                executor = root / "scripts/apply-deployment.py"
                if (root / "config/application-modules/state.json").is_file():
                    snapshot = subprocess.run([sys.executable, str(executor), "--root", str(root),
                                               "--snapshot-modules"], capture_output=True, text=True,
                                              timeout=30, check=True).stdout
                    result = subprocess.run([sys.executable, str(executor), "--root", str(root),
                                             "--reconcile-modules"], input=snapshot,
                                            capture_output=True, text=True, timeout=300)
                    checks["application_modules"] = result.returncode == 0
                    if result.returncode:
                        print(f"{now()} WATCHDOG: application module networks/health need retry", file=sys.stderr)
        except BlockingIOError:
            pass
        except (OSError, subprocess.SubprocessError):
            checks["application_modules"] = False
    state = {"last_check": now(), "checks": checks, "restarted": checks["restarted"]}
    state_path = root / "config" / "watchdog-state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if node_kind == "worker":
        report_result = report_to_core(checks)
        print(f"{now()} WATCHDOG: {report_result}", file=sys.stderr)


if __name__ == "__main__":
    main()
