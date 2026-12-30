"""#461: the installed-model list comes from a real Ollama HTTP endpoint, and its failure
is reported instead of being turned into an empty list.

A controlled local HTTP server stands in for Ollama; the consumer is the actual route.
"""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.api import models, system
from core.deployment_plan import create_modular_plan, deployment_services, deployment_request_fields


class FakeOllama:
    def __init__(self):
        self.models = [{"name": "llama3.2:3b", "size": 1}]
        self.status = 200
        self.body = None
        self.requests = []
        self.stateful_delete = False
        self.delete_body = "{}"
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode() if length else ""
                owner.requests.append((self.command, self.path, raw))
                payload = owner.body if owner.body is not None else json.dumps({"models": owner.models})
                status = owner.status
                if owner.stateful_delete and self.command == "DELETE":
                    name = json.loads(raw)["name"]
                    if any(item["name"] == name for item in owner.models):
                        owner.models = [item for item in owner.models if item["name"] != name]
                        payload = owner.delete_body
                    else:
                        status = 404
                        payload = json.dumps({"error": f"model '{name}' not found"})
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload.encode())

            do_GET = do_DELETE = _answer

            def log_message(self, *_args):
                return None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _closed_port_url():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{probe.getsockname()[1]}"


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("NODE_ROLE", "core")
    monkeypatch.delenv("NODE_ADDITIONAL_ROLES", raising=False)
    (tmp_path / "installation.json").write_text(json.dumps({"completed_at": "now", "system_components": ["core", "worker"],
                                                             "ai_backend": {"type": "skip"}}))
    app = FastAPI()
    app.include_router(system.router)
    app.include_router(models.router)
    ollama = FakeOllama()
    yield TestClient(app), tmp_path, ollama
    ollama.close()


def _select_text(root, selected=True):
    plan = create_modular_plan(deployment_services(), "core", system.application_version(), ["text"] if selected else [])
    (root / "deployment-plan.json").write_text(json.dumps(plan))


def test_installed_models_come_from_the_local_ollama(api, monkeypatch):
    client, root, ollama = api
    _select_text(root)
    monkeypatch.setenv("OLLAMA_URL", ollama.url)
    body = client.get("/api/system/models").json()
    assert body["local_status"] == "ok" and [item["name"] for item in body["models"]] == ["llama3.2:3b"]
    assert ("GET", "/api/tags", "") in ollama.requests
    assert "nodes" in body
    ollama.models = []
    empty = client.get("/api/system/models").json()
    assert empty["local_status"] == "ok" and empty["models"] == []


@pytest.mark.parametrize("fault", ["unreachable", "http_500", "malformed"])
def test_list_failure_is_reported_and_recovery_needs_no_reload(api, monkeypatch, fault):
    client, root, ollama = api
    _select_text(root)
    if fault == "unreachable":
        monkeypatch.setenv("OLLAMA_URL", _closed_port_url())
    else:
        monkeypatch.setenv("OLLAMA_URL", ollama.url)
        if fault == "http_500":
            ollama.status = 500
        else:
            ollama.body = '{"models": "not-a-list"}'
    failed = client.get("/api/system/models")
    assert failed.status_code == 200  # per-node placement stays available
    body = failed.json()
    assert body["local_status"] == "unavailable" and body["models"] == [] and body["local_error"]
    assert "127.0.0.1" not in body["local_error"]  # sanitized: no internal address
    # The dependency recovers: the same request returns the actual list.
    ollama.status, ollama.body = 200, None
    monkeypatch.setenv("OLLAMA_URL", ollama.url)
    recovered = client.get("/api/system/models").json()
    assert recovered["local_status"] == "ok" and recovered["models"][0]["name"] == "llama3.2:3b"


def test_core_without_local_ollama_is_not_an_error(api, monkeypatch):
    client, root, _ollama = api
    _select_text(root, selected=False)
    monkeypatch.setenv("OLLAMA_URL", _closed_port_url())
    assert client.get("/api/system/models").json()["local_status"] == "not_selected"
    monkeypatch.delenv("OLLAMA_URL")
    assert client.get("/api/system/models").json()["local_status"] == "not_configured"


def test_local_delete_reaches_ollama(api, monkeypatch):
    client, root, ollama = api
    monkeypatch.setenv("OLLAMA_URL", ollama.url)
    response = client.delete("/api/system/models/llama3.2:3b")
    assert response.status_code == 200
    assert ollama.requests[-1][:2] == ("DELETE", "/api/delete")
    assert json.loads(ollama.requests[-1][2]) == {"name": "llama3.2:3b"}


@pytest.mark.parametrize("status", [200, 204])
def test_687_local_delete_empty_success_updates_list(api, monkeypatch, status):
    client, root, ollama = api
    _select_text(root)
    monkeypatch.setenv("OLLAMA_URL", ollama.url)
    ollama.models = [{"name": "qwen2.5:0.5b"}, {"name": "smollm2:135m"}]
    ollama.stateful_delete = True
    assert len(client.get("/api/system/models").json()["models"]) == 2
    ollama.status, ollama.delete_body = status, ""
    deleted = client.delete("/api/system/models/smollm2%3A135m")
    assert deleted.status_code == 200
    assert deleted.json() == {"status": "deleted"}
    ollama.status, ollama.body = 200, None
    assert [item["name"] for item in client.get("/api/system/models").json()["models"]] == ["qwen2.5:0.5b"]
    assert client.delete("/api/system/models/smollm2:135m").status_code == 404


@pytest.mark.parametrize("fault", ["unreachable", "http_500", "malformed", "json_list", "json_null", "whitespace"])
def test_687_delete_refuses_invalid_nonempty_response_and_transport_fault(api, monkeypatch, fault):
    client, _, ollama = api
    monkeypatch.setenv("OLLAMA_URL", _closed_port_url() if fault == "unreachable" else ollama.url)
    if fault == "http_500":
        ollama.status, ollama.body = 500, "private upstream error"
    elif fault != "unreachable":
        ollama.body = {"malformed": "not JSON secret", "json_list": "[]", "json_null": "null", "whitespace": "   "}[fault]
    response = client.delete("/api/system/models/smollm2:135m")
    assert response.status_code == 502
    detail = response.json()["detail"]
    assert "127.0.0.1" not in detail and "secret" not in detail and "private" not in detail
    if fault == "unreachable":
        assert "недоступний" in detail
    elif fault == "http_500":
        assert "HTTP 500" in detail
    else:
        assert "некоректну відповідь" in detail


def test_local_delete_404_on_missing_model(api, monkeypatch):
    client, root, ollama = api
    monkeypatch.setenv("OLLAMA_URL", ollama.url)
    ollama.status = 404
    ollama.body = json.dumps({"error": "model 'nonexistent-model' not found"})
    response = client.delete("/api/system/models/nonexistent-model")
    assert response.status_code == 404
    assert "Model 'nonexistent-model' not found" in response.json()["detail"]
    assert ollama.requests[-1][:2] == ("DELETE", "/api/delete")
    assert json.loads(ollama.requests[-1][2]) == {"name": "nonexistent-model"}


def test_two_sessions_delete_race_reads_current_tags(api, monkeypatch):
    """#685: a 404 through the UI route must be followed by the actual Ollama list."""
    client, root, ollama = api
    _select_text(root)
    monkeypatch.setenv("OLLAMA_URL", ollama.url)
    ollama.models = [{"name": "qwen2.5:0.5b"}, {"name": "smollm2:135m"}]
    ollama.stateful_delete = True
    second = TestClient(client.app)
    assert [item["name"] for item in client.get("/api/system/models").json()["models"]] == [
        "qwen2.5:0.5b", "smollm2:135m"]
    assert second.delete("/api/models/text/smollm2:135m").status_code == 200
    missing = client.delete("/api/system/models/smollm2%3A135m")
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Model 'smollm2:135m' not found"}
    current = client.get("/api/system/models").json()
    assert current["local_status"] == "ok"
    assert [item["name"] for item in current["models"]] == ["qwen2.5:0.5b"]
    assert [(method, path) for method, path, _ in ollama.requests] == [
        ("GET", "/api/tags"), ("DELETE", "/api/delete"),
        ("DELETE", "/api/delete"), ("GET", "/api/tags")]


# #658: exercise the actual /api/models/text route, Worker helper, and httpx
# DELETE wire format. No monkeypatch of the HTTP client or Worker executor.

def test_text_delete_reaches_ollama(api, monkeypatch):
    client, _root, ollama = api
    monkeypatch.setenv("OLLAMA_URL", ollama.url)
    ollama.body = ""  # Ollama need not return JSON on successful deletion.
    name = "namespace/llama3.2:3b"
    response = client.delete(f"/api/models/text/{name}")
    assert response.status_code == 200
    assert response.json() == {"deleted": name}
    assert ollama.requests[-1][:2] == ("DELETE", "/api/delete")
    assert json.loads(ollama.requests[-1][2]) == {"name": name}


def test_text_delete_404_on_missing_model(api, monkeypatch):
    client, _root, ollama = api
    monkeypatch.setenv("OLLAMA_URL", ollama.url)
    ollama.status = 404
    ollama.body = json.dumps({"error": "model 'nonexistent-model' not found"})
    response = client.delete("/api/models/text/nonexistent-model")
    assert response.status_code == 404
    assert response.json() == {"detail": "Model 'nonexistent-model' not found"}
    assert ollama.requests[-1][:2] == ("DELETE", "/api/delete")
    assert json.loads(ollama.requests[-1][2]) == {"name": "nonexistent-model"}


@pytest.mark.parametrize("fault", ["unreachable", "http_500"])
def test_text_delete_preserves_distinct_upstream_failures(api, monkeypatch, fault):
    client, _root, ollama = api
    if fault == "unreachable":
        monkeypatch.setenv("OLLAMA_URL", _closed_port_url())
    else:
        monkeypatch.setenv("OLLAMA_URL", ollama.url)
        ollama.status = 500
        ollama.body = '{"error":"private internal diagnostics"}'
    response = client.delete("/api/models/text/nonexistent-model")
    assert response.status_code == 502
    detail = response.json()["detail"]
    assert "127.0.0.1" not in detail and "private internal diagnostics" not in detail
    if fault == "unreachable":
        assert detail == "Ollama is unreachable"
        assert not ollama.requests
    else:
        assert detail == "Ollama delete failed (HTTP 500)"
        assert ollama.requests[-1][:2] == ("DELETE", "/api/delete")


def test_active_model_is_shown_and_selection_persists(api, monkeypatch):
    client, root, ollama = api
    _select_text(root)
    monkeypatch.setenv("OLLAMA_URL", ollama.url)
    monkeypatch.setenv("OLLAMA_MODEL", "")  # undone after the test: selection writes os.environ
    (root / "installation.json").write_text(json.dumps({"completed_at": "now", "system_components": ["core", "worker"],
                                                         "ai_backend": {"type": "ollama", "model": "llama3.2:1b"}}))
    assert client.get("/api/system/models").json()["active"] == "llama3.2:1b"  # the First Run Wizard model
    assert client.post("/api/system/models/active", json={"name": "bad name"}).status_code == 422
    assert client.post("/api/system/models/active", json={"name": "llama3.2:3b"}).json() == {"active": "llama3.2:3b"}
    assert client.get("/api/system/models").json()["active"] == "llama3.2:3b"
    from core.provider_switch import provider_executor_config
    assert provider_executor_config()["OLLAMA_MODEL"] == "llama3.2:3b"  # delivered to Workers
