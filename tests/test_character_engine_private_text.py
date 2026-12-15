"""Private lane contract through CORE Gateway, Worker protocol, and local Ollama HTTP."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import base64
from contextlib import nullcontext
from threading import RLock, Thread
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import system_state
from core.api import workflow_execution as workflow
from core.dispatcher import Dispatcher
from core.module import character_engine_text as private, gateway
from core.workflow import runtime as workflow_runtime
from core.workflow.runtime import PollingWorkerTransport
from worker.service import execute_task


@contextmanager
def _ollama(saw):
    class Ollama(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            saw.append((self.path, json.loads(self.rfile.read(int(self.headers["content-length"])))))
            payload = json.dumps({"response": '{"schema_version":"1.0","reply":"fixture answer",'
                                             '"observations":[],"proposals":[],"intents":[]}'})
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload.encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Ollama) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def test_gateway_worker_local_ollama_and_no_workflow_checkpoint(monkeypatch, tmp_path):
    app = FastAPI()
    app.include_router(gateway.router)
    app.include_router(workflow.router)
    dispatch = Dispatcher()
    workers = {node: PollingWorkerTransport() for node in ("eligible", "old-worker")}
    for node, transport in workers.items():
        dispatch.register_node(node, {private.CAPABILITY}, {"private_character_text": node == "eligible"}, "text")
        dispatch.register_transport(node, transport)
    permissions = [private.PERMISSION]
    states = {"eligible": {"node_name": "eligible", "status": "READY", "private_character_text": True}}
    registry = SimpleNamespace(placement=SimpleNamespace(approvals={private.MODULE: permissions}),
                               dispatch_targets=lambda _: {n: {"version": "1.0"} for n in workers})
    lane = private.PrivateTextLane(dispatch, registry)
    engine = SimpleNamespace(_lock=RLock(), _jobs={}, state=Mock())
    clock = SimpleNamespace(_lock=RLock(), dispatcher=dispatch, engine=engine, private_text=lane, tick=lane.purge)
    audit = tmp_path / "module-audit.jsonl"
    monkeypatch.setenv("VERTEP_MODULE_AUDIT_FILE", str(audit))
    monkeypatch.setattr(workflow_runtime, "workflow_runtime", lambda: clock)
    monkeypatch.setattr(gateway, "_registry", lambda: registry)
    manifest = SimpleNamespace(permissions=permissions.copy(),
                               requires=[{"name": private.CAPABILITY, "type": "capability"}])
    monkeypatch.setattr(gateway, "_caller_module", lambda req, _: SimpleNamespace(
        module_id=private.MODULE if req.headers.get("x-test") != "foreign" else "other",
        node_id=req.headers.get("x-test", "owner"), manifest=manifest))
    monkeypatch.setattr(workflow, "worker_transport", lambda *_args, **_kw: (clock, workers["eligible"]))
    store = SimpleNamespace(workers=states, save_worker=Mock())
    monkeypatch.setattr(workflow, "store", store)
    monkeypatch.setattr(system_state, "dispatch_allowed", lambda: True)

    prompt = "synthetic private canary"
    payload = {"topic": prompt, "model": "fixture-local", "timeout": 30}
    saw = []
    real = os.getenv("VERTEP_TEST_REAL_PRIVATE_OLLAMA")
    if real:
        assert real.startswith("http://127.0.0.1:")
        prompt = 'Synthetic smoke only. Return exactly {"schema_version":"1.0","reply":"Test OK","observations":[],"proposals":[],"intents":[]}.'
        payload.update(topic=prompt, model="smollm2:135m", timeout=90)
    with TestClient(app) as client, (nullcontext(real) if real else _ollama(saw)) as origin:
        monkeypatch.setenv("VERTEP_PRIVATE_CHARACTER_OLLAMA", origin)
        assert client.post(private.PATH, json=payload, headers={"x-test": "foreign"}).status_code == 403
        created = client.post(private.PATH, json=payload)
        assert created.status_code == 200 and created.headers["cache-control"] == "private, no-store"
        job = created.json()["task_id"]
        assert client.get(f"{private.PATH}/{job}", headers={"x-test": "other-node"}).status_code == 404
        assert workers["old-worker"].poll() is None
        task = client.post("/api/tasks/claim/workflow", json={"node_name": "eligible"}).json()["task"]
        assert task["private_character_text"] and task["topic"] == prompt
        assert "params" not in workers["eligible"].active["request"].payload
        result = execute_task(None, task, "eligible")
        if real:
            dispatch.heartbeat("eligible")  # production Worker heartbeats during inference
        assert result["success"]
        reply = {"node_name": "eligible", "task_id": task["task_id"],
                 "lease_id": task["lease_id"], "result": result["artifacts"]}
        assert client.post("/api/tasks/result/workflow", json={**reply, "lease_id": "wrong"}).status_code == 409
        assert client.post("/api/tasks/result/workflow", json=reply).status_code == 200
        assert client.post("/api/tasks/result/workflow", json=reply).status_code == 409
        finished = client.get(f"{private.PATH}/{job}")
        assert finished.json()["status"] == "COMPLETED"
        assert client.get(f"{private.PATH}/{job}").status_code == 404

    if real:
        from modules.character_engine.cognition import Snapshot, decode_output
        f = frozenset()
        raw = base64.b64decode(result["artifacts"][0]["data_base64"])
        assert decode_output(raw, Snapshot("test", "test", "test", 0, 0, "test", f, f, f, f)).reply
    else:
        assert len(saw) == 1 and saw[0][0] == "/api/generate"
        assert saw[0][1]["format"]["required"] == ["schema_version", "reply", "observations", "proposals", "intents"]
        assert saw[0][1]["format"]["additionalProperties"] is False
        assert prompt in saw[0][1]["prompt"]
    assert prompt not in repr(store.save_worker.call_args_list)
    assert not audit.exists() or prompt not in audit.read_text()
    assert not engine._jobs
    engine.state.save_job.assert_not_called()


def test_private_deadline_drops_queued_prompt_without_reassigning():
    dispatch = Dispatcher()
    transport = PollingWorkerTransport()
    dispatch.register_node("node", {private.CAPABILITY}, {"private_character_text": True}, "text")
    dispatch.register_transport("node", transport)
    registry = SimpleNamespace(dispatch_targets=lambda _: {"node": {"version": "1.0"}})
    seconds = [0]
    lane = private.PrivateTextLane(dispatch, registry, now=lambda: seconds[0])
    job = lane.submit("owner", {"topic": "fixture", "model": "test", "timeout": 1})
    seconds[0] = 2
    lane.purge()
    assert transport.poll() is None
    assert lane.status(job, "owner") is None


def test_private_worker_errors_do_not_record_provider_text(monkeypatch, caplog):
    import worker.private_character_text as transport
    def fail(_):
        raise RuntimeError("sensitive provider exception")
    monkeypatch.setattr(transport, "execute", fail)
    task = {"job_id": "private", "task_id": "task", "architecture_workflow": True,
            "private_character_text": True}
    result = execute_task(None, task, "worker")
    assert result["error"] == "private Text failed"
    assert "sensitive provider exception" not in repr(result) + caplog.text
