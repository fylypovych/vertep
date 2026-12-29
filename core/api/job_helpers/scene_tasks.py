"""Scene task construction, Worker selection and queueing."""

import base64
import hashlib
import os
import re
import time
from pathlib import Path


from ...dispatcher import available_worker
from ...models import StageName
from ...state import (
    logger,
    store,
    task_queue,
    workflow_registry,
)
from .tts import _authorize_voice_task


def _select_worker(
        workers: list[dict],
        job,
        task_type: str | None = None,
        min_vram_mb: int | None = None,
        voice_requirements: dict | None = None):
    from ...module.routing import eligible
    workers = eligible(workers, task_type)  # #497: lifecycle-managed functions run only on READY placed instances
    if not workers:
        return None
    return available_worker(workers, job, task_type=task_type, min_vram_mb=min_vram_mb,
                            voice_requirements=voice_requirements)


def workflow_input_image(job, reference: dict) -> bytes:
    """Bytes of the approved storyboard frame, still the ones that were approved."""
    artifact = next((item for item in job.artifacts if item.artifact_id == reference["artifact_id"]), None)
    if artifact is None:
        raise ValueError("Image-to-video workflow requires an approved storyboard image")
    root = (store.root / job.job_id).resolve()
    image_path = (root / artifact.path).resolve()
    if root not in image_path.parents:
        raise ValueError("Invalid storyboard image path")
    if image_path.stat().st_size > 10 * 1024 * 1024:
        raise ValueError("Storyboard image exceeds workflow input limit")
    data = image_path.read_bytes()
    if hashlib.sha256(data).hexdigest() != reference["sha256"]:
        raise ValueError("Storyboard image no longer matches approved artifact")
    return data


def with_workflow_input(job, task: dict) -> dict:
    """The task as its assigned Worker receives it: the queue and history keep only the frame's id."""
    reference = task.get("workflow_input_artifact")
    if not reference:
        return task
    try:
        return {**task, "workflow_input_image": base64.b64encode(workflow_input_image(job, reference)).decode()}
    except (ValueError, OSError) as error:
        # Without the image the Worker fails the task and names the missing input.
        logger.warning("workflow input image unavailable task=%s: %s", task.get("task_id"), error)
        return task


def _task_for(job, scene=None) -> dict:
    workflow = job.workflow or f"workflows/{job.task_type}/demo.json"
    from ...workflows import workflow_metadata
    meta = workflow_metadata(workflow) if job.task_type in {"image", "video"} else {}
    input_artifact = None
    if job.task_type == "video" and meta.get("input_mode") == "image_video":
        # The approved storyboard scene, not an arbitrary character portrait.
        storyboard = next((item for item in job.storyboards if item.version == job.active_storyboard_version), None)
        frame = next((item for item in storyboard.scenes if item.scene_id == getattr(scene, "scene_id", None)
                      or item.index == getattr(scene, "index", None)), None) if storyboard is not None else None
        artifact = next((item for item in job.artifacts if item.artifact_id == getattr(frame, "image_artifact_id", None)), None)
        if artifact is None:
            raise ValueError("Image-to-video workflow requires an approved storyboard image")
        input_artifact = {"artifact_id": artifact.artifact_id, "sha256": artifact.sha256}
        workflow_input_image(job, input_artifact)
    script = job.script
    task_id = job.active_task_id
    scene_id = None
    if scene is not None:
        scene_id = scene.scene_id
        task_id = scene.task_id
        script = {"scenes": [{"prompt": scene.prompt,
                              "video_prompt": scene.video_prompt,
                              "voiceover": scene.voiceover,
                              "duration": scene.duration}]}
    return {
        "job_id": job.job_id,
        "task": job.task_type,
        "priority": job.priority,
        "min_vram_mb": job.min_vram_mb,
        "workflow": workflow,
        "topic": job.topic,
        "script": script,
        "task_id": task_id,
        "scene_id": scene_id,
        **({"translate_to_english": meta["translate_to_english"]} if "translate_to_english" in meta else {}),
        **({"workflow_input_artifact": input_artifact} if input_artifact else {}),
        **reference_task_fields(job.character_id, workflow, job.task_type, job=job,
                                prompt=scene.prompt if scene is not None else None)}


def _character_in_frame(name: str, prompt: str) -> bool:
    """Whether the description names the character, in any Ukrainian case ending.

    shortcut: compares the stem of the longest word of the name, store an explicit
    flag per scene if characters with similar names appear in one video.
    """
    word = max(re.findall(r"\w+", name.lower()), key=len, default="")
    return word[:max(4, len(word) - 2)] in prompt.lower()


def reference_task_fields(character_id: str, workflow: str, task_type: str, *, job=None,
                          prompt: str | None = None) -> dict:
    """Attach the character's references to its image tasks by default.

    A character with references must not be rendered by the plain default workflow, which
    has no image input; a workflow chosen explicitly is kept and checked on the worker.
    """
    if task_type != "image":
        return {}
    from ...workflows import workflow_metadata
    meta = workflow_metadata(workflow)
    if meta.get("origin") == "comfyui" and not meta.get("supports_reference"):
        return {}
    from ...character_references import job_references, list_references
    references = job_references(job) if job is not None else list_references(character_id)
    if not references:
        return {}
    if job is not None and prompt:
        # A crowd, a map or another person must not be drawn with the character's face.
        from ...configuration import job_character
        if not _character_in_frame(job_character(job).name, prompt):
            return {}
    if workflow == "workflows/image/demo.json":
        workflow = os.getenv("COMFYUI_REFERENCE_WORKFLOW", "workflows/image/ip-adapter.json")
    return {"workflow": workflow, "character_references": [
        {"filename": item["filename"], "sha256": item["sha256"]} for item in references]}


def _validate_workflow_reference(reference: str | None, task_type: str) -> str:
    value = reference or f"workflows/{task_type}/demo.json"
    parts = Path(value).as_posix().split("/")
    if len(parts) != 3 or parts[0] != "workflows" or parts[1] != task_type:
        raise ValueError("Workflow must use workflows/<task_type>/<name>.json")
    document = workflow_registry.load(parts[1], parts[2])
    from ...comfyui_model_downloads import require_models
    try:
        require_models(document["meta"].get("required_models", []))
    except RuntimeError as error:
        raise ValueError(str(error)) from error
    return value


def _enqueue_job_task(
        job,
        scene=None,
        *,
        new_attempt: bool = False,
        delay: float = 0) -> dict | None:
    task = _task_for(job, scene)
    if job.task_type == "voice" and not _authorize_voice_task(
        job, task, StageName.ASSETS, query=task["topic"]
    ):
        return None
    if delay:
        task["not_before"] = time.time() + delay
    queued = task_queue.enqueue(task, new_attempt=new_attempt)
    job.active_task_id = queued["task_id"]
    if scene is not None:
        scene.task_id = queued["task_id"]
        job.active_task_ids[queued["task_id"]] = scene.scene_id
    store.repository.record_task(queued, "QUEUED")
    suffix = f" FOR {scene.scene_id}" if scene is not None else ""
    store.event(job, f"TASK {queued['task_id']} QUEUED{suffix}")
    return queued
