"""The Worker on the CORE host enrolls with mTLS like any node (owner decision 20.11.2026).

Regression: with NODE_MTLS_REQUIRED the local Worker called http://core:8080 with the
shared token and every heartbeat was refused (401), so a single-server installation had
no node: modules could not be placed and jobs never left the queue.
"""

import json
import os
import shutil
import stat
from pathlib import Path

import pytest

from core.local_node import ENROLLMENT_FILE, ensure_local_worker_enrollment
from core.node_registry import create_node_csr, create_registration_token, enroll_node, registered_nodes
from worker.enrollment import local_core_connection

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="node PKI needs openssl")

PLAN = {"schema": 2, "system_components": ["core", "worker"],
        "services": ["core", "proxy", "worker"], "selected_modules": ["backup", "monitoring", "text"]}


@pytest.fixture
def core_host(monkeypatch, tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    (config / "deployment-plan.json").write_text(json.dumps(PLAN))
    certificate = tmp_path / "vertep.crt"
    certificate.write_text("-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n")
    for name, value in {"CONFIG_ROOT": str(config), "NODE_MTLS_REQUIRED": "true", "NODE_NAME": "vertep",
                        "WEB_DOMAIN": "10.10.10.10", "CORE_CERTIFICATE_PATH": str(certificate)}.items():
        monkeypatch.setenv(name, value)
    for name in ("CORE_URL", "REGISTRATION_TOKEN", "CORE_CA_PATH", "VERTEP_CORE_TLS_PINNED"):
        # setenv first so monkeypatch restores the original state after the Worker code set it.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    return config


def test_core_offers_its_worker_an_enrollment_without_task_rights(core_host, tmp_path):
    result = ensure_local_worker_enrollment()
    assert result["state"] == "offered" and result.get("created")
    offer_path = core_host / ENROLLMENT_FILE
    assert stat.S_IMODE(offer_path.stat().st_mode) == 0o600
    offer = json.loads(offer_path.read_text())
    assert offer["node_id"] == "vertep" and offer["core_url"] == "https://proxy:8443" and offer["pin_certificate"]
    # A valid offer is not replaced on the next watchdog pass.
    assert ensure_local_worker_enrollment().get("created") is None

    # The Worker side: the local default URL becomes the proxy, CORE is pinned, the token is used.
    url = local_core_connection("http://core:8080", core_host / "node-credentials.json")
    assert url == "https://proxy:8443" and os.environ["VERTEP_CORE_TLS_PINNED"] == "1"
    assert os.environ["REGISTRATION_TOKEN"] == offer["token"]
    assert os.environ["CORE_CA_PATH"].endswith("pki/core-server.crt")
    pin = Path(os.environ["CORE_CA_PATH"])
    pin.write_text("renewed certificate", encoding="utf-8")
    assert local_core_connection("http://core:8080", core_host / "node-credentials.json") == url
    assert pin.read_text(encoding="utf-8") == "renewed certificate"

    # Enrollment binds a local identity, but the plan does not issue task grants.
    enrolled = enroll_node(offer["token"], "vertep", ["text_generation", "backup"], {}, "0.0.4.23",
                           create_node_csr("vertep", tmp_path / "worker-pki"))
    assert "role" not in enrolled and enrolled["certificate"].startswith("-----BEGIN CERTIFICATE-----")
    assert enrolled["configuration"]["capabilities"] == []
    assert [node["node_id"] for node in registered_nodes()] == ["vertep"]
    monkeypatch_dir = core_host / "pki"
    with pytest.MonkeyPatch.context() as environment:
        environment.setenv("NODE_PKI_DIR", str(monkeypatch_dir))
        assert ensure_local_worker_enrollment()["state"] == "enrolled"
    assert pin.read_text(encoding="utf-8") == Path(os.environ["CORE_CERTIFICATE_PATH"]).read_text()


def test_registration_offer_does_not_encode_deployment_selection(core_host):
    offer = create_registration_token(ttl_seconds=900)
    assert isinstance(offer["token"], str) and "role" not in offer


def test_nothing_changes_without_mtls_or_for_a_configured_remote_node(core_host, monkeypatch):
    monkeypatch.setenv("NODE_MTLS_REQUIRED", "false")
    assert ensure_local_worker_enrollment()["state"] == "not_applicable"
    assert not (core_host / ENROLLMENT_FILE).exists()
    monkeypatch.setenv("NODE_MTLS_REQUIRED", "true")
    ensure_local_worker_enrollment()
    # A remote node has its own CORE_URL: the local offer never redirects it.
    monkeypatch.setenv("CORE_URL", "https://core.example:8443")
    assert local_core_connection("https://core.example:8443", core_host / "node-credentials.json") == "https://core.example:8443"
    assert "REGISTRATION_TOKEN" not in os.environ


def test_an_offer_for_another_node_is_ignored(core_host, monkeypatch):
    ensure_local_worker_enrollment()
    monkeypatch.setenv("NODE_NAME", "other-node")
    assert local_core_connection("http://core:8080", core_host / "node-credentials.json") == "http://core:8080"


def test_an_offer_without_pinning_from_0_0_4_23_is_replaced(core_host):
    path = core_host / ENROLLMENT_FILE
    path.write_text(json.dumps({"node_id": "vertep", "token": "VT-OLD", "core_url": "https://vertep:8443",
                                "expires_at": "2099-01-01T00:00:00+00:00", "core_ca": "x"}))
    assert ensure_local_worker_enrollment().get("created") is True
    offer = json.loads(path.read_text())
    assert offer["core_url"] == "https://proxy:8443" and offer["pin_certificate"] is True and offer["token"] != "VT-OLD"


def test_the_local_worker_trusts_exactly_the_pinned_certificate_whatever_the_address(tmp_path, monkeypatch):
    """The proxy is reached as https://proxy:8443 while CORE's certificate names the public address."""
    import socket
    import ssl
    import subprocess
    import threading
    import httpx
    from worker.enrollment import core_tls

    def certificate(name):
        key, crt = tmp_path / f"{name}.key", tmp_path / f"{name}.crt"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=vertep",
                        "-addext", "subjectAltName=IP:10.10.10.10", "-keyout", str(key), "-out", str(crt)],
                       check=True, capture_output=True)
        return key, crt

    key, crt = certificate("core")
    _, other = certificate("other")
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(crt, key)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)
    port = listener.getsockname()[1]

    def serve():
        for _ in range(2):
            try:
                connection, _ = listener.accept()
                with server.wrap_socket(connection, server_side=True) as tls:
                    tls.recv(4096)
                    tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            except (ssl.SSLError, OSError):
                continue

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    monkeypatch.setenv("VERTEP_CORE_TLS_PINNED", "1")
    url = f"https://127.0.0.1:{port}/api/health"  # not the address in the certificate
    with httpx.Client(timeout=5, **core_tls(str(crt))) as client:
        assert client.get(url).text == "ok"
    with pytest.raises(httpx.ConnectError):
        with httpx.Client(timeout=5, **core_tls(str(other))) as client:
            client.get(url)
    listener.close()


def test_remote_worker_tls_keeps_hostname_verification_and_loads_client_chain(tmp_path, monkeypatch):
    import http.server
    import ssl
    import subprocess
    import threading

    import httpx

    from worker.enrollment import core_tls

    monkeypatch.delenv("VERTEP_CORE_TLS_PINNED", raising=False)

    def certificate(name):
        key, crt = tmp_path / f"{name}.key", tmp_path / f"{name}.crt"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", f"/CN={name}", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", str(key), "-out", str(crt)], check=True, capture_output=True)
        return str(crt), str(key)

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()

    ca, server_key = certificate("core")
    client_certificate = certificate("worker")
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(ca, server_key)
    server_tls.load_verify_locations(cafile=client_certificate[0])
    server_tls.verify_mode = ssl.CERT_REQUIRED
    with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.socket = server_tls.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        options = core_tls(ca, client_certificate)
        assert options["verify"].check_hostname
        with httpx.Client(timeout=5, **options) as client:
            response = client.get(f"https://127.0.0.1:{server.server_port}/api/health")
        assert response.status_code == 200
        thread.join(timeout=5)
