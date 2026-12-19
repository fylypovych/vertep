"""Keep one generation engine in memory: ComfyUI and Ollama share the node's RAM and VRAM."""

import logging
import os
import time

import httpx

from worker.node_role import effective_modules

logger = logging.getLogger(__name__)

TASK_ENGINES = {"text": "text", "script": "text", "storyboard": "text", "image": "image", "video": "image"}
# ComfyUI only queues the request; on the stand the memory came back within about 2.5 s.
COMFYUI_RELEASE_SECONDS = 3

# Unknown after a Worker restart, so the first text task asks ComfyUI too.
_comfyui_loaded = True


def _release_comfyui() -> None:
    httpx.post(f"{os.getenv('COMFYUI_URL', 'http://comfyui:8188').rstrip('/')}/free",
               json={"unload_models": True, "free_memory": True}, timeout=10).raise_for_status()
    time.sleep(COMFYUI_RELEASE_SECONDS)


def _release_ollama() -> None:
    from worker.private_character_text import configured_origin
    for origin in {os.getenv("OLLAMA_URL", "http://ollama:11434").rstrip("/"), configured_origin()} - {None}:
        loaded = httpx.get(f"{origin}/api/ps", timeout=10)
        loaded.raise_for_status()
        for model in loaded.json().get("models") or []:
            httpx.post(f"{origin}/api/generate", json={"model": model["name"], "keep_alive": 0},
                       timeout=30).raise_for_status()


def make_room(engine: str | None) -> None:
    """Unload the other engine's models before ``engine`` loads its own.

    A failure is logged and never fails the task: the engine may still fit.
    """
    global _comfyui_loaded
    if engine is None or os.getenv("DEMO_MODE", "false").lower() == "true":
        return
    if not {"text", "image"} <= effective_modules():
        return
    try:
        if engine == "image":
            _comfyui_loaded = True
            _release_ollama()
        elif _comfyui_loaded and (os.getenv("VERTEP_LLM_PROVIDER") or "ollama").strip().lower() == "ollama":
            _release_comfyui()
            _comfyui_loaded = False
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as error:
        logger.warning("Model memory was not released before %s: %s", engine, type(error).__name__)
