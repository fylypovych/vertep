"""#617: exercise the first document navigation, not a mocked setup API."""
from urllib.parse import urlparse
import base64
import os
import json
import threading

import httpx
import pytest
import uvicorn

from core.app import app
from tests.test_media_browser_e2e import _free_port, _wait_until, _web_dist, sync_playwright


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

    def configured():
        if fault.is_set():
            raise RuntimeError("controlled ordinary server failure")
        return actual_configured()

    monkeypatch.setattr(auth, "is_configured", configured)
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    # This route proof does not exercise background application startup.
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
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
        yield url, first_run, fault
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        assert not thread.is_alive()


def test_browser_first_document_navigation_obeys_setup_gate(root_backend):
    url, first_run, fault = root_backend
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
