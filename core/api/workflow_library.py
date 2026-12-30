"""Owner-only mutations for the installed ComfyUI template wizard."""
from __future__ import annotations

import threading
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from core import comfyui_templates as templates
from core.comfyui_model_downloads import ModelDownload, model_status, resolve_sizes
from core import state, workflow_probe

router = APIRouter(prefix="/api/workflows-library")
_downloads: dict[str, ModelDownload] = {}
_lock = threading.Lock()


def _owner(request):
    if getattr(request.state, "vertep_identity", (None, None))[1] != "admin":
        raise HTTPException(403, "Administrator role required")


def _prepare(name, *, sizes=True):
    try:
        prepared = templates.prepare_template(name)
        if sizes:
            prepared["required_models"] = resolve_sizes(prepared["required_models"])
        prepared["models"] = model_status(prepared["required_models"])
        return prepared
    except httpx.HTTPError as error:
        raise HTTPException(503, "Installed ComfyUI is unavailable") from error
    except (ValueError, KeyError, TypeError) as error:
        raise HTTPException(422, f"Цей шаблон поки не підтримується: {error}") from error


@router.get("")
def library():
    try:
        return templates.catalog()
    except (httpx.HTTPError, ValueError, TypeError) as error:
        raise HTTPException(503, "Installed ComfyUI template library is unavailable") from error


@router.get("/steps")
def steps(request: Request):
    _owner(request)  # file inputs list the names of everything uploaded to ComfyUI, whatever the brand
    try:
        return templates.steps()
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as error:
        raise HTTPException(503, "Installed ComfyUI is unavailable") from error


@router.get("/{name}/thumbnail")
def thumbnail(name: str):
    try:
        entry = templates.template_entry(name)
        # ComfyUI serves its registered package asset names, not an arbitrary URL.
        asset = f"{name}-1.{entry.get('media_subtype') or 'webp'}"
        if entry.get("media_subtype") not in {"webp", "jpg", "jpeg", "png", "webm", "mp4", None}:
            raise ValueError("Unsupported thumbnail")
        response = httpx.get(templates._base_url() + "/templates/" + quote(asset, safe=""), timeout=10)
        response.raise_for_status()
        content_type = response.headers.get("content-type", "").split(";")[0]
        if content_type not in {"image/webp", "image/jpeg", "image/png", "video/webm", "video/mp4"}:
            raise ValueError("Invalid thumbnail content")
        if len(response.content) > 20 * 1024 * 1024:
            raise ValueError("Thumbnail too large")
        return Response(response.content, media_type=content_type)
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        raise HTTPException(404, "Template thumbnail unavailable")


@router.get("/{name}")
def details(name: str):
    return _prepare(name)


@router.post("/{name}/download")
def start_download(name: str, request: Request):
    _owner(request)
    prepared = _prepare(name)
    with _lock:
        if any(download.snapshot()["status"] in {"queued", "downloading"} for download in _downloads.values()):
            raise HTTPException(409, "A model download is already running")
        download = ModelDownload(prepared["required_models"])
        _downloads[name] = download
        threading.Thread(target=download.run, daemon=True).start()
    return download.snapshot()


@router.get("/{name}/download")
def download_status(name: str):
    with _lock:
        download = _downloads.get(name)
    return download.snapshot() if download else {"status": "idle", "downloaded_bytes": 0}


@router.post("/{name}/cancel-download")
def cancel_download(name: str, request: Request):
    _owner(request)
    with _lock:
        download = _downloads.get(name)
    if download:
        download.cancel()
    return download_status(name)


def _select_input(prepared, kind, requested):
    candidates = prepared["inputs"][kind]
    if requested is None and len(candidates) == 1:
        return candidates[0]
    if requested in candidates:
        return requested
    raise HTTPException(422, "Оберіть поле опису сцени" if kind == "text" else "Оберіть поле вхідної картинки")


@router.post("/{name}/save")
def save_template(name: str, payload: dict, request: Request):
    _owner(request)
    prepared = _prepare(name)
    workflow = prepared["workflow"]
    entry = prepared["entry"]
    if any(file["state"] != "ready" for file in prepared["models"]["files"]):
        raise HTTPException(409, "Download all required model files first")
    text = _select_input(prepared, "text", payload.get("text_input"))
    workflow[text["node_id"]]["inputs"][text["input"]] = "{{TOPIC}}"
    image = None
    if entry["mode"] == "image_video":
        image = _select_input(prepared, "image", payload.get("image_input"))
        workflow[image["node_id"]]["inputs"][image["input"]] = "{{REFERENCE_IMAGE}}"
    elif payload.get("image_input") is not None:
        image = _select_input(prepared, "image", payload["image_input"])
        workflow[image["node_id"]]["inputs"][image["input"]] = "{{REFERENCE_IMAGE}}"
    allowed_fields = {"width", "height", "steps", "seed", "noise_seed", "style", "aspect_ratio"}
    for change in payload.get("settings", []):
        try:
            field = change["input"]
            value = change["value"]
            inputs = workflow[change["node_id"]]["inputs"]
            old = inputs[field]
            if field not in allowed_fields or isinstance(old, (dict, list, bool)):
                raise ValueError
            if type(old) is int and (type(value) is not int or value < 0):
                raise ValueError
            if type(old) is float and not isinstance(value, (int, float)):
                raise ValueError
            if isinstance(old, str) and not isinstance(value, str):
                raise ValueError
            inputs[field] = value
        except (KeyError, ValueError, TypeError):
            raise HTTPException(422, "Invalid workflow setting")
    meta = {"origin": "comfyui", "template_id": name, "title": entry["title"], "input_mode": entry["mode"],
            "required_models": prepared["required_models"], "min_vram_mb": entry.get("min_vram_mb"),
            "license": entry.get("license"), "translate_to_english": bool(payload.get("translate_to_english", True)),
            "supports_reference": image is not None, "verified": False}
    try:
        return state.workflow_registry.save(entry["kind"], str(payload.get("name") or name + ".json"),
                                      workflow, metadata=meta)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/copy/{kind}/{name}")
def copy_template(kind: str, name: str, payload: dict, request: Request):
    _owner(request)
    try:
        return state.workflow_registry.copy(kind, name, str(payload.get("name") or ""))
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error)) from error


@router.post("/probe/{kind}/{name}")
def probe_template(kind: str, name: str, payload: dict, request: Request):
    _owner(request)
    try:
        return workflow_probe.start(kind, name, str(payload.get("topic") or "A landscape"),
                                    payload.get("reference"))
    except (ValueError, OSError, RuntimeError) as error:
        raise HTTPException(422, str(error)) from error


@router.get("/probe/{task_id}/status")
def probe_status(task_id: str):
    try:
        return workflow_probe.snapshot(task_id)
    except KeyError:
        raise HTTPException(404, "Probe not found")
