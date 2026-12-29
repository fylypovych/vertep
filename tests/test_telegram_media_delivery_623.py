"""Approval/chat boundaries and publication summary without network calls."""
from types import SimpleNamespace
from unittest.mock import Mock


def test_source_chat_only_gets_working_video_actions(tmp_path, monkeypatch, caplog):
    from core import pipeline

    output = tmp_path / "synthetic.mp4"
    output.touch()
    job = SimpleNamespace(job_id="job-1", source="telegram:42:111", active_video_version=2,
                          output_path=str(output), scenes=[], artifacts=[])
    sent = Mock()
    sent.configured.return_value = True

    def send_video(chat, path, *, caption):
        if chat == "42":
            raise RuntimeError("https://telegram.invalid/bot-secret")

        return {"ok": True}

    sent.send_video.side_effect = send_video
    monkeypatch.setattr(pipeline, "_admin_chat_ids", lambda: ["42", "99", "99"])
    monkeypatch.setattr(pipeline, "TelegramAdapter", lambda: sent)
    monkeypatch.setattr("adapters.telegram.TelegramAdapter", lambda: sent)
    pipeline._send_video_approval_to_telegram(job)
    source, admin = sent.send_message.call_args_list
    assert source.args[0] == "42" and "не доставлено" in source.args[1] and source.args[2] is None
    assert admin.args[0] == "99" and len(admin.args) == 2
    assert "Telegram video delivery failed: RuntimeError" in caplog.text
    assert "bot-secret" not in caplog.text

    sent.reset_mock()
    sent.send_video.side_effect = None
    sent.send_video.return_value = {"ok": True}
    pipeline._send_video_approval_to_telegram(job)
    source, admin = sent.send_message.call_args_list
    assert "inline_keyboard" in source.args[2] and len(admin.args) == 2
    assert sent.send_video.call_count == 2


def test_publish_all_reports_queued_as_pending(monkeypatch):
    from core.telegram import job_callbacks as callbacks
    telegram = Mock()
    job = SimpleNamespace(brand_id="brand")
    channel = SimpleNamespace(enabled=True, channel_type="telegram", target="channel-id")
    repository = SimpleNamespace(list_channels=lambda _: [channel])
    monkeypatch.setattr("core.brand_store.list_channels", repository.list_channels)
    monkeypatch.setattr(callbacks, "store", SimpleNamespace(jobs={"job": job}, repository=repository))
    monkeypatch.setattr(callbacks, "TelegramAdapter", lambda: telegram)
    monkeypatch.setattr(callbacks, "_admin_chat_ids", lambda: ["42"])
    monkeypatch.setattr(callbacks, "_publish_to_channel", lambda *_args: {"status": "QUEUED"})
    callbacks._handle_publish_all({"id": "cb"}, "42", "job")
    telegram.answer_callback.assert_called_once_with("cb", "Публікація в черзі")
    assert "⏳ У черзі" in telegram.send_message.call_args.args[1]
    assert "❌" not in telegram.send_message.call_args.args[1]


def test_distinct_telegram_channels_keep_independent_tasks_and_receipts(tmp_path, monkeypatch):
    from fastapi import HTTPException
    import pytest
    from core import state
    from core.api import task_results
    from core.api.job_helpers import publish
    from core.models import Job, JobStatus, TaskResult, utc_now
    from core.queue import TaskQueue
    from core.telegram import job_callbacks as callbacks
    from worker.role_executor import execute_publisher

    output = tmp_path / "synthetic.mp4"
    output.write_bytes(b"synthetic test metadata, no upload")
    job = Job(job_id="2026-900001", topic="test", character_id="fixture", brand_id="brand", priority=1,
              status=JobStatus.READY, created_at=utc_now(), approval_status="approved", output_path=str(output))
    channels = [SimpleNamespace(channel_id=key, channel_type="telegram", target=target, enabled=True)
                for key, target in (("chat-a", "-1001"), ("chat-b", "-1002"))]
    monkeypatch.setattr("core.brand_store.list_channels", lambda _brand=None: channels)
    monkeypatch.setenv("PUBLISHER_MOCK", "true")  # no credentials, platform transport or uploads
    monkeypatch.setenv("DEMO_MODE", "true")
    queue = TaskQueue()
    from threading import RLock
    host = Mock()
    host.lock = RLock()
    host.workers = {"pub": {}}
    host.jobs = {job.job_id: job}
    host.update.side_effect = lambda item, status, _event: setattr(item, "status", status)
    monkeypatch.setattr(publish, "task_queue", queue)
    monkeypatch.setattr(state, "task_queue", queue)
    monkeypatch.setattr(task_results, "task_queue", queue)
    monkeypatch.setattr(task_results, "store", host)
    monkeypatch.setattr(callbacks, "store", host)
    monkeypatch.setattr(publish, "_has_publisher_worker", lambda _store: True)

    assert all(callbacks._publish_to_channel(job, channel)["status"] == "QUEUED" for channel in channels)
    assert set(job.publish_task_ids.values()) == {"telegram:chat-a", "telegram:chat-b"}
    assert callbacks._publish_to_channel(job, channels[0])["duplicate"]
    assert queue.depth() == 2

    for other in (0, 1):
        task = queue.claim()
        assert task["channel"] == "telegram"
        assert task["publish_intent"]["target"] == channels[other].target
        host.workers["pub"].update(current_task=task["task_id"], current_job=job.job_id)
        receipts = execute_publisher(task)
        if other == 0:
            # Even a valid receipt for the same platform is rejected for the other channel ID.
            import base64
            import json
            forged = json.loads(base64.b64decode(receipts[0]["data_base64"]))
            forged["channel_id"] = "chat-b"
            invalid = [{**receipts[0], "data_base64": base64.b64encode(json.dumps(forged).encode()).decode()}]
            with pytest.raises(HTTPException, match="400"):
                task_results.publish_result(job, TaskResult(job_id=job.job_id, task_id=task["task_id"],
                                                            node_name="pub", success=True, artifacts=invalid))
        task_results.publish_result(job, TaskResult(job_id=job.job_id, task_id=task["task_id"],
                                                    node_name="pub", success=True, artifacts=receipts))

    assert job.status == JobStatus.PUBLISHED
    assert {key: receipt["channel_id"] for key, receipt in job.publication_results.items()} == {
        "telegram:chat-a": "chat-a", "telegram:chat-b": "chat-b"}
    assert job.published_to == ["telegram"]  # existing API platform summary stays compatible
    assert all(callbacks._publish_to_channel(job, channel)["duplicate"] for channel in channels)
    # A retry cannot use the other destination when its own target is removed.
    refreshed = channels[0]
    job.publish_intent["telegram:chat-a"] = {"channel_id": refreshed.channel_id, "target": refreshed.target}
    assert publish._reenqueue_publish_task(host, job, "telegram:chat-a")["publish_intent"]["channel_id"] == "chat-a"
    before = queue.depth()
    refreshed.enabled = False
    assert publish._reenqueue_publish_task(host, job, "telegram:chat-a") is None
    assert queue.depth() == before
    assert job.publication_results["telegram:chat-a"]["status"] == "FAILED"
    assert job.publication_results["telegram:chat-b"]["status"] == "PUBLISHED"
