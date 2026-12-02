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


def check_role() -> str:
    root = Path(os.getenv("VERTEP_ROOT", Path(__file__).resolve().parent.parent))
    try:
        plan = json.loads((root / "config" / "deployment-plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        plan = {}
    if isinstance(plan, dict) and plan.get("schema") == 2:
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from core.deployment_plan import plan_scope
            return "core" if plan.get("setup_pending") else plan_scope(plan)[0] or "unknown"
        except (ImportError, TypeError, ValueError):
            return "unknown"
    try:
        return Path(os.getenv("NODE_ROLE_FILE", "/etc/vertep/node.conf")).read_text(encoding="utf-8").split("ROLE=", 1)[1].splitlines()[0].strip()
    except (OSError, IndexError, ValueError):
        return plan.get("role") or "unknown" if isinstance(plan, dict) else "unknown"


def check_containers(role: str) -> dict:
    root = Path(os.getenv("VERTEP_ROOT", Path(__file__).resolve().parent.parent))
    compose = compose_command(root)
    required = {"core": ["core", "postgres", "redis"],
                "gpu": ["worker"],
                "text": ["worker", "ollama"],
                "voice": ["worker", "tts"],
                "publisher": ["worker", "publisher-worker"],
                "backup": ["worker", "backup-service"],
                "monitoring": ["worker", "monitoring"]}.get(role, ["worker"])
    running = set(run([*compose, "ps", "--services", "--filter", "status=running"]).splitlines())
    return {svc: (svc in running) for svc in required}


def check_gpu() -> dict:
    if os.getenv("GPU_VENDOR") == "amd":
        return {"rocminfo": not run(["rocminfo"]).startswith("ERROR")}
    return {"nvidia_smi": not run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"]).startswith("ERROR")}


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


def restart_containers(role: str) -> str:
    root = Path(os.getenv("VERTEP_ROOT", Path(__file__).resolve().parent.parent))
    compose = compose_command(root)
    services = {"core": ["core", "postgres", "redis"],
                "gpu": ["worker"],
                "text": ["worker", "ollama"],
                "voice": ["worker", "tts"],
                "publisher": ["worker", "publisher-worker"],
                "backup": ["worker", "backup-service"],
                "monitoring": ["worker", "monitoring"]}.get(role, ["worker"])
    output = run([*compose, "restart", *services], timeout=120)
    return output


def run_checks(role: str | None = None) -> dict:
    role = role or os.getenv("NODE_ROLE", "core")
    checks = {"role": role, "checked_at": datetime.now(timezone.utc).isoformat()}
    checks["docker"] = check_docker()
    if role == "core":
        checks["postgres"] = check_postgres()
        checks["redis"] = check_redis()
        checks["core_api"] = (True, "local")
        checks["ollama"] = check_ollama()
        checks["monitoring"] = check_monitoring()
    elif role == "gpu":
        checks["gpu"] = check_gpu()
        checks["cuda"] = check_cuda()
        checks["comfyui"] = check_comfyui()
    elif role == "text":
        checks["ollama"] = check_ollama()
    elif role == "voice":
        checks["tts"] = check_tts()
    elif role == "publisher":
        checks["publisher"] = check_publisher()
    elif role == "backup":
        checks["backup"] = check_backup()
    elif role == "monitoring":
        checks["monitoring"] = check_monitoring()
    core_url = os.getenv("CORE_ADDRESS", "")
    if core_url:
        checks["core_api"] = check_core_api(core_url)
    return checks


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
    payload = json.dumps({"role": checks.get("role"), "checks": {key: value for key, value in checks.items() if isinstance(value, tuple)},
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
    role = check_role()
    root = Path(os.getenv("VERTEP_ROOT", Path(__file__).resolve().parent.parent))
    core_url = (os.getenv("CORE_ADDRESS") or os.getenv("VERTEP_CORE_URL")
                or (os.getenv("CORE_URL") if role == "worker" else None) or "http://localhost:8080")
    checks = {"role": role, "checked_at": now()}
    checks.update(check_containers(role))
    if role == "gpu":
        checks.update(check_gpu())
    if role != "core":
        checks.update(check_core_api(core_url))
    checks.update(check_update_agent())
    checks.update(check_agent_slot(root))
    # A failed update is reported, not healed: restarting cannot fix it and would undo a rollback.
    report_only = {"update_agent"}
    if role == "worker":
        # A network outage cannot be repaired by restarting a healthy Worker.
        report_only.add("core_api")
    failed = [name for name, ok in checks.items() if ok is False and name not in report_only]
    if update_in_progress():
        print(f"{now()} WATCHDOG: update in progress, no restart", file=sys.stderr)
        failed = []
    if failed:
        print(f"{now()} WATCHDOG: restarting {', '.join(failed)}", file=sys.stderr)
        restart_output = restart_containers(role)
        checks["restart_output"] = restart_output
        print(f"{now()} WATCHDOG: restart result: {restart_output}", file=sys.stderr)
    checks["restarted"] = bool(failed)
    state = {"last_check": now(), "checks": checks, "restarted": bool(failed)}
    state_path = root / "config" / "watchdog-state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if role != "core":
        report_result = report_to_core(checks)
        print(f"{now()} WATCHDOG: {report_result}", file=sys.stderr)


if __name__ == "__main__":
    main()
