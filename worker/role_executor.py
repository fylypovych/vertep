"""Capability-specific task executors used by the universal node agent."""

import base64
import hashlib
import json
import logging
import os
import re
import time as _time
import uuid
from pathlib import Path
import httpx
from worker.node_role import MODULE_TASKS, effective_modules, supported_tasks
from worker.migration_trace import post as migration_post, stream as migration_stream, external as migration_external
from adapters import media_integrity
from adapters.providers import providers
from publishers.task_secrets import task_secrets

logger = logging.getLogger("worker.executor")


def _artifact(filename: str, kind: str, data: bytes) -> dict:
    if not data:
        raise RuntimeError(f"{kind} runtime returned an empty artifact")
    return {"filename": filename, "kind": kind,
            "data_base64": base64.b64encode(data).decode("ascii")}


# The structural media rules live in ``adapters.media_integrity`` so the Worker
# (which downloads the bytes) and CORE (which stores them) verify the payload
# the same way: a runtime that answers with an HTML error page, a signature-only
# stub, a signature followed by junk or a truncated download must never travel
# as an artifact (Issue #121/#178.3).
def media_signature(suffix: str) -> str:
    """Return the declared mime type for a supported media suffix."""
    try:
        return media_integrity.media_mime_type(suffix)
    except media_integrity.MediaIntegrityError as error:
        raise RuntimeError(str(error)) from error


def verify_media(data: bytes, suffix: str) -> str:
    """Validate that ``data`` really is the media its filename claims.

    Validation is structural, not just a magic-byte prefix check: a runtime that
    answers with an HTML error page, a signature-only stub, a signature followed
    by junk, a truncated download or an empty body must be rejected on the
    worker instead of being shipped to CORE as an artifact (Issue #121/#178).
    """
    try:
        return media_integrity.verify_media_bytes(data, suffix)
    except media_integrity.MediaIntegrityError as error:
        raise RuntimeError(str(error)) from error


def _media_artifact(filename: str, kind: str, data: bytes, *, workflow: str | None = None,
                    task_type: str | None = None) -> dict:
    """Build a media artifact with a verifiable contract (sha256 + mime + size).

    CORE re-checks the contract when the result arrives, so a truncated or
    swapped payload is detected end-to-end rather than trusted.
    """
    suffix = Path(filename).suffix or (".png" if kind == "image" else ".mp4")
    mime_type = verify_media(data, suffix)
    artifact = _artifact(filename, kind, data)
    artifact["contract"] = {
        "format": "media_contract/v1",
        "kind": kind,
        "task_type": task_type or kind,
        "mime_type": mime_type,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "workflow": workflow or None,
        "generated_at": _time.time(),
    }
    return artifact


def execute_text(task: dict) -> list[dict]:
    stream = bool(task.get("stream", False))
    timeout = task.get("timeout", 120)
    text = providers.llm().complete(
        task["topic"],
        model=task.get("model"),
        stream=stream,
        purpose="text",
        timeout=timeout,
        post=lambda url, **kwargs: migration_post(httpx, url, **kwargs),
        stream_fn=lambda method, url, **kwargs: migration_stream(httpx, method, url, **kwargs),
    )
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError("Ollama returned no generated text")
    return [_artifact("response.txt", "text", text.encode("utf-8"))]


def _script_stop_reason(task: dict) -> str | None:
    if task.get("cancelled"):
        return "cancelled"
    if task.get("lease_lost"):
        return "lease lost"
    return None


def execute_script(task: dict) -> list[dict]:
    """Generate a video script on the Text Worker: Structure -> Scenes -> Assembly.

    The task runs through the formal Provider Layer: ``providers.llm()``
    executes the staged ``core.script_agent.ScriptAgent`` over the backend
    selected by ``VERTEP_LLM_PROVIDER`` (Ollama / OpenAI-compatible); the
    backend protocol stays in ``adapters.llm_clients``.  The Worker supplies
    its traced HTTP transport, so CORE never performs inference.  Every stage
    is a separate request bounded by the script timeout; an invalid scene is
    regenerated on its own and errors (including an unsupported backend)
    propagate so CORE applies its retries.  In ``DEMO_MODE`` a deterministic
    demo script is returned without any network call (used by local fallback /
    tests).
    """
    if os.getenv("DEMO_MODE", "false").lower() == "true":
        from core.script_agent import ScriptAgent
        script = ScriptAgent().generate_script(task["topic"], task.get("system_prompt", ""), task.get("character"))
        return [_artifact("script.json", "script", json.dumps(script, ensure_ascii=False).encode("utf-8"))]

    from core.script_agent import ScriptBudget

    timeout = int(task.get("timeout", os.getenv("OLLAMA_SCRIPT_TIMEOUT", "300")))
    # i.0.0.4.74: the task timeout is the budget of the whole Structure -> Scenes
    # run. The Worker loop marks the very task dict it executes when CORE cancels
    # it or its lease is lost; no new LLM request starts after that.
    budget = ScriptBudget(timeout, stop=lambda: _script_stop_reason(task))

    def post(url, **kwargs):
        kwargs["timeout"] = budget.bound(kwargs.get("timeout", timeout))
        return migration_post(httpx, url, **kwargs)

    script = providers.llm().generate_script(
        task["topic"], task.get("system_prompt", ""), task.get("character"),
        revision=task.get("revision"), brief=task.get("prompt"), timeout=timeout,
        post=post, checkpoint=budget.check, target_duration=task.get("target_duration"))
    return [_artifact("script.json", "script", json.dumps(script, ensure_ascii=False).encode("utf-8"))]


def execute_storyboard(task: dict) -> list[dict]:
    from core.storyboard_prompt import PROMPT_VERSION, build_storyboard_prompt
    from core.script_schema import normalize_script
    from core.configuration import load_character, read_json
    from core.models import StoryboardScene
    from pathlib import Path
    import json as _json

    model = task.get("model") or os.getenv("OLLAMA_STORYBOARD_MODEL") or (os.getenv("OLLAMA_MODEL") or "llama3.2")
    timeout = task.get("timeout", 300)
    raw = providers.llm().complete(
        task["prompt"],
        model=task.get("model"),
        format_json=True,
        purpose="storyboard",
        timeout=timeout,
        post=lambda url, **kwargs: migration_post(httpx, url, **kwargs),
    )
    if not raw:
        raise RuntimeError("Ollama returned empty response for storyboard")
    data = _json.loads(raw)
    script = normalize_script(data, task["topic"])
    scenes = [StoryboardScene(index=index, **scene)
              for index, scene in enumerate(script["scenes"], 1)]
    target = float(task.get("target_duration") or os.getenv("STORYBOARD_TARGET_DURATION", "60"))
    tolerance = float(os.getenv("STORYBOARD_DURATION_TOLERANCE", "0.15"))
    total_duration = sum(scene.duration for scene in scenes)
    if abs(total_duration - target) > target * tolerance:
        raise ValueError(
            f"Storyboard duration {total_duration:g}s is outside "
            f"{target:g}s ± {tolerance:.0%}"
        )
    for scene in scenes:
        scene.scene_id = f"sb-{task['storyboard_version']}-{scene.index}"
        scene.image_prompt = scene.prompt
        scene.image_version = task.get("image_version", 1)
    artifact = {
        "version": task["storyboard_version"],
        "title": script["title"],
        "description": script.get("description", ""),
        "hashtags": script.get("hashtags", []),
        "scenes": [scene.model_dump() for scene in scenes],
        "prompt_version": PROMPT_VERSION,
        "model": model,
        "status": "pending_approval",
        "revision_request": task.get("revision"),
        "image_version": task.get("image_version", 1),
        "image_status": "pending",
    }
    return [_artifact("storyboard.json", "storyboard", _json.dumps(artifact, ensure_ascii=False).encode("utf-8"))]


def list_text_models() -> list[dict]:
    endpoint = f"{os.getenv('OLLAMA_URL', 'http://ollama:11434')}/api/tags"
    response = httpx.get(endpoint, timeout=30)
    response.raise_for_status()
    return response.json().get("models", [])


def pull_text_model(model: str) -> dict:
    endpoint = f"{os.getenv('OLLAMA_URL', 'http://ollama:11434')}/api/pull"
    response = httpx.post(endpoint, json={"name": model, "stream": False}, timeout=600)
    response.raise_for_status()
    return response.json()


def delete_text_model(model: str) -> None:
    endpoint = f"{os.getenv('OLLAMA_URL', 'http://ollama:11434')}/api/delete"
    # httpx.delete() deliberately does not accept a request body; Ollama's
    # DELETE /api/delete requires the model name in JSON.
    response = httpx.request("DELETE", endpoint, json={"name": model}, timeout=30)
    response.raise_for_status()


def voice_catalog() -> dict:
    """The TTS runtime /voices document: voices, default_voice and speed_range."""
    endpoint = os.getenv("TTS_URL", "http://tts:8090").rstrip("/") + "/voices"
    response = httpx.get(endpoint, timeout=30)
    response.raise_for_status()
    document = response.json()
    if not isinstance(document, dict):
        raise ValueError("voice catalog is not an object")
    return document


def list_voices() -> list[dict]:
    return voice_catalog().get("voices", [])


def synthesize_voice(text: str, voice: str = "default", speed: int = 150) -> bytes:
    endpoint = os.getenv("TTS_URL", "http://tts:8090").rstrip("/") + "/synthesize"
    response = httpx.post(endpoint, json={"text": text, "voice": voice, "speed": speed}, timeout=180)
    response.raise_for_status()
    content_type = response.headers.get("content-type", "")
    if "json" in content_type:
        encoded = response.json().get("audio_base64")
        if not encoded:
            raise RuntimeError("TTS runtime returned no audio")
        return base64.b64decode(encoded, validate=True)
    return response.content


def _resolve_voice_config(task: dict) -> dict:
    """Resolve the effective character voice configuration for a voice task.

    The character voice config (``provider``/``voice``/``language``/``model``/
    ``speed``) is what actually drives the synthesis request.  We never fall
    back to a silent placeholder: an explicitly disabled provider or an empty
    voice id is a hard error so the job can retry/fail loudly instead of
    producing a bogus audio artifact.
    """
    provider = (
        str(task.get("provider") or os.getenv("TTS_PROVIDER", "none"))
    ).strip().lower()
    if provider in {"disabled", "off", "false"}:
        raise RuntimeError(
            f"TTS provider is disabled for character "
            f"'{task.get('character_id') or 'unknown'}'; no synthesis requested"
        )
    voice = str(
        task.get("voice") or os.getenv("TTS_VOICE", "default")
    ).strip()
    if not voice:
        raise RuntimeError("Character voice has no voice identifier; cannot synthesize")
    return {
        "provider": provider or "none",
        "voice": voice,
        "language": str(task.get("language") or os.getenv("TTS_LANGUAGE", "uk")),
        "model": str(
            task.get("model") or task.get("engine") or os.getenv("TTS_MODEL") or ""
        ).strip(),
        "speed": int(task.get("speed") or os.getenv("TTS_SPEED", "150")),
        "character_id": task.get("character_id"),
        "scene_id": task.get("scene_id"),
    }


def execute_voice(task: dict) -> list[dict]:
    """Synthesize speech on the Voice Worker.

    Produces a real audio artifact carrying a verifiable ``contract`` that
    records exactly which character voice config (provider / voice / language /
    model / speed) was used and a sha256 of the resulting bytes so CORE can
    validate the artifact end-to-end.
    """
    config = _resolve_voice_config(task)
    preview = task.get("kind") == "voice_preview"
    req_language = str(task["language"]) if preview and task.get("language") else (None if preview else config["language"])
    req_model = str(task["model"]) if preview and task.get("model") else (None if preview else config["model"])
    tts_provider = providers.tts(
        config["provider"],
        runtime_url=os.getenv("TTS_URL", "http://tts:8090"),
        post=lambda url, **kwargs: migration_post(httpx, url, **kwargs),
    )
    data, meta = tts_provider.synthesize_bytes(
        task["topic"],
        voice=config["voice"],
        speed=config["speed"],
        language=req_language,
        model=req_model,
        provider=config["provider"],
        preview=preview,
        timeout=180,
    )
    mime_type = meta.get("mime_type") or "audio/wav"
    engine = meta.get("engine") or ""
    duration = meta.get("duration")
    if not data:
        raise RuntimeError("TTS runtime returned empty audio")
    name = f"speech-{config['scene_id'] or 'voice'}.wav"
    contract = {
        "format": "audio_contract/v1",
        "provider": config["provider"],
        "voice": config["voice"],
        "language": req_language if preview else config["language"],
        "model": (req_model if preview else config["model"]) or None,
        "engine": engine or None,
        "mime_type": mime_type,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "text_sha256": hashlib.sha256(task["topic"].encode("utf-8")).hexdigest(),
        "duration": duration,
        "speed": config["speed"],
        "scene_id": config["scene_id"],
        "character_id": config["character_id"],
    }
    artifact = _artifact(name, "audio", data)
    artifact["contract"] = contract
    return [artifact]


def _task_secret_source(task: dict):
    """A node without the database receives credentials from CORE for this task only."""
    from publishers.task_secrets import TaskSecrets
    from worker.enrollment import core_client_tls_options
    base = _core_base_url()
    node_name = str(os.getenv("NODE_NAME") or os.getenv("WORKER_NAME") or "")
    task_id = task.get("task_id")
    explicit_channel = bool((task.get("publish_intent") or {}).get("dispatch_key"))
    if (os.getenv("DATABASE_URL") and not explicit_channel) or not base or not node_name or not task_id:
        return None
    return TaskSecrets(
        f"{base}/api/tasks/{task_id}/secrets",
        _worker_auth_headers(node_name),
        tls_options=core_client_tls_options(base),
    )


def execute_publisher(task: dict) -> list[dict]:
    """Publish a video to a platform (the code lives in ``publishers.runner``).

    The helpers are looked up at call time, so the Worker's configuration (and tests that
    replace them) apply exactly as before the extraction.
    """
    from publishers.runner import run_publication
    return run_publication(
        task,
        artifact=lambda filename, kind, data: _artifact(filename, kind, data),
        core_base_url=lambda: _core_base_url(),
        fetch_input=lambda item, relative, destination, sha: _fetch_approved_input(item, relative, destination, sha),
        secret_source=lambda item: _task_secret_source(item),
        use_task_secrets=lambda source: task_secrets(source),
        upload=lambda publisher, channel, path, metadata: _upload_publication(publisher, channel, path, metadata))


def _upload_publication(publisher, channel: str, video_path: str, metadata: dict) -> dict:
    """Upload through the Publisher module container when it runs on this node (stage 3).

    Only the upload moves: this Worker still owns the task, verified the approved video and
    keeps the publication ledger. The container gets the video bytes and this task's own
    credentials from CORE; refreshed tokens come back and are saved in CORE as before.
    Credentials kept in this node's environment, or no running container: local adapter.
    """
    from publishers.task_secrets import TaskSecrets, current_task_secrets
    from worker.application_supervisor import local_module
    source = current_task_secrets()
    container = local_module("publisher") if isinstance(source, TaskSecrets) else None
    if container is None:
        return publisher.publish(video_path, metadata)
    endpoint, token = container
    credentials = source._load()
    request = base64.b64encode(json.dumps({"channel": channel, "metadata": metadata,
                                           "credentials": {"secrets": credentials.get("secrets") or {},
                                                           "oauth": credentials.get("oauth") or {}}}).encode()).decode()
    with open(video_path, "rb") as video:
        response = httpx.post(f"{endpoint}/api/v1/publish", content=video,
                              headers={"x-vertep-module-token": token, "x-vertep-publish": request,
                                       "Content-Length": str(os.path.getsize(video_path))},
                              timeout=float(os.getenv("PUBLISHER_MODULE_TIMEOUT_SECONDS", "3600")))
    try:
        body = response.json()
    except ValueError:
        body = {}
    updates = body.get("credential_updates") or {}
    if updates.get("secrets") or updates.get("oauth"):
        source.save(updates.get("secrets") or {}, updates.get("oauth") or {})
    if response.status_code != 200:
        # Same classification as a local adapter error: the runner decides retry or failure.
        raise RuntimeError(body.get("error") or f"Publisher module answered {response.status_code}")
    return body.get("result") or {"channel": channel, "status": "FAILED", "error": "empty module answer"}


def execute_backup(task: dict) -> list[dict]:
    endpoint = os.getenv("BACKUP_URL", "http://backup-service:8092").rstrip("/") + "/snapshots"
    response = httpx.post(endpoint, json={"job_id": task["job_id"], "request": task}, timeout=600)
    response.raise_for_status()
    receipt = response.json()
    if not isinstance(receipt, dict) or not receipt.get("snapshot_id"):
        raise RuntimeError("Backup service returned no snapshot receipt")
    return [_artifact("snapshot.json", "backup_receipt",
                      json.dumps(receipt, sort_keys=True).encode("utf-8"))]


def _fetch_character_references(task: dict) -> list[tuple[str, bytes]]:
    """Pull the character's references from CORE and verify them before use."""
    from worker.enrollment import core_client_tls_options
    fetched = []
    node_name = str(os.getenv("NODE_NAME") or os.getenv("WORKER_NAME") or "")
    base = _core_base_url()
    tls_options = core_client_tls_options(base)
    for entry in task.get("character_references") or []:
        url = f"{base}/api/tasks/{task['task_id']}/character-references/{entry['filename']}"
        if tls_options:
            with httpx.Client(timeout=60, **tls_options) as client:
                response = client.get(url, headers=_worker_auth_headers(node_name))
        else:
            response = httpx.get(url, headers=_worker_auth_headers(node_name), timeout=60)
        if response.status_code != 200:
            raise RuntimeError(f"CORE refused character reference {entry['filename']}: HTTP {response.status_code}")
        if hashlib.sha256(response.content).hexdigest() != entry["sha256"]:
            raise RuntimeError(f"Character reference {entry['filename']} does not match its digest")
        fetched.append((entry["filename"], response.content))
    return fetched


def _check_compute_cancelled(task: dict) -> None:
    if task.get("cancelled") or task.get("lease_lost"):
        from adapters.comfyui import PromptCancelledError
        raise PromptCancelledError("GPU task cancelled by CORE or lease lost")


def _english_prompt(text: str) -> str:
    """SDXL text encoders read English only: a Cyrillic description is noise to them.

    shortcut: without a text model on this node the original text is used, translate
    on a text Worker when image-only nodes become common.
    """
    if not re.search("[\u0400-\u04ff]", text):
        return text
    from worker.model_memory import make_room
    request = ('Translate this image description into English for an image generator. Reply with JSON '
               '{"english": "..."} containing only the English translation, at most 60 words.\n\n'
               f"Description: {text}")
    # Both engines together exhaust the host memory, so ComfyUI leaves first.
    make_room("text")
    try:
        for _ in range(3):
            try:
                answer = json.loads(providers.llm().complete(
                    request, format_json=True, purpose="storyboard", timeout=180,
                    post=lambda url, **kwargs: migration_post(httpx, url, **kwargs)))
            except ValueError:
                continue
            english = answer.get("english") if isinstance(answer, dict) else None
            # The model may keep one original word, such as an abbreviation in brackets.
            if isinstance(english, str) and len(re.findall("[A-Za-z]", english)) > 3 * len(
                    re.findall("[\u0400-\u04ff]", english)):
                return re.sub(r"\s*\(?[\u0400-\u04ff][\u0400-\u04ff'’-]*\)?", "", english).strip()
        logger.warning("Image description was not translated into English")
    except Exception as error:  # noqa: BLE001 - the picture is still generated from the original text
        logger.warning("Image description was not translated into English: %s", type(error).__name__)
    finally:
        make_room("image")
    return text


def _check_workflow_probe(task: dict):
    if task.get("kind") != "workflow_probe":
        return
    if os.getenv("DEMO_MODE", "false").lower() == "true":
        raise RuntimeError("Demo mode cannot verify a ComfyUI template")
    from core.workflow_probe import digest
    from core.workflows import WorkflowRegistry
    parts = str(task.get("workflow") or "").split("/")
    if len(parts) != 3 or parts[0] != "workflows":
        raise ValueError("Invalid probe workflow")
    document = WorkflowRegistry(os.getenv("WORKFLOWS_ROOT", "workflows")).load(parts[1], parts[2])
    if digest(document["workflow"]) != task.get("workflow_sha256"):
        raise ValueError("Template changed before Worker probe")
    from core.comfyui_model_downloads import require_models
    require_models(document["meta"].get("required_models", []))


def _workflow_probe_input(task: dict):
    raw = task.get("probe_reference") or task.get("workflow_input_image")
    if not raw:
        return []
    import base64
    from core.file_validation import validate_media_integrity
    data = base64.b64decode(raw, validate=True)
    if len(data) > 10 * 1024 * 1024:
        raise ValueError("Workflow input image exceeds limit")
    suffix = ".jpeg" if data.startswith(b"\xff\xd8") else ".webp" if data.startswith(b"RIFF") else ".png"
    validate_media_integrity(data, suffix)
    import hashlib
    return [(f"vertep-{hashlib.sha256(data).hexdigest()}{suffix}", data)]


def _workflow_prompt(task, text):
    return _english_prompt(text) if task.get("translate_to_english", True) else text


def execute_image(task: dict) -> list[dict]:
    _check_compute_cancelled(task)
    _check_workflow_probe(task)
    adapter = providers.compute()
    references = _workflow_probe_input(task) or _fetch_character_references(task)
    if references:
        real_generate = adapter.generate_output

        class _WithReferences:
            @staticmethod
            def generate_output(workflow, prompt, kind="image"):
                return real_generate(workflow, prompt, kind, references=references)
        adapter = _WithReferences
    workflow = task.get("workflow") or os.getenv("COMFYUI_DEFAULT_WORKFLOW", "workflows/image/demo.json")
    topic = task.get("topic") or task.get("prompt") or ""
    scenes = (task.get("script") or {}).get("scenes")
    if scenes:
        artifacts = []
        for index, scene in enumerate(scenes, 1):
            _check_compute_cancelled(task)
            prompt = _workflow_prompt(task, scene.get("prompt") or topic)
            _check_compute_cancelled(task)
            data, filename, kind = migration_external(("compute", workflow, prompt, "image"), lambda: adapter.generate_output(workflow, prompt, "image"))
            _check_compute_cancelled(task)
            if kind != "image":
                raise RuntimeError(f"ComfyUI workflow returned unexpected kind: {kind}")
            artifacts.append(_media_artifact(f"scene-{index:03d}{Path(filename).suffix or '.png'}",
                                            "image", data, workflow=workflow, task_type="image"))
        return artifacts
    topic = _workflow_prompt(task, topic)
    _check_compute_cancelled(task)
    data, filename, kind = migration_external(("compute", workflow, topic, "image"), lambda: adapter.generate_output(workflow, topic, "image"))
    _check_compute_cancelled(task)
    if kind != "image":
        raise RuntimeError(f"ComfyUI workflow returned unexpected kind: {kind}")
    return [_media_artifact(filename, "image", data, workflow=workflow, task_type="image")]


def execute_video(task: dict) -> list[dict]:
    _check_compute_cancelled(task)
    _check_workflow_probe(task)
    adapter = providers.compute()
    workflow = task.get("workflow") or os.getenv("COMFYUI_DEFAULT_VIDEO_WORKFLOW", "")
    topic = task.get("topic") or task.get("prompt") or ""
    if not workflow:
        # CORE accepts only real video here, so still frames could never pass.
        raise RuntimeError("Відео-workflow не налаштовано: задайте workflow або COMFYUI_DEFAULT_VIDEO_WORKFLOW")
    scenes = (task.get("script") or {}).get("scenes") or []
    if scenes and "translate_to_english" in task:
        topic = scenes[0].get("video_prompt") or scenes[0].get("prompt") or topic
    # Preserve legacy video prompts; apply the explicit language preference to
    # newly imported templates only.
    if "translate_to_english" in task:
        topic = _workflow_prompt(task, topic)
    references = _workflow_probe_input(task)
    data, filename, kind = migration_external(("compute", workflow, topic, "video"),
        lambda: adapter.generate_output(workflow, topic, "video", references=references) if references
        else adapter.generate_output(workflow, topic, "video"))
    _check_compute_cancelled(task)
    if kind == "image" and task.get("kind") == "workflow_probe":
        raise RuntimeError("Probe produced a still image instead of video")
    if kind == "image":
        # AGENTS.md §14: ComfyUI returned a frame instead of a video, so the
        # node assembles the video from it with FFmpeg (CORE accepts only video).
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            frame = Path(tmp) / f"frame{Path(filename).suffix or '.png'}"
            frame.write_bytes(data)
            output = providers.assembly().assemble(Path(tmp) / "video.mp4", image=frame,
                                                   aspect_ratio=str(task.get("aspect_ratio") or "16:9"))
            data, filename, kind = output.read_bytes(), f"{Path(filename).stem}.mp4", "video"
    if kind != "video":
        raise RuntimeError(f"ComfyUI workflow returned unexpected kind: {kind}")
    return [_media_artifact(filename, "video", data, workflow=workflow, task_type="video")]


def execute_assembly(task: dict) -> list[dict]:
    """Render the final video version of a Job on this node (Issue #122 P5/P6/P7).

    The engine decision is fixed by CORE before the task was dispatched and
    travels with it as an immutable snapshot: this node must run exactly that
    engine, and it refuses the task when its effective configuration drifted
    (P7). The result is returned as a verifiable media contract, so CORE can
    import only a complete, decodable render of the dispatched version.
    """
    snapshot = task.get("engine_snapshot") or {}
    if not snapshot:
        raise RuntimeError("Assembly task carries no engine snapshot")
    engine = providers.video_engine()
    from core.engine_config import EngineSnapshotMismatch, verify_engine_snapshot

    try:
        verify_engine_snapshot(engine, snapshot, extra={
            "aspect_ratio": str(task.get("aspect_ratio") or "16:9"),
            "preset": task.get("preset"),
            "task_type": str(task.get("task_type") or "image"),
        })
    except EngineSnapshotMismatch as error:
        # Issue #122 P5/P7: the attempt was decided against one exact configuration.
        # A node whose engine, endpoint, revision or pinned upstream drifted since
        # the dispatch refuses the render instead of silently producing the video
        # with something else.
        raise RuntimeError(
            f"{error.code}: {error}; dispatched {snapshot.get('engine_id')!r}"
        ) from error

    engine_id = str(snapshot.get("engine_id") or "")
    job_id = str(task["job_id"])
    root = _job_root()
    # A Worker does not have to share CORE's storage: the approved bytes are pulled into
    # this node's own Job root when they are not there already (Issue #122 P3).
    _deliver_inputs(task, snapshot, job_id, root)
    output = _job_path(root, job_id, str(task.get("output") or ""))
    materials = [_job_path(root, job_id, item) for item in (task.get("materials") or [])]
    audio = _job_path(root, job_id, task.get("audio")) if task.get("audio") else None
    music = _job_path(root, job_id, task.get("music")) if task.get("music") else None
    subtitles = _job_path(root, job_id, task.get("subtitles")) if task.get("subtitles") else None
    watermark = _job_path(root, job_id, task.get("watermark")) if task.get("watermark") else None
    if not materials or any(item is None or not item.is_file() for item in materials):
        raise RuntimeError(
            "Assembly materials are missing from the Job storage of this node and could "
            "not be delivered from CORE"
        )
    for label, optional in (("audio", audio), ("music", music), ("subtitles", subtitles),
                            ("watermark", watermark)):
        if optional is not None and not optional.is_file():
            raise RuntimeError(f"Assembly {label} is missing from the Job storage")
    _verify_delivered_inputs(snapshot, materials=materials, audio=audio, music=music,
                             subtitles=subtitles, watermark=watermark)

    version = int(task.get("version") or 1)
    # The render is written to an attempt-scoped temporary name; CORE promotes it
    # to the immutable version only after it verified the bytes (P3/P6).
    output.parent.mkdir(parents=True, exist_ok=True)
    # The name keeps the output suffix last: an engine such as FFmpeg chooses the
    # container from the extension and refuses a ``.part`` file (#498).
    temporary = output.parent / f".{output.stem}.{task['task_id'][:8]}.part{output.suffix}"
    try:
        engine.render(
            temporary,
            images=None if task.get("task_type") == "video" else materials,
            clips=materials if task.get("task_type") == "video" else None,
            durations=[float(value) for value in (task.get("durations") or [])],
            audio=audio,
            music=music,
            subtitles=subtitles,
            aspect_ratio=str(task.get("aspect_ratio") or "16:9"),
            preset=task.get("preset"),
            watermark=watermark,
            task_type=str(task.get("task_type") or "image"),
            script=task.get("script"),
            submit_key=task.get("submit_key"),
        )
        data = temporary.read_bytes()
        verify_media(data, output.suffix)
        artifact = _media_artifact(output.name, "video", data,
                                   workflow=engine_id, task_type="video")
        artifact["contract"]["video_version"] = version
        artifact["contract"]["engine_id"] = engine_id
        artifact["contract"]["engine_snapshot"] = snapshot
        return [artifact]
    finally:
        if temporary.exists():
            temporary.unlink()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_delivered_inputs(snapshot: dict, *, materials, audio, music, subtitles,
                             watermark) -> None:
    """Prove the delivered inputs are the approved ones (Issue #122 P3/P5).

    The dispatching CORE records every staged reference with the SHA256 of the
    approved bytes (§9.15). Verifying them here is what makes delivery across a
    different storage root provable: a Worker does not trust its own Job directory,
    it renders exactly the input the approval was given for. A changed or missing
    digest is refused instead of rendered.
    """
    approved_materials = snapshot.get("materials")
    if not isinstance(approved_materials, list):
        raise RuntimeError("Assembly snapshot carries no approved scene inputs")
    if len(approved_materials) != len(materials):
        raise RuntimeError(
            f"Assembly materials do not match the approved snapshot: "
            f"{len(materials)} delivered, {len(approved_materials)} approved"
        )
    for entry, path in zip(approved_materials, materials):
        if _file_sha256(path) != str(entry.get("sha256") or ""):
            raise RuntimeError(
                f"Assembly scene {entry.get('reference')!r} does not match its approved digest"
            )
    inputs = snapshot.get("inputs")
    if not isinstance(inputs, dict):
        raise RuntimeError("Assembly snapshot carries no approved input references")
    for label, path in (("audio", audio), ("music", music), ("subtitles", subtitles),
                        ("watermark", watermark)):
        entry = inputs.get(label)
        if entry is None:
            if path is not None:
                raise RuntimeError(f"Assembly {label} is not part of the approved snapshot")
            continue
        if path is None:
            raise RuntimeError(f"Approved assembly {label} was not delivered")
        if _file_sha256(path) != str(entry.get("sha256") or ""):
            raise RuntimeError(f"Assembly {label} does not match its approved digest")


def _job_root() -> Path:
    return Path(os.getenv("JOB_ROOT", "jobs")).resolve()


def _job_path(root: Path, job_id: str, relative: str) -> Path | None:
    """Resolve a Job-scoped relative path, refusing anything outside the Job.

    CORE never sends an absolute path of its own filesystem (Issue #122 §6/P3):
    a path that escapes the Job directory, or an id that is not a plain directory
    name, is refused instead of being resolved.
    """
    if not relative:
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", job_id):
        raise RuntimeError(f"Invalid job id in assembly task: {job_id!r}")
    candidate = Path(relative)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise RuntimeError(f"Assembly input must be a Job-scoped relative path: {relative!r}")
    resolved = (root / job_id / candidate).resolve()
    if not resolved.is_relative_to(root / job_id):
        raise RuntimeError(f"Assembly input escapes the Job directory: {relative!r}")
    return resolved


def _core_base_url() -> str:
    """The CORE this node registered at, used to pull approved inputs (Issue #122 P3).

    ``CORE_ADDRESS`` comes first because it is the variable the Worker itself registers
    with (``worker/service.py``) and the one ``docker-compose.worker.yml`` requires. A
    delivery base that ignored it would resolve to an empty string on a stock
    configuration, so approved inputs would never reach a node with a different
    ``JOB_ROOT``.
    """
    raw = (os.getenv("CORE_ADDRESS") or os.getenv("CORE_URL")
           or os.getenv("CORE_API_URL")
           or os.getenv("VERTEP_CORE_URL") or "").rstrip("/")
    if not raw:
        return ""
    from worker.enrollment import local_core_connection
    return local_core_connection(raw).rstrip("/")


def _worker_auth_headers(node_name: str) -> dict[str, str]:
    """The same worker authentication CORE accepts for claim/renew/result."""
    from worker.enrollment import core_auth_token
    token = core_auth_token()
    headers = {"x-vertep-node": node_name}
    if token:
        headers["x-vertep-token"] = token
    return headers


def _fetch_approved_input(task: dict, relative: str, destination: Path,
                          expected_sha256: str) -> Path:
    """Pull one approved input from CORE when this node cannot see the bytes locally.

    Issue #122 P3: the dispatching CORE owns the approved bytes, and this node may run
    with a different ``JOB_ROOT`` on another host. The transfer is authenticated like
    every other worker route and the digest from the approved snapshot is verified before
    the file is used, so a node renders exactly the approved input or refuses the attempt.
    """
    from worker.enrollment import core_client_tls_options
    base = _core_base_url()
    node_name = str(os.getenv("NODE_NAME") or os.getenv("WORKER_NAME") or "")
    if not base or not node_name:
        raise RuntimeError(
            f"Assembly input {relative!r} is not available on this node and "
            f"CORE_ADDRESS/NODE_NAME are not configured for its delivery"
        )
    task_id = str(task.get("task_id") or "")
    url = f"{base}/api/tasks/{task_id}/inputs/{relative.lstrip('/')}"
    tls_options = core_client_tls_options(base)
    with httpx.Client(timeout=httpx.Timeout(60.0, read=600.0), **tls_options) as client:
        response = client.get(url, headers=_worker_auth_headers(node_name))
    if response.status_code != 200:
        raise RuntimeError(
            f"CORE refused to deliver assembly input {relative!r}: "
            f"HTTP {response.status_code} {response.text[:200]}"
        )
    data = response.content
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected_sha256:
        raise RuntimeError(
            f"Delivered assembly input {relative!r} does not match its approved digest"
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.parent / f".{destination.name}.delivering"
    try:
        temporary.write_bytes(data)
        # An interrupted transfer must never leave a partial file that the digest check
        # of a later run could mistake for a delivered input.
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()
    return destination


def _deliver_inputs(task: dict, snapshot: dict, job_id: str, root: Path) -> None:
    """Make every approved input of the attempt available under this node's ``JOB_ROOT``.

    Shared storage keeps working exactly as before: a file that is already there is left
    alone and only verified. When it is missing, the approved bytes are pulled from CORE
    into the same Job-scoped location, so a Worker on another host renders the approved
    input rather than failing or substituting something else. A file that exists but does
    not match its approved digest is never silently replaced — the attempt is refused by
    :func:`_verify_delivered_inputs`, so a tampered delivery is visible instead of healed.
    """
    approved: dict[str, str] = {}
    for entry in snapshot.get("materials") or []:
        reference = str(entry.get("reference") or "")
        if reference:
            approved[reference] = str(entry.get("sha256") or "")
    for entry in (snapshot.get("inputs") or {}).values():
        reference = str((entry or {}).get("reference") or "")
        if reference:
            approved[reference] = str((entry or {}).get("sha256") or "")
    if not approved:
        return
    delivered = False
    for reference, digest in approved.items():
        path = _job_path(root, job_id, reference)
        if path is None or not digest:
            raise RuntimeError(f"Assembly snapshot pins an undeliverable input: {reference!r}")
        if path.exists():
            continue
        _fetch_approved_input(task, reference, path, digest)
        delivered = True
    if delivered:
        logger.info("Assembly inputs delivered from CORE for %s", job_id)


def execute_stt(task: dict) -> list[dict]:
    """Transcribe audio on a Worker via the local faster-whisper STT runtime (#544)."""
    from adapters.providers.stt_backends import FasterWhisperProvider

    audio_base64 = task.get("audio_base64")
    audio_path_raw = task.get("audio_path")
    filename = str(task.get("filename") or "audio.wav").strip() or "audio.wav"
    if isinstance(audio_base64, str) and audio_base64.strip():
        audio_bytes = base64.b64decode(audio_base64, validate=True)
    elif isinstance(audio_path_raw, str) and audio_path_raw.strip():
        job_root = Path(os.getenv("JOB_ROOT", "storage/jobs")).resolve()
        candidate = Path(audio_path_raw)
        resolved = candidate.resolve() if candidate.is_absolute() else (job_root / candidate).resolve()
        if resolved != job_root and job_root not in resolved.parents:
            raise ValueError("STT audio_path escapes JOB_ROOT")
        if not resolved.is_file():
            raise FileNotFoundError(f"STT audio file not found: {audio_path_raw}")
        audio_bytes = resolved.read_bytes()
        filename = resolved.name
    else:
        raise ValueError("STT task requires audio_base64 or audio_path")

    stt_url = os.getenv("STT_URL", "http://stt:8099").rstrip("/")
    provider = FasterWhisperProvider(
        url=stt_url,
        model=str(task.get("model") or os.getenv("STT_MODEL") or "").strip() or None,
        post=lambda url, **kwargs: migration_post(httpx, url, **kwargs),
    )
    transcript = provider.transcribe_bytes(
        audio_bytes,
        filename=filename,
        language=task.get("language"),
        model=task.get("model"),
        vad_filter=bool(task.get("vad_filter", True)),
    )
    payload = json.dumps(transcript, ensure_ascii=False).encode("utf-8")
    scene_id = task.get("scene_id") or "stt"
    artifact = _artifact(f"transcript-{scene_id}.json", "transcript", payload)
    artifact["contract"] = {
        "format": transcript["format"],
        "provider": transcript["provider"],
        "engine": transcript["engine"],
        "model": transcript["model"],
        "language": transcript["language"],
        "duration": transcript["duration"],
        "audio_sha256": transcript["audio_sha256"],
        "sha256": hashlib.sha256(payload).hexdigest(),
        "size": len(payload),
    }
    return [artifact]


def execute_lora_train(task: dict) -> list[dict]:
    """Train a character LoRA on a GPU Worker via isolated ostris/ai-toolkit (#548)."""
    import tempfile
    from adapters.lora_training import (
        LORA_CONTRACT_FORMAT,
        prepare_character_dataset,
        save_lora_artifact,
        validate_base_model,
    )

    character_id = str(task.get("character_id") or "").strip()
    base_model = str(task.get("base_model") or "").strip()
    spec = validate_base_model(base_model)
    trigger_word = str(task.get("trigger_word") or f"vertep_{character_id}").strip()
    steps = int(task.get("steps") or 1000)
    rank = int(task.get("rank") or 16)
    learning_rate = float(task.get("learning_rate") or 1e-4)
    resolution = int(task.get("resolution") or spec["default_resolution"])

    images_payload: list[dict] = []
    if task.get("character_references"):
        images_payload = [{"filename": name, "content_base64": base64.b64encode(data).decode("ascii"),
                           "caption": f"portrait of {trigger_word}"}
                          for name, data in _fetch_character_references(task)]
        ds_sha = hashlib.sha256(
            json.dumps(images_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
    elif isinstance(task.get("images"), list) and task["images"]:
        images_payload = list(task["images"])
        ds_sha = hashlib.sha256(
            json.dumps(images_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
    else:
        with tempfile.TemporaryDirectory(prefix="vertep-lora-ds-") as ds_tmp:
            dataset = prepare_character_dataset(
                character_id,
                Path(ds_tmp),
                trigger_word=trigger_word,
            )
            ds_sha = dataset["dataset_sha256"]
            for entry in dataset["images"]:
                img_path = Path(ds_tmp) / entry["filename"]
                cap_path = Path(ds_tmp) / entry["caption_file"]
                images_payload.append({
                    "filename": entry["filename"],
                    "content_base64": base64.b64encode(img_path.read_bytes()).decode("ascii"),
                    "caption": cap_path.read_text(encoding="utf-8").strip(),
                })

    endpoint = os.getenv("LORA_TRAINER_URL", "http://lora-trainer:8101").rstrip("/") + "/train"
    response = migration_post(
        httpx,
        endpoint,
        json={
            "character_id": character_id,
            "base_model": spec["model"],
            "trigger_word": trigger_word,
            "steps": steps,
            "rank": rank,
            "learning_rate": learning_rate,
            "resolution": resolution,
            "images": images_payload,
        },
        timeout=int(os.getenv("LORA_TRAIN_TIMEOUT_SECONDS", "14400")),
    )
    response.raise_for_status()
    body = response.json()
    lora_b64 = body.get("lora_base64")
    if not isinstance(lora_b64, str) or not lora_b64:
        raise RuntimeError("LoRA trainer returned no weights")
    lora_bytes = base64.b64decode(lora_b64, validate=True)
    actual_sha = hashlib.sha256(lora_bytes).hexdigest()
    if body.get("sha256") and body["sha256"] != actual_sha:
        raise RuntimeError("LoRA artifact SHA256 mismatch")

    lora_root = Path(os.getenv("LORA_MODELS_ROOT", "models/loras"))
    saved = save_lora_artifact(
        lora_bytes,
        character_id=character_id,
        base_model=spec["model"],
        trigger_word=trigger_word,
        steps=steps,
        rank=rank,
        dataset_sha256=body.get("dataset_sha256") or ds_sha,
        output_root=lora_root,
        filename=body.get("filename"),
    )
    artifact = _artifact(saved["filename"], "lora", lora_bytes)
    artifact["contract"] = {
        "format": LORA_CONTRACT_FORMAT,
        "engine": "ai-toolkit",
        "character_id": character_id,
        "base_model": spec["model"],
        "base_model_license": spec["license"],
        "trigger_word": trigger_word,
        "steps": steps,
        "rank": rank,
        "comfyui_lora_name": saved["comfyui_lora_name"],
        "dataset_sha256": saved["dataset_sha256"],
        "sha256": actual_sha,
        "size": len(lora_bytes),
    }
    return [artifact]


def _resolve_lipsync_portrait(task: dict) -> tuple[bytes, str]:
    """Resolve portrait/avatar media from task payload or character references (#551)."""
    portrait_b64 = task.get("portrait_base64")
    if isinstance(portrait_b64, str) and portrait_b64.strip():
        filename = str(task.get("portrait_filename") or "avatar.png").strip() or "avatar.png"
        return base64.b64decode(portrait_b64, validate=True), Path(filename).name

    portrait_path_raw = task.get("portrait_path")
    if isinstance(portrait_path_raw, str) and portrait_path_raw.strip():
        root = Path(os.getenv("JOB_ROOT", "storage/jobs")).resolve()
        resolved = (root / portrait_path_raw).resolve()
        if root not in resolved.parents:
            raise ValueError("Lip-sync portrait_path escapes allowed storage roots")
        if not resolved.is_file():
            raise FileNotFoundError(f"Lip-sync portrait file not found: {portrait_path_raw}")
        return resolved.read_bytes(), resolved.name

    requested = str(task.get("portrait_filename") or "").strip()
    for filename, data in _fetch_character_references(task):
        if not requested or requested == filename:
            return data, filename
    if task.get("character_id"):
        raise FileNotFoundError("Character has no matching reference portrait in this task")
    raise ValueError("Lip-sync task requires portrait_base64, portrait_path, or character_references")


def _resolve_lipsync_audio(task: dict) -> tuple[bytes, str, str | None]:
    """Resolve and verify WAV audio (including audio_contract/v1 SHA256) for lip-sync (#551)."""
    audio_artifact = task.get("audio_artifact")
    audio_contract = task.get("audio_contract")
    filename = str(task.get("audio_filename") or "speech.wav").strip() or "speech.wav"

    if isinstance(audio_artifact, dict) and audio_artifact.get("data_base64"):
        audio_bytes = base64.b64decode(str(audio_artifact["data_base64"]), validate=True)
        filename = str(audio_artifact.get("filename") or filename).strip() or "speech.wav"
        if audio_contract is None and isinstance(audio_artifact.get("contract"), dict):
            audio_contract = audio_artifact["contract"]
    elif isinstance(task.get("audio_base64"), str) and task["audio_base64"].strip():
        audio_bytes = base64.b64decode(task["audio_base64"], validate=True)
    elif isinstance(task.get("audio_path"), str) and task["audio_path"].strip():
        job_root = Path(os.getenv("JOB_ROOT", "storage/jobs")).resolve()
        candidate = Path(task["audio_path"])
        resolved = candidate.resolve() if candidate.is_absolute() else (job_root / candidate).resolve()
        if resolved != job_root and job_root not in resolved.parents:
            raise ValueError("Lip-sync audio_path escapes JOB_ROOT")
        if not resolved.is_file():
            raise FileNotFoundError(f"Lip-sync audio file not found: {task['audio_path']}")
        audio_bytes = resolved.read_bytes()
        filename = resolved.name
    else:
        raise ValueError("Lip-sync task requires audio_artifact, audio_base64, or audio_path")

    contract_format: str | None = None
    if isinstance(audio_contract, dict):
        contract_format = str(audio_contract.get("format") or "").strip() or None
        if contract_format and contract_format != "audio_contract/v1":
            raise ValueError(f"Unsupported audio contract format: {contract_format}")
        expected_sha = str(audio_contract.get("sha256") or "").strip()
        if expected_sha and hashlib.sha256(audio_bytes).hexdigest() != expected_sha:
            raise RuntimeError("Lip-sync input audio does not match audio_contract/v1 sha256")

    return audio_bytes, Path(filename).name, contract_format


def execute_lipsync(task: dict) -> list[dict]:
    """Animate a character avatar portrait against WAV speech via MuseTalk on GPU Worker (#551)."""
    from adapters.providers.lipsync_backends import LIPSYNC_CONTRACT_FORMAT, MuseTalkProvider

    portrait_bytes, portrait_filename = _resolve_lipsync_portrait(task)
    audio_bytes, audio_filename, audio_contract_format = _resolve_lipsync_audio(task)
    character_id = str(task.get("character_id") or "").strip() or None
    scene_id = task.get("scene_id")
    fps = int(task.get("fps") or 25)
    bbox_shift = int(task.get("bbox_shift") or 0)

    endpoint = os.getenv("MUSETALK_URL", "http://musetalk:8102").rstrip("/")
    provider = MuseTalkProvider(
        url=endpoint,
        post=lambda url, **kwargs: migration_post(httpx, url, **kwargs),
    )
    video_bytes, meta = provider.animate_bytes(
        portrait_bytes,
        audio_bytes,
        portrait_filename=portrait_filename,
        audio_filename=audio_filename,
        fps=fps,
        bbox_shift=bbox_shift,
        character_id=character_id,
    )
    output_name = f"lipsync-{scene_id or character_id or 'avatar'}.mp4"
    artifact = _media_artifact(
        output_name,
        "video",
        video_bytes,
        workflow="musetalk",
        task_type="lipsync",
    )
    artifact["contract"].update({
        "format": LIPSYNC_CONTRACT_FORMAT,
        "provider": meta["provider"],
        "engine": meta["engine"],
        "license": meta["license"],
        "character_id": character_id,
        "scene_id": scene_id,
        "fps": meta["fps"],
        "bbox_shift": meta["bbox_shift"],
        "audio_sha256": meta["audio_sha256"],
        "portrait_sha256": meta["portrait_sha256"],
        "audio_contract_format": audio_contract_format,
    })
    return [artifact]


def _download_book(task: dict, destination: Path) -> None:
    """Stream the PDF to disk: it can be hundreds of MB."""
    from worker.enrollment import core_client_tls_options
    base = _core_base_url()
    node_name = str(os.getenv("NODE_NAME") or os.getenv("WORKER_NAME") or "")
    digest = hashlib.sha256()
    url = f"{base}/api/tasks/{task['task_id']}/inputs/{task['pdf']['name']}"
    with httpx.Client(timeout=httpx.Timeout(60.0, read=600.0), **core_client_tls_options(base)) as client, \
            client.stream("GET", url, headers=_worker_auth_headers(node_name)) as response:
        if response.status_code != 200:
            raise RuntimeError(f"CORE refused to deliver the PDF: HTTP {response.status_code}")
        with destination.open("wb") as target:
            for chunk in response.iter_bytes(1024 * 1024):
                digest.update(chunk)
                target.write(chunk)
    if digest.hexdigest() != task["pdf"]["sha256"]:
        raise RuntimeError("Delivered PDF does not match its digest")


def execute_knowledge_extract(task: dict) -> list[dict]:
    """Deterministic document extraction, sanitization, and optional OCR on CPU Worker (#506 K2)."""
    from worker.knowledge_extractor import extract_from_task, extract_pdf_file
    if task.get("pdf"):
        import tempfile
        with tempfile.TemporaryDirectory(prefix="vertep-pdf-") as folder:
            book = Path(folder) / "book.pdf"
            _download_book(task, book)
            result = extract_pdf_file(book, sha256=task["pdf"]["sha256"], language=task["language"])
    else:
        result = extract_from_task(task)
    payload = json.dumps(result, ensure_ascii=False).encode("utf-8")
    return [_artifact("knowledge_extract.json", "knowledge_extract", payload)]


EXECUTORS = {"text": execute_text, "script": execute_script, "voice": execute_voice,
             "stt": execute_stt,
             "lora_train": execute_lora_train,
             "lipsync": execute_lipsync,
             "publish": execute_publisher, "backup": execute_backup,
             "image": execute_image, "video": execute_video,
             "assembly": execute_assembly,
             "storyboard": execute_storyboard,
             "knowledge_extract": execute_knowledge_extract}
# Retain the documented executor symbol; keys are signed module IDs, not node roles.
ROLE_TASKS = MODULE_TASKS


def execute_role_task(task: dict, *, _routing: bool = False, _migration: bool = False) -> list[dict]:
    if task.get("module_name"):
        from worker.module_runtime import execute_module
        return execute_module(task["module_name"], task)
    task_type = task.get("task")
    if task_type not in supported_tasks():
        raise PermissionError(f"No applied Worker module supports task {task_type}")
    if not _migration and not _routing:
        from worker.migration import ROUTES, execute
        for module, (_, kinds) in ROUTES.items():
            if module in effective_modules() and task_type in kinds:
                return execute(module, task, execute_role_task)
    if not _routing and task_type in {"script", "text", "image", "video"}:
        from worker.gpu_routing import router_for
        router = router_for(execute_role_task)
        if router is not None:
            capability = {"script": "text_generation", "text": "text_generation",
                          "image": "image_generation", "video": "video_generation"}[task_type]
            result = migration_external(("gpu_router", capability, task), lambda: router.execute(capability, task))
            if result.get("status") not in {"complete", "completed"}:
                raise RuntimeError("Provider has not completed inference")
            return result["artifacts"]
    executor = EXECUTORS.get(task_type)
    if not executor:
        raise ValueError(f"No executor for task type {task_type}")
    return executor(task)
