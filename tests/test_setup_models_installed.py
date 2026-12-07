"""#573 Part A: installed Ollama models are listed in the First Run Wizard via
/setup/models/installed (setup-token authenticated, before admin login)."""
import hashlib
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from core.app import app


class FakeOllama:
    def __init__(self):
        self.models = [{"name": "llama3.2:3b"}, {"name": "nomic-embed-text:latest"}]
        self.status = 200
        self.requests = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                owner.requests.append((self.command, self.path, self.rfile.read(length).decode() if length else ""))
                payload = json.dumps({"models": owner.models})
                self.send_response(owner.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload.encode())

            do_GET = _answer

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
def setup_client(monkeypatch, tmp_path):
    monkeypatch.setenv('CONFIG_ROOT', str(tmp_path))
    monkeypatch.setenv('NODE_ROLE', 'core')
    monkeypatch.setenv('SETUP_TOKEN_HASH', hashlib.sha256(b'setup-models-test').hexdigest())
    monkeypatch.delenv('SETUP_TOKEN_EXPIRES_AT', raising=False)
    return TestClient(app), tmp_path


def test_setup_installed_models_list_comes_from_ollama(setup_client, monkeypatch):
    client, _ = setup_client
    ollama = FakeOllama()
    monkeypatch.setenv('OLLAMA_URL', ollama.url)
    headers = {'X-Vertep-Setup-Token': 'setup-models-test'}
    response = client.get('/api/setup/models/installed', headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body == {"models": ["llama3.2:3b", "nomic-embed-text:latest"], "ollama_available": True}
    assert ("GET", "/api/tags", "") in ollama.requests
    ollama.close()


def test_setup_installed_models_empty_when_ollama_unreachable(setup_client, monkeypatch):
    client, _ = setup_client
    monkeypatch.setenv('OLLAMA_URL', _closed_port_url())
    headers = {'X-Vertep-Setup-Token': 'setup-models-test'}
    response = client.get('/api/setup/models/installed', headers=headers)
    assert response.status_code == 200
    assert response.json() == {"models": [], "ollama_available": False}


def test_setup_installed_models_requires_setup_token(setup_client, monkeypatch):
    client, _ = setup_client
    response = client.get('/api/setup/models/installed')
    assert response.status_code == 401
