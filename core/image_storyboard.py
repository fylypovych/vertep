"""Image storyboard: preview images per scene via GPU Worker/ComfyUI."""
from __future__ import annotations
import base64, binascii, os
from pathlib import Path
from .models import Job
from adapters.telegram import TelegramAdapter


def _image_task_for(job: Job, storyboard_version: int, scene, image_version: int) -> dict:
    try:
        from .configuration import job_character
        ch = job_character(job)
        # Same order as job creation, so frames and scenes use one template.
        from .workflows import character_workflow
        workflow = character_workflow(ch, "image")
    except Exception:
        workflow = None
    workflow = workflow or (job.workflow if (job.workflow or "").startswith("workflows/image/") else None) or "workflows/image/demo.json"
    from .workflows import workflow_min_vram_mb, workflow_metadata
    meta = workflow_metadata(workflow)
    prompt = scene.image_prompt or scene.prompt or job.topic
    from .api.job_helpers.scene_tasks import reference_task_fields
    return {
        "job_id": job.job_id, "task": "image", "task_type": "image",
        "kind": "image_storyboard", "storyboard_version": storyboard_version,
        "image_version": image_version, "scene_index": scene.index,
        "scene_id": getattr(scene, "scene_id", None) or f"sb-{storyboard_version}-{scene.index}",
        "prompt": prompt, "topic": prompt, "workflow": workflow,
        "priority": job.priority, "min_vram_mb": max(workflow_min_vram_mb(workflow), 0 if job.task_type == "video" else job.min_vram_mb), "task_id": None,
        "translate_to_english": meta.get("translate_to_english", True),
        # Same references as the scene images, only for frames that name the character.
        **reference_task_fields(job.character_id, workflow, "image", job=job, prompt=prompt),
    }


def queue_image_storyboard(store, job: Job, storyboard_version: int, scene_indexes: list[int] | None = None) -> Job:
    from .models import JobStatus
    from .state import result_locks
    with result_locks[job.job_id]:
        if job.status in {JobStatus.PAUSED, JobStatus.CANCELLED}:
            return job
        return _queue_image_storyboard(store, job, storyboard_version, scene_indexes)


def _queue_image_storyboard(store, job: Job, storyboard_version: int,
                            scene_indexes: list[int] | None = None) -> Job:
    from .state import task_queue
    storyboard = next((s for s in job.storyboards if s.version == storyboard_version), None)
    if not storyboard:
        raise KeyError("Storyboard not found")
    storyboard.image_status = "generating"
    job.image_storyboard_error = None
    job.active_storyboard_version = storyboard_version
    job.active_image_version = storyboard.image_version
    targets = set(scene_indexes) if scene_indexes else {s.index for s in storyboard.scenes}
    queued = 0
    for scene in storyboard.scenes:
        if scene.index not in targets:
            continue
        if not scene.scene_id:
            scene.scene_id = f"sb-{storyboard_version}-{scene.index}"
        if not scene.image_prompt:
            scene.image_prompt = scene.prompt
        scene.image_version = storyboard.image_version
        task = _image_task_for(job, storyboard_version, scene, storyboard.image_version)
        enqueued = task_queue.enqueue(task)
        job.image_storyboard_task_ids[enqueued["task_id"]] = scene.scene_id
        job.image_storyboard_task_versions[enqueued["task_id"]] = {
            "storyboard_version": storyboard_version,
            "image_version": storyboard.image_version,
        }
        store.repository.record_task(enqueued, "QUEUED", None)
        queued += 1
    store.event(job, f"IMAGE STORYBOARD {storyboard_version}:{storyboard.image_version} QUEUED {queued} scene(s)")
    return job


def handle_image_result(store, job: Job, task_id: str, success: bool, image_base64: str | None = None,
                        error: str | None = None, artifacts: list[dict] | None = None) -> Job:
    from .models import JobStatus
    from .state import result_locks
    with result_locks[job.job_id]:
        if job.status in {JobStatus.PAUSED, JobStatus.CANCELLED}:
            return job
        return _handle_image_result(store, job, task_id, success, image_base64, error, artifacts)


def _handle_image_result(store, job: Job, task_id: str, success: bool, image_base64: str | None,
                         error: str | None, artifacts: list[dict] | None) -> Job:
    from .artifacts import register_artifact
    from .file_validation import validate_media_contract, validate_media_integrity
    scene_id = job.image_storyboard_task_ids.get(task_id)
    if scene_id is None:
        return job
    versions = job.image_storyboard_task_versions.get(task_id)
    if versions:
        if versions.get("storyboard_version") != job.active_storyboard_version:
            job.image_storyboard_task_ids.pop(task_id, None)
            job.image_storyboard_task_versions.pop(task_id, None)
            return job
        storyboard = next((s for s in job.storyboards if s.version == job.active_storyboard_version), None)
        if storyboard and versions.get("image_version") != storyboard.image_version:
            job.image_storyboard_task_ids.pop(task_id, None)
            job.image_storyboard_task_versions.pop(task_id, None)
            return job
    storyboard = next((s for s in job.storyboards if s.version == job.active_storyboard_version), None)
    scene = next((s for s in (storyboard.scenes if storyboard else []) if s.scene_id == scene_id), None) if storyboard else None
    if not success:
        if storyboard:
            storyboard.image_status = "pending"
        job.image_storyboard_error = error or "unknown error"
        job.image_storyboard_task_ids.pop(task_id, None)
        job.image_storyboard_task_versions.pop(task_id, None)
        store.event(job, f"IMAGE STORYBOARD SCENE {scene.index if scene else '?'} FAILED: {error}")
        return job
    raw_images: list[tuple[str, bytes]] = []
    if artifacts:
        for item in artifacts:
            b64 = item.get("data_base64") or item.get("image_base64") or ""
            fname = item.get("filename") or f"sb-{storyboard.version}-{scene.index}.png"
            try:
                data = base64.b64decode(b64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError(f"Invalid base64: {exc}") from exc
            validate_media_integrity(data, Path(fname).suffix.lower() or ".png")
            validate_media_contract(item, data, expected="image")
            raw_images.append((fname, data))
    elif image_base64:
        try:
            data = base64.b64decode(image_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError(f"Invalid base64: {exc}") from exc
        fname = f"sb-{storyboard.version}-{scene.index}.png"
        validate_media_integrity(data, ".png")
        raw_images.append((fname, data))
    if not raw_images:
        raise ValueError("No image data provided")
    fname, data = raw_images[0]
    # Issue #6: path must include BOTH storyboard version and image version so
    # different storyboard versions with the same image_version never overwrite
    # an older artifact (which would silently change its checksum).
    folder = store.root / job.job_id / "storyboard" / f"sb{storyboard.version}" / f"v{storyboard.image_version}"
    folder.mkdir(parents=True, exist_ok=True)
    suffix = Path(fname).suffix or ".png"
    safe_name = f"scene-{scene.index:03d}-sb{storyboard.version}-v{storyboard.image_version}{suffix}"
    path = folder / safe_name
    path.write_bytes(data)
    artifact = register_artifact(job, store.root, path, "storyboard_image",
                                 scene_id=scene.scene_id, task_id=task_id,
                                 workflow=storyboard.prompt_version if storyboard else "")
    scene.image_artifact_id = artifact.artifact_id
    scene.artifact_id = artifact.artifact_id
    job.image_storyboard_task_ids.pop(task_id, None)
    job.image_storyboard_task_versions.pop(task_id, None)
    if storyboard and all(s.image_artifact_id for s in storyboard.scenes):
        storyboard.image_status = "ready"
        from .models import JobStatus
        if job.status == JobStatus.STORYBOARD_PENDING_APPROVAL:
            store.transition(
                job, JobStatus.STORYBOARD_READY,
                f"IMAGE STORYBOARD {storyboard.version}:{storyboard.image_version} READY")
        else:
            store.event(job, f"IMAGE STORYBOARD {storyboard.version}:{storyboard.image_version} READY")
        if job.source.startswith("telegram:"):
            chat_id = job.source.split(":", 2)[1]
            try:
                from .storyboard_telegram import send_storyboard_images, storyboard_keyboard, render_storyboard
                shown = send_storyboard_images(chat_id, job, storyboard, store.root)
                chunks = render_storyboard(job, storyboard, shown_with_photo=shown)
                for index, chunk in enumerate(chunks):
                    markup = storyboard_keyboard(job.job_id, storyboard.version) if index == len(chunks) - 1 else None
                    TelegramAdapter().send_message(chat_id, chunk, markup)
            except Exception:
                pass
    return job
