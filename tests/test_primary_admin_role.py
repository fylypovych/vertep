"""Основний адміністратор зберігає права при застарілій ролі у записі/сесії."""
import pytest

from core import security


@pytest.fixture
def accounts(monkeypatch):
    monkeypatch.setattr(security, "configured_user", lambda: None)
    monkeypatch.setattr(security, "session_secret", lambda: "isolated-session-signing-secret")
    monkeypatch.setenv("ADMIN_USER", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "test-primary-password")
    monkeypatch.setattr(security, "_load_all_users", lambda: {})


def test_persisted_moderator_role_does_not_demote_primary_admin(accounts, monkeypatch):
    encoded = security._hash_secret("changed-password")
    monkeypatch.setattr(security, "_load_all_users", lambda: {
        "admin": {"password_hash": encoded, "role": "moderator"},
    })
    assert security._authenticate_user("admin", "changed-password") == "admin"
    assert security._authenticate_user("admin", "incorrect") is None


def test_wizard_administrator_is_admin_even_with_old_moderator_record(accounts, monkeypatch):
    encoded = security._hash_secret("wizard-password")
    monkeypatch.setattr(security, "configured_user", lambda: (
        "owner", {"password_hash": encoded, "role": "moderator"},
    ))
    assert security._authenticate_user("owner", "wizard-password") == "admin"
    assert security._valid_session(security._session_token("owner", "moderator")) == ("owner", "admin")


def test_existing_primary_admin_session_recovers_role(accounts):
    token = security._session_token("admin", "moderator")
    assert security._valid_session(token) == ("admin", "admin")
    assert security._valid_session(token + "tampered") is None


def test_ordinary_moderator_keeps_role(accounts, monkeypatch):
    encoded = security._hash_secret("moderator-password")
    monkeypatch.setattr(security, "_load_all_users", lambda: {
        "reader": {"password_hash": encoded, "role": "moderator"},
    })
    assert security._authenticate_user("reader", "moderator-password") == "moderator"
    assert security._valid_session(security._session_token("reader", "moderator")) == ("reader", "moderator")


def test_name_admin_alone_does_not_grant_privileges(accounts, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD")
    assert security._valid_session(security._session_token("admin", "moderator")) == ("admin", "moderator")


def test_expired_primary_admin_session_is_rejected(accounts, monkeypatch):
    monkeypatch.setenv("SESSION_TTL", "-1")
    assert security._valid_session(security._session_token("admin", "moderator")) is None


def test_empty_admin_password_is_rejected_for_default_admin(accounts, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    assert security._authenticate_user("admin", "") is None
    assert security._authenticate_user("admin", "not-empty") is None


def test_worker_token_without_config_is_fail_closed(monkeypatch):
    monkeypatch.delenv("NODE_API_TOKEN", raising=False)
    monkeypatch.delenv("WORKER_TOKEN_HASHES", raising=False)
    monkeypatch.delenv("REVOKED_TOKEN_HASHES", raising=False)
    assert security._valid_worker_token("gpu-1", "anything") is False


def test_unconfigured_backend_requires_setup_routes_only(monkeypatch, tmp_path):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    # Keep the installation unconfigured without touching /data/config on CI.
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path / "unconfigured"))
    monkeypatch.delenv("USERS_JSON", raising=False)
    from fastapi.testclient import TestClient
    from core.app import app
    client = TestClient(app, raise_server_exceptions=False)
    root = client.get("/", follow_redirects=False)
    assert root.status_code == 307
    assert root.headers["Location"] == "/setup"
    assert client.get("/api/setup").status_code == 200
    assert client.get("/api/health").status_code == 200
    blocked = client.get("/api/jobs")
    assert blocked.status_code == 503
    assert blocked.headers["X-Vertep-Setup"] == "required"
