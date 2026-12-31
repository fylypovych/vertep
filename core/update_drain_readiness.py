"""Operation-scoped readiness for an idle, drained CORE-local Worker (#679).

This is not a dispatch predicate. Keep DRAINING outside normal live worker
states. The host can also use this evidence against a previous, unpatched
release after rollback; no worker state or admission fence is changed.
"""
from datetime import datetime, timezone
import base64
import json
import os
from pathlib import Path
import re
import ssl
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from .version import USABLE_SELF_TEST, worker_incompatibility


def read_status(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def active_operation(system: dict, status: dict, expected: str | None = None) -> str | None:
    request_id = system.get("operation_id")
    if (not isinstance(request_id, str) or not re.fullmatch(r"[a-f0-9]{32}", request_id)
            or (expected is not None and request_id != expected)
            or system.get("state") not in {"UPDATING", "RECOVERING"}
            or status.get("request_id") != request_id or status.get("state") != "RUNNING"
            or status.get("action") not in {"update", "rollback"}
            or status.get("phase") not in {"VERIFYING", "RECOVERING"}):
        return None
    return request_id


def _stamp(value) -> datetime:
    stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Missing timezone")
    return stamp


def drained_worker_ready(worker: dict, system: dict, status: dict, version: str,
                         now: datetime | None = None) -> bool:
    operation_id = active_operation(system, status)
    desired_state = worker.get("desired_state")
    if desired_state is None:
        # /api/workers reports the server-owned desired state in update_state.
        desired_state = (worker.get("update_state") or {}).get("desired_state")
    if (not operation_id or not version or worker.get("version") != version
            or worker.get("status") != "DRAINING" or desired_state != "DRAINING"
            or worker.get("drain_operation_id") != operation_id
            or worker.get("current_task") or worker.get("current_job")
            or worker.get("revoked_at") or worker_incompatibility(worker)
            or worker.get("runtime_status") not in {"ONLINE", "READY", "FREE"}):
        return False
    test = worker.get("self_test") or {}
    if (not isinstance(test, dict) or test.get("status") not in USABLE_SELF_TEST
            or not isinstance(test.get("module_results"), dict)):
        return False
    try:
        now = now or datetime.now(timezone.utc)
        seen = _stamp(worker["last_seen"])
        # A recently restored snapshot can contain a heartbeat that is still
        # inside the timeout. Require a new heartbeat after VERIFYING begins
        # (or after the rollback restores the old state and starts its probe).
        boundary = _stamp(status["updated_at"])
        test_stamp = _stamp(test["checked_at"])
        heartbeat_age = (now - seen).total_seconds()
        test_age = (now - test_stamp).total_seconds()
        skew = int(os.getenv("WORKER_CLOCK_SKEW_SECONDS", "300"))
        return (seen >= boundary and -skew <= heartbeat_age <= int(os.getenv("HEARTBEAT_TIMEOUT", "45"))
                and -skew <= test_age <= int(os.getenv("WORKER_SELF_TEST_MAX_AGE_SECONDS", "900")))
    except (KeyError, ValueError, TypeError):
        return False


def drain_idle(readiness: dict, node: str, operation_id: str) -> bool:
    """Check queue and claim ownership, not merely the heartbeat's task field."""
    busy = readiness.get("busy_workers")
    acknowledged = readiness.get("acknowledged_workers")
    return (readiness.get("queue_paused") is True
            and readiness.get("drain_operation_id") == operation_id
            and type(readiness.get("inflight")) is int and readiness["inflight"] == 0
            and readiness.get("active_jobs") == []
            and isinstance(busy, list) and node not in busy
            and isinstance(acknowledged, list) and node in acknowledged)


def legacy_drained_health_ready(health: dict, get_json, expected_status: dict,
                                version: str) -> bool:
    """Old CORE rejected DRAINING with a 503; verify the exact missing proof.

    Require every other configured check to pass. Use the already existing
    authenticated endpoints rather than weakening /health/ready or resuming
    the Worker in the restored release. Never accept a generic 503.
    """
    try:
        checks = health["checks"]
        required = checks["required"]
        # A CORE host reports exactly one of them: gpu_worker with a GPU, local_worker without.
        local = [key for key in ("gpu_worker", "local_worker") if key in required]
        if (health.get("status") != "UNHEALTHY" or not isinstance(required, list)
                or len(local) != 1
                or checks[local[0]] != [False, "health_worker_not_ready"]
                or not {"core_api", "docker", "postgres", "redis"}.issubset(required)):
            return False
        for key in required:
            if key == local[0]:
                continue
            value = checks[key]
            if key == "application_modules" and str(value[1]).startswith("Application modules not ready: "):
                # 0.0.6.73-0.0.6.75 lose a drained node's modules when CORE restarts;
                # the host has just probed every module from CORE and the Worker.
                continue
            if not isinstance(value, list) or len(value) != 2 or value[0] is not True:
                return False
        expected = expected_status.get("request_id")
        if not isinstance(expected, str) or not expected:
            return False
        # The host's own status and the restored CORE's view must agree.
        status = get_json("/api/system/update")
        system = status["system"]
        operation_id = active_operation(system, status, expected)
        if not operation_id or active_operation(system, expected_status, expected) != operation_id:
            return False
        if status.get("updated_at") != expected_status.get("updated_at"):
            return False
        readiness = get_json("/api/system/update/readiness")
        # /api/nodes is an authenticated internal-key read on old COREs.
        # /api/workers instead requires an admin session and can reject the
        # host's internal key. The registered node carries the same live record.
        nodes = get_json("/api/nodes")
        local_nodes = [node for node in nodes if node.get("is_core_local") is True]
        if len(local_nodes) != 1:
            return False
        record = local_nodes[0]
        worker = record.get("runtime")
        node = record.get("node_id")
        if (not isinstance(worker, dict) or not node
                or (worker.get("node_id") or worker.get("node_name")) != node
                or record.get("revoked_at")
                or record.get("runtime_status") not in {"ONLINE", "READY", "FREE"}
                or not drain_idle(readiness, node, operation_id)):
            return False
        if not drained_worker_ready(worker, system, status, version):
            return False
        # A competing operator/operation must not invalidate the evidence.
        return active_operation(get_json("/api/system/state"), status, expected) == operation_id
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return False


def core_get_json(core_url: str, path: str):
    """Authenticated host-local API read. No credentials in the URL or output."""
    url = core_url.rstrip("/") + path
    request = Request(url)
    key = os.getenv("INTERNAL_API_KEY")
    password = os.getenv("ADMIN_PASSWORD")
    if key:
        request.add_header("X-Vertep-Internal-Key", key)
    elif password:
        credentials = f"{os.getenv('ADMIN_USER', 'admin')}:{password}"
        request.add_header("Authorization", "Basic " + base64.b64encode(credentials.encode()).decode())
    options = {"timeout": 10}
    parsed = urlparse(url)
    if parsed.scheme == "https" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        options["context"] = context
    with urlopen(request, **options) as response:
        return json.load(response)
