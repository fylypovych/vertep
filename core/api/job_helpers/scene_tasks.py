"""Scene task construction, Worker selection and queueing."""

import os
import re
import time
from pathlib import Path


from ...dispatcher import available_worker
from ...models import StageName
from ...state import (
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


def _task_for(job, scene=None) -> dict:
    workflow = job.workflow or "workflows/image/demo.json"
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
    workflow_registry.load(parts[1], parts[2])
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
