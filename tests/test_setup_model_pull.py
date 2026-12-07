"""Tests for setup model pull endpoint (issue #573, Part A AC2)."""
import hashlib
import importlib
import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

import core.shared_storage as shared_storage
from core.app import app


class FakeOllama:
    def __init__(self):
        self.models = [{"name": "llama3.2:3b"}]
        self.status = 200
        self.pull_requests = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode() if length else ""
                owner.pull_requests.append((self.command, self.path, body))
                payload = json.dumps({"models": owner.models})
                self.send_response(owner.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload.encode())

            do_GET = do_POST = do_DELETE = _answer

            def log_message(self, *_args):
                return None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def setup_env(tmp_path, monkeypatch):
    """Set environment for setup tests: unconfigured, valid setup token, tmp share root."""
    share_root = tmp_path / "share"
    share_root.mkdir()
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("NODE_ROLE", "core")
    monkeypatch.setenv("VERTEP_SHARE_ROOT", str(share_root))
    monkeypatch.setenv("SETUP_TOKEN_HASH", hashlib.sha256(b'setup-pull-test').hexdigest())
    monkeypatch.delenv("SETUP_TOKEN_EXPIRES_AT", raising=False)
    importlib.reload(shared_storage)
    shared_storage.ensure_layout()
    yield tmp_path
    monkeypatch.undo()
    importlib.reload(shared_storage)  # do not leak the tmp share root into other tests


def _token_headers():
    return {"x-vertep-setup-token": "setup-pull-test"}


def test_setup_model_pull_requires_setup_token(setup_env, monkeypatch):
    client = TestClient(app)
    response = client.post('/api/setup/models/pull', json={"name": "llama3.2:3b"})
    assert response.status_code == 401


def test_setup_model_pull_validates_model_name(setup_env, monkeypatch):
    client = TestClient(app)
    response = client.post('/api/setup/models/pull',
                           json={"name": "invalid name!"}, headers=_token_headers())
    assert response.status_code == 422


def test_setup_model_pull_starts_operation(setup_env, monkeypatch):
    ollama = FakeOllama()
    monkeypatch.setenv('OLLAMA_URL', ollama.url)
    client = TestClient(app)
    response = client.post('/api/setup/models/pull',
                           json={"name": "llama3.2:3b"}, headers=_token_headers())
    assert response.status_code == 200
    body = response.json()
    assert "operation_id" in body
    assert body["status"] in {"QUEUED", "RUNNING"}
    ollama.close()


def test_setup_model_pull_cancel(setup_env, monkeypatch):
    ollama = FakeOllama()
    monkeypatch.setenv('OLLAMA_URL', ollama.url)
    client = TestClient(app)
    headers = _token_headers()
    start = client.post('/api/setup/models/pull',
                        json={"name": "llama3.2:3b"}, headers=headers)
    op_id = start.json()["operation_id"]
    cancel = client.post(f'/api/setup/models/pull/{op_id}/cancel', headers=headers)
    assert cancel.status_code == 200
    ollama.close()


def test_setup_model_pull_waits_for_ollama(setup_env, monkeypatch):
    from core import pull_executor
    from worker import role_executor

    def unavailable():
        import httpx
        raise httpx.ConnectError("Temporary failure in name resolution")

    def unexpected_pull(*args, **kwargs):
        pytest.fail("Setup queued a pull before Ollama was available")

    monkeypatch.setattr(role_executor, "list_text_models", unavailable)
    monkeypatch.setattr(pull_executor, "start_pull", unexpected_pull)
    response = TestClient(app).post('/api/setup/models/pull',
                                    json={"name": "llama3.2:3b"}, headers=_token_headers())
    assert response.status_code == 503
    assert "Продовжте до підготовки служб" in response.json()["detail"]
