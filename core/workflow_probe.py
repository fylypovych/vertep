"""One isolated workflow probe through the existing authenticated Worker queue."""
from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from core.dispatcher import available_worker
from core.models import Job, JobStatus

JOB_ID = "workflow-probe"
KIND = "workflow_probe"
_probes = {}
_lock = threading.RLock()


def digest(workflow):
    return hashlib.sha256(json.dumps(workflow, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def worker_for(workers, task):
    from core.module.routing import eligible
    kind = task["task"]
    job = Job(job_id=JOB_ID, character_id="", topic=task["topic"], priority=5,
              status=JobStatus.NEW, created_at=datetime.now(timezone.utc).isoformat(),
              task_type=kind, min_vram_mb=task["min_vram_mb"], workflow=task["workflow"])
    return available_worker(eligible(workers, kind), job,
                            task_type=kind, min_vram_mb=job.min_vram_mb)


def start(kind, name, topic, reference=None):
    from core import state
    from core.comfyui_model_downloads import require_models
    from core.system_state import dispatch_allowed
    document = state.workflow_registry.load(kind, name)
    meta = document["meta"]
    if meta.get("origin") != "comfyui":
        raise ValueError("Пробу можна запустити лише для шаблону з бібліотеки ComfyUI")
    if not document["validation"]["valid"]:
        raise ValueError("Шаблон має помилки")
    require_models(meta.get("required_models", []))
    if not dispatch_allowed():
        raise ValueError("Видачу завдань призупинено")
    if reference:
        if not meta.get("supports_reference"):
            raise ValueError("Шаблон не підтримує вхідну картинку")
        reference_bytes = base64.b64decode(reference, validate=True)
        from core.file_validation import validate_media_integrity
        validate_media_integrity(reference_bytes, ".png")
        if len(reference_bytes) > 10 * 1024 * 1024:
            raise ValueError("Картинка для проби більша за 10 МБ")
    if meta.get("input_mode") == "image_video" and not reference:
        raise ValueError("Додайте картинку для проби")
    task = {"job_id": JOB_ID, "task_id": "workflow-probe-" + uuid.uuid4().hex,
            "task": kind, "kind": KIND, "workflow": f"workflows/{kind}/{name}",
            "workflow_sha256": digest(document["workflow"]), "priority": 5,
            "min_vram_mb": meta.get("min_vram_mb") or 0, "topic": topic[:1000],
            "translate_to_english": meta.get("translate_to_english", True)}
    if worker_for(list(state.store.workers.values()), task) is None:
        raise ValueError("Немає готового вузла, який може виконати цю пробу")
    with _lock:
        if any(p["status"] in {"queued", "running"} for p in _probes.values()):
            raise ValueError("Інша проба ще виконується")
        _probes[task["task_id"]] = {"task": task, "reference": reference, "status": "queued", "created": time.monotonic(),
                                   "owner": None, "error": None}
    state.task_queue.enqueue(task)
    # A probe is never silently left in the queue forever.
    threading.Thread(target=_expire, args=(task["task_id"],), daemon=True).start()
    return snapshot(task["task_id"])


def _expire(task_id):
    time.sleep(2100)  # longer than one ComfyUI generation (adapters.comfyui), so that limit reports first
    from core import state
    with _lock:
        probe = _probes.get(task_id)
        if not probe or probe["status"] not in {"queued", "running"}:
            return
        probe.update(status="failed", error="Час очікування проби вичерпано")
        if probe["owner"]:
            state.task_queue.request_cancel(probe["owner"], task_id)
        else:
            state.task_queue.discard(task_id)


def snapshot(task_id):
    with _lock:
        probe = _probes.get(task_id)
        if probe is None:
            raise KeyError(task_id)
        return {"id": task_id, "status": probe["status"], "error": probe["error"],
                "workflow": probe["task"]["workflow"]}


def pending(task_id):
    with _lock:
        probe = _probes.get(task_id)
        return bool(probe and probe["status"] in {"queued", "running"})


def claimed(task_id, node_name):
    from core import state
    with _lock:
        probe = _probes.get(task_id)
        if not probe or not pending(task_id):
            return False
        previous = probe["owner"]
        if previous and previous != node_name:
            state.task_queue.request_cancel(previous, task_id)
        probe.update(status="running", owner=node_name)
        return True


def delivery(task):
    """The probe as its Worker receives it; the queue never holds the uploaded image."""
    with _lock:
        return {**task, "probe_reference": _probes[task["task_id"]].get("reference")}


def renew(task_id, node_name):
    from core import state
    with _lock:
        probe = _probes.get(task_id)
        if not probe or not pending(task_id) or probe["owner"] != node_name:
            return False
        return state.task_queue.renew(task_id, active_only=True, preview_owner=node_name)


def complete(result):
    from core import state
    from core.file_validation import validate_media_contract, validate_media_integrity
    from core.voice_dispatch import release_worker
    with _lock:
        probe = _probes.get(result.task_id)
        if not probe or not pending(result.task_id) or probe["owner"] != result.node_name:
            # Late result against a retired owner: release only that worker,
            # without touching the current owner's queue lease or verification.
            release_worker(result.node_name, result.task_id)
            return False
        if not state.task_queue.inflight_active(result.task_id, preview_owner=result.node_name):
            return False
        task = probe["task"]
        try:
            if not result.success or result.cancelled:
                raise ValueError(result.error or "Вузол не виконав пробу")
            kind = task["task"]
            artifact = next((a for a in result.artifacts if a.get("kind") == kind), None)
            if artifact is None:
                raise ValueError("Вузол не повернув зображення або відео")
            data = base64.b64decode(artifact["data_base64"], validate=True)
            suffix = Path(artifact["filename"]).suffix.lower()
            if suffix not in ({"image": {".png", ".jpg", ".jpeg", ".webp", ".ppm"},
                               "video": {".mp4", ".webm", ".mov"}}[kind]):
                raise ValueError("Probe returned an unsupported media type")
            validate_media_integrity(data, suffix)
            contract = artifact.get("contract") or {}
            if contract.get("workflow") != task["workflow"] or contract.get("kind") != kind:
                raise ValueError("Probe result does not match workflow contract")
            validate_media_contract(artifact, data, expected=kind)
            _, workflow_kind, name = task["workflow"].split("/")
            current = state.workflow_registry.load(workflow_kind, name)
            if digest(current["workflow"]) != task["workflow_sha256"]:
                raise ValueError("Шаблон змінено під час проби")
            meta = {**current["meta"], "verified": True, "verified_sha256": task["workflow_sha256"],
                    "verified_at": datetime.now(timezone.utc).isoformat()}
            state.workflow_registry._save_meta(workflow_kind, name, meta)
            probe["status"] = "passed"
        except (ValueError, KeyError, OSError, RuntimeError) as error:
            probe.update(status="failed", error=str(error)[:500])
        state.task_queue.ack(result.task_id)
        release_worker(result.node_name, result.task_id)
        return True
