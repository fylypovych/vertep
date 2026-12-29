"""Character knowledge extraction through the regular Worker task queue (#506 K2).

CORE never parses documents (AGENTS.md §3.1): a job-less ``knowledge_extract``
task goes into the task queue like the voice preview (``voice_dispatch``), a Text
Worker claims it via ``/api/tasks/claim`` and returns the extraction through
``/api/tasks/result``. The task carries its own routing (character, brand,
source), so nothing but the queue is held in memory. Works in static and
dynamic workflow mode alike, since Workers always claim from this queue first.
"""

from __future__ import annotations

import logging
import uuid

from . import voice_dispatch
from .dispatcher import available_worker

logger = logging.getLogger(__name__)

TASK_KIND = "knowledge_extract"
JOB_ID = "knowledge-extract"  # synthetic owner; no Job with this id exists
MAX_ACTIVE = 8  # these tasks carry the document itself
MAX_PDF = 50


class ExtractionNotQueued(RuntimeError):
    """The task could not be queued; the source stays registered."""


def is_extract_task(task: dict | None) -> bool:
    return bool(task) and task.get("kind") == TASK_KIND


def worker_for(workers: list[dict]) -> dict | None:
    """A ready Text Worker (CPU, no VRAM needed)."""
    return available_worker(workers, voice_dispatch._selection_job(), task_type="text", min_vram_mb=0)


def pdf_tasks() -> list[tuple[dict, str]]:
    """Each PDF task with its state, in the order they will be read."""
    from .state import task_queue
    return [(task, status) for tasks, status in ((task_queue.inflight_tasks(), "processing"), (task_queue.ready_tasks(), "queued"))
            for task in tasks if is_extract_task(task) and task.get("pdf")]


def enqueue_pdf(character_id: str, brand_id: str, pdf: dict) -> str:
    """The Worker downloads the file: a book of hundreds of MB does not fit into the queue."""
    return _enqueue({"character_id": character_id, "brand_id": brand_id, "source_id": None, "pdf": pdf,
                     "source_type": "pdf", "language": "uk", "priority": 5})  # a pile of books must not hold up the Jobs


def enqueue(meta: dict, *, data_base64: str, source_type: str, language: str = "uk") -> str:
    return _enqueue({"data_base64": data_base64, "source_type": source_type, "language": language,
                     "character_id": meta["character_id"], "brand_id": meta["brand_id"],
                     "source_id": meta["source_id"]})


def _enqueue(fields: dict) -> str:
    """The task waits for a free Text Worker, also through maintenance and a CORE restart."""
    from .state import task_queue

    pdf = "pdf" in fields
    waiting = sum(1 for task in [*task_queue.ready_tasks(), *task_queue.inflight_tasks()]
                  if is_extract_task(task) and ("pdf" in task) == pdf)
    if waiting >= (MAX_PDF if pdf else MAX_ACTIVE):
        raise ExtractionNotQueued("knowledge queue is full")
    task = {"task_id": f"knowledge-extract-{uuid.uuid4().hex}", "job_id": JOB_ID, "kind": TASK_KIND,
            "task": TASK_KIND, "priority": 9, "min_vram_mb": 0, "workflow": "", **fields}
    task_queue.enqueue(task)
    return task["task_id"]


def owned_by(task_id: str, node_name: str) -> bool:
    from .state import store
    worker = store.workers.get(node_name)
    return bool(worker) and worker.get("current_task") == task_id


def finish(task_id: str, node_name: str, *, success: bool, artifacts: list):
    """``(meta, extraction-or-None)`` for the claiming node, ``None`` for a stale result."""
    from .module.knowledge_extraction import parse_result
    from .state import task_queue

    task = task_queue.find(task_id)
    if not is_extract_task(task) or not owned_by(task_id, node_name):
        return None
    if task.get("pdf"):
        from . import pdf_knowledge
        pdf_knowledge.saving(task_id, task)  # before ack: the person must not see it vanish
    task_queue.ack(task_id)
    voice_dispatch.release_worker(node_name, task_id)
    meta = {key: task[key] for key in ("character_id", "brand_id", "source_id", "pdf") if key in task}
    return meta, (parse_result(artifacts) if success else None)


def expired(task: dict) -> None:
    """A lease ran out: warn with the source, free the Worker, never re-run silently."""
    from .state import store, task_queue
    task_queue.discard(task["task_id"])
    logger.warning("Knowledge extraction lease expired: source_id=%s", task.get("source_id"))
    if task.get("pdf"):
        from . import pdf_knowledge
        pdf_knowledge.fail(task["task_id"], task, pdf_knowledge.TIMED_OUT)
    for worker in list(store.workers.values()):
        if worker.get("current_task") == task["task_id"]:
            voice_dispatch.release_worker(worker["node_name"], task["task_id"])
