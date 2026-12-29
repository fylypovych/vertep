"""Text model and voice model management routes for the Vertep CORE web application."""
import io

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from adapters.providers import provider_matrix
from worker.role_executor import delete_text_model, list_text_models

from .. import voice_dispatch

router = APIRouter()

_PREVIEW_TEXT_LIMIT = 500
_TTS_DISABLED_BACKENDS = {"none", "", "placeholder"}
DEFAULT_VOICE = "default"


def voice_catalog() -> dict:
    """The TTS runtime /voices document, imported at call time.

    CORE must start even beside a ``worker`` package of another release (the fleet
    acceptance mounts this CORE over a published image), so the import is lazy.
    """
    from worker.role_executor import voice_catalog as fetch
    return fetch()


def _normalized_catalog() -> dict:
    """Runtime catalog as {id, name, gender?} voices and speed bounds (#455).

    The runtime answers ``{"id": "uk", "name": "Ukrainian"}`` items; older shapes
    (a bare string or only ``name``) are accepted. The id is what synthesis uses.
    """
    document = voice_catalog()
    items = document.get("voices") if isinstance(document, dict) else document
    if not isinstance(items, list):
        raise ValueError("voices is not a list")
    voices = []
    for item in items:
        ident = (item.get("id") or item.get("name")) if isinstance(item, dict) else item
        if not isinstance(ident, str) or not ident:
            raise ValueError("voice without identifier")
        name = item.get("name") if isinstance(item, dict) and isinstance(item.get("name"), str) else ident
        gender = item.get("gender") if isinstance(item, dict) else None
        voices.append({"id": ident, "name": name or ident, **({"gender": gender} if gender in {"male", "female"} else {})})
    speed = (document.get("speed_range") if isinstance(document, dict) else None) or {"min": 1, "max": 500}
    speed_range = {"min": int(speed.get("min", 1)), "max": int(speed.get("max", 500))}
    return {"voices": voices, "default_voice": DEFAULT_VOICE, "speed_range": speed_range,
            "speed_unit": "words_per_minute", "engine": document.get("engine") if isinstance(document, dict) else None}


@router.get("/api/models/text")
def list_text_models_endpoint():
    try:
        return {"models": list_text_models()}
    except httpx.HTTPError as error:
        raise HTTPException(502, f"Ollama is unreachable: {error}") from error


@router.post("/api/models/text/pull")
def pull_text_model_endpoint(payload: dict):
    """Start an async local pull and return the durable operation record."""
    model = payload.get("model")
    if not model or not isinstance(model, str):
        raise HTTPException(422, "model is required")
    from core.pull_executor import PlacementError, start_pull
    try:
        return start_pull(model, requested_by="web",
                          node_name=str(payload.get("node") or "") or None)
    except PlacementError as error:
        raise HTTPException(error.status_code, error.message) from error


@router.delete("/api/models/text/{model:path}")
def delete_text_model_endpoint(model: str):
    try:
        delete_text_model(model)
        return {"deleted": model}
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        if status == 404:
            raise HTTPException(404, f"Model '{model}' not found") from error
        raise HTTPException(502, f"Ollama delete failed (HTTP {status})") from error
    except httpx.HTTPError as error:
        raise HTTPException(502, "Ollama is unreachable") from error


@router.get("/api/models/voices")
def list_voices_endpoint():
    try:
        return _normalized_catalog()
    except httpx.HTTPError as error:
        raise HTTPException(502, "TTS runtime is unreachable") from error
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise HTTPException(502, "TTS runtime returned an unreadable voice catalog") from error


def _tts_backend() -> str:
    return str(provider_matrix().get("tts", {}).get("backend") or "").strip().lower()


def _optional_text(payload: dict, key: str) -> dict:
    value = payload.get(key)
    if value is None or value == "":
        return {}
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(422, f"{key} must be a string")
    return {key: value.strip()}


def synthesize_through_worker(text: str, voice: str, speed: int, **options) -> bytes:
    """Run the synthesis on a Voice Worker (Issue i.0.0.4.70); CORE never calls TTS."""
    return voice_dispatch.synthesize(text, voice, speed, **options)


def _worker_path_error(error: voice_dispatch.VoiceDispatchError) -> HTTPException:
    """Fixed, coded messages: no CORE fallback hides an unavailable Worker path."""
    if isinstance(error, voice_dispatch.VoiceWorkerUnavailable):
        return HTTPException(503, "No ready Voice Worker is available")
    if isinstance(error, voice_dispatch.VoiceDispatchTimeout):
        return HTTPException(504, "Voice Worker did not return audio in time")
    return HTTPException(502, "Voice preview failed")


@router.post("/api/models/voices/synthesize")
def synthesize_voice_endpoint(payload: dict):
    text = payload.get("text")
    if not text or not isinstance(text, str):
        raise HTTPException(422, "text is required")
    voice = payload.get("voice", "default")
    try:
        speed = int(payload.get("speed", 150))
    except (TypeError, ValueError) as error:
        raise HTTPException(422, "speed must be an integer") from error
    options = {**_optional_text(payload, "language"), **_optional_text(payload, "model")}
    try:
        audio = synthesize_through_worker(text, voice, speed, **options)
    except voice_dispatch.VoiceDispatchError as error:
        raise _worker_path_error(error) from error
    except httpx.HTTPError as error:
        raise HTTPException(502, f"TTS synthesis failed: {error}") from error
    return StreamingResponse(io.BytesIO(audio), media_type="audio/wav")


@router.post("/api/models/voices/preview")
def voice_preview_endpoint(payload: dict):
    """Synthesize a short sample through the deployed TTS configuration.

    Negative paths are explicit: disabled/incomplete backend (409), invalid
    request (422), unreachable runtime or unreadable catalog (502).

    Issue i.0.0.1.17: the preview proves the *effective* configuration — the
    persisted switch, the live matrix entry and the executor subset delivered
    to the Worker must agree, otherwise the preview is refused instead of
    reporting success for a backend the executor never observed.
    """
    from ..provider_switch import (
        ProviderSwitchError,
        effective_provider_config,
        executor_backend_mismatches,
    )

    try:
        effective = effective_provider_config("tts")
    except ProviderSwitchError as error:
        raise HTTPException(error.status_code, error.message) from error
    text = str(payload.get("text") or "").strip()
    if not text:
        raise HTTPException(422, "text is required")
    if len(text) > _PREVIEW_TEXT_LIMIT:
        raise HTTPException(422, f"Preview text must be at most {_PREVIEW_TEXT_LIMIT} characters")
    try:
        speed = int(payload.get("speed", 150))
    except (TypeError, ValueError) as error:
        raise HTTPException(422, "speed must be an integer") from error
    if not 1 <= speed <= 500:
        raise HTTPException(422, "speed must be between 1 and 500")

    tts = provider_matrix().get("tts", {})
    if str(tts.get("backend") or "").strip().lower() in _TTS_DISABLED_BACKENDS:
        raise HTTPException(409, "TTS backend is disabled — enable a provider first")
    if tts.get("configured") is False:
        raise HTTPException(409, "TTS backend is not fully configured")
    executor_backend = str((effective.get("executor_config") or {}).get("TTS_PROVIDER", "")).strip().lower()
    if executor_backend and executor_backend != str(tts.get("backend") or "").strip().lower():
        # The switch was persisted in CORE but the executor subset delivered to
        # the Worker still names the previous backend: refuse instead of
        # previewing through a backend the executor never observed.
        raise HTTPException(409, "TTS backend switch has not reached the executor yet")
    mismatches = executor_backend_mismatches("tts")
    if mismatches:
        # A Worker reported back an executor configuration that still names a
        # different backend than CORE considers effective: the switch has not
        # reached every node that can run the task, so preview must not claim
        # success (Issue i.0.0.1.70).
        node = mismatches[0]
        raise HTTPException(
            409,
            f"TTS backend switch has not reached worker '{node['node_name']}' yet "
            f"(reported '{node['observed']}')",
        )

    voice = str(payload.get("voice") or DEFAULT_VOICE).strip() or DEFAULT_VOICE
    options = {**_optional_text(payload, "language"), **_optional_text(payload, "model")}
    try:
        catalog = _normalized_catalog()
    except httpx.HTTPError as error:
        raise HTTPException(502, "TTS runtime is unreachable") from error
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise HTTPException(502, "TTS runtime returned an unreadable voice catalog") from error
    ids = {item["id"] for item in catalog["voices"]}
    # "default" is the engine's own voice, not a catalog entry.
    if voice != DEFAULT_VOICE and ids and voice not in ids:
        raise HTTPException(422, "Unknown voice")
    if not catalog["speed_range"]["min"] <= speed <= catalog["speed_range"]["max"]:
        raise HTTPException(422, "Speed is outside the range of the TTS runtime")

    try:
        audio = synthesize_through_worker(text, voice, speed, **options)
    except voice_dispatch.VoiceDispatchError as error:
        raise _worker_path_error(error) from error
    except httpx.HTTPError as error:
        raise HTTPException(502, "Voice preview failed") from error
    if not audio:
        raise HTTPException(502, "TTS runtime returned no audio")
    return StreamingResponse(io.BytesIO(audio), media_type="audio/wav")
