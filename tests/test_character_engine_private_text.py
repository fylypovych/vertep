"""Private lane contract through CORE Gateway, Worker protocol, and local Ollama HTTP."""
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import base64
from threading import Thread
from types import SimpleNamespace
import shutil

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import state
from core.api import workers as worker_routes, workflow_execution as workflow
from core.dispatcher import Dispatcher
from core.module import character_engine_text as private, gateway
from core.deployment_plan import create_modular_plan, deployment_services
from core.node_registry import create_node_csr, create_registration_token, enroll_node, set_node_capabilities
from core.version import WORKER_API, application_version
from tests.media_harness import worker_probe
from core.pipeline import JobStore
from core.workflow import runtime as workflow_runtime
from core.workflow.runtime import PollingWorkerTransport, WorkflowRuntime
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


@pytest.mark.skipif(shutil.which("openssl") is None, reason="enrolled Worker fixture needs PKI")
def test_gateway_worker_local_ollama_and_no_workflow_checkpoint(monkeypatch, tmp_path):
    app = FastAPI()
    app.include_router(gateway.router)
    app.include_router(worker_routes.router)
    app.include_router(workflow.router)
    # Use the actual enrollment store, registration/heartbeat, dispatcher,
    # transport and API gate. Mock only the module caller and Text placement.
    config = tmp_path / "config"
    checkpoints = tmp_path / "workflow-state"
    monkeypatch.setenv("CONFIG_ROOT", str(config))
    monkeypatch.setenv("NODE_REGISTRY_BACKEND", "file")
    monkeypatch.setenv("NODE_MTLS_REQUIRED", "true")
    monkeypatch.setenv("JOB_ROOT", str(tmp_path / "jobs"))
    monkeypatch.setenv("WORKFLOW_STATE_BACKEND", "file")
    monkeypatch.setenv("WORKFLOW_STATE_ROOT", str(checkpoints))
    monkeypatch.setenv("VERTEP_MODULE_LIFECYCLE_ROOT", str(tmp_path / "modules"))
    monkeypatch.setenv("VERTEP_MODULE_PLACEMENT_FILE", str(tmp_path / "placement.json"))
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path / "update"))
    monkeypatch.setenv("NODE_API_TOKEN", "")
    monkeypatch.setenv("WORKER_TOKEN_HASHES", "")
    monkeypatch.setenv("REVOKED_TOKEN_HASHES", "")
    monkeypatch.setenv("WORKER_TOKENS", "")
    store = JobStore(str(tmp_path / "jobs"))
    monkeypatch.setattr(state, "store", store)
    monkeypatch.setattr(worker_routes, "store", store)
    monkeypatch.setattr(workflow, "store", store)
    runtime = WorkflowRuntime(tmp_path / "definitions")
    monkeypatch.setattr(workflow_runtime, "workflow_runtime", lambda: runtime)
    monkeypatch.setattr(workflow, "workflow_runtime", lambda: runtime)
    nodes = ("eligible", "old-worker")
    monkeypatch.setattr(runtime.modules, "dispatch_targets",
                        lambda _: {node: {"version": "1.0"} for node in nodes})
    permissions = [private.PERMISSION]
    runtime.modules.placement.approvals[private.MODULE] = permissions
    audit = tmp_path / "module-audit.jsonl"
    monkeypatch.setenv("VERTEP_MODULE_AUDIT_FILE", str(audit))
    monkeypatch.setattr(gateway, "_registry", lambda: runtime.modules)
    manifest = SimpleNamespace(permissions=permissions.copy(),
                               requires=[{"name": private.CAPABILITY, "type": "capability"}])
    monkeypatch.setattr(gateway, "_caller_module", lambda req, _: SimpleNamespace(
        module_id=private.MODULE if req.headers.get("x-test") != "foreign" else "other",
        node_id=req.headers.get("x-test", "owner"), manifest=manifest))
    credentials = {}
    for node in nodes:
        token = create_registration_token()["token"]
        identity = enroll_node(token, node, [private.CAPABILITY], {}, "1.0.0",
                               create_node_csr(node, tmp_path / "client" / node))
        # TestClient terminates no TLS. Supply only the actual issued serial and
        # certificate CN as the trusted proxy would after mTLS verification.
        credentials[node] = {"x-vertep-token": identity["jwt"],
                             "x-vertep-client-dn": f"CN={node}",
                             "x-vertep-client-serial": identity["certificate_serial"]}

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
        for node in nodes:
            set_node_capabilities(node, [private.CAPABILITY])
            heartbeat = client.post("/api/workers/heartbeat", headers=credentials[node], json={
                "node_name": node, "status": "READY", "capabilities": [private.CAPABILITY],
                "worker_api": WORKER_API, "detected_capabilities": [private.CAPABILITY], "private_character_text": node == "eligible",
                "self_test": worker_probe({"text"}),
            })
            assert heartbeat.status_code == 200 and heartbeat.json()["accepted"], heartbeat.text
        assert set(runtime.transports) == set(nodes)
        assert client.post(private.PATH, json=payload, headers={"x-test": "foreign"}).status_code == 403
        created = client.post(private.PATH, json=payload)
        assert created.status_code == 200 and created.headers["cache-control"] == "private, no-store"
        job = created.json()["task_id"]
        assert client.get(f"{private.PATH}/{job}", headers={"x-test": "other-node"}).status_code == 404
        claim_url = "/api/tasks/claim/workflow"
        claim = {"node_name": "eligible"}
        worker_headers = credentials["eligible"]
        old_worker_headers = credentials["old-worker"]
        assert client.post(claim_url, json=claim).status_code == 401
        assert client.post(claim_url, json=claim, headers=old_worker_headers).status_code == 401
        assert client.post(claim_url, json=claim, headers={
            "x-vertep-token": worker_headers["x-vertep-token"],
        }).status_code == 401
        old_claim = client.post(claim_url, json={"node_name": "old-worker"}, headers=old_worker_headers)
        assert old_claim.status_code == 200 and old_claim.json() == {"task": None}
        eligible_claim = client.post(claim_url, json=claim, headers=worker_headers)
        assert eligible_claim.status_code == 200, eligible_claim.text
        task = eligible_claim.json()["task"]
        assert task["private_character_text"] and task["topic"] == prompt
        assert "params" not in runtime.transports["eligible"].active["request"].payload
        renewed = client.post("/api/tasks/renew/workflow", headers=worker_headers, json={
            "node_name": "eligible", "task_id": task["task_id"], "lease_id": task["lease_id"],
            "progress_percent": 50,
        })
        assert renewed.json() == {"renewed": True, "cancelled": False}
        plan = create_modular_plan(deployment_services(), "worker", application_version(), ["text"])
        (tmp_path / "deployment-plan.json").write_text(json.dumps(plan), encoding="utf-8")
        monkeypatch.setenv("NODE_CONFIG_PATH", str(tmp_path / "node-credentials.json"))
        result = execute_task(None, task, "eligible")
        if real:
            runtime.dispatcher.heartbeat("eligible")  # production Worker heartbeats during inference
        assert result["success"]
        reply = {"node_name": "eligible", "task_id": task["task_id"],
                 "lease_id": task["lease_id"], "result": result["artifacts"]}
        result_url = "/api/tasks/result/workflow"
        assert client.post(result_url, json=reply, headers=old_worker_headers).status_code == 401
        assert client.post(result_url, json={**reply, "lease_id": "wrong"}, headers=worker_headers).status_code == 409
        response = client.post(result_url, json=reply, headers=worker_headers)
        assert response.status_code == 200, response.text
        assert client.post(result_url, json=reply, headers=worker_headers).status_code == 409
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
    assert prompt not in repr(store.load_workers())
    assert not audit.exists() or prompt not in audit.read_text()
    assert not runtime.engine._jobs
    assert runtime.engine.state.list_checkpoints() == []
    assert not list(checkpoints.iterdir())


def test_private_deadline_drops_queued_prompt_without_reassigning():
    dispatch = Dispatcher()
    transport = PollingWorkerTransport()
    dispatch.register_node("node", {private.CAPABILITY}, {"private_character_text": True})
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
