import json
import os
import uuid
from datetime import datetime, timezone
from fastapi import APIRouter, Body, HTTPException, Request
from ..models import NodeAction, utc_now
from ..node_registry import (create_registration_token, enroll_node, registered_nodes,
                             renew_node, record_self_test, revoke_node)
from ..version import USABLE_SELF_TEST
from ..security import _valid_worker_request
from ..state import store
from ..version import worker_incompatibility
from .workers import workers

router = APIRouter()

CAPABILITY_BACKENDS = {
    "text_generation": "Ollama / LLM Provider",
    "speech_synthesis": "TTS Provider",
    "speech_recognition": "STT Provider",
    "lora_training": "LoRA Trainer (ai-toolkit)",
    "avatar_lipsync": "MuseTalk Lip-Sync",
    "image_generation": "ComfyUI",
    "image_upscale": "ComfyUI",
    "controlnet": "ComfyUI",
    "inpainting": "ComfyUI",
    "publishing": "Publisher Provider",
    "backup": "Backup Service",
    "metrics": "Prometheus",
    "logs": "Loki",
    "alerting": "Alertmanager",
}


def _node_context(node: dict) -> dict:
    from ..local_node import is_core_local_node
    from core.workflow.runtime import module_runtime

    # Old on-disk worker snapshots may still contain this metadata. It grants nothing.
    node = {key: value for key, value in node.items() if key != "role"}
    node_id = node.get("node_id") or node.get("node_name")
    runtime = node.get("runtime") if isinstance(node.get("runtime"), dict) else {}
    runtime = {key: value for key, value in runtime.items() if key != "role"}
    if isinstance(runtime.get("self_test"), dict):
        runtime["self_test"] = {key: value for key, value in runtime["self_test"].items() if key != "role"}
    if "runtime" in node:
        node["runtime"] = runtime or None
    # #644: enrollment hardware is a historical snapshot. Overlay authenticated
    # Worker telemetry for both the list and details, without reenrollment or
    # mutating the registered node's identity/capability grants.
    import re
    hardware = dict(node["hardware"]) if isinstance(node.get("hardware"), dict) else {}
    def valid_cuda(value):
        return isinstance(value, str) and re.fullmatch(r"\d+\.\d+(?:\.\d+)?", value) is not None
    if runtime.get("gpu_available") is not False and valid_cuda(runtime.get("cuda_version")):
        hardware["cuda_version"] = runtime["cuda_version"]
        hardware["cuda_version_source"] = runtime.get("cuda_version_source") or "legacy_report"
        for field in ("cuda_runtime_version", "cuda_driver_max_version"):
            value = runtime.get(field)
            hardware[field] = value if valid_cuda(value) else None
    if hardware or "hardware" in node:
        node["hardware"] = hardware

    if isinstance(node.get("self_test"), dict):
        node["self_test"] = {key: value for key, value in node["self_test"].items() if key != "role"}
    # #644: a cold/periodic self-test is live but has not proved readiness.
    # Do not let a stale durable ONLINE receipt mask the fresh pending probe.
    pending_receipt = runtime.get("self_test")
    if (isinstance(pending_receipt, dict) and pending_receipt.get("status") == "PENDING"
            and node.get("status") in {"SELF_TESTING", "DRAINING", "UPDATING", "RECOVERING", "RESTARTING"}):
        node["runtime_status"] = "PENDING_SELF_TEST"

    capabilities = list(node.get("capabilities") or [])
    detected = runtime.get("detected_capabilities") or node.get("detected_capabilities") or []
    allowed = node.get("allowed_capabilities", runtime.get("allowed_capabilities", capabilities))
    platform = module_runtime()
    modules = sorted({item.module_id for item in platform.modules.instances()
                      if item.node_id == node_id}) if platform else []
    return {
        **node,
        "node_name": node.get("node_name") or node_id,
        "is_core_local": is_core_local_node(node_id),
        "capabilities": capabilities,
        "allowed_capabilities": list(allowed or []),
        "detected_capabilities": list(detected or []),
        # Runtime readiness is measured, never implied by a heartbeat alone.
        "runtime_status": node.get("runtime_status") or "PENDING_SELF_TEST",
        "self_test_capabilities": node.get("self_test_capabilities") or [],
        "last_self_test_at": node.get("last_self_test_at"),
        "compatibility_issue": worker_incompatibility(node.get("runtime")),
        "modules": modules,
        "capability_backends": {
            item: CAPABILITY_BACKENDS.get(item, "Vertep runtime") for item in capabilities
        },
    }


@router.post("/api/nodes/registration-tokens")
async def registration_token(request: Request):
    payload = await request.json()
    try:
        if not isinstance(payload, dict) or set(payload) - {"ttl_seconds", "push_token"}:
            raise ValueError("Invalid registration token request")
        return create_registration_token(int(payload.get("ttl_seconds", 900)),
                                         push_token=bool(payload.get("push_token", False)))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error



@router.post("/api/nodes/register")
async def register_node(request: Request):
    payload = await request.json()
    try:
        if (not isinstance(payload, dict)
                or set(payload) - {"registration_token", "node_id", "version", "csr",
                                   "enrollment_id", "capabilities", "hardware"}
                or len(str(payload.get("registration_token", ""))) > 64
                or len(str(payload.get("node_id", ""))) > 64 or len(str(payload.get("version", ""))) > 64
                or len(str(payload.get("csr", ""))) > 16384
                or len(str(payload.get("enrollment_id", "") or "")) > 128
                or not isinstance(payload.get("capabilities", []), list)
                or len(payload.get("capabilities", [])) > 32
                or not isinstance(payload.get("hardware", {}), dict)
                or len(json.dumps(payload.get("hardware", {}))) > 65536):
            raise ValueError("Node registration payload exceeds allowed limits")
        return enroll_node(str(payload.get("registration_token", "")), str(payload.get("node_id", "")),
                           payload.get("capabilities") or [], payload.get("hardware") or {},
                           str(payload.get("version", "unknown")), str(payload.get("csr", "")),
                           payload.get("enrollment_id"))
    except PermissionError as error:
        raise HTTPException(401, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error



@router.get("/api/nodes")
def nodes():
    live = {item.get("node_name"): item for item in workers()}
    # #442 D9: the version a node runs is the one it reports, not the one it enrolled with.
    return [_node_context({**node, "runtime": live.get(node["node_id"]),
             "version": (live.get(node["node_id"]) or {}).get("version") or node.get("version"),
             "status": (live.get(node["node_id"]) or {}).get("status", "OFFLINE")})
            for node in registered_nodes()]


def _module_registry():
    from core.workflow.runtime import module_runtime
    runtime = module_runtime()
    if runtime is None:
        raise HTTPException(409, "Module platform is not available")
    return runtime.modules


@router.get("/api/nodes/module-registry")
def module_registry():
    """Nodes, module definitions, node/module instances, placement and conflicts."""
    return _module_registry().snapshot()


@router.put("/api/nodes/module-registry/placement/{module_id}")
async def module_placement(module_id: str, request: Request):
    # Non-GET /api/nodes/* is administrator-only in the auth middleware.
    payload = await request.json()
    from core.module.catalog import SYSTEM_COMPONENTS, check_placement
    from core.module.gateway import audit
    if module_id in SYSTEM_COMPONENTS:
        audit("module.placement", "denied", module=module_id, nodes=payload.get("node_ids"),
              reason="System component is deployed and updated with the Vertep release")
        raise HTTPException(409, "System component is deployed and updated with the Vertep release")
    try:
        node_ids = payload.get("node_ids")
        if isinstance(node_ids, list) and all(isinstance(node, str) for node in node_ids):
            # A node that cannot run the module is refused with the reason (#496).
            check_placement(_module_registry(), module_id, node_ids)
        result = _module_registry().set_placement(module_id, node_ids)
    except ValueError as error:
        # A refused placement is audited too (#523), e.g. LAB on a production node.
        audit("module.placement", "denied", module=module_id, nodes=payload.get("node_ids"), reason=str(error))
        raise HTTPException(422, str(error)) from error
    audit("module.placement", "allowed", module=module_id, nodes=result["node_ids"])
    return result


@router.put("/api/nodes/module-registry/approval/{module_id}")
async def module_permission_approval(module_id: str, request: Request):
    """Administrator approves the exact declared permission set (new or expanded)."""
    from core.module.gateway import audit
    payload = await request.json()
    try:
        result = _module_registry().approve_permissions(module_id, payload.get("permissions"))
    except ValueError as error:
        audit("module.approval", "denied", module=module_id, reason=str(error))
        raise HTTPException(422, str(error)) from error
    audit("module.approval", "allowed", module=module_id, permissions=result["permissions"],
          actor=(getattr(request.state, "vertep_identity", None) or [None])[0])
    return result


@router.put("/api/nodes/module-registry/secrets/{module_id}")
async def module_secret_values(module_id: str, request: Request):
    """Store values for a module's declared secret references in the platform store."""
    from core.module.gateway import audit, store_module_secrets
    payload = await request.json()
    try:
        names = store_module_secrets(_module_registry(), module_id, payload.get("secrets"))
    except ValueError as error:
        audit("module.secrets.store", "denied", module=module_id)
        raise HTTPException(422, str(error)) from error
    audit("module.secrets.store", "allowed", module=module_id, names=names)
    return {"module_id": module_id, "stored": names}


@router.get("/api/nodes/module-catalog")
def module_catalog():
    """Modules x nodes with state, readiness and honest compatibility reasons (#496)."""
    from core.workflow.runtime import module_runtime
    from core.module.catalog import catalog
    runtime = module_runtime()
    if runtime is None:
        raise HTTPException(409, "Module platform is not available")
    return catalog(runtime)


@router.get("/api/nodes/module-registry/audit")
def module_audit(request: Request):
    from core.module.gateway import read_audit
    _require_admin(request)
    return {"events": read_audit()}


def _lifecycle():
    from core.workflow.runtime import module_runtime
    runtime = module_runtime()
    if runtime is None:
        raise HTTPException(409, "Module platform is not available")
    return runtime.lifecycle


def _require_admin(request: Request) -> str:
    identity = getattr(request.state, "vertep_identity", None)
    if not identity or identity[1] != "admin":
        raise HTTPException(403, "Administrator role required")
    return identity[0]


@router.get("/api/nodes/module-registry/lifecycle")
def module_lifecycle_records():
    return {"modules": [{key: record.get(key) for key in ("module_id", "version", "state")}
                        | {"previous_version": (record.get("previous") or {}).get("version")}
                        for record in _lifecycle().records().values()]}


@router.post("/api/nodes/module-registry/lifecycle/{action}")
def module_lifecycle_action(action: str, request: Request, payload: dict = Body(default_factory=dict)):
    """install | activate | deactivate | update | rollback | uninstall (administrator only).

    Synchronous on purpose: drain and self-test wait for Worker reports, which
    must keep flowing through the event loop meanwhile.
    """
    from core.module.gateway import audit
    from core.module.lifecycle import LifecycleError
    actor = _require_admin(request)
    lifecycle = _lifecycle()
    module_id = str(payload.get("module_id", ""))
    operations = {
        "install": lambda: (lifecycle.install_bundled(str(payload["bundled"])) if payload.get("bundled")
                            else lifecycle.install(payload.get("package") or {})),
        "activate": lambda: lifecycle.activate(module_id),
        "deactivate": lambda: lifecycle.deactivate(module_id),
        "update": lambda: lifecycle.update(payload.get("package") or {}, confirmed=payload.get("confirm") is True),
        "rollback": lambda: lifecycle.rollback(module_id),
        "uninstall": lambda: lifecycle.uninstall(module_id, confirmed=payload.get("confirm") is True),
        # #513/#515: manual rollback to a suitable point (later writes lost only when confirmed),
        # run by the Update Manager so it is serialized and journalled as an UPDATE operation.
        "rollback_point": lambda: _update_manager().rollback_to_point(
            module_id, str(payload.get("operation", "")), accept_data_loss=payload.get("accept_data_loss") is True,
            actor=actor),
        "purge": lambda: lifecycle.purge(module_id, confirmed=payload.get("confirm") is True),
    }
    if action not in operations:
        raise HTTPException(404, "Unknown module lifecycle action")
    from core.module.catalog import SYSTEM_COMPONENTS
    if module_id in SYSTEM_COMPONENTS or str(payload.get("bundled", "")) in SYSTEM_COMPONENTS:
        raise HTTPException(409, "System component is deployed and updated with the Vertep release")
    try:
        result = operations[action]()
    except (LifecycleError, ValueError, KeyError) as error:
        audit("module.lifecycle", "failed", operation=action, module=module_id or None, actor=actor, reason=str(error))
        raise HTTPException(409, f"Module lifecycle action failed: {error}") from error
    if result.get("ok") is False:
        # A rollback whose restored version failed its check (#515): a failure with its operation id.
        from fastapi.responses import JSONResponse
        audit("module.lifecycle", "failed", operation=action, module=result.get("module_id"), actor=actor,
              reason=result.get("error"))
        return JSONResponse(status_code=409, content={**result, "detail": result.get("error")})
    audit("module.lifecycle", "allowed", operation=action, module=result.get("module_id"), actor=actor, state=result.get("state"))
    return result


def _advisories() -> list[dict]:
    """Signed advisory feed (#511): a local copy in the config root or the configured https URL."""
    import json as _json
    from core.first_run import config_root
    from core.module.sources import _default_fetch, verify_advisories
    local = config_root() / "module-advisories.json"
    if local.is_file():
        return verify_advisories(_json.loads(local.read_text(encoding="utf-8")))
    url = os.getenv("VERTEP_MODULE_ADVISORIES_URL", "")
    return verify_advisories(_json.loads(_default_fetch(url))) if url else []


def _module_sources():
    from core.module.sources import ModuleSources
    from core.version import application_version
    return ModuleSources(_lifecycle(), core_version=application_version(), advisories=_advisories)


@router.post("/api/nodes/module-registry/sources/{action}")
def module_source_action(action: str, request: Request, payload: dict = Body(default_factory=dict)):
    """assess | install | update from the Module Registry or a GitHub URL (#511, administrator only).

    ``assess`` installs nothing; install/update need the approved access profile shown by assess.
    """
    from core.module.catalog import SYSTEM_COMPONENTS
    from core.module.gateway import audit
    from core.module.lifecycle import LifecycleError
    from core.module.sources import SourceError
    actor = _require_admin(request)
    module_id = str(payload.get("module_id", ""))
    try:
        sources = _module_sources()
        operations = {
            "assess": lambda: sources.assess(payload.get("source"), module_id, payload.get("version")),
            "install": lambda: sources.install(payload.get("source"), module_id, payload.get("version"),
                                               approved_profile=payload.get("approved_profile")),
            "update": lambda: sources.update(module_id, payload.get("version"),
                                             approved_profile=payload.get("approved_profile"),
                                             source=payload.get("source")),
        }
        if action not in operations:
            raise HTTPException(404, "Unknown module source action")
        if action in {"install", "update"} and module_id in SYSTEM_COMPONENTS:
            audit("module.source", "failed", operation=action, module=module_id, actor=actor,
                  reason="System component is deployed and updated with the Vertep release")
            raise HTTPException(409, "System component is deployed and updated with the Vertep release")
        result = operations[action]()
    except (SourceError, LifecycleError, ValueError, KeyError, OSError) as error:
        audit("module.source", "failed", operation=action, module=module_id or None, actor=actor, reason=str(error))
        raise HTTPException(409, f"Module source action failed: {error}") from error
    audit("module.source", "allowed", operation=action, module=module_id, actor=actor,
          version=result.get("version"), profile=result.get("profile"))
    return result


def _agent_request_status(request_id: str) -> dict | None:
    """The Update Agent's final status of exactly this request (#512), else None (still running)."""
    from core.update_manager import update_status
    status = update_status()
    return status if status.get("request_id") == request_id else None


def _update_manager():
    """#512: the platform Update Manager with the production checks."""
    import httpx
    from core.module.update_manager import UpdateManager
    from core.state import store
    from core.update_manager import request_update
    from core.version import application_version
    from core.workflow.runtime import module_runtime
    runtime = module_runtime()
    lifecycle, registry = runtime.lifecycle, runtime.modules
    sources = _module_sources()

    def package_for(module_id: str, version: str) -> dict:
        record = lifecycle.record(module_id) or {}
        if (record.get("version") == version
                and isinstance(record.get("package"), dict)
                and "bundled" not in record["package"]):
            return record["package"]
        data = sources.cache.get(module_id, version)
        if data is None:
            pin = sources.pin(module_id)
            if pin is None:
                raise ValueError(f"No verified package of {module_id} {version} in the CORE cache")
            from core.module.sources import parse_source
            _, data, _ = sources._fetch(parse_source(pin["source"]), module_id, version)
            sources.cache.put(module_id, version, data)
        return json.loads(data)

    def health(module_id: str, node_id: str, version: str) -> dict:
        instance = next((i for i in registry.instances(module_id) if i.node_id == node_id), None)
        installed = lifecycle.record(module_id)
        instance_matches = bool(instance and installed and installed["version"] == instance.manifest.version == version
                                and instance.manifest.kind == lifecycle._manifest(installed).kind)
        checks = {"container": bool(instance_matches and instance.reported_ready)}
        try:
            # The claimed endpoint is on the internal node/module network, like the Worker probe.
            checks["api"] = bool(instance_matches and instance.endpoint and httpx.get(
                f"{instance.endpoint}/health", timeout=5, trust_env=False,
            ).status_code == 200)
        except httpx.HTTPError:
            checks["api"] = False
        manifest = instance.manifest if instance else None
        checks["database"] = not (manifest and manifest.migrations) or bool(
            lifecycle.database is not None and lifecycle.database.exists(module_id))
        checks["dependencies"] = bool(instance) and not [r for r in instance.reasons if "depend" in r]
        return checks

    def node_online(node_id: str) -> bool:
        return (store.workers.get(node_id) or {}).get("status") not in {None, "OFFLINE", "REVOKED"}

    return UpdateManager(lifecycle.root, lifecycle,
                         placement=lambda module_id: registry.placement.placement.get(module_id, []),
                         package_for=package_for, core_version=application_version,
                         # #512: the agent installs exactly the version of the approved plan.
                         request_core_update=lambda version: request_update("update", target_version=version),
                         core_request_status=_agent_request_status,
                         health=health, node_online=node_online)


@router.post("/api/nodes/module-registry/updates/plan")
def module_update_plan(request: Request, payload: dict = Body(default_factory=dict)):
    """Plan concrete versions, dependency stages and nodes; nothing runs before approval (#512)."""
    from core.module.gateway import audit
    from core.module.lifecycle import LifecycleError
    from core.module.update_manager import PlanError
    actor = _require_admin(request)
    try:
        plan = _update_manager().plan(dict(payload.get("targets") or {}), payload.get("core_version"))
    except (PlanError, LifecycleError, ValueError, KeyError) as error:
        raise HTTPException(409, f"Update plan refused: {error}") from error
    audit("module.update.plan", "allowed", actor=actor, plan=plan["id"])
    return plan


@router.get("/api/nodes/module-registry/updates/recommendations")
def module_update_recommendations(request: Request, refresh: bool = False, probe: bool = False):
    """#515 / #553 AC5: newer stable releases found in pinned sources, with compatibility and risk.

    Ordinary GET returns cached recommendations immediately without blocking
    network I/O; pass ``?refresh=true`` (or ``?probe=true``) to start a
    bounded background scan and poll the cache on subsequent GETs.
    """
    _require_admin(request)
    return _module_sources().recommendations_snapshot(refresh=bool(refresh or probe), background=True)


@router.get("/api/nodes/module-registry/updates")
def module_update_plans(request: Request):
    _require_admin(request)
    manager = _update_manager()
    plans = [plan for plan in manager.plans() if not manager.outdated(plan)]
    # The Web UI reverses this chronological list to display the newest plan first.
    return {"plans": sorted(plans, key=lambda plan: (plan.get("created_at") or 0, plan["id"]))}


@router.post("/api/nodes/module-registry/updates/{plan_id}/{action}")
def module_update_action(plan_id: str, action: str, request: Request):
    """approve | execute an update plan (administrator only); execute runs in the background."""
    import threading
    from core.module.gateway import audit
    from core.module.update_manager import OUTDATED, PlanError
    actor = _require_admin(request)
    manager = _update_manager()
    try:
        if action == "approve":
            plan = manager.approve(plan_id, actor)
        elif action == "execute":
            plan = manager.get(plan_id)
            if plan["status"] not in {"APPROVED", "WAITING_CORE"}:
                raise PlanError("Only an approved plan is executed")
            if manager.outdated(plan):
                raise PlanError(OUTDATED)
            threading.Thread(target=manager.execute, args=(plan_id,), daemon=True).start()
        else:
            raise HTTPException(404, "Unknown update plan action")
    except PlanError as error:
        raise HTTPException(409, f"Update plan action failed: {error}") from error
    audit("module.update", "allowed", actor=actor, plan=plan_id, operation=action)
    return manager.get(plan_id)


@router.post("/api/nodes/module-registry/advisories/enforce")
def module_advisories_enforce(request: Request):
    """Apply the signed advisory feed now: confirmed critical threats block at once (#511)."""
    from core.module.gateway import audit
    from core.module.sources import SourceError
    actor = _require_admin(request)
    try:
        blocked = _module_sources().enforce()
    except (SourceError, OSError, ValueError) as error:
        raise HTTPException(409, f"Advisory feed refused: {error}") from error
    for item in blocked:
        audit("module.block", "allowed", module=item["module_id"], actor=actor, advisory=item["advisory"])
    return {"blocked": blocked}


@router.get("/api/nodes/module-registry/rollback-points/{module_id}")
def module_rollback_points(module_id: str, request: Request):
    """#513: verified points with version, copy date and whether the package is available."""
    _require_admin(request)
    return {"module_id": module_id, "points": _lifecycle().rollback_points(module_id)}


@router.get("/api/nodes/module-registry/archives")
def module_archives(request: Request):
    _require_admin(request)
    return {"archives": _lifecycle().archives()}


@router.get("/api/nodes/module-registry/archives/{name}")
def module_archive_download(name: str, request: Request):
    from fastapi.responses import FileResponse
    from core.module.gateway import audit
    actor = _require_admin(request)
    path = _lifecycle().root / "archives" / name
    if "/" in name or not name.endswith(".tar") or not path.is_file():
        raise HTTPException(404, "Module archive not found")
    audit("module.archive.download", "allowed", archive=name, actor=actor)
    return FileResponse(path, media_type="application/x-tar", filename=name)


@router.post("/api/nodes/module-registry/archives/{name}/restore")
def module_archive_restore(name: str, request: Request):
    from core.module.gateway import audit
    from core.module.lifecycle import LifecycleError
    actor = _require_admin(request)
    path = _lifecycle().root / "archives" / name
    if "/" in name or not name.endswith(".tar") or not path.is_file():
        raise HTTPException(404, "Module archive not found")
    try:
        result = _lifecycle().restore_archive(path)
    except (LifecycleError, ValueError) as error:
        audit("module.archive.restore", "failed", archive=name, actor=actor, reason=str(error))
        raise HTTPException(409, f"Module lifecycle action failed: {error}") from error
    audit("module.archive.restore", "allowed", archive=name, actor=actor, module=result["module_id"])
    return result


@router.put("/api/nodes/module-registry/profile/{node_id}")
async def module_node_profile(node_id: str, request: Request):
    payload = await request.json()
    if node_id not in {node["node_id"] for node in registered_nodes()}:
        raise HTTPException(404, "Node not found")
    try:
        return _module_registry().set_node_profile(node_id, str(payload.get("environment", "")),
                                                   str(payload.get("isolation", "")))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/api/nodes/{node_id}")
def node_detail(node_id: str):
    from datetime import datetime
    live = None
    for worker in store.load_workers():
        if worker.get("node_id") == node_id or worker.get("node_name") == node_id:
            live = worker
            break
    registry = {node["node_id"]: node for node in registered_nodes()}
    record = registry.get(node_id, {})
    if not record and not live:
        raise HTTPException(404, "Node not found")
    merged = {**(record or {}), **(live or {})}
    if record:
        merged["allowed_capabilities"] = list(record.get("capabilities") or [])
    if live:
        merged["runtime"] = live
        merged["status"] = live.get("status", "OFFLINE")
        merged["certificate_serial"] = record.get("certificate_serial")
        merged["certificate_expires_at"] = record.get("certificate_expires_at")
        merged["credential_generation"] = record.get("credential_generation")
        merged["registered_at"] = record.get("registered_at")
        merged["revoked_at"] = record.get("revoked_at")
    # The durable self-test result in the registry is authoritative for runtime
    # readiness; a heartbeat without self-test must not advertise the node as ready.
    merged["runtime_status"] = (record.get("runtime_status")
                                or merged.get("runtime_status") or "PENDING_SELF_TEST")
    merged.setdefault("status", "OFFLINE")
    merged.setdefault("capabilities", [])
    merged.setdefault("hardware", {})
    merged.setdefault("runtime_status", "PENDING_SELF_TEST")
    merged.setdefault("self_test_capabilities", [])
    merged.setdefault("last_self_test_at", None)
    # Fleet contract: expose transient control/update fields inside a single
    # `update_state` envelope, mirroring the `/api/workers` listing shape so the
    # (detail, listing) digests never drift apart.
    merged["update_state"] = {
        "desired_state": merged.pop("desired_state", None),
        "update_target_version": merged.pop("update_target_version", None),
        "rollback_target_version": merged.pop("rollback_target_version", None),
        "self_test_requested_at": merged.pop("self_test_requested_at", None),
        "restart_operation_id": merged.pop("restart_operation_id", None),
        "restart_ack": merged.pop("restart_ack", None),
    }
    return _node_context(merged)


@router.put("/api/nodes/{node_id}/capabilities")
async def update_node_capabilities(node_id: str, request: Request):
    """Administrator enables or disables discovered capabilities for a node (#567)."""
    from core.module.gateway import audit
    from ..node_registry import set_node_capabilities

    actor = _require_admin(request)
    payload = await request.json()
    allowed = payload.get("allowed_capabilities") if isinstance(payload, dict) else None
    if not isinstance(allowed, list) or len(allowed) > 64 or any(not isinstance(item, str) for item in allowed):
        raise HTTPException(422, "Invalid allowed_capabilities payload")
    try:
        record = set_node_capabilities(node_id, allowed)
    except KeyError as error:
        raise HTTPException(404, "Node is missing or revoked") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    worker = store.workers.get(node_id) or next(
        (item for item in store.load_workers() if item.get("node_id") == node_id or item.get("node_name") == node_id),
        None,
    )
    if worker is not None:
        detected = set(worker.get("detected_capabilities") or [])
        approved = set(record["capabilities"])
        effective = detected & approved
        attested = set(worker.get("tested_capabilities") or [])
        worker["allowed_capabilities"] = sorted(approved)
        worker["capabilities"] = sorted(effective)
        worker["tested_capabilities"] = sorted(effective & attested)
        worker["system_only"] = not bool(approved)
        if worker["system_only"]:
            worker["supported_tasks"] = []
        if effective - attested:
            worker["self_test_requested_at"] = utc_now()
        store.save_worker(worker)
    audit("node.capabilities", "allowed", node=node_id, actor=actor, allowed_capabilities=record["capabilities"])
    return node_detail(node_id)


@router.post("/api/nodes/{node_id}/actions")
def control_node(node_id: str, command: NodeAction):
    worker = store.workers.get(node_id)
    if not worker:
        worker = next((item for item in store.load_workers()
                       if item.get("node_id") == node_id or item.get("node_name") == node_id), None)
    if not worker:
        raise HTTPException(404, "Worker runtime is not available")
    timestamp = utc_now()
    if command.action == "drain":
        worker["desired_state"] = "DRAINING"
        if worker.get("status") != "BUSY" and not worker.get("current_task"):
            worker["status"] = "DRAINING"
    elif command.action == "resume":
        if worker.get("desired_state") == "QUARANTINED":
            raise HTTPException(409, "Quarantined worker must be explicitly unquarantined")
        worker.pop("desired_state", None)
        worker["status"] = "READY" if (worker.get("self_test") or {}).get("status") in USABLE_SELF_TEST else "ERROR"
    elif command.action == "quarantine":
        worker.update({"desired_state": "QUARANTINED", "status": "QUARANTINED"})
    elif command.action == "unquarantine":
        if worker.get("desired_state") != "QUARANTINED":
            raise HTTPException(409, "Worker is not quarantined")
        worker.pop("desired_state", None)
        if (worker.get("self_test") or {}).get("status") in USABLE_SELF_TEST:
            worker["status"] = "READY"
        else:
            # Unknown readiness after quarantine: force a fresh self-test.
            worker["status"] = "SELF_TESTING"
            worker["self_test_requested_at"] = timestamp
    elif command.action == "self-test":
        if worker.get("status") == "BUSY":
            raise HTTPException(409, "Busy worker cannot start a self-test")
        worker["self_test_requested_at"] = timestamp
        worker["status"] = "SELF_TESTING"
    elif command.action == "rotate":
        from ..node_registry import rotate_node_credentials
        try:
            rotate_node_credentials(node_id)
        except KeyError as error:
            raise HTTPException(404, "Node is missing or revoked") from error
    elif command.action == "disable":
        worker.update({"desired_state": "DISABLED", "status": "OFFLINE"})
    elif command.action == "enable":
        worker.pop("desired_state", None)
        worker["status"] = "READY" if (worker.get("self_test") or {}).get("status") in USABLE_SELF_TEST else "ERROR"
    elif command.action == "restart":
        worker["desired_state"] = "RESTARTING"
        worker["status"] = "UPDATING"
        worker["restart_operation_id"] = uuid.uuid4().hex
        worker["restart_previous_instance_id"] = worker.get("runtime_instance_id")
    elif command.action == "logs":
        pass
    elif command.action == "update":
        worker["desired_state"] = "UPDATING"
        worker["status"] = "UPDATING"
    elif command.action == "revoke":
        try:
            return revoke_node(node_id)
        except KeyError as error:
            raise HTTPException(404, "Node is missing or revoked") from error
    else:
        raise HTTPException(400, f"Unsupported action: {command.action}")
    worker["state_reason"] = command.reason
    worker["state_changed_at"] = timestamp
    store.save_worker(worker)
    return worker



def _withdraw_modules(node_id: str) -> None:
    from core.workflow.runtime import module_runtime
    runtime = module_runtime()
    if runtime is not None:
        runtime.revoke_node(node_id)


@router.post("/api/nodes/{node_id}/revoke")
def disable_node(node_id: str):
    try:
        record = revoke_node(node_id)
        _withdraw_modules(node_id)
        worker = store.workers.get(node_id)
        if worker:
            worker.update({"status": "REVOKED", "runtime_status": "REVOKED", "tested_capabilities": [],
                "desired_state": "REVOKED", "revoked_at": record.get("revoked_at")})
            store.save_worker(worker)
        return record
    except KeyError:
        # Fleet member known only to the runtime store (e.g. enrolled-then-offboarded
        # before a registry record materialised): remove it from active fleet control.
        worker = next((item for item in store.load_workers()
                       if item.get("node_id") == node_id or item.get("node_name") == node_id), None)
        if not worker:
            raise HTTPException(404, "Node not found")
        worker.update({"status": "REVOKED", "desired_state": "REVOKED", "revoked_at": utc_now()})
        store.save_worker(worker)
        _withdraw_modules(node_id)
        return {key: value for key, value in worker.items() if key != "secret_hash"}



@router.post("/api/nodes/{node_id}/renew")
async def renew_node_credentials(node_id: str, request: Request):
    if not _valid_worker_request(node_id, request):
        raise HTTPException(401, "Node credentials are not valid")
    payload = await request.json()
    try:
        return renew_node(node_id, str(payload.get("csr", "")))
    except KeyError as error:
        raise HTTPException(404, "Node is missing or revoked") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/api/nodes/{node_id}/token")
async def refresh_node_token(node_id: str, request: Request):
    """A new short-lived node JWT (``NODE_TOKEN_TTL_SECONDS``, 24 h) for the node's long-lived
    secret, under mTLS with its certificate. Before this a Worker kept the JWT of its enrollment
    and was refused (401) by every call a day later (#442 D12). An expiring JWT cannot mint
    a new one: only the secret can."""
    from ..node_registry import issue_node_token
    if "." in request.headers.get("x-vertep-token", "") or not _valid_worker_request(node_id, request):
        raise HTTPException(401, "Node credentials are not valid")
    node = next((item for item in registered_nodes() if item.get("node_id") == node_id
                 and not item.get("revoked_at") and item.get("status") != "REVOKED"), None)
    if node is None:
        raise HTTPException(404, "Node is missing or revoked")
    return {"jwt": issue_node_token(node_id, int(node.get("credential_generation") or 1))}


@router.post("/api/nodes/{node_id}/self-test")
async def submit_node_self_test(node_id: str, request: Request):
    """Record a worker self-test result, separating enrollment from runtime readiness."""
    if not _valid_worker_request(node_id, request):
        raise HTTPException(401, "Node credentials are not valid")
    payload = await request.json()
    if not isinstance(payload, dict) or set(payload) - {"status", "capabilities"}:
        raise HTTPException(422, "Invalid self-test payload")
    status = str(payload.get("status", "")).lower()
    capabilities = payload.get("capabilities") or []
    if (status not in {"passed", "failed"} or not isinstance(capabilities, list)
            or len(capabilities) > 32 or any(not isinstance(item, str) for item in capabilities)):
        raise HTTPException(422, "Invalid self-test payload")
    from ..dispatcher import current_tested_capabilities, worker_self_test_fresh
    from ..node_registry import _node_record

    node = _node_record(node_id)
    if not node or node.get("revoked_at") or node.get("status") == "REVOKED":
        raise HTTPException(404, "Node is missing or revoked")
    live = store.workers.get(node_id)
    if live is None:
        live = next((item for item in store.load_workers() if item.get("node_name") == node_id), None)
    if status == "passed" and (not live or not worker_self_test_fresh(live)):
        raise HTTPException(409, "A fresh module-aware Worker heartbeat is required")
    attested = (set(capabilities) & set(node.get("capabilities") or []) & current_tested_capabilities(live)
                if status == "passed" else set())
    try:
        record = record_self_test(node_id, status, sorted(attested))
    except KeyError as error:
        raise HTTPException(404, "Node is missing or revoked") from error
    if live:
        live["runtime_status"] = record["runtime_status"]
        live["self_test_capabilities"] = record["self_test_capabilities"]
        if status == "failed":
            live["self_test"] = {"status": "FAILED", "checked_at": record["last_self_test_at"],
                                 "module_results": {}}
        live["tested_capabilities"] = sorted(attested)
        store.save_worker(live)
    return record
