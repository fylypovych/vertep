"""«Запам'ятати на цьому комп'ютері»: 7-day session only when asked (owner, 14.12.2026)."""
import base64
import json
import time

import pytest
from fastapi.testclient import TestClient

AUTH = {"Authorization": "Basic " + base64.b64encode(b"admin:remember-contract-password").decode()}


@pytest.fixture
def client(monkeypatch, tmp_path):
    from core.app import app
    monkeypatch.setenv("ADMIN_USER", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "remember-contract-password")
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("USERS_JSON", "{}")
    monkeypatch.delenv("SESSION_TTL", raising=False)
    (tmp_path / "installation.json").write_text(json.dumps(
        {"installation_id": "t", "completed_at": "2026-01-01T00:00:00+00:00"}))
    return TestClient(app)


def _lifetime(response):
    cookie = response.headers.get_list("set-cookie")
    session = next(c for c in cookie if c.startswith("vertep_session="))
    max_age = int(session.split("Max-Age=")[1].split(";")[0])
    expiry = int(response.cookies["vertep_session"].strip('"').split(":", 1)[0])
    return max_age, expiry - int(time.time())


@pytest.mark.parametrize("body, expected", [
    (None, 8 * 3600),
    ({"remember": False}, 8 * 3600),
    ({"remember": True}, 7 * 24 * 3600),
])
def test_remember_extends_the_session_and_its_cookie(client, body, expected):
    response = client.post("/api/session", headers=AUTH, json=body)
    assert response.status_code == 200
    max_age, token_lifetime = _lifetime(response)
    assert max_age == expected
    assert abs(token_lifetime - expected) <= 5
    cookies = {"vertep_session": response.cookies["vertep_session"]}
    assert TestClient(client.app).get("/api/jobs", cookies=cookies).status_code == 200


def test_remember_does_not_bypass_a_wrong_password(client):
    bad = {"Authorization": "Basic " + base64.b64encode(b"admin:wrong").decode()}
    assert client.post("/api/session", headers=bad, json={"remember": True}).status_code == 401
