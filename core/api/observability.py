from pydantic import BaseModel
import httpx
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import APIRouter, Body, HTTPException, Request
from starlette.responses import Response
from ..models import JobStatus, StageStatus, WorkerLogBatch, utc_now
from ..health_checks import run_checks as _run_health_checks, health_status as _health_status
from ..logging_config import read_logs, secret_redact
from ..maintenance import cleanup_jobs, cleanup_temporary_files
from ..security import _valid_worker_request
from ..state import store, task_queue, logger, result_locks
from ..first_run import config_root, default_update_state_dir
from ..alert_store import get_alert_store
from ..system_state import get_system_state
from ..update_manager import update_status
from ..runtime_identity import CORE_RUNTIME_INSTANCE_ID
from .job_helpers import _job_is_due
from .workers import workers

router = APIRouter()


@router.get("/api/monitoring/grafana-link")
def grafana_link() -> dict[str, str | None]:
    """Return only the operator-configured Grafana HTTPS address; never probe it."""
    url = os.getenv("GRAFANA_PUBLIC_URL", "").strip()
    if not url or any(ord(char) < 33 or ord(char) == 127 for char in url) or any(
        char in url for char in "\\?#"
    ):
        return {"url": None}
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.port == 0):
            return {"url": None}
    except ValueError:
        return {"url": None}
    return {"url": url}


@router.get("/api/health")
def health() -> dict:
    checks = _run_health_checks(None)
    from ..system_state import get_system_state
    try:
        system_state = get_system_state().get("state")
    except Exception:  # noqa: BLE001 - liveness must answer even if the state is unreadable
        system_state = None
    # #442: components may be healthy while the system is in EMERGENCY after a failed restore.
    return {"status": _health_status(checks), "service": "core", "system_state": system_state,
            "runtime_instance_id": CORE_RUNTIME_INSTANCE_ID,
            "jobs": len(store.jobs), "checks": checks}


@router.get("/api/health/control")
def health_control():
    """Readiness of the management API, independent of active generation modules.

    This endpoint admits setup and administrative recovery, never Worker tasks.
    The full module-aware readiness contract remains /api/health/ready.
    """
    from ..health_checks import run_control_checks
    checks = run_control_checks()
    status = _health_status(checks)
    payload = {"status": status, "service": "core", "scope": "control",
               "runtime_instance_id": CORE_RUNTIME_INSTANCE_ID, "checks": checks}
    return Response(json.dumps(payload, ensure_ascii=False), media_type="application/json",
                    status_code=200 if status == "HEALTHY" else 503)


@router.get("/api/health/ready")
def health_ready():
    """Readiness gate for container/probe health checks.

    Unlike ``/api/health`` (a liveness/info endpoint that always answers 200),
    this probe returns HTTP 503 whenever the aggregated status is UNHEALTHY so
    that a successful ``curl`` on the health gate never implies a healthy node.
    """
    checks = _run_health_checks(None)
    from ..health_checks import check_application_modules
    application_check = check_application_modules()
    if application_check is not None:
        checks["application_modules"] = application_check
        checks["required"] = sorted(set(checks.get("required", ())) | {"application_modules"})
    status = _health_status(checks)
    payload = {"status": status, "service": "core",
               "runtime_instance_id": CORE_RUNTIME_INSTANCE_ID,
               "jobs": len(store.jobs), "checks": checks}
    response = Response(json.dumps(payload, ensure_ascii=False), media_type="application/json")
    if status != "HEALTHY":
        response.status_code = 503
    return response



@router.post("/api/watchdog/report")
async def watchdog_report(request: Request):
    if not _valid_worker_request(request.headers.get("x-vertep-node-name", ""), request):
        raise HTTPException(401, "Invalid worker token")
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    report = {"received_at": utc_now(), "payload": payload}
    report_path = default_update_state_dir() / "watchdog-reports.jsonl"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(report, ensure_ascii=False) + "\n")
    return {"accepted": True}



def _monitoring_history(route: str, params=None):
    from ..module.gateway import call_module
    try:
        answer = call_module("monitoring", "GET", route, params)
    except (httpx.HTTPError, ValueError):
        return None
    if answer and answer[0] == 200 and isinstance(answer[1], list):
        return [row for row in answer[1] if isinstance(row, dict)]
    return None


@router.get("/api/health/history")
def health_history(limit: int = 100, changes: int = 0):
    """Unhealthy events of the current and previous UTC day.

    With ``changes`` repeated polling of one failure is folded into one incident,
    represented by its first original event; the journal itself is not rewritten.
    """
    from ..health_history import incidents, read_lines

    def public(entry: dict) -> dict:
        output = {key: value for key, value in entry.items() if key != "role"}
        if isinstance(output.get("checks"), dict):
            output["checks"] = {key: value for key, value in output["checks"].items()
                                if key not in {"role", "selected_roles"}}
        return output

    try:
        rows = _monitoring_history("/health/core/history", {"limit": 1000})
        if rows is None:
            lines = read_lines(default_update_state_dir())
        else:
            lines = [json.dumps({"timestamp": row["checked_at"], "component": "core",
                                 "status": row["message"], "checks": row["details"]["checks"]})
                     for row in reversed(rows) if row.get("status") != "healthy"
                     and "checked_at" in row and "message" in row
                     and isinstance(row.get("details"), dict) and isinstance(row["details"].get("checks"), dict)]
        if changes > 0:
            return {"history": [public(entry) for entry in incidents(lines, min(changes, 100))]}
        lines = lines[-max(1, min(limit, 1000)):]
        history = []
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                history.append(public(entry))
        return {"history": history}
    except (OSError, ValueError):
        return {"history": []}



def _subject_alt_names(cert) -> dict:
    """Report the certificate SAN entries so the operator sees the real scope.

    ``security/check`` must not present a certificate without SANs as fully
    covered: modern TLS clients ignore CN entirely, so a certificate that only
    carries a Common Name will fail hostname verification in practice.
    """
    from cryptography import x509

    names: list[str] = []
    try:
        extension = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        names = [str(name.value) for name in extension.value]
    except x509.ExtensionNotFound:
        names = []
    except Exception:
        names = []
    return {"subject_alt_names": names, "san_count": len(names)}


@router.get("/api/security/check")
def security_check():
    weak = _env_weak_values()
    seals = _secret_store_status()
    certificates = _certificate_statuses()
    integrations = _integration_summary()
    effective_config = _effective_config_summary()

    remediation = [f"Задайте для {name} надійне унікальне випадкове значення" for name in weak]
    if seals.get("sealed") is False:
        remediation.append("Повторно запечатайте ключ даних сховища секретів за допомогою SECRET_STORE_PASSPHRASE")
    if seals.get("status") == "unusable":
        remediation.append(
            "Запечатаний ключ даних сховища секретів не відкривається налаштованою "
            f"парольною фразою ({seals.get('detail')}); відновіть відповідну SECRET_STORE_PASSPHRASE")
    for label, info in certificates.items():
        if info.get("status") in ("expiring", "expired"):
            state = "термін дії спливає" if info["status"] == "expiring" else "термін дії минув"
            remediation.append(f"{_CERT_NAMES.get(label, label)}: {state} ({info.get('expires_at')}); оновіть його")
        elif info.get("status") == "missing":
            remediation.append(f"{_CERT_NAMES.get(label, label)}: відсутній; встановіть його")
        elif info.get("status") == "unreadable":
            remediation.append(f"{_CERT_NAMES.get(label, label)}: є, але не читається; відновіть або замініть")
        elif label != "server_key" and info.get("san_count") == 0:
            remediation.append(
                f"{_CERT_NAMES.get(label, label)}: немає subjectAltName; перевипустіть його із записами SAN, "
                "щоб перевірка імені хоста проходила")

    # Fail-closed: a missing or unreadable certificate is never reported as ok.
    # Previously a missing cert was folded into the "ok" bucket alongside a
    # healthy one, so a deployment without TLS could still pass the gate.
    certs_ok = all(info.get("status") == "ok" for info in certificates.values())
    ok = (not weak) and seals.get("status") == "ok" and certs_ok
    return {
        "ok": ok,
        "weak_or_missing": list(weak),
        "recommendation": (" ; ".join(remediation) or "Облікові дані середовища та сертифікати відповідають політиці"),
        "checks": {
            "secrets_store": seals,
            "certificates": certificates,
            "integrations": integrations,
            "effective_config": effective_config,
        },
    }


_CERT_NAMES = {"server_certificate": "Сертифікат сервера", "server_key": "Ключ сервера",
               "node_ca": "CA вузлів"}


def _effective_secret_store_passphrase() -> str:
    from ..first_run import read_secret_store_passphrase
    try:
        return read_secret_store_passphrase()
    except RuntimeError:
        return ""


def _effective_postgres_password() -> str:
    value = os.getenv("POSTGRES_PASSWORD", "")
    if value:
        return value
    password_file = os.getenv("POSTGRES_PASSWORD_FILE", "")
    if password_file:
        try:
            return Path(password_file).read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    return ""


def _env_weak_values() -> dict[str, str]:
    from ..security import (
        SECRET_MIN_LENGTH,
        admin_credentials_status,
        has_weak_value_marker,
        password_policy_violations,
    )

    weak: dict[str, str] = {}

    # #553 AC9: enforce the single password policy for ADMIN_PASSWORD and accept
    # administrators configured via First Run / user store when no env fallback is set.
    admin_password = os.getenv("ADMIN_PASSWORD", "")
    if admin_password:
        if password_policy_violations(admin_password):
            weak["ADMIN_PASSWORD"] = ""
    elif admin_credentials_status().get("state") != "configured":
        weak["ADMIN_PASSWORD"] = ""

    secret_fields = (
        ("NODE_API_TOKEN", os.getenv("NODE_API_TOKEN", "")),
        ("POSTGRES_PASSWORD", _effective_postgres_password()),
        ("SECRET_STORE_PASSPHRASE", _effective_secret_store_passphrase()),
        ("SESSION_SECRET", os.getenv("SESSION_SECRET", "")),
    )
    for name, value in secret_fields:
        if not value or len(value) < SECRET_MIN_LENGTH or has_weak_value_marker(value):
            weak[name] = ""
    return weak


def _secret_store_status() -> dict:
    from ..first_run import inspect_data_key
    state = inspect_data_key()
    sealed = state.get("sealed")
    passphrase_configured = bool(_effective_secret_store_passphrase())
    sealing_required = os.getenv("REQUIRE_SECRET_KEY_SEALING", "false").lower() == "true"
    if sealed is True and state.get("unsealable") is False:
        # Fail-closed: a sealed key the Core cannot open breaks every secret.
        status = "unusable"
    elif sealed is False and (passphrase_configured or sealing_required):
        status = "warning"
    else:
        status = "ok"
    return {"status": status, "sealed": sealed, "detail": state.get("detail"),
            "unsealable": state.get("unsealable"),
            "passphrase_configured": passphrase_configured, "sealing_required": sealing_required}


def _certificate_statuses() -> dict:
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    certificates: dict = {}
    for label, env_name, default in (("server_certificate", "CORE_CERTIFICATE_PATH", "/data/tls/vertep.crt"),
                                     ("server_key", "CORE_KEY_PATH", "/data/tls/vertep.key"),
                                     ("node_ca", "NODE_CA_CERT_PATH", "/data/tls/node-ca.crt")):
        path = Path(os.getenv(env_name, default))
        info = {"present": path.exists()}
        if not path.exists():
            info["status"] = "missing"
            certificates[label] = info
            continue
        try:
            raw = path.read_bytes()
            info["sha256"] = hashlib.sha256(raw).hexdigest()
            info["size_bytes"] = len(raw)
            if label.endswith("_key"):
                info["status"] = "ok"
                try:
                    serialization.load_pem_private_key(raw, password=None)
                except Exception:
                    info["status"] = "unreadable"
            else:
                cert = x509.load_pem_x509_certificate(raw)
                not_after = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after
                days = (not_after - now).days
                info.update({
                    "status": "ok" if days > 7 else ("expiring" if days > 0 else "expired"),
                    "expires_at": not_after.isoformat(),
                    "days_remaining": days,
                    "subject": cert.subject.rfc4514_string(),
                    "issuer": cert.issuer.rfc4514_string(),
                    "issued_at": (getattr(cert, "not_valid_before_utc", None) or cert.not_valid_before).isoformat(),
                    "serial_number": format(cert.serial_number, "X"),
                })
                info.update(_subject_alt_names(cert))
        except Exception:
            info["status"] = "unreadable"
        certificates[label] = info
    return certificates


def _integration_summary() -> list[dict]:
    items = []
    if os.getenv("PUBLISHER_MOCK", "").lower() == "true":
        items.append({"name": "publisher", "status": "mock"})
    if os.getenv("VERTEP_LLM_PROVIDER") == "openai":
        items.append({"name": "llm", "status": "external"})
    # Per-platform publisher credential readiness
    try:
        from adapters.publisher import PUBLISHERS
        for channel, pub in PUBLISHERS.items():
            items.append({
                "name": f"publisher:{channel}",
                "status": "ready" if pub.ready() else ("configured" if pub.configured() else "not_configured"),
                "missing_scopes": pub.missing_scopes(),
            })
    except Exception:
        pass
    return items


def _effective_config_summary() -> dict:
    """Report effective configuration values (key/cert paths, integrations)."""
    from ..first_run import config_root
    from ..security import admin_credentials_status
    config_path = config_root()
    admin = admin_credentials_status()
    return {
        "config_root": str(config_path),
        # The effective administrator account, not only the ADMIN_PASSWORD env fallback (#457).
        "admin_password_set": admin["state"] == "configured",
        "admin_credentials": admin,
        "node_api_token_set": bool(os.getenv("NODE_API_TOKEN")),
        "postgres_password_set": bool(_effective_postgres_password()),
        "secret_store_passphrase_set": bool(_effective_secret_store_passphrase()),
        "session_secret_set": bool(os.getenv("SESSION_SECRET")),
        "llm_provider": os.getenv("VERTEP_LLM_PROVIDER", ""),
        "tts_provider": os.getenv("TTS_PROVIDER", ""),
        "publisher_mock": os.getenv("PUBLISHER_MOCK", "false").lower() == "true",
    }



@router.get("/api/logs")
def logs(request: Request, limit: int = 200, level: str | None = None, job_id: str | None = None,
         node_name: str | None = None, before: str | None = None, category: str | None = None,
         operation_id: str | None = None, include_alerts: bool = False):
    _, role = request.state.vertep_identity
    if not include_alerts and role != "admin":
        raise HTTPException(403, "Administrator role required")
    extra_records = ()
    if include_alerts:
        _reconcile_alerts()
        extra_records = (_alert_log_record(alert) for alert in get_alert_store().list())
    return read_logs(limit, level, job_id, node_name, before, category, operation_id,
                     extra_records=extra_records, include_file_records=role == "admin")


def _alert_log_record(alert: dict) -> dict:
    level = str(alert.get("severity", "")).upper()
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        level = "WARNING"
    return {
        "timestamp": alert.get("created_at") or alert.get("updated_at") or "",
        "level": level,
        "logger": alert.get("source") or "alerts",
        "category": "ALERT",
        "message": alert.get("message") or "",
        "alert_id": alert["id"],
        "alert_type": alert["type"],
        "alert_state": alert["state"],
        **{key: alert[key] for key in ("job_id", "node_name", "task_id", "operation_id") if alert.get(key)},
    }



@router.post("/api/logs/ingest")
def ingest_logs(batch: WorkerLogBatch, request: Request):
    if not _valid_worker_request(batch.node_name, request):
        raise HTTPException(401, "Token is not valid for this worker")
    for entry in batch.entries:
        level = str(entry.get("level", "INFO")).upper()
        # Redact secrets the moment untrusted worker text crosses the boundary;
        # JsonFormatter additionally scrubs on serialisation.
        logger.log(getattr(__import__("logging"), level, 20), secret_redact(str(entry.get("message", ""))),
                   extra={"node_name": batch.node_name, "job_id": entry.get("job_id")})
    return {"accepted": len(batch.entries)}



@router.get("/api/metrics")
def metrics():
    statuses = {status.value: sum(job.status == status for job in store.jobs.values()) for status in JobStatus}
    scene_statuses = {status.value: sum(scene.status == status for job in store.jobs.values() for scene in job.scenes)
                      for status in StageStatus}
    module_executions = {name: worker.get("module_inventory", []) for name, worker in store.workers.items()}
    return {"module_overview": module_executions, "jobs_total": len(store.jobs), "jobs_by_status": statuses, "queue_ready": task_queue.depth(),
            "queue_inflight": task_queue.inflight_depth(),
            "queue_dead_letter": len(task_queue.dead_letters()),
            "jobs_scheduled": sum(job.status == JobStatus.NEW and not _job_is_due(job) for job in store.jobs.values()),
            "scenes_by_status": scene_statuses,
            "workers_expected": len(store.workers),
            "workers_online": sum(worker.get("status") != "OFFLINE" for worker in store.workers.values())}



@router.get("/metrics", response_class=Response)
def prometheus_metrics():
    values = metrics()
    lines = [f"vertep_jobs_total {values['jobs_total']}", f"vertep_queue_ready {values['queue_ready']}",
             f"vertep_queue_inflight {values['queue_inflight']}",
             f"vertep_queue_dead_letter {values['queue_dead_letter']}",
             f"vertep_jobs_scheduled {values['jobs_scheduled']}",
             f"vertep_workers_online {values['workers_online']}",
             f"vertep_workers_expected {values['workers_expected']}"]
    lines.extend(f'vertep_jobs_status{{status="{status}"}} {count}' for status, count in values["jobs_by_status"].items())
    lines.extend(f'vertep_scenes_status{{status="{status}"}} {count}' for status, count in values["scenes_by_status"].items())
    # Worker nodes are outbound-only (Issue #80): they publish no scrape endpoint,
    # so CORE re-exports each registered worker's availability for Prometheus.
    for name, worker in store.workers.items():
        up = 0 if worker.get("status") == "OFFLINE" else 1
        node = _prometheus_label(name)
        lines.append(f'vertep_worker_up{{node="{node}"}} {up}')
        for module in worker.get("module_inventory", []):
            label = _prometheus_label(module.get("name", ""))
            for metric in ("executions", "successes", "failures", "latency_seconds"):
                value = float(module.get("metrics", {}).get(metric, 0))
                lines.append(f'vertep_module_{metric}{{node="{node}",module="{label}"}} {value}')
    return Response("\n".join(lines) + "\n", media_type="text/plain")


def _prometheus_label(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")



@router.get("/api/alerts")
def alerts(limit: int = 200, state: str | None = None):
    _reconcile_alerts()
    limit = min(max(limit, 1), 1000)
    current = get_alert_store().list(limit=limit, state=state)
    if state not in {None, "resolved"}:
        return current
    archived = _monitoring_history("/alerts") or []
    records = {row["id"]: row for item in archived
               if isinstance(item.get("labels"), dict) and isinstance(row := item["labels"].get("record"), dict)
               and row.get("state") == "resolved" and row.get("id")}
    records.update({row["id"]: row for row in current})
    return sorted(records.values(), key=lambda row: row.get("created_at", ""), reverse=True)[:limit]


@router.post("/api/alerts/{alert_id}/acknowledge")
def acknowledge_alert(alert_id: str, request: Request):
    # D9 (monitoring ack): the actor is the identity the auth middleware
    # verified for this request (request.state.vertep_identity), never a
    # client-supplied body value -- an empty or forged actor must not be
    # recorded as the acknowledgement.
    identity = getattr(request.state, "vertep_identity", None)
    if not identity:
        raise HTTPException(401, "Authentication required")
    auth_actor = identity[0]
    try:
        return get_alert_store().acknowledge(alert_id, auth_actor)
    except KeyError:
        raise HTTPException(404, "Alert not found")
    except ValueError as error:
        raise HTTPException(409, str(error))


def _reconcile_alerts() -> None:
    """Fold the current system/update/deployment/job/worker/task state into the
    persistent alert store, recording firing alerts (deduplicated) and resolving
    those that recovered -- without erasing history."""
    alert_svc = get_alert_store()

    system = get_system_state()
    if system.get("state") != "NORMAL":
        alert_svc.record({
            "severity": "error" if system.get("state") == "EMERGENCY" else "warning",
            "type": "SYSTEM_STATE",
            "state_value": system.get("state"),
            "message": system.get("reason") or "System is not in normal mode",
            "operation_id": system.get("operation_id"),
            "updated_at": system.get("updated_at"),
        })
    else:
        alert_svc.resolve({"type": "SYSTEM_STATE"}, "system returned to NORMAL")

    update = update_status()
    if update.get("state") in {"FAILED", "ROLLED_BACK"}:
        alert_svc.record({
            "severity": "error", "type": "UPDATE_FAILED",
            "message": update.get("message") or "Оновлення не вдалося",
            "operation_id": update.get("request_id"),
            "updated_at": update.get("updated_at"),
            "details": (update.get("log") or [])[-20:],
        })
    else:
        alert_svc.resolve({"type": "UPDATE_FAILED"}, "update operation finished")

    deployment = _read_optional_json(config_root() / "deployment-status.json")
    from ..deployment_state import stale_failure
    if deployment.get("state") == "FAILED" and not stale_failure(deployment):
        alert_svc.record({
            "severity": "error", "type": "MODULE_DEPLOYMENT_FAILED",
            "message": deployment.get("error") or "Не вдалося активувати роль",
            "updated_at": deployment.get("updated_at"),
        })
    else:
        alert_svc.resolve({"type": "MODULE_DEPLOYMENT_FAILED"}, "deployment recovered")

    failed_jobs = {job.job_id for job in store.jobs.values() if job.status == JobStatus.FAILED}
    for job_id in failed_jobs:
        job = store.jobs.get(job_id)
        alert_svc.record({
            "severity": "error", "type": "JOB_FAILED", "job_id": job_id,
            "message": job.events[-1] if job and job.events else "Job failed",
        })
    for alert in alert_svc.list():
        if alert.get("type") == "JOB_FAILED" and alert.get("job_id") and alert["job_id"] not in failed_jobs:
            alert_svc.resolve({"type": "JOB_FAILED", "job_id": alert["job_id"]}, "job recovered")

    # A live node reports READY after a heartbeat (ONLINE/FREE are normalized to
    # READY on ingest), so a WORKER_OFFLINE alert must clear on READY as well;
    # otherwise a recovered node stays alerted forever.
    online_states = {"READY", "BUSY", "DRAINING", "ONLINE", "FREE", "SELF_TESTING"}
    online_names = {w.get("node_name") for w in workers() if w.get("status") in online_states}
    for worker in workers():
        if worker.get("status") in {"OFFLINE", "ERROR"}:
            alert_svc.record({
                "severity": "error", "type": "WORKER_OFFLINE", "node_name": worker["node_name"],
            })
    for alert in alert_svc.list():
        if alert.get("type") == "WORKER_OFFLINE" and alert.get("node_name") and alert["node_name"] in online_names:
            alert_svc.resolve({"type": "WORKER_OFFLINE", "node_name": alert["node_name"]}, "node is back online")

    dead = task_queue.dead_letters()
    dead_keys = {(item.get("job_id"), item.get("task_id")) for item in dead}
    for item in dead:
        alert_svc.record({
            "severity": "error", "type": "DEAD_LETTER_TASK",
            "job_id": item.get("job_id"), "task_id": item.get("task_id"),
            "message": item.get("error") or "Task retries exhausted",
        })
    for alert in alert_svc.list():
        if alert.get("type") == "DEAD_LETTER_TASK" and \
                (alert.get("job_id"), alert.get("task_id")) not in dead_keys:
            alert_svc.resolve({"type": "DEAD_LETTER_TASK",
                               "job_id": alert.get("job_id"), "task_id": alert.get("task_id")},
                              "dead-letter task drained")



@router.post("/api/maintenance/cleanup")
def maintenance_cleanup(dry_run: bool = True, retention_days: int | None = None):
    from core.runtime import _preparing
    try:
        result = cleanup_jobs(store, retention_days, dry_run, queue=task_queue,
                              result_locks=result_locks, preparing=_preparing)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    result["temporary_files"] = cleanup_temporary_files(
        store.root, dry_run=dry_run, store=store, queue=task_queue,
        result_locks=result_locks, preparing=_preparing)
    logger.info("Maintenance cleanup", extra={"action": "dry-run" if dry_run else "delete"})
    return result



def _read_optional_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


class ErrorReport(BaseModel):
    timestamp: str
    error: str
    user_agent: str | None = None
    url: str | None = None


@router.post("/api/errors/collect")
def collect_errors(report: ErrorReport):
    """Collect page errors from Web UI for diagnostics."""
    # Fail closed: store error metadata, do not expose secrets
    import logging
    logger = logging.getLogger("vertep.errors")
    logger.warning("Collected page error", extra={
        "timestamp": report.timestamp,
        "user_agent": report.user_agent,
        "url": report.url,
        "error": str(report.error)[:500],
    })
    return {"accepted": True}
