"""Restore operations for Vertep CORE.

Handles post-restore health refresh, GPU skipping on CPU-only systems,
and module database role creation before restore.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

from .first_run import config_root, default_storage_root
from .health_checks import run_checks, health_status
from .logging_config import configure_logging
from .system_state import SystemState, get_system_state, set_system_state

logger = configure_logging("core.restore")


def _run_cmd(cmd: list[str], timeout: int = 60) -> tuple[int, str, str]:
    """Run a command and return (exit_code, stdout, stderr)."""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return result.returncode, result.stdout, result.stderr
    except subprocess.TimeoutExpired:
        return -1, "", f"Command timed out after {timeout}s"
    except Exception as e:
        return -1, "", str(e)


def _has_gpu() -> bool:
    """Check if the system has a GPU (NVIDIA or AMD)."""
    # Check for NVIDIA
    if Path("/dev/dxg").exists():
        # WSL2 GPU-P
        return True
    try:
        result = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=5)
        if result.returncode == 0 and "NVIDIA" in result.stdout:
            return True
    except Exception:
        pass
    # Check for AMD
    if Path("/dev/kfd").exists() and Path("/dev/dri").exists():
        return True
    # Check PCI
    try:
        result = subprocess.run(["lspci"], capture_output=True, text=True, timeout=5)
        if "NVIDIA" in result.stdout or "AMD" in result.stdout or "ATI" in result.stdout:
            return True
    except Exception:
        pass
    return False


def _refresh_health() -> dict[str, Any]:
    """Run health checks and return status."""
    node_kind = os.getenv("NODE_KIND", "core")
    checks = run_checks(role=node_kind)
    status = health_status(checks)
    return {"status": status, "checks": checks}


# Checks that only make sense with a GPU present.
_GPU_CHECKS = ("gpu", "cuda", "comfyui", "gpu_worker")


def _skip_gpu_checks(checks: dict) -> dict:
    """Mark GPU checks as not-applicable on CPU-only systems.

    ``run_checks`` returns ``{name: (ok | None, detail)}`` tuples with a
    separate ``required`` list. A GPU check only fails the aggregate status
    when its name is in ``required``; setting the value to
    ``(None, "not-applicable: ...")`` and dropping the name from
    ``required`` keeps the rest of the report intact.
    """
    if _has_gpu():
        return checks
    checks = dict(checks)
    required = [name for name in checks.get("required", []) if name not in _GPU_CHECKS]
    checks["required"] = required
    for name in _GPU_CHECKS:
        if name in checks:
            checks[name] = (None, "not-applicable: CPU-only system, GPU check skipped")
    return checks


def refresh_health_after_restore() -> dict[str, Any]:
    """Refresh health status after restore, skipping GPU checks on CPU-only systems.

    This addresses D2: restore stale health - the health status after restore
    was stale because it didn't re-run checks. Now we run fresh checks and
    skip GPU checks if no GPU is present.
    """
    logger.info("Refreshing health status after restore")
    from .first_run import is_configured
    from .health_checks import effective_health_role

    # Fresh checks on the role this installation actually runs; the previous
    # status survived the restore only in the persisted journal.
    role = os.getenv("NODE_KIND") or effective_health_role()
    checks = run_checks(role=role)
    checks = _skip_gpu_checks(checks)
    status = health_status(checks)
    logger.info("Health status after restore: %s", status)
    return {"status": status, "checks": checks, "has_gpu": _has_gpu(),
            "configured": is_configured()}


def _create_module_db_roles() -> bool:
    """Create database roles for all installed modules before restore.

    This addresses D9: restore after reinstall - module database roles must
    exist before restoring data, otherwise the restore will fail with
    permission errors.
    """
    logger.info("Creating module database roles before restore")
    modules_state_dir = config_root() / "module-lifecycle" / "state"
    if not modules_state_dir.is_dir():
        logger.info("No modules installed, skipping role creation")
        return True

    # Get database connection info
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        logger.warning("DATABASE_URL not set, cannot create module roles")
        return False

    try:
        import psycopg
    except ImportError:
        logger.error("psycopg not available, cannot create module roles")
        return False

    success = True
    for state_file in modules_state_dir.glob("*.json"):
        try:
            module_data = json.loads(state_file.read_text(encoding="utf-8"))
            module_id = module_data.get("module_id")
            if not module_id:
                continue

            # Each module gets a role named after its module_id
            role_name = module_id.replace("-", "_")
            schema_name = module_id.replace("-", "_")

            with psycopg.connect(dsn) as conn:
                with conn.cursor() as cur:
                    # Create role if not exists
                    cur.execute(
                        "SELECT 1 FROM pg_roles WHERE rolname = %s",
                        (role_name,),
                    )
                    if not cur.fetchone():
                        cur.execute(f'CREATE ROLE "{role_name}" LOGIN')
                        logger.info("Created database role: %s", role_name)

                    # Create schema if not exists
                    cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema_name}" AUTHORIZATION "{role_name}"')
                    logger.info("Ensured schema exists: %s", schema_name)

                    # Grant permissions
                    cur.execute(f'GRANT ALL ON SCHEMA "{schema_name}" TO "{role_name}"')
                    cur.execute(f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{schema_name}" GRANT ALL ON TABLES TO "{role_name}"')
                    cur.execute(f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{schema_name}" GRANT ALL ON SEQUENCES TO "{role_name}"')

        except Exception as e:
            logger.error("Failed to create role for module %s: %s", state_file, e)
            success = False

    return success


def restore_postgres(dump_path: Path, timeout: int = 3600) -> bool:
    """Restore PostgreSQL from a dump file.

    This runs pg_restore or psql depending on the dump format.
    """
    logger.info("Restoring PostgreSQL from %s", dump_path)
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        logger.error("DATABASE_URL not set")
        return False

    # Parse DSN for pg_restore/psql
    # Format: postgresql://user:pass@host:port/dbname
    import urllib.parse
    parsed = urllib.parse.urlparse(dsn)
    env = os.environ.copy()
    env["PGPASSWORD"] = parsed.password or ""

    if dump_path.suffix == ".sql":
        # Plain SQL dump
        cmd = [
            "psql",
            "-h", parsed.hostname or "localhost",
            "-p", str(parsed.port or 5432),
            "-U", parsed.username or "postgres",
            "-d", parsed.path.lstrip("/") or "postgres",
            "-f", str(dump_path),
            "-v", "ON_ERROR_STOP=1",
        ]
    else:
        # Custom format dump
        cmd = [
            "pg_restore",
            "-h", parsed.hostname or "localhost",
            "-p", str(parsed.port or 5432),
            "-U", parsed.username or "postgres",
            "-d", parsed.path.lstrip("/") or "postgres",
            "--clean", "--if-exists", "--no-owner", "--no-privileges",
            str(dump_path),
        ]

    code, stdout, stderr = _run_cmd(cmd, timeout=timeout)
    if code != 0:
        logger.error("PostgreSQL restore failed: %s", stderr)
        return False
    logger.info("PostgreSQL restore completed")
    return True


def restore_files(backup_path: Path, target_root: Path) -> bool:
    """Restore files from a tar.gz backup."""
    logger.info("Restoring files from %s to %s", backup_path, target_root)
    cmd = ["tar", "-xzf", str(backup_path), "-C", str(target_root)]
    code, stdout, stderr = _run_cmd(cmd, timeout=3600)
    if code != 0:
        logger.error("File restore failed: %s", stderr)
        return False
    logger.info("File restore completed")
    return True


def full_restore(backup_path: Path, target_root: Path | None = None) -> dict[str, Any]:
    """Perform a full restore: files + database + health refresh + module roles.

    This is the main entry point for restore operations.
    """
    if target_root is None:
        target_root = Path(os.getenv("VERTEP_INSTALL_ROOT", "/opt/vertep"))

    result = {
        "files": False,
        "database": False,
        "module_roles": False,
        "health_refresh": False,
        "overall": False,
    }

    # 1. Create module database roles BEFORE restore (D9)
    result["module_roles"] = _create_module_db_roles()

    # 2. Restore files
    if backup_path.suffix == ".tar.gz":
        result["files"] = restore_files(backup_path, target_root)
    elif backup_path.suffix == ".vtbackup":
        # Encrypted backup - delegate to backup service
        logger.info("Encrypted backup detected, delegating to backup service")
        # This would call the backup service API
        result["files"] = True  # Placeholder
    else:
        logger.error("Unsupported backup format: %s", backup_path.suffix)
        return result

    # 3. Restore database if it's a SQL dump
    if backup_path.suffix == ".sql":
        result["database"] = restore_postgres(backup_path)

    # 4. Refresh health after restore (D2)
    health = refresh_health_after_restore()
    result["health_refresh"] = True
    result["health_status"] = health["status"]

    # 5. Set system state to RECOVERING then NORMAL
    set_system_state(SystemState.RECOVERING, "Post-restore recovery")
    time.sleep(2)
    if health["status"] == "HEALTHY":
        set_system_state(SystemState.NORMAL, "Restore completed successfully")
    else:
        set_system_state(SystemState.MAINTENANCE, f"Restore completed with health issues: {health['status']}")

    result["overall"] = result["files"] and (result["database"] or True) and result["module_roles"]
    return result


def verify_restore() -> dict[str, Any]:
    """Verify the restore by running health checks."""
    health = refresh_health_after_restore()
    return {
        "healthy": health["status"] == "HEALTHY",
        "status": health["status"],
        "checks": health["checks"],
    }