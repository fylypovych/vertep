from datetime import datetime, timezone
from datetime import timedelta
from threading import RLock
from uuid import uuid4
from functools import wraps
import os

from .models import Job, JobStatus

# Runtime readiness states that qualify a node for dispatch when emitted by its
# durable self-test record (enrollment separated from runtime readiness).
RUNTIME_READY_STATUSES = {"ONLINE", "READY", "FREE", "BUSY"}

TASK_REQUIRED_CAPABILITY: dict[str, str] = {
    "image": "image_generation",
    "video": "video_generation",
    "text": "text_generation",
    "voice": "speech_synthesis",
    "stt": "speech_recognition",
    "lora_train": "lora_training",
    "lipsync": "avatar_lipsync",
    "publish": "publishing",
    # Issue #122 P5: final assembly of an external engine
    # runs on a Worker, so it is gated like any other task.
    "assembly": "video_assembly",
}

# Minimum GPU VRAM (MiB) required by default for GPU-bound task types (#551).
TASK_MIN_VRAM_MB: dict[str, int] = {
    "lipsync": 8192,
}


def _dispatcher_locked(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return call


def worker_self_test_fresh(worker: dict, now: datetime | None = None) -> bool:
    """Require a current Worker probe in the module-aware contract, even if it runs no tasks."""
    from .version import USABLE_SELF_TEST, worker_incompatibility
    if worker_incompatibility(worker):
        return False

    test = worker.get("self_test") or {}
    if (not isinstance(test, dict) or test.get("status") not in USABLE_SELF_TEST
            or not isinstance(test.get("module_results"), dict)):
        return False
    try:
        checked = datetime.fromisoformat(str(test["checked_at"]).replace("Z", "+00:00"))
        if checked.tzinfo is None:
            return False
        age = ((now or datetime.now(timezone.utc)) - checked).total_seconds()
    except (KeyError, TypeError, ValueError):
        return False
    return -int(os.getenv("WORKER_CLOCK_SKEW_SECONDS", "300")) <= age <= int(
        os.getenv("WORKER_SELF_TEST_MAX_AGE_SECONDS", "900"))


def current_tested_capabilities(worker: dict, now: datetime | None = None) -> set[str]:
    """Only granted and detected capabilities with positive current module evidence."""
    if not worker_self_test_fresh(worker, now):
        return set()
    from .deployment_plan import ENGINE_RUNTIMES, deployment_services

    test = worker["self_test"]
    execution = {**((deployment_services() or {}).get("execution") or {}), **ENGINE_RUNTIMES}
    available = {
        capability for module_id, result in test["module_results"].items()
        if module_id != "core" and isinstance(result, dict) and result.get("status") == "PASSED"
        for capability in (execution.get(module_id) or {}).get("capabilities", [])
    }
    evidence = test.get("evidence") or {}
    media_capabilities = evidence.get("media_capabilities", []) if isinstance(evidence, dict) else []
    prerequisites = {"speech_recognition": "audio", "lora_training": "image", "avatar_lipsync": "image"}
    if isinstance(media_capabilities, list):
        available.update(capability for capability, module_id in prerequisites.items()
                         if capability in media_capabilities
                         and isinstance(test["module_results"].get(module_id), dict)
                         and test["module_results"][module_id].get("status") == "PASSED")
    return available & set(worker.get("allowed_capabilities") or []) & set(worker.get("capabilities") or [])


def runtime_ready(worker: dict) -> bool:
    """True when the durable self-test ``runtime_status`` does not disqualify a node.

    When a worker record carries a persisted ``runtime_status`` (the outcome of
    its Worker self-test), an explicitly-failed/pending node is never eligible for
    dispatch even if a stale heartbeat claims capability readiness.  Records that
    never carry the field are treated as runtime-ready so existing callers that
    build worker dicts without registry data keep working.
    """
    runtime_status = worker.get("runtime_status")
    return runtime_status is None or runtime_status in RUNTIME_READY_STATUSES


def _voice_ready(worker: dict, requirements: dict | None) -> bool:
    """Fail-closed readiness check for a voice requirement against a worker catalog.

    Issue i.0.0.1.5: a worker that *declares* a voice catalog must prove it
    supports the exact voice/model/language the Job requires.  A declared-but-
    empty catalog is not treated as "accepts anything": an empty ``voices``
    list means the node has no voices at all, so it is refused instead of
    silently trusted.  Missing evidence is not readiness, so a worker that never
    advertised a catalog is refused as well.

    A requirement is satisfied when the catalog advertises the value, advertises
    the wildcard ``"*"``, or omits the key entirely (the worker did not claim to
    gate on that dimension).  Any other combination is unsupported and the node
    is skipped so the Job is not dispatched to a runtime that cannot honour it.
    """
    if not requirements:
        return True
    catalog = worker.get("voice_catalog")
    if not catalog:
        return False
    plural = {"voice": "voices", "model": "models", "language": "languages",
              "provider": "providers", "engine": "engines"}
    for key, required in requirements.items():
        if not required:
            continue
        if key == "speed":
            # Speed is bounded by the espeak runtime (80..450); a catalog may
            # advertise its own ``speed_range`` — an out-of-range request is
            # unsupported and refused at dispatch time.
            try:
                wanted = int(required)
            except (TypeError, ValueError):
                return False
            speed_range = catalog.get("speed_range") if isinstance(catalog, dict) else None
            minimum = 80
            maximum = 450
            if isinstance(speed_range, dict):
                try:
                    minimum = int(speed_range.get("min", minimum))
                    maximum = int(speed_range.get("max", maximum))
                except (TypeError, ValueError):
                    return False
            if wanted < minimum or wanted > maximum:
                return False
            continue
        catalog_key = plural.get(key, key)
        if catalog_key not in catalog:
            # The node did not claim to gate on this dimension: assume capable.
            continue
        supported = catalog.get(catalog_key)
        if not supported:
            # A declared-but-empty list means the node has none: refuse.
            return False
        if "*" in supported or required in supported:
            continue
        return False
    return True


def compute_load_score(worker: dict) -> float:
    """Normalized 0..1 composite load score for a worker.

    Combines GPU load (percent), CPU load (fraction) and an inflight penalty so
    the dispatcher can rank equally-capable nodes and favour the least-loaded
    one (locality/load-aware scheduling).  Unknown/absent metrics are treated
    as zero so a healthy but metric-free node is scored more favourably than a
    node that demonstrably reports load.
    """
    try:
        gpu = min(1.0, max(0.0, float(worker.get("gpu_load") or 0) / 100.0))
    except (TypeError, ValueError):
        gpu = 0.0
    try:
        cpu = min(1.0, max(0.0, float(worker.get("cpu_load") or 0)))
    except (TypeError, ValueError):
        cpu = 0.0
    busy = 1.0 if (worker.get("current_task") or worker.get("status") == "BUSY") else 0.0
    return round(0.5 * gpu + 0.3 * cpu + 0.2 * busy, 4)


def _satisfies_locality(worker: dict, job: Job) -> bool:
    """Locality: a worker must expose every ``scheduler_tags`` the job requires.

    Tag affinity routes a job that pins to specific nodes (e.g. a node hosting
    a particular model/comfyui backend) to only those workers.  When a job
    declares no required tags, any capable node is a locality candidate.
    """
    required = set(job.required_tags or [])
    if not required:
        return True
    tags = set(worker.get("scheduler_tags") or [])
    return required.issubset(tags)


def available_worker(workers: list[dict], job: Job, task_type: str | None = None, min_vram_mb: int | None = None,
                     voice_requirements: dict | None = None) -> dict | None:
    from .role_runtime import _heartbeat_fresh
    from .turns import dispatch_policy

    now = datetime.now(timezone.utc)
    policy = dispatch_policy()
    candidates: list[dict] = []
    for worker in workers:
        if not _heartbeat_fresh(worker, now, int(os.getenv("HEARTBEAT_TIMEOUT", "45"))):
            continue
        if worker.get("status") not in {"ONLINE", "FREE", "READY"}:
            continue
        if not policy.get("allow_core_worker_execution", True) and worker.get("is_core_local") is True:
            continue
        tested_capabilities = current_tested_capabilities(worker, now)
        if not tested_capabilities or not runtime_ready(worker):
            continue
        available_vram = worker.get("free_vram_mb")
        if available_vram is None:
            available_vram = worker.get("vram_mb", 0)
        effective_task_type = task_type or job.task_type
        default_vram = TASK_MIN_VRAM_MB.get(effective_task_type, 0)
        required_vram = (
            min_vram_mb
            if min_vram_mb is not None
            else max(job.min_vram_mb, default_vram)
        )
        if available_vram < required_vram:
            continue
        required_capability = TASK_REQUIRED_CAPABILITY.get(
            effective_task_type, effective_task_type
        )
        allowed_nodes = (policy.get("capability_nodes") or {}).get(required_capability)
        if allowed_nodes:
            node_id = worker.get("node_id") or worker.get("node_name")
            if node_id not in allowed_nodes:
                continue
        if required_capability not in tested_capabilities:
            continue
        supported_workflows = worker.get("supported_workflows", ["*"])
        if "*" not in supported_workflows and (job.workflow or "") not in supported_workflows:
            continue
        if effective_task_type == "voice" and voice_requirements and not _voice_ready(worker, voice_requirements):
            continue
        if not _satisfies_locality(worker, job):
            continue
        worker["load_score"] = compute_load_score(worker)
        candidates.append(worker)
    if not candidates:
        return None
    # Prefer the lowest composite load
    # score (load-aware), then the most free VRAM, then fair-share scheduling
    # (fewest prior dispatches). Node name makes equal scores deterministic.
    return min(candidates, key=lambda worker: (
        float(worker.get("load_score", 0.0)),
        -int(worker.get("free_vram_mb") if worker.get("free_vram_mb") is not None
             else worker.get("vram_mb", 0)),
        int(worker.get("scheduler_dispatch_count", 0)),
        str(worker.get("node_name", "")),
    ))


def can_retry(job: Job) -> bool:
    return job.retries < job.max_retries


# ── Issue #300 (i.0.0.3.0): Architecture 2.0 Dispatcher with shadow mode ──

from dataclasses import dataclass, field  # noqa: E402


@dataclass
class TaskRequest:
    """A task to be dispatched to a worker/module."""

    task_id: str
    task_type: str
    capabilities_required: set[str] = field(default_factory=set)
    vram_mb: int | None = None
    payload: dict = field(default_factory=dict)
    shadow_mode: bool = False


@dataclass
class TaskResponse:
    """Response from task assignment."""

    accepted: bool
    worker_id: str | None = None
    capabilities_matched: set[str] = field(default_factory=set)
    declined_reason: str | None = None
    shadow_result: dict | None = None
    lease_id: str = ""


class Dispatcher:
    """Dispatcher for assigning tasks to workers/modules with shadow mode.

    Shadow mode routes a task to both a built-in Worker executor and a managed module in
    parallel, records results for parity comparison, and supports rollback
    to the built-in executor.
    """

    RUNTIME_READY_STATUSES = {"ONLINE", "READY", "FREE", "BUSY"}

    def __init__(self, config: dict | None = None) -> None:
        self.config = config or {}
        self._node_registry: dict[str, dict] = {}
        self._task_leases: dict[str, dict] = {}
        self._node_capabilities: dict[str, set] = {}
        self._node_resources: dict[str, dict] = {}
        # Shadow results: task_id -> {worker_result, module_result, parity_ok}
        self._shadow_results: dict[str, dict] = {}
        self._lock = RLock()
        self._transports = {}

    @_dispatcher_locked
    def register_transport(self, node_id: str, transport) -> None:
        """Attach a worker transport with submit(request, lease) and cancel(lease)."""
        if node_id not in self._node_registry:
            raise ValueError("Worker must register before attaching transport")
        self._transports[node_id] = transport

    def submit_task(self, task: TaskRequest):
        """Assign then send to the selected worker; never fabricate a result."""
        with self._lock:
            response = self.assign_task(task)
            if not response.accepted:
                raise RuntimeError(response.declined_reason)
            lease = dict(self._task_leases[task.task_id])
            transport = self._transports.get(response.worker_id)
            if transport is None:
                self.revoke_task(task.task_id)
                raise RuntimeError("Selected worker has no execution transport")
            try:
                future = transport.submit(task, lease)
            except Exception:
                self.revoke_task(task.task_id)
                raise
            return lease, future

    def accept_result(self, task_id: str, worker_id: str, lease_id: str) -> bool:
        """Fence late results from revoked/expired/reassigned attempts."""
        with self._lock:
            if not self.owns_lease(task_id, worker_id, lease_id):
                return False
            self._task_leases.pop(task_id)
            return True

    def owns_lease(self, task_id: str, worker_id: str, lease_id: str) -> bool:
        with self._lock:
            lease = self._task_leases.get(task_id)
            worker = self._node_registry.get(worker_id)
            now = datetime.now(timezone.utc)
            return bool(lease and worker and lease["worker_id"] == worker_id and lease["lease_id"] == lease_id
                        and lease["expires_at"] > now and (now - worker["last_heartbeat"]).total_seconds() <= 45)

    def renew_lease(self, task_id: str, worker_id: str, lease_id: str) -> bool:
        with self._lock:
            lease = self._task_leases.get(task_id)
            now = datetime.now(timezone.utc)
            if not lease or lease["worker_id"] != worker_id or lease["lease_id"] != lease_id or lease["expires_at"] <= now:
                return False
            lease["expires_at"] = now + timedelta(minutes=self.config.get("lease_duration_minutes", 30))
            return True

    @_dispatcher_locked
    def register_node(self, node_id: str, capabilities: set, resources: dict, protocol_version: str = "1.0.0") -> None:
        """Register a worker node with its capabilities and resources."""
        from core.protocol.task import compatible_protocol
        if not compatible_protocol(protocol_version):
            raise ValueError("Incompatible worker protocol")
        self._node_registry[node_id] = {
            "capabilities": capabilities,
            "resources": resources,
            "protocol_version": protocol_version,
            "last_heartbeat": __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
        }
        self._node_capabilities[node_id] = capabilities
        self._node_resources[node_id] = resources

    @_dispatcher_locked
    def unregister_node(self, node_id: str) -> None:
        """Unregister a worker node and revoke its active tasks."""
        self._node_registry.pop(node_id, None)
        self._node_capabilities.pop(node_id, None)
        self._node_resources.pop(node_id, None)
        for task_id, lease in list(self._task_leases.items()):
            if lease.get("worker_id") == node_id:
                self.revoke_task(task_id)

    def assign_task(self, task: TaskRequest) -> TaskResponse:
        with self._lock:
            return self._assign_task(task)

    def _assign_task(self, task: TaskRequest) -> TaskResponse:
        """Assign a task to the best available worker.

        In shadow mode, records the assignment for parity comparison.
        """
        existing = self._task_leases.get(task.task_id)
        if existing and existing["expires_at"] > datetime.now(timezone.utc):
            return TaskResponse(accepted=False, declined_reason="Task already has an owner")
        default_cap = TASK_REQUIRED_CAPABILITY.get(task.task_type, task.task_type)
        required_cap = task.capabilities_required or ({default_cap} if default_cap else set())
        if not required_cap:
            return TaskResponse(accepted=False, declined_reason="Task has no required capability")
        candidates = self._find_candidates(required_cap, task)
        if not candidates:
            return TaskResponse(
                accepted=False,
                declined_reason="No worker with required capabilities available",
            )
        candidate = self._select_best_candidate(candidates, task)
        if not candidate:
            return TaskResponse(
                accepted=False,
                declined_reason="No suitable worker after filtering",
            )
        targets = task.payload.get("module_targets") if isinstance(task.payload, dict) else None
        if targets is not None:
            task.payload["module_version"] = targets[candidate["node_id"]]["version"]
        lease_duration = __import__("datetime").timedelta(
            minutes=self.config.get("lease_duration_minutes", 30)
        )
        expires_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc) + lease_duration
        self._task_leases[task.task_id] = {
            "worker_id": candidate["node_id"],
            "expires_at": expires_at,
            "task_id": task.task_id,
            "lease_id": str(uuid4()),
        }
        self._node_registry[candidate["node_id"]]["last_heartbeat"] = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
        if getattr(task, "shadow_mode", False):
            self._shadow_results[task.task_id] = {
                "task_type": task.task_type,
                "worker": candidate["node_id"],
                "worker_result": None,
                "module_result": None,
                "parity_ok": None,
            }
        return TaskResponse(
            accepted=True,
            worker_id=candidate["node_id"],
            capabilities_matched=candidate["capabilities"],
            lease_id=self._task_leases[task.task_id]["lease_id"],
        )

    @_dispatcher_locked
    def record_shadow_result(self, task_id: str, source: str, result: dict) -> None:
        """Record a shadow execution result for parity comparison."""
        if task_id not in self._shadow_results:
            self._shadow_results[task_id] = {
                "task_type": "", "worker": "", "worker_result": None,
                "module_result": None, "parity_ok": None,
            }
        entry = self._shadow_results[task_id]
        if source == "worker":
            entry["worker_result"] = result
        elif source == "module":
            entry["module_result"] = result
        if entry["worker_result"] is not None and entry["module_result"] is not None:
            entry["parity_ok"] = self._compare_results(entry["worker_result"], entry["module_result"])

    def _compare_results(self, worker_result: dict, module_result: dict) -> bool:
        """Compare Worker and module results for parity."""
        return (
            worker_result.get("kind") == module_result.get("kind")
            and bool(worker_result.get("data") or worker_result.get("filename"))
            and bool(module_result.get("data") or module_result.get("filename"))
        )

    @_dispatcher_locked
    def get_shadow_parity(self, task_id: str) -> dict | None:
        """Get shadow parity result for a task."""
        return self._shadow_results.get(task_id)

    @_dispatcher_locked
    def rollback_to_worker(self, task_id: str) -> bool:
        """Rollback a task from a managed module to the built-in executor."""
        if task_id in self._shadow_results:
            self._shadow_results[task_id]["parity_ok"] = False
            self._shadow_results[task_id]["rolled_back"] = True
            return True
        return False

    def _find_candidates(self, required_cap: set, task: TaskRequest) -> list[dict]:
        candidates = []
        from .turns import dispatch_policy

        policy = dispatch_policy()
        for node_id, info in self._node_registry.items():
            resources = info["resources"]
            if not policy.get("allow_core_worker_execution", True) and resources.get("is_core_local") is True:
                continue
            restricted = policy.get("capability_nodes") or {}
            if any(restricted.get(capability) and node_id not in restricted[capability] for capability in required_cap):
                continue
            transport = self._transports.get(node_id)
            if transport is not None and not transport.is_available():
                continue
            if (datetime.now(timezone.utc) - info["last_heartbeat"]).total_seconds() > 45:
                continue
            if any(lease["worker_id"] == node_id and lease["expires_at"] > datetime.now(timezone.utc)
                   for lease in self._task_leases.values()):
                continue
            capabilities = info["capabilities"]
            if resources.get("worker_evidence"):
                from .state import store

                current = store.workers.get(node_id)
                if (not current or not worker_self_test_fresh(current) or not runtime_ready(current)
                        or current.get("desired_state") not in {None, ""}):
                    continue
                capabilities &= set(current.get("allowed_capabilities") or []) & set(current.get("capabilities") or [])
            if not required_cap.issubset(capabilities):
                continue
            resources = info["resources"]
            if resources.get("busy"):
                continue
            payload = getattr(task, "payload", {})
            targets = payload.get("module_targets")
            if targets is not None:
                # Only READY, placed, compatible instances on this node qualify.
                target = targets.get(node_id)
                if target is None:
                    continue
                requirements = target.get("resource_requirements", {})
                if (resources.get("vram_mb") or 0) < requirements.get("min_vram_mb", 0):
                    continue
            elif payload.get("module_name") and resources.get("module_versions", {}).get(payload["module_name"]) != payload.get("module_version"):
                continue
            else:
                requirements = payload.get("resource_requirements", {})
            if (resources.get("cpu_cores") or 0) < requirements.get("min_cpu_cores", 0) or (resources.get("ram_mb") or 0) < requirements.get("min_ram_mb", 0):
                continue
            min_vram = (
                task.vram_mb
                if task.vram_mb is not None
                else TASK_MIN_VRAM_MB.get(task.task_type)
            )
            if min_vram is not None:
                if resources.get("vram_mb", 0) < min_vram:
                    continue
            candidates.append({
                "node_id": node_id,
                "capabilities": capabilities,
                "resources": resources,
            })
        return candidates

    def _select_best_candidate(self, candidates: list[dict], task: TaskRequest) -> dict | None:
        if not candidates:
            return None
        return candidates[0]

    def revoke_task(self, task_id: str) -> bool:
        """Revoke/cancel a task lease."""
        with self._lock:
            lease = self._task_leases.pop(task_id, None)
            if lease is None:
                return False
            transport = self._transports.get(lease["worker_id"])
            if transport is not None:
                transport.cancel(dict(lease))
            return True

    @_dispatcher_locked
    def query_worker_status(self, node_id: str) -> dict | None:
        """Query the status of a worker node."""
        return self._node_registry.get(node_id)

    @_dispatcher_locked
    def heartbeat(self, node_id: str) -> None:
        """Process a heartbeat from a worker node."""
        if node_id in self._node_registry:
            self._node_registry[node_id]["last_heartbeat"] = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
