"""Configured Telegram choice and revision fencing."""

import json
from unittest.mock import Mock

import pytest

from tests.media_harness import ready_worker


def test_telegram_choice_precedes_execution_and_is_idempotent(tmp_path, monkeypatch):
    import core.telegram.workflows as telegram
    from core.workflow.runtime import workflow_runtime
    root = tmp_path / "templates"
    root.mkdir()
    (root / "standard.json").write_text(json.dumps({"name": "Стандартний", "tasks": [{"id": "script", "type": "text_generation"}]}), encoding="utf-8")
    monkeypatch.setenv("WORKFLOW_DEFINITIONS_ROOT", str(root))
    monkeypatch.setenv("WORKFLOW_STATE_ROOT", str(tmp_path / "state"))
    adapter = Mock()
    monkeypatch.setattr(telegram, "TelegramAdapter", lambda: adapter)
    pending = {"pending": {"text": "topic"}, "brand_id": "brand01"}
    offered = telegram.offer_workflows("chat", pending, "character")
    assert offered["status"] == "workflow_selection"
    runtime = workflow_runtime()
    assert runtime.engine._jobs == {}
    selected = telegram.select_workflow({"id": "choice"}, "chat", "0", pending)
    assert selected["status"] == "IN_PROGRESS"
    assert len(runtime.engine._jobs) == 1
    repeat = telegram.select_workflow({"id": "choice"}, "chat", "0", pending)
    assert repeat["job_id"] == selected["job_id"]
    assert len(runtime.engine._jobs) == 1
    with pytest.raises(ValueError, match="чату"):
        telegram.handle_action({}, "other-chat", "c:" + selected["job_id"])
    cancelled = telegram.handle_action({}, "chat", "c:" + selected["job_id"])
    assert cancelled["status"] == "CANCELLED"


def test_telegram_revision_reexecutes_and_rejects_old_approval(tmp_path, monkeypatch):
    import core.telegram.workflows as telegram
    from core.workflow.runtime import workflow_runtime
    from core.state import store
    root = tmp_path / "templates"
    root.mkdir()
    (root / "standard.json").write_text(json.dumps({"name": "Стандартний", "tasks": [{"id": "script", "type": "text_generation", "approval_required": True}]}))
    monkeypatch.setenv("WORKFLOW_DEFINITIONS_ROOT", str(root))
    monkeypatch.setenv("WORKFLOW_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.setattr(telegram, "TelegramAdapter", lambda: Mock())
    pending = {"pending": {"text": "topic"}, "brand_id": "brand01"}
    telegram.offer_workflows("chat", pending, "character")
    selected = telegram.select_workflow({}, "chat", "0", pending)
    runtime = workflow_runtime()
    worker = ready_worker("text", node_name="worker", status="READY", capabilities=["text_generation"])
    store.workers["worker"] = worker
    transport = runtime.register(worker)
    runtime.tick()
    first = transport.poll()
    assert first is not None
    transport.result(first["lease_id"], [{"text": "first external output"}])
    runtime.tick()
    job = selected["job_id"]
    telegram.handle_action({}, "chat", f"e:{job}:0:1")
    telegram.apply_revision("chat", "Змінити завершення")
    second = transport.poll()
    assert second["lease_id"] != first["lease_id"]
    assert second["revision"] == "Змінити завершення"
    transport.result(second["lease_id"], [{"text": "revised external output"}])
    runtime.tick()
    with pytest.raises(ValueError, match="Stale"):
        telegram.handle_action({}, "chat", f"a:{job}:0:1")
    final = telegram.handle_action({}, "chat", f"a:{job}:0:2")
    assert final["status"] == "COMPLETED"
    assert final["tasks"]["script"]["output"] == [{"text": "revised external output"}]
    # A leftover request of a finished or cancelled workflow must not block new topics.
    runtime.engine._jobs[job]["pending_revision"] = {"chat_id": "chat", "task_id": "script", "revision": 2}
    assert telegram.apply_revision("chat", "Нова тема") is None
