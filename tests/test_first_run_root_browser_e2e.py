"""#617: exercise the first document navigation, not a mocked setup API."""
from urllib.parse import urlparse
import base64
import hashlib
import os
import json
import threading
import uuid

from pathlib import Path

import httpx
import pytest
import uvicorn
from starlette.responses import Response

from core.app import app
from tests.test_media_browser_e2e import _free_port, _wait_until, _web_dist, sync_playwright
from tests.test_issue_553_ac8_headers import NGINX_IMAGE, _docker_nginx_available, _make_tls_and_crl, _run

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def root_backend(monkeypatch, tmp_path):
    _web_dist()
    from core import first_run
    from core.security import _hash_secret

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path / "update"))
    monkeypatch.setenv("POSTGRES_HOST", "127.0.0.1")
    monkeypatch.delenv("CORE_ADDRESS", raising=False)
    monkeypatch.delenv("SETUP_TOKEN_HASH", raising=False)
    monkeypatch.delenv("SETUP_TOKEN_EXPIRES_AT", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("USERS_JSON", json.dumps({"admin": {"password_hash": _hash_secret("root-acceptance-password"), "role": "admin"}}))
    from core.api import auth
    actual_configured = auth.is_configured
    fault = threading.Event()
    unavailable = threading.Event()

    def configured():
        if fault.is_set():
            raise RuntimeError("controlled ordinary server failure")
        return actual_configured()

    monkeypatch.setattr(auth, "is_configured", configured)
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    async def backend(scope, receive, send):
        # Exercise a generic 503 without the explicit setup-required response header.
        if unavailable.is_set() and scope["type"] == "http" and scope["path"] == "/api/session":
            await Response("Service temporarily unavailable", status_code=503)(scope, receive, send)
        else:
            await app(scope, receive, send)

    # This route proof does not exercise background application startup.
    server = uvicorn.Server(uvicorn.Config(backend, host="127.0.0.1", port=port,
                                            lifespan="off", log_level="critical"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    def ready():
        try:
            return httpx.get(url + "/", timeout=2).status_code == 307
        except httpx.HTTPError:
            return False

    try:
        _wait_until(ready, timeout=15, message="fresh CORE root")
        yield url, first_run, fault, unavailable
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        assert not thread.is_alive()


def test_browser_first_document_navigation_obeys_setup_gate(root_backend):
    url, first_run, fault, _ = root_backend
    with sync_playwright() as playwright:
        launch = {}
        if os.getenv("VERTEP_LOCAL_CHROMIUM"):
            launch["executable_path"] = os.environ["VERTEP_LOCAL_CHROMIUM"]
        browser = playwright.chromium.launch(**launch)
        try:
            for state in ("fresh", "configured", "failure"):
                if state == "configured":
                    first_run._write("installation.json", {"node_role": "core", "completed_at": "test"})
                if state == "failure":
                    fault.set()
                context = browser.new_context()
                # Prevent any external assets/telemetry from entering this fixture.
                context.route("**/*", lambda route: route.continue_()
                              if route.request.url.startswith(url + "/") else route.abort())
                if state == "configured":
                    basic = base64.b64encode(b"admin:root-acceptance-password").decode()
                    session = context.request.post(url + "/api/session", headers={"Authorization": "Basic " + basic})
                    assert session.status == 200, session.text()
                page = context.new_page()
                documents = []
                page.on("response", lambda response: documents.append(
                    (urlparse(response.url).path, response.status)) if response.request.is_navigation_request() else None)
                try:
                    response = page.goto(url + "/", wait_until="domcontentloaded")
                    assert response is not None
                    if state == "fresh":
                        assert documents[:2] == [("/", 307), ("/setup", 200)]
                        assert urlparse(page.url).path == "/setup"
                    elif state == "configured":
                        assert documents[0] == ("/", 200)
                        assert "text/html" in response.headers["content-type"]
                        assert urlparse(page.url).path != "/setup"
                    else:
                        assert documents == [("/", 500)]
                        assert urlparse(page.url).path == "/"
                finally:
                    context.close()
        finally:
            browser.close()


@pytest.fixture
def https_proxy(root_backend, tmp_path):
    """Actual shipped nginx proxy and Web UI config, isolated on loopback.

    Only bind ports and upstream addresses differ from production. The CORE API
    is the real root_backend, not a proxy stub; static assets are the production
    Angular build, not the CORE's development static-file mount.
    """
    if not _docker_nginx_available():
        message = f"requires Docker image {NGINX_IMAGE} and openssl"
        if os.getenv("VERTEP_REQUIRE_MEDIA_BROWSER_E2E") == "1":
            pytest.fail(message)
        pytest.skip(message)
    core_url, _, _, _ = root_backend
    tls, revocation = _make_tls_and_crl(tmp_path)
    proxy_port, ui_port = _free_port(), _free_port()
    while ui_port == proxy_port:
        ui_port = _free_port()
    proxy_conf = tmp_path / "proxy-675.conf"
    proxy_conf.write_text(
        (ROOT / "deploy/proxy.conf.template").read_text(encoding="utf-8")
        .replace("${WEB_DOMAIN}", "vertep.test")
        .replace("listen 8443 ssl;", f"listen 127.0.0.1:{proxy_port} ssl;")
        .replace("http://core:8080", core_url)
        .replace("http://web-ui:8080", f"http://127.0.0.1:{ui_port}"),
        encoding="utf-8",
    )
    ui_conf = tmp_path / "web-ui-675.conf"
    ui_conf.write_text(
        (ROOT / "docker/web-ui/nginx.conf").read_text(encoding="utf-8")
        .replace("listen 8080;", f"listen 127.0.0.1:{ui_port};"),
        encoding="utf-8",
    )
    suffix = uuid.uuid4().hex[:8]
    ui_name, proxy_name = f"vertep-675-ui-{suffix}", f"vertep-675-proxy-{suffix}"
    proxy_url = f"https://127.0.0.1:{proxy_port}"
    try:
        # Host networking on Linux keeps all the disposable listeners bound to
        # 127.0.0.1, including the actual Python CORE process.
        _run(
            "docker", "run", "-d", "--name", ui_name, "--network", "host",
            "-v", f"{ui_conf}:/etc/nginx/conf.d/default.conf:ro",
            "-v", f"{_web_dist()}:/usr/share/nginx/html:ro", NGINX_IMAGE,
        )
        _run(
            "docker", "run", "-d", "--name", proxy_name, "--network", "host",
            "-v", f"{proxy_conf}:/etc/nginx/conf.d/default.conf:ro",
            "-v", f"{tls}:/etc/vertep/tls:ro",
            "-v", f"{revocation}:/etc/vertep/revocation:ro", NGINX_IMAGE,
        )

        def ready():
            try:
                root = httpx.get(proxy_url + "/", verify=False, timeout=2)
                session = httpx.get(proxy_url + "/api/session", verify=False, timeout=2)
                return (root.status_code == 200 and
                        session.status_code == 503 and
                        session.headers.get("X-Vertep-Setup") == "required")
            except httpx.HTTPError:
                return False

        _wait_until(ready, timeout=30, message="fresh HTTPS proxy and separate Web UI",
                    on_timeout=lambda: _run("docker", "logs", proxy_name, check=False).stderr)
        yield proxy_url
    finally:
        _run("docker", "rm", "-f", proxy_name, ui_name, check=False)


def test_browser_first_run_through_https_proxy(root_backend, https_proxy, monkeypatch):
    """#675: a new browser uses /setup only for the explicit setup-required signal."""
    _, first_run, fault, unavailable = root_backend
    code = "disposable-675-setup-code"
    monkeypatch.setenv("SETUP_TOKEN_HASH", hashlib.sha256(code.encode()).hexdigest())

    with sync_playwright() as playwright:
        launch = {}
        if os.getenv("VERTEP_LOCAL_CHROMIUM"):
            launch["executable_path"] = os.environ["VERTEP_LOCAL_CHROMIUM"]
        browser = playwright.chromium.launch(**launch)
        try:
            for state in ("fresh", "configured", "unavailable", "failure"):
                if state == "configured":
                    first_run._write("installation.json", {"node_role": "core", "completed_at": "test"})
                if state == "unavailable":
                    unavailable.set()
                if state == "failure":
                    unavailable.clear()
                    fault.set()
                context = browser.new_context(ignore_https_errors=True)
                context.route("**/*", lambda route: route.continue_()
                              if route.request.url.startswith(https_proxy + "/") else route.abort())
                page = context.new_page()
                navigations = []
                page.on("framenavigated", lambda frame: navigations.append(frame.url)
                        if frame == page.main_frame else None)
                try:
                    with page.expect_response(lambda response: urlparse(response.url).path == "/api/session") as session_response:
                        document = page.goto(https_proxy + "/", wait_until="domcontentloaded")
                    assert document is not None and document.status == 200
                    assert "text/html" in document.headers["content-type"]
                    session = session_response.value
                    if state == "fresh":
                        assert session.status == 503
                        assert session.headers["x-vertep-setup"] == "required"
                        page.wait_for_url("**/setup", timeout=10000)
                        page.locator("#setupCode").wait_for(state="visible")
                        assert page.locator("#setupCode").input_value() == ""
                        assert urlparse(page.url).query == ""
                        assert code not in page.content()
                        assert all(code not in url for url in navigations)
                    elif state == "configured":
                        assert session.headers.get("x-vertep-setup") is None
                        page.wait_for_url("**/login", timeout=10000)
                        page.get_by_test_id("login-username").fill("admin")
                        page.get_by_test_id("login-password").fill("root-acceptance-password")
                        page.locator('button[type="submit"]').click()
                        page.wait_for_url("**/mc", timeout=10000)
                        assert not any(urlparse(url).path == "/setup" for url in navigations)
                    else:
                        assert session.status == (503 if state == "unavailable" else 500)
                        assert session.headers.get("x-vertep-setup") is None
                        page.wait_for_url("**/mc", timeout=10000)
                        assert not any(urlparse(url).path == "/setup" for url in navigations)
                finally:
                    context.close()
        finally:
            browser.close()
