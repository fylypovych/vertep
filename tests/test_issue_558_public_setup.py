"""#558 (i.0.0.5.58): public, unauthenticated GETs never disclose the administrator
password hash or installation details; the First Run Wizard keeps its contract."""

import json

from fastapi.testclient import TestClient

from tests.test_issue_553_block_a import _client_as

PASSWORD = "VerySecurePass1!"
# Contract: the only fields an unauthenticated client sees after First Run.
PUBLIC_SETUP_KEYS = {"configured", "selected_role"}
PRIVATE_MARKERS = ("password_hash", "pbkdf2", "administrator", "installation_id",
                   "core_url", "web_domain", "ai_backend")


def _configured(monkeypatch, tmp_path):
    from core.first_run import complete_setup, installation

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    complete_setup("Vertep 558", "admin", PASSWORD, PASSWORD, "skip")
    stored = installation()["administrator"]["password_hash"]
    assert stored  # the record really carries a hash that must stay private
    return stored


def _anonymous():
    from core.app import app
    return TestClient(app, headers={"Authorization": ""})


def test_public_setup_after_first_run_is_the_minimal_contract(monkeypatch, tmp_path):
    stored_hash = _configured(monkeypatch, tmp_path)
    response = _anonymous().get("/api/setup")
    assert response.status_code == 200
    assert set(response.json()) == PUBLIC_SETUP_KEYS and response.json()["configured"] is True
    # Independent of the hash format: neither the stored value nor its digest part leaks.
    assert stored_hash not in response.text and stored_hash.split("$")[-1] not in response.text
    for marker in PRIVATE_MARKERS:
        assert marker not in response.text


def test_public_gets_do_not_disclose_hashes_secrets_or_tokens(monkeypatch, tmp_path):
    stored_hash = _configured(monkeypatch, tmp_path)
    anonymous = _anonymous()
    for path in ("/api/health", "/api/health/ready", "/api/health/live", "/api/setup/health",
                 "/status", "/openapi.json", "/api/system/installation-manifest"):
        response = anonymous.get(path)
        assert stored_hash not in response.text, path
        assert stored_hash.split("$")[-1] not in response.text, path
        assert "password_hash" not in response.text, path
        if response.status_code == 200 and path != "/openapi.json":
            assert "administrator" not in response.text, path


def test_installation_manifest_keeps_its_filtering_for_the_administrator(monkeypatch, tmp_path):
    stored_hash = _configured(monkeypatch, tmp_path)
    admin = _client_as(monkeypatch, "admin", "admin")
    manifest = admin.get("/api/system/installation-manifest")
    assert manifest.status_code == 200
    assert "password_hash" not in manifest.text and stored_hash not in manifest.text
    administrator = manifest.json().get("administrator")
    assert administrator in (None, {"username": "admin", "role": "admin"})
    setup = admin.get("/api/setup")
    assert setup.status_code == 200 and "password_hash" not in json.dumps(setup.json())


def test_first_run_wizard_on_a_clean_installation_is_unchanged(monkeypatch, tmp_path):
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.delenv("USERS_JSON", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    response = _anonymous().get("/api/setup")
    assert response.status_code == 200
    body = response.json()
    assert body["configured"] is False and body["installation"] is None
    assert {"hardware", "backends", "selected_role"} <= set(body)
    assert "password_hash" not in response.text
