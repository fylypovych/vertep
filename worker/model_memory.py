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


def local_text_provider() -> bool:
    return (os.getenv("VERTEP_LLM_PROVIDER") or "ollama").strip().lower() == "ollama"


def _local_comfyui() -> bool:
    from urllib.parse import urlsplit
    origin = os.getenv("COMFYUI_URL", "http://localhost:8188").rstrip("/")
    return (os.getenv("VERTEP_COMPUTE_PROVIDER", "").strip().lower() != "comfyui-distributed"
            and urlsplit(origin).hostname in
            {"localhost", "127.0.0.1", "::1", "comfyui", "host.docker.internal"})


def _release_comfyui() -> bool:
    """Ask the local, idle engine to unload models; never interrupt prompts."""
    if not _local_comfyui():
        return False
    origin = os.getenv("COMFYUI_URL", "http://localhost:8188").rstrip("/")
    queue = httpx.get(f"{origin}/queue", timeout=3)
    queue.raise_for_status()
    state = queue.json()
    if not isinstance(state, dict) or any(
        not isinstance(state.get(key), list) or state[key]
        for key in ("queue_running", "queue_pending")
    ):
        return False
    # The pinned ComfyUI handles /free as a queue flag, between prompt
    # executions. It does not interrupt an executing prompt.
    httpx.post(f"{origin}/free", json={"unload_models": True, "free_memory": True},
               timeout=3).raise_for_status()
    time.sleep(COMFYUI_RELEASE_SECONDS)
    return True


def idle_comfyui_cleanup_applicable() -> bool:
    return (os.getenv("DEMO_MODE", "false").lower() != "true"
            and "image" in effective_modules() and _local_comfyui())


def release_idle_comfyui() -> bool:
    """Retry a pending cache release only while the Worker has no active work.

    Return False if the queue was not empty or release could not be verified
    as requested. The caller must retain measured rather than assumed VRAM.
    """
    global _comfyui_loaded
    if not idle_comfyui_cleanup_applicable():
        return True
    try:
        if _release_comfyui():
            _comfyui_loaded = False
            return True
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as error:
        logger.warning("Idle ComfyUI memory release failed: %s", type(error).__name__)
    return False


def _release_ollama() -> None:
    from worker.private_character_text import configured_origin
    for origin in {os.getenv("OLLAMA_URL", "http://ollama:11434").rstrip("/"), configured_origin()} - {None}:
        loaded = httpx.get(f"{origin}/api/ps", timeout=10)
        loaded.raise_for_status()
        for model in loaded.json().get("models") or []:
            httpx.post(f"{origin}/api/generate", json={"model": model["name"], "keep_alive": 0},
                       timeout=30).raise_for_status()


def release_idle_ollama() -> bool:
    """Unload text models once CORE has no more work for this node; False asks for a retry."""
    from worker.private_character_text import configured_origin
    if os.getenv("DEMO_MODE", "false").lower() == "true" or "text" not in effective_modules():
        return True
    if not local_text_provider() and configured_origin() is None:
        return True
    try:
        _release_ollama()
        return True
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as error:
        logger.warning("Idle Ollama memory release failed: %s", type(error).__name__)
        return False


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
        elif _comfyui_loaded and local_text_provider():
            if _release_comfyui():
                _comfyui_loaded = False
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as error:
        logger.warning("Model memory was not released before %s: %s", engine, type(error).__name__)
