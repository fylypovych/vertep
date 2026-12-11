from __future__ import annotations

import asyncio
import shutil
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from core import local_node, pull_executor
from core.api import system as system_api
from worker import application_supervisor, service


def test_sync_local_core_server_certificate_updates_pinned_cert(tmp_path, monkeypatch):
    cert = tmp_path / "vertep.crt"
    pki = tmp_path / "pki"
    pki.mkdir()
    pinned = pki / "core-server.crt"
    cert.write_text("NEW-CERT", encoding="utf-8")
    pinned.write_text("OLD-CERT", encoding="utf-8")
    monkeypatch.setenv("CORE_CERTIFICATE_PATH", str(cert))
    monkeypatch.setenv("NODE_PKI_DIR", str(pki))

    assert local_node.sync_local_core_server_certificate() is True
    assert pinned.read_text(encoding="utf-8") == "NEW-CERT"
    assert local_node.sync_local_core_server_certificate() is False


@pytest.mark.skipif(shutil.which("openssl") is None, reason="TLS test needs openssl")
def test_running_worker_reloads_rotated_core_pin(tmp_path, monkeypatch):
    def certificate(name):
        key, pem = tmp_path / f"{name}.key", tmp_path / f"{name}.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=vertep", "-keyout", str(key), "-out", str(pem)],
                       check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(pem, key)
        return context, pem.read_bytes()

    original_context, original_pem = certificate("original")
    renewed_context, renewed_pem = certificate("renewed")
    pin = tmp_path / "core-server.crt"
    pin.write_bytes(original_pem)
    heartbeats = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.path == "/api/workers/heartbeat":
                heartbeats.append(self.headers.get("X-Vertep-Token"))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    class Server(ThreadingHTTPServer):
        tls_context = original_context

        def get_request(self):
            connection, address = super().get_request()
            try:
                return self.tls_context.wrap_socket(connection, server_side=True), address
            except OSError:
                connection.close()
                raise

    class EndWorkerLoop(BaseException):
        pass

    with Server(("127.0.0.1", 0), Handler) as server:
        def pause(_):
            if heartbeats == ["worker-token"] and server.tls_context is original_context:
                server.tls_context = renewed_context
                updated = pin.with_suffix(".new")
                updated.write_bytes(renewed_pem)
                updated.replace(pin)
                return
            raise EndWorkerLoop

        monkeypatch.setenv("CORE_ADDRESS", f"https://127.0.0.1:{server.server_port}")
        monkeypatch.setenv("CORE_CA_PATH", str(pin))
        monkeypatch.setenv("VERTEP_CORE_TLS_PINNED", "1")
        monkeypatch.setenv("WORKER_REQUIRE_GPU", "false")
        monkeypatch.setenv("NODE_CONFIG_PATH", str(tmp_path / "node.json"))
        monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=time.monotonic, sleep=pause))
        monkeypatch.setattr(service, "gpu_info", lambda: {"gpu_available": False})
        monkeypatch.setattr(service, "system_worker_only", lambda: True)
        monkeypatch.setattr(service, "role_self_test", lambda *args: {"status": "PASSED"})
        monkeypatch.setattr(service, "enroll", lambda *_: "worker-token")
        monkeypatch.setattr(service, "renew_if_needed", lambda *_: "worker-token")
        monkeypatch.setattr(service, "refresh_node_token", lambda *_: "worker-token")
        monkeypatch.setattr(service, "text_model_catalog", lambda: [])
        monkeypatch.setattr(application_supervisor, "enabled", lambda: False)
        server_thread = threading.Thread(target=server.serve_forever)
        server_thread.start()
        try:
            with pytest.raises(EndWorkerLoop):
                service.main()
        finally:
            server.shutdown()
            server_thread.join()
    assert heartbeats == ["worker-token", "worker-token"]


def test_delete_missing_ollama_model_returns_404_not_502():
    err = HTTPException(status_code=502, detail="Сервіс OLLAMA_URL повернув помилку (HTTP 404)")
    with patch.object(system_api, "_internal_api", new=AsyncMock(side_effect=err)):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(system_api.delete_system_model("nonexistent-test-model:latest", SimpleNamespace()))
    assert exc_info.value.status_code == 404


def test_start_pull_rejects_when_free_space_below_model_download_bytes(tmp_path, monkeypatch):
    monkeypatch.setenv("OLLAMA_MODELS_DIR", str(tmp_path))
    monkeypatch.setenv("OLLAMA_MIN_FREE_BYTES", str(512 * 1024 * 1024))
    fake_usage = SimpleNamespace(free=1024 * 1024 * 1024)  # 1 GiB > 512 MiB min, < 4 GiB model
    with (
        patch("shutil.disk_usage", return_value=fake_usage),
        patch("core.model_catalog.load_catalog", return_value={"models": [{"name": "qwen2.5:7b", "download_bytes": 4 * 1024 * 1024 * 1024}]}),
    ):
        with pytest.raises(pull_executor.PlacementError) as exc_info:
            pull_executor.start_pull("qwen2.5:7b")
    assert exc_info.value.status_code == 507


def test_ollama_space_check_uses_accessible_models_directory(tmp_path, monkeypatch):
    from pathlib import Path

    models = tmp_path / ".ollama" / "models"
    models.mkdir(parents=True)
    monkeypatch.delenv("OLLAMA_MODELS_DIR", raising=False)
    monkeypatch.delenv("OLLAMA_MODELS", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    real_is_dir = Path.is_dir

    def is_dir(path):
        if path == Path("/usr/share/ollama/.ollama/models"):
            return False
        if path == Path("/root/.ollama/models"):
            raise PermissionError(path)
        return real_is_dir(path)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    monkeypatch.setenv("OLLAMA_MIN_FREE_BYTES", "1")
    with patch("shutil.disk_usage", return_value=SimpleNamespace(free=0)) as disk_usage:
        with pytest.raises(pull_executor.PlacementError) as error:
            pull_executor._check_local_disk_space()

    disk_usage.assert_called_once_with(models)
    assert error.value.status_code == 507
