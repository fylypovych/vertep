"""Synthetic regressions for authorization and non-replay restart recovery."""

from copy import deepcopy
from threading import RLock
from types import SimpleNamespace
from time import time

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from core.api import workflow_execution as api
from core.workflow.access import can_access
from core.workflow.engine import WorkflowEngine
from core.workflow.runtime import PollingWorkerTransport
from core.workflow.state import WorkflowState


def engine_at(path):
    engine = WorkflowEngine(WorkflowState(state_root=path))
    transport = PollingWorkerTransport()
    engine.dispatcher.register_node("synthetic-worker", {"text_generation"}, {"vram_mb": 0})
    engine.dispatcher.register_transport("synthetic-worker", transport)
    return engine, transport


def started(engine, **params):
    job = engine.create_job({"name": "Workflow", "tasks": [{"id": "stage", "type": "text"}]}, params)
    engine.start_job(job)
    return job


def view(engine, job):
    return engine.get_job_status(job)["tasks"]["stage"]


def test_workflow_read_contract_isolated_by_owner_and_brand(tmp_path, monkeypatch):
    engine, _ = engine_at(tmp_path)
    a = started(engine, owner="owner-a", brand_id="brand-a")
    b = started(engine, owner="owner-b", brand_id="brand-b")

    def client(actor, role, brands):
        app = FastAPI()
        app.include_router(api.router)
        @app.middleware("http")
        async def trusted_fixture_identity(request: Request, call_next):
            request.state.vertep_identity = (actor, role)
            request.state.vertep_brands = brands
            return await call_next(request)
        return TestClient(app)

    instance = SimpleNamespace(engine=engine, tick=lambda: None)
    monkeypatch.setattr(api, "runtime", lambda: instance)

    for job, owner, brand, other_brand in [
        (a, "owner-a", "brand-a", "brand-b"), (b, "owner-b", "brand-b", "brand-a")]:
        status = "/api/workflow-execution/" + job
        with client(owner, "moderator", {brand}) as scoped:
            assert scoped.get(status).status_code == 200
            assert scoped.post(status + "/action", json={"action": "pause"}).status_code == 403
        with client(owner, "moderator", {other_brand}) as out_of_scope:
            assert out_of_scope.get(status).status_code == 404
        with client("different-owner", "moderator", {brand}) as not_owner:
            assert not_owner.get(status).status_code == 404
        with client("administrator", "admin", None) as admin:
            assert admin.get(status).status_code == 200
        with client(owner, "unknown", {brand}) as denied:
            assert denied.get(status).status_code == 404


def test_workflow_views_distinguish_transport_principals():
    module = {"params": {"module_owner": "module-a", "telegram_chat_id": "chat-a", "brand_id": "brand-a"}}
    chat = {"params": {"telegram_chat_id": "chat-a", "brand_id": "brand-a"}}
    assert can_access(module, principal="module", actor="module-a")
    assert not can_access(module, principal="module", actor="module-b")
    assert not can_access(module, principal="telegram", actor="chat-a")
    assert can_access(chat, principal="telegram", actor="chat-a")
    assert not can_access(chat, principal="telegram", actor="chat-b")


def test_restart_reissues_only_never_delivered_work(tmp_path):
    old, worker = engine_at(tmp_path)
    job = started(old)
    original = worker.active["lease"]["task_id"]
    assert view(old, job)["status"] == "RUNNING"

    restored, replacement = engine_at(tmp_path)
    restored.tick()
    assert replacement.active["lease"]["task_id"] != original
    issued = replacement.poll(before_delivery=restored.mark_delivered)
    assert issued["task_id"] != original
    assert replacement.poll(before_delivery=restored.mark_delivered) is None


def test_restart_accepts_fenced_late_result_without_redispatch(tmp_path, monkeypatch):
    old, worker = engine_at(tmp_path)
    job = started(old)
    issued = worker.poll(before_delivery=old.mark_delivered)
    restored, replacement = engine_at(tmp_path)
    restored.tick()
    assert replacement.active is None
    assert view(restored, job)["recovery"] == "awaiting_result"

    node = {"node_name": "synthetic-worker", "current_task": issued["task_id"]}
    runtime = SimpleNamespace(engine=restored, _lock=RLock(), tick=restored.tick)
    monkeypatch.setattr(api, "runtime", lambda: runtime)
    # This fixture supplies an already authenticated synthetic node. Token handling
    # remains covered by the existing Worker HTTP protocol tests.
    monkeypatch.setattr(api, "authenticated_workflow_worker", lambda *_: node)
    monkeypatch.setattr(api.store, "save_worker", lambda *_: None)
    report = api.WorkerMessage(node_name=node["node_name"], task_id=issued["task_id"],
                               lease_id=issued["lease_id"], result={"receipt": "one-result"})
    assert api.renew_workflow(report, None) == {"renewed": True, "cancelled": False}
    assert api.result_workflow(report, None) == {"accepted": True}
    assert restored.get_job_status(job)["status"] == "COMPLETED"
    assert engine_at(tmp_path)[0].get_job_status(job)["status"] == "COMPLETED"
    assert view(restored, job)["output"] == {"receipt": "one-result"}
    assert not restored.finish_recovered_attempt(issued["task_id"], node["node_name"],
                                                 issued["lease_id"], {"receipt": "one-result"}, False)
    assert replacement.active is None
    assert node["current_task"] is None


def test_uncertain_attempt_can_be_closed_without_replay(tmp_path):
    old, worker = engine_at(tmp_path)
    job = started(old)
    worker.poll(before_delivery=old.mark_delivered)
    old._jobs[job]["tasks"]["stage"]["deadline"] = time() - 1
    old.state.save_job(job, old._jobs[job])

    restored, replacement = engine_at(tmp_path)
    assert view(restored, job)["recovery"] == "manual_review"
    with pytest.raises(ValueError, match="reconciliation"):
        restored.revise_task(job, "stage", {}, 1)
    assert restored.close_interrupted_task(job, "stage", 1)["status"] == "FAILED"
    restored.tick()
    assert replacement.active is None


def test_snapshot_does_not_restore_recovery_lease_or_proof(tmp_path, monkeypatch):
    from core.backup import workflow as backup

    old, worker = engine_at(tmp_path / "live")
    job = started(old)
    # Snapshot predates delivery, so it cannot prove the live execution did not start.
    snapshot = SimpleNamespace(verify=lambda: True, module_state={}, workflow_checkpoints={
        job: {"job_id": job, "state": deepcopy(old.state.load_job(job))}})
    issued = worker.poll(before_delivery=old.mark_delivered)
    assert snapshot.workflow_checkpoints[job]["state"]["tasks"]["stage"]["delivery_started"] is False
    assert old.state.load_job(job)["tasks"]["stage"]["delivery_started"] is True
    restored_state = WorkflowState(state_root=tmp_path / "restored")
    monkeypatch.setattr(backup, "workflow_state", lambda: restored_state)
    assert backup.restore(snapshot) == 1
    restored, replacement = engine_at(restored_state.state_root)
    assert view(restored, job)["recovery"] == "manual_review"
    assert not restored.has_recovery_lease(issued["task_id"], "synthetic-worker", issued["lease_id"])
    restored.tick()
    assert replacement.active is None


def test_operator_pause_is_preserved_after_late_result(tmp_path):
    old, worker = engine_at(tmp_path)
    job = started(old)
    issued = worker.poll(before_delivery=old.mark_delivered)
    old.pause_job(job)

    restored, replacement = engine_at(tmp_path)
    assert restored.finish_recovered_attempt(issued["task_id"], "synthetic-worker",
                                             issued["lease_id"], {"receipt": "one-result"}, False)
    restored.tick()
    assert restored.get_job_status(job)["status"] == "PAUSED"
    assert view(restored, job)["status"] == "COMPLETED"
    assert replacement.active is None
