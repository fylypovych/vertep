"""Settings, integrations and logo routes for the Vertep CORE web application."""
import asyncio
import os

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.responses import JSONResponse

from ..first_run import config_root, integration_secret_status, set_integration_secret
from ..logging_config import secret_redact
from ..models import IntegrationSecretUpdate
from ..provider_switch import ProviderSwitchError, switch_provider
from adapters.providers import provider_matrix

router = APIRouter()

#: slot backend -> (endpoint env, its default, model env, its default, key envs)
_CONNECTIONS = {
    "ollama": ("OLLAMA_URL", "http://localhost:11434", "OLLAMA_MODEL", "llama3.2", ()),
    "openai": ("OPENAI_BASE_URL", "https://api.openai.com/v1", "OPENAI_MODEL", "gpt-4o-mini",
               ("OPENAI_API_KEY", "LLM_API_KEY")),
    "piper": ("PIPER_URL", "", "PIPER_MODEL", "", ()),
    "kokoro": ("KOKORO_URL", "", "KOKORO_MODEL", "kokoro", ("KOKORO_API_KEY",)),
    "espeak-ng": ("TTS_URL", "", "", "", ()),
    "faster-whisper": ("STT_URL", "", "STT_MODEL", "", ()),
    "musetalk": ("MUSETALK_URL", "", "", "", ()),
    "vertep-worker": ("COMFYUI_URL", "", "COMFYUI_CHECKPOINT", "", ()),
    "comfyui-distributed": ("COMFYUI_DISTRIBUTED_URL", "", "COMFYUI_CHECKPOINT", "",
                            ("COMFYUI_DISTRIBUTED_TOKEN",)),
}


def _connection(backend: str) -> dict | None:
    """Address, model and key presence of a backend; the key itself never leaves CORE."""
    from ..engine_config import _url_identity

    if backend not in _CONNECTIONS:
        return None
    url_env, url_default, model_env, model_default, key_envs = _CONNECTIONS[backend]
    return {
        # Only scheme, host and port: a URL can carry credentials.
        "endpoint": _url_identity(os.getenv(url_env) or (os.getenv("TTS_URL") if backend == "piper" else "")
                                  or url_default) or None,
        "model": (os.getenv(model_env) or model_default or None) if model_env else None,
        "key_required": bool(key_envs),
        "key_set": any(os.getenv(name) for name in key_envs),
    }


@router.get("/api/settings/providers")
def provider_backends(probe: bool = False, refresh: bool = False):
    """Active backend matrix (Settings → Движки обробки).

    Issue #181.3: the matrix is accompanied by the activation evidence of the
    nodes that run the tasks.  A backend that a node could not activate is
    reported as a failed activation instead of a success, so the UI never shows
    a provider as effective while the node executing the tasks still uses the
    previous one.

    Issue #553 AC5: ordinary GET computes the matrix once from local config and
    cached state without blocking network probes; ``?probe=true`` / ``?refresh=true``
    performs a live refresh.
    """
    from ..provider_switch import provider_activation, worker_provider_acks
    from ..read_cache import nonblocking_provider_matrix, slot_mismatches

    raw_matrix = nonblocking_provider_matrix(probe=bool(probe or refresh))
    current = provider_activation()
    matrix = {slot: dict(entry) for slot, entry in raw_matrix.items()}
    active_slot = current.get("slot")
    if active_slot in matrix and current.get("status") in {"APPLYING", "AWAITING_WORKER"}:
        matrix[active_slot] = {
            **matrix[active_slot],
            "selected_backend": matrix[active_slot].get("backend"),
            "backend": current.get("previous_backend"),
            "configured": current.get("previous_configured"),
            "activation_status": current["status"],
        }
    for entry in matrix.values():
        entry["connection"] = _connection(str(entry.get("backend") or ""))
    acks = worker_provider_acks()
    activation: dict[str, dict] = {}
    for slot in matrix:
        mismatches = slot_mismatches(raw_matrix, slot, acks)
        activation[slot] = {"ok": not mismatches, "mismatches": mismatches}
        if active_slot == slot and current.get("status") in {"AWAITING_WORKER", "APPLYING"}:
            activation[slot].update({"ok": False, "status": current["status"]})
    return {"matrix": matrix, "worker_acks": acks,
            "worker_activation": activation, "activation": current}


@router.get("/api/settings/video-engine")
def effective_video_engine(probe: bool = False, refresh: bool = False):
    """Effective video-engine configuration (Issue #122 P7, #553 AC5).

    ``selected``, ``effective`` and ``config_revision`` are returned together so a
    caller can prove they describe one and the same engine. No secret value is ever
    exposed: only the reference of the secret the engine uses. ``probe=true`` (or
    ``refresh=true``) additionally verifies readiness on the actual runtime;
    ordinary GET never performs blocking network probes.
    """
    from ..provider_switch import provider_activation
    from ..read_cache import nonblocking_video_engine_config

    activation = provider_activation()
    result = nonblocking_video_engine_config(probe=bool(probe or refresh))
    if activation.get("slot") == "video_engine" and activation.get("status") in {"APPLYING", "AWAITING_WORKER"}:
        result.update({"effective": activation.get("previous_backend"), "agree": False,
            "ready": False, "reason": "worker_activation_pending"})
    return {**result, "worker_activation": activation}


@router.get("/api/settings/publishing")
def get_publishing_settings():
    from ..publishing_settings import publishing_settings
    return publishing_settings()


@router.get("/api/settings/dispatch")
def get_dispatch_settings():
    from ..turns import dispatch_policy
    return dispatch_policy()


@router.put("/api/settings/dispatch")
def put_dispatch_settings(payload: dict, request: Request):
    from ..module.gateway import audit
    from ..turns import save_dispatch_policy
    try:
        updated = save_dispatch_policy(payload)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    identity = getattr(request.state, "vertep_identity", None)
    audit("dispatch.policy", "updated", actor=identity[0] if identity else None, policy=updated)
    return updated


@router.put("/api/settings/publishing")
def put_publishing_settings(payload: dict):
    from ..publishing_settings import save_publishing_settings
    try:
        return save_publishing_settings(str(payload.get("public_url") or ""))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@router.get("/api/settings/request-limit")
def get_request_limit():
    from ..request_limit import request_limit_settings
    return request_limit_settings()


@router.put("/api/settings/request-limit")
def put_request_limit(payload: dict, request: Request):
    from ..module.gateway import audit
    from ..request_limit import FILE_LIMITS, save_request_limit
    try:
        updated = save_request_limit(payload.get("max_request_mb"),
                                     {name: payload[name] for name in FILE_LIMITS if name in payload})
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    identity = getattr(request.state, "vertep_identity", None)
    audit("settings.request_limit", "updated", actor=identity[0] if identity else None, limit_mb=updated["max_request_mb"],
          file_mb=updated["max_file_mb"], knowledge_mb=updated["max_knowledge_mb"])
    return updated


@router.get("/api/settings/workflow-mode")
def get_workflow_mode():
    from ..workflow.mode import workflow_mode_state
    return workflow_mode_state()


@router.post("/api/settings/workflow-mode")
def post_workflow_mode(payload: dict):
    from ..workflow.mode import set_workflow_mode
    try:
        return set_workflow_mode(str(payload.get("mode") or ""))
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.get("/api/settings/lab-panel")
def get_lab_panel(request: Request):
    """#491 L2: the optional connection to the separate LAB panel («Лабораторія» entry).
    The address is the administrator's, like /api/lab/panel."""
    identity = getattr(request.state, "vertep_identity", None)
    if not identity or identity[1] != "admin":
        raise HTTPException(403, "Administrator role required")
    from ..lab_identity import panel_url
    return {"url": panel_url() or None}


@router.get("/api/settings/share")
def get_share_settings():
    from ..share_settings import share_settings
    return share_settings()


@router.put("/api/settings/share")
def put_share_settings(payload: dict):
    from ..share_settings import save_share_settings
    try:
        return save_share_settings(payload)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
@router.put("/api/settings/lab-panel")
def put_lab_panel(payload: dict, request: Request):
    from ..lab_identity import set_panel_url
    from ..module.gateway import audit
    try:
        url = set_panel_url(str(payload.get("url") or ""))
    except ValueError as error:
        raise HTTPException(422, "Invalid LAB panel address") from error
    identity = getattr(request.state, "vertep_identity", None)
    audit("lab.panel", "updated" if url else "cleared", actor=identity[0] if identity else None)
    return {"url": url or None}


@router.post("/api/settings/providers/{slot}")
def switch_provider_backend(slot: str, payload: dict):
    """Switch one provider slot with persist → apply → verify → rollback.

    The system-state guard for this write is the existing ``configuration`` rule applied
    to ``/api/settings`` in :mod:`core.app`; the read model advertises the same rule as
    ``change_allowed`` so Settings can disable the control instead of only explaining a
    refusal after it. For the video engine an ``endpoint`` may be supplied with the same
    apply → verify → rollback flow (Issue #122 P8).
    """
    actor = str(payload.get("actor") or "").strip()[:120] or f"web:settings:{slot}"
    endpoint = payload.get("endpoint")
    if slot == "video_engine" and payload.get("runtime") == "local":
        # The runtime shipped with Vertep: its address is known and its key is generated
        # by Vertep, so the operator supplies neither (#456).
        from ..engine_config import LOCAL_ENGINE_RUNTIMES, local_runtime_state
        backend = str(payload.get("backend") or "")
        state = local_runtime_state(backend)
        if backend not in LOCAL_ENGINE_RUNTIMES or not state.get("supported"):
            raise HTTPException(422, "Engine has no local runtime")
        if not state["available"]:
            raise HTTPException(409, "Local engine runtime is not available on this server")
        if state["deploying"] or not state["in_plan"]:
            from .system import _read_optional_json, request_core_deployment
            current = _read_optional_json(config_root() / "deployment-plan.json")
            runtimes = sorted(set(current.get("engine_runtimes", [])) | {LOCAL_ENGINE_RUNTIMES[backend]})
            deployment = request_core_deployment(
                current.get("selected_modules", []), runtimes)
            return JSONResponse({"state": "RUNTIME_DEPLOYING", "deployment": deployment,
                                 "local_runtime": local_runtime_state(backend)}, status_code=202)
        endpoint = state["endpoint"]
    try:
        result = switch_provider(
            slot,
            str(payload.get("backend") or ""),
            actor=actor,
            endpoint=str(endpoint) if endpoint is not None else None,
        )
        from ..provider_switch import provider_status_matrix
        result["matrix"] = provider_status_matrix()
        if result.get("worker_activation", {}).get("status") == "AWAITING_WORKER":
            return JSONResponse(result, status_code=202)
        return result
    except ProviderSwitchError as error:
        raise HTTPException(error.status_code, error.message) from error


def _comfyui_applicable() -> bool:
    """#553 AC10: ComfyUI is probed only where it can exist.

    It applies when COMFYUI_URL points at an explicitly configured host, when the applied
    deployment plan has the image module or a ComfyUI service, or when a compatible worker is
    registered. Without any plan (development/tests) the former behaviour is kept.
    """
    explicit = os.getenv("COMFYUI_URL", "").strip().rstrip("/")
    if explicit and explicit not in {"http://comfyui:8188", "http://127.0.0.1:8188", "http://localhost:8188"}:
        return True
    from .system import _read_optional_json
    plan = _read_optional_json(config_root() / "deployment-plan.json")
    if not isinstance(plan, dict) or not plan:
        return True
    services = set(plan.get("services") or [])
    if "image" in plan.get("selected_modules", []) or {"comfyui", "comfyui-amd"} & services:
        return True
    try:
        from ..state import store
        return any({"image_generation", "video_generation"} & set(item.get("capabilities") or [])
                   for item in store.load_workers())
    except Exception:  # noqa: BLE001 - an unreadable registry must not hide a real GPU-capable Worker
        return False


@router.get("/api/integrations")
def integrations():
    endpoints = {
        "ollama": os.getenv("OLLAMA_URL", "http://127.0.0.1:11434") + "/api/tags",
        "comfyui": os.getenv("COMFYUI_URL", "http://127.0.0.1:8188") + "/system_stats",
    }
    result = {}
    for name, endpoint in endpoints.items():
        if name == "comfyui" and not _comfyui_applicable():
            result[name] = {"status": "NOT_DEPLOYED",
                            "detail": "ComfyUI не розгорнуто на цьому вузлі (немає ролі gpu)"}
            continue
        try:
            # These are node-local probes; inherited host proxy settings can
            # both misroute them and require optional SOCKS dependencies.
            with httpx.Client(timeout=3, trust_env=False) as client:
                response = client.get(endpoint)
            result[name] = {"status": "ONLINE", "http_status": response.status_code}
        except (httpx.HTTPError, OSError, ValueError, ImportError) as error:
            # Issue #84: transport errors can embed credentials (proxy URLs with
            # auth, tokens in query strings), so the API must not echo them raw.
            result[name] = {"status": "OFFLINE", "error": secret_redact(str(error))}
    matrix = provider_matrix()
    result["publisher"] = matrix.get("publisher", {}).get("platforms", {})
    return result


@router.get("/api/settings/secrets")
def secret_settings():
    return {"secrets": integration_secret_status(), "values_exposed": False}


@router.put("/api/settings/secrets/{name}")
def update_secret_setting(name: str, payload: IntegrationSecretUpdate):
    try:
        result = {"secrets": set_integration_secret(name, payload.value), "values_exposed": False}
        if name == "money_printer_token":
            from ..provider_switch import reset_provider_registry
            reset_provider_registry()
        if name == "telegram_bot_token":
            from ..telegram_pump import restart_polling
            restart_polling()
        return result
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.delete("/api/settings/secrets/{name}")
def delete_secret_setting(name: str):
    try:
        result = {"secrets": set_integration_secret(name, None), "values_exposed": False}
        if name == "money_printer_token":
            from ..provider_switch import reset_provider_registry
            reset_provider_registry()
        if name == "telegram_bot_token":
            from ..telegram_pump import restart_polling
            restart_polling()
        return result
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/api/settings/logo")
def get_logo():
    logo_path = config_root() / "dashboard-logo.png"
    if not logo_path.is_file():
        raise HTTPException(404, "Logo not found")
    return FileResponse(logo_path, media_type="image/png")


@router.put("/api/settings/logo")
async def put_logo(request: Request):
    content_type = request.headers.get("content-type", "")
    if "image/png" not in content_type and "image/" not in content_type:
        raise HTTPException(422, "Expected image upload")
    body = await request.body()
    if len(body) > 2 * 1024 * 1024:
        raise HTTPException(413, "Logo too large")
    logo_path = config_root() / "dashboard-logo.png"
    await asyncio.to_thread(logo_path.write_bytes, body)  # i.0.0.4.77
    return {"saved": True}


@router.delete("/api/settings/logo")
def delete_logo():
    logo_path = config_root() / "dashboard-logo.png"
    if logo_path.is_file():
        logo_path.unlink()
    return {"deleted": True}


@router.post("/api/settings/publisher/{channel}/reconnect")
def reconnect_publisher_channel(channel: str):
    """Trigger OAuth reconnection for a publisher channel (Issue #167.3).

    Invalidates the cached token and attempts to obtain a fresh one from the
    secret store or via OAuth refresh. Returns the new ready state and, if
    applicable, missing scopes.
    """
    from adapters.publisher import PUBLISHERS
    from ..logging_config import secret_redact

    publisher = PUBLISHERS.get(channel)
    if not publisher:
        raise HTTPException(404, f"Unknown publisher channel: {channel}")

    try:
        reconnected = publisher.reconnect()
    except Exception as error:
        return {
            "channel": channel,
            "reconnected": False,
            "ready": publisher.ready(),
            "error": secret_redact(str(error)),
        }

    return {
        "channel": channel,
        "reconnected": reconnected,
        "ready": publisher.ready(),
        "configured": publisher.configured(),
        "missing_scopes": publisher.missing_scopes(),
    }
