"""Old publishers never receive tasks whose upload identity they cannot fence."""
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

from core.api import tasks
from core.models import JobStatus, TaskClaim
from core.queue import TaskQueue


def test_publish_channel_claim_negotiates_contract_without_rerouting(monkeypatch, tmp_path):
    queue = TaskQueue()
    host = Mock()
    host.lock = RLock()
    host.root = Path(tmp_path)
    from tests.media_harness import ready_worker
    host.workers = {name: ready_worker("publisher", node_name=name, capabilities=["publishing"],
                                       supported_tasks=["publish"]) for name in ("old", "new")}
    job = SimpleNamespace(job_id="job", brand_id="brand", status=JobStatus.PUBLISHING,
                          publish_task_ids={}, publish_intent={})
    host.jobs = {job.job_id: job}
    fixed = {"dispatch_key": "telegram:chat-a", "channel_id": "chat-a", "target": "-1001"}
    specific = queue.enqueue({"job_id": job.job_id, "task": "publish", "channel": "telegram",
                              "priority": 9, "publish_intent": fixed})
    ordinary = queue.enqueue({"job_id": job.job_id, "task": "publish", "channel": "youtube"})
    job.publish_task_ids = {specific["task_id"]: fixed["dispatch_key"], ordinary["task_id"]: "youtube"}
    job.publish_intent = {fixed["dispatch_key"]: fixed}
    record = SimpleNamespace(channel_id="chat-a", channel_type="telegram", target="-1001", enabled=True)
    other = SimpleNamespace(channel_id="chat-b", channel_type="telegram", target="-1002", enabled=True)
    monkeypatch.setattr("core.brand_store.list_channels", lambda _brand: [other, record])
    monkeypatch.setattr("core.shared_content.publication_allowed", lambda *_args: (True, None))
    check_rights = Mock()
    monkeypatch.setattr(tasks, "verify_job_publish_rights", check_rights)
    monkeypatch.setattr(tasks, "store", host)
    monkeypatch.setattr(tasks, "task_queue", queue)
    monkeypatch.setattr(tasks, "dispatch_allowed", lambda: True)
    monkeypatch.setattr(tasks, "hold_gpu_for_laboratory", lambda _worker: False)
    monkeypatch.setattr(tasks, "_select_worker", lambda workers, *_args, **_kwargs: workers[0])

    # The old peer skips the higher-priority explicit task, can still receive a
    # legacy-platform task, and never starts/records an upload for chat-a.
    old = tasks._claim_task(TaskClaim(node_name="old"))
    assert old["task"]["task_id"] == ordinary["task_id"]
    assert check_rights.call_count == 1
    assert not queue.inflight_has(specific["task_id"])
    assert job.publish_intent[fixed["dispatch_key"]] == fixed
    assert [call.args[0]["task_id"] for call in host.repository.record_task.call_args_list] == [ordinary["task_id"]]

    new = tasks._claim_task(TaskClaim(node_name="new", publish_channel_id_contract=True))
    assert new["task"]["task_id"] == specific["task_id"]
    assert new["task"]["publish_intent"] == fixed
    assert host.workers["new"]["current_task"] == specific["task_id"]
