"""One private Character Engine→Text lane, not a workflow Job or checkpoint."""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from time import monotonic
from uuid import uuid4

from core.dispatcher import TaskRequest

MODULE = "character_engine"
PERMISSION = "character_engine.text.private"
PATH = "/api/modules/self/character-engine/text-tasks"
CAPABILITY = "text_generation"
MAX_TOPIC = 64 * 1024
MAX_REPLY = 16384
NO_STORE = {"Cache-Control": "private, no-store"}
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")


@dataclass
class _Attempt:
    owner: str
    task_id: str
    worker_id: str
    lease_id: str
    deadline: float
    status: str = "IN_PROGRESS"
    result: dict | None = field(default=None, repr=False)


def approved(registry, caller) -> bool:
    return (caller is not None and caller.module_id == MODULE
            and PERMISSION in caller.manifest.permissions
            and PERMISSION in registry.placement.approvals.get(MODULE, ())
            and any(row["type"] == "capability" and row["name"] == CAPABILITY
                    for row in caller.manifest.requires))


def inputs(body: dict) -> dict:
    if (type(body) is not dict or set(body) != {"topic", "model", "timeout"}
            or type(body["topic"]) is not str or not body["topic"].strip()
            or len(body["topic"].encode("utf-8")) > MAX_TOPIC
            or type(body["model"]) is not str or not _MODEL.fullmatch(body["model"])
            or type(body["timeout"]) is not int or not 1 <= body["timeout"] <= 120):
        raise ValueError("invalid private Text task")
    return body


def _artifact(result: object) -> dict | None:
    if type(result) is not list or len(result) != 1 or type(result[0]) is not dict:
        return None
    data = result[0]
    value = data.get("data_base64")
    if (data.get("filename") != "response.txt" or data.get("kind") != "text"
            or type(value) is not str or not 1 <= len(value) <= 4 * ((MAX_REPLY + 2) // 3)):
        return None
    try:
        if not 1 <= len(base64.b64decode(value, validate=True)) <= MAX_REPLY:
            return None
    except ValueError:
        return None
    return {"filename": "response.txt", "kind": "text", "data_base64": value}


class PrivateTextLane:
    """Bounded transient data; callers serialize using WorkflowRuntime._lock."""

    def __init__(self, dispatcher, registry, *, now=monotonic):
        self._dispatcher = dispatcher
        self._registry = registry
        self._now = now
        self._active: dict[str, _Attempt] = {}

    def submit(self, owner: str, raw: dict) -> str:
        data = inputs(raw)
        self.purge()
        if len(self._active) >= 16:
            raise RuntimeError("private Text is busy")
        job = str(uuid4())
        task = f"{job}:private-text"
        targets = {}
        for node, target in self._registry.dispatch_targets("text").items():
            status = self._dispatcher.query_worker_status(node)
            if status and status["resources"].get("private_character_text") is True:
                targets[node] = target
        lease, _ = self._dispatcher.submit_task(TaskRequest(
            task, "text", capabilities_required={CAPABILITY},
            payload={"workflow_job_id": job, "module_name": "text", "module_targets": targets,
                     "params": data, "private_character_text": True}))
        self._active[job] = _Attempt(owner, task, lease["worker_id"], lease["lease_id"],
                                     self._now() + data["timeout"])
        return job

    def purge(self):
        for job, a in list(self._active.items()):
            if self._now() >= a.deadline:
                if a.status == "IN_PROGRESS":
                    self._dispatcher.revoke_task(a.task_id)
                del self._active[job]
            elif a.status == "IN_PROGRESS" and not self._dispatcher.owns_lease(a.task_id, a.worker_id, a.lease_id):
                self._dispatcher.revoke_task(a.task_id)
                a.status = "FAILED"

    def finish(self, job: str, *, node: str, task: str, lease: str, output, failed: bool) -> bool:
        self.purge()
        a = self._active.get(job)
        if (a is None or a.status != "IN_PROGRESS"
                or (a.worker_id, a.task_id, a.lease_id) != (node, task, lease)):
            return False
        if not self._dispatcher.accept_result(task, node, lease):
            return False
        a.result = None if failed else _artifact(output)
        a.status = "COMPLETED" if a.result is not None else "FAILED"
        return True

    def status(self, job: str, owner: str) -> dict | None:
        self.purge()
        a = self._active.get(job)
        if a is None or a.owner != owner:
            return None
        out = {"task_id": job, "status": a.status,
               "output": {"artifacts": [a.result]} if a.result is not None else None}
        if a.status != "IN_PROGRESS":
            del self._active[job]  # terminal content is returned once, not archived
        return out
