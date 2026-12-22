"""Тести Блоку A (#553 / #527): A1, A2, A7, A8, A9, A25, A28."""

import base64
import hashlib
import hmac
import json
import os
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


def _client_as(monkeypatch, user: str, role: str, brands=None, *, password: str = "ValidSecret123!"):
    from core.app import app
    from core.first_run import password_hash
    from core.security import _session_token, session_secret

    record = {"password_hash": password_hash(password), "role": role}
    if brands is not None:
        record["brands"] = brands
    monkeypatch.setenv("USERS_JSON", json.dumps({user: record}))
    session = _session_token(user, role)
    secret = session_secret()
    csrf = hmac.new(secret.encode() if isinstance(secret, str) else secret, session.encode(), hashlib.sha256).hexdigest()
    client = TestClient(app, headers={"Authorization": "", "x-csrf-token": csrf})
    client.cookies.set("vertep_session", session)
    client.cookies.set("vertep_csrf", csrf)
    return client


def _csr_pem(node_id: str) -> str:
    from core.node_registry import create_node_csr
    return create_node_csr(node_id)


# ── A1: /api/setup post-setup та password_hash ────────────────────────────────────────────────


def test_a1_setup_never_exposes_password_hash_and_minimizes_post_setup_output(monkeypatch, tmp_path):
    from core.app import app
    from core.first_run import complete_setup, setup_status

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("VERTEP_VERSION", "0.0.4.70")
    complete_setup("Vertep Prod", "admin", "VerySecurePass1!", "VerySecurePass1!", "skip")

    # Even authenticated setup_status never carries password_hash.
    sanitized = setup_status(authenticated_admin=True)
    assert "password_hash" not in json.dumps(sanitized)
    assert sanitized["installation"]["administrator"]["username"] == "admin"

    # Unauthenticated GET /api/setup after completion returns minimal state only.
    anon = TestClient(app, headers={"Authorization": ""})
    resp = anon.get("/api/setup")
    assert resp.status_code == 200
    body = resp.json()
    assert body == {"configured": True, "setup_action": body["setup_action"]}
    assert "installation" not in body and "hardware" not in body and "roles" not in body
    # Post-setup /api/setup/health requires admin auth.
    assert anon.get("/api/setup/health").status_code == 401

    # Authenticated admin gets full sanitized status (no password_hash).
    admin = _client_as(monkeypatch, "admin", "admin")
    admin_resp = admin.get("/api/setup")
    assert admin_resp.status_code == 200
    assert "password_hash" not in admin_resp.text
    assert admin_resp.json()["installation"]["installation_name"] == "Vertep Prod"


# ── A2: /jobs/{job_id}/files/... потребує автентифікації та перевірки бренду ────────────────


def test_a2_legacy_job_files_require_auth_and_enforce_brand_scope(monkeypatch, tmp_path):
    from core.app import app
    from core.models import ArtifactRecord
    from core.state import store

    monkeypatch.setenv("USERS_JSON", json.dumps({"admin": {"password_hash": "x", "role": "admin"}}))
    monkeypatch.setattr(store, "root", tmp_path)
    job_a = store.create("Topic A", "char-a", 1, "api", "image", 0, "brand-a")
    job_b = store.create("Topic B", "char-b", 1, "api", "image", 0, "brand-b")
    for job, name in ((job_a, "a.png"), (job_b, "b.png")):
        img = tmp_path / job.job_id / "images" / name
        img.parent.mkdir(parents=True, exist_ok=True)
        payload = b"\x89PNG\r\n\x1a\n" + b"0" * 32
        img.write_bytes(payload)
        job.artifacts.append(ArtifactRecord(
            artifact_id=f"art-{job.job_id}",
            kind="image",
            path=f"images/{name}",
            filename=name,
            size=len(payload),
            mime_type="image/png",
            sha256=hashlib.sha256(payload).hexdigest(),
            created_at="2026-11-28T00:00:00Z",
        ))

    # Anonymous visitor is refused (401).
    anon = TestClient(app, headers={"Authorization": ""})
    assert anon.get(f"/jobs/{job_a.job_id}/files/images/a.png").status_code == 401
    # The Web UI route /jobs/<id> is the static SPA, not job data: it loads without a session.
    assert anon.get(f"/jobs/{job_a.job_id}").status_code != 401
    assert anon.get(f"/jobs/{job_a.job_id}/other").status_code == 401
    assert anon.get("/jobs//files/images/a.png").status_code == 401

    # Brand moderator accesses only own brand.
    mod_a = _client_as(monkeypatch, "mod-a", "moderator", ["brand-a"])
    assert mod_a.get(f"/jobs/{job_a.job_id}/files/images/a.png").status_code == 200
    assert mod_a.get(f"/jobs/{job_b.job_id}/files/images/b.png").status_code == 403

    # #654: the artifact metadata, integrity scan and download all obey the
    # same strict owning-brand rule; being involved in a shared character is
    # not a grant to list the originating Job's artifacts.
    def check(client, job, expected):
        path = f"/api/jobs/{job.job_id}/artifacts"
        listed = client.get(path)
        verified = client.post(path + "/verify")
        downloaded = client.get(path + f"/art-{job.job_id}/download")
        assert (listed.status_code, verified.status_code, downloaded.status_code) == (expected,) * 3
        if expected == 200:
            assert listed.json()["artifacts"][0]["artifact_id"] == f"art-{job.job_id}"
            assert verified.json()["valid"] is True
            assert downloaded.content == payload
        else:
            assert job.artifacts[0].sha256 not in listed.text
            assert job.artifacts[0].filename not in verified.text

    job_b.character_owner_brand = "brand-a"
    check(mod_a, job_a, 200)
    check(mod_a, job_b, 403)
    mod_b = _client_as(monkeypatch, "mod-b", "moderator", ["brand-b"])
    check(mod_b, job_b, 200)
    check(mod_b, job_a, 403)
    admin = _client_as(monkeypatch, "admin", "admin")
    check(admin, job_a, 200)
    check(admin, job_b, 200)
    check(anon, job_a, 401)


# ── A7: Обмежений перевипуск enrollment_id та очищення після self-test/rotate ─────────────────


def test_a7_enrollment_reissue_window_and_cleanup_on_self_test_and_rotate(monkeypatch, tmp_path):
    from core import node_registry as nr

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("NODE_ENROLLMENT_REISSUE_WINDOW_SECONDS", "900")
    monkeypatch.setattr(nr, "_path", lambda: tmp_path / "node-registry.json")
    (tmp_path / "pki").mkdir(parents=True, exist_ok=True)
    nr._create_installation_ca(tmp_path / "pki/ca.key", tmp_path / "pki/ca.crt")
    monkeypatch.setenv("NODE_CA_KEY_PATH", str(tmp_path / "pki/ca.key"))
    monkeypatch.setenv("NODE_CA_CERT_PATH", str(tmp_path / "pki/ca.crt"))
    monkeypatch.setenv("NODE_CRL_PATH", str(tmp_path / "node-ca.crl"))

    token = nr.create_registration_token(600)["token"]
    csr = _csr_pem("gpu-a7")
    first = nr.enroll_node(token, "gpu-a7", ["image_generation"], {}, "1.0", csr, enrollment_id="enroll-key-123456")
    assert first["worker_id"] == "gpu-a7"

    # Within window (before self-test passes), lost-response retry succeeds.
    retried = nr.enroll_node(token, "gpu-a7", ["image_generation"], {}, "1.0", csr, enrollment_id="enroll-key-123456")
    assert retried["certificate_serial"] != first["certificate_serial"]

    # After self-test passes, enrollment_hash is cleared -> retry is denied.
    nr.record_self_test("gpu-a7", "passed", ["image_generation"])
    with pytest.raises(PermissionError):
        nr.enroll_node(token, "gpu-a7", ["image_generation"], {}, "1.0", csr, enrollment_id="enroll-key-123456")

    # Separate node: rotate_node_credentials also clears enrollment_hash.
    token2 = nr.create_registration_token(600)["token"]
    csr2 = _csr_pem("text-a7")
    nr.enroll_node(token2, "text-a7", ["text_generation"], {}, "1.0", csr2, enrollment_id="enroll-key-654321")
    nr.rotate_node_credentials("text-a7")
    with pytest.raises(PermissionError):
        nr.enroll_node(token2, "text-a7", ["text_generation"], {}, "1.0", csr2, enrollment_id="enroll-key-654321")

    # Separate node: expired reissue window is denied even without self-test.
    token3 = nr.create_registration_token(600)["token"]
    csr3 = _csr_pem("voice-a7")
    nr.enroll_node(token3, "voice-a7", ["speech_synthesis"], {}, "1.0", csr3, enrollment_id="enroll-key-999999")
    reg = nr._load()
    reg["nodes"]["voice-a7"]["registered_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1000)).isoformat()
    nr._save(reg)
    with pytest.raises(PermissionError):
        nr.enroll_node(token3, "voice-a7", ["speech_synthesis"], {}, "1.0", csr3, enrollment_id="enroll-key-999999")


# ── A8: post-setup/backup-key вимагає admin + пароль після acknowledgement + аудит ───────────


def test_a8_post_setup_backup_key_requires_admin_password_after_ack_and_audits(monkeypatch, tmp_path):
    from core import post_setup

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("LOG_ROOT", str(tmp_path / "logs"))
    monkeypatch.setattr(post_setup, "config_root", lambda: tmp_path)
    (tmp_path / "installation.json").write_text(json.dumps({"completed_at": "2026-11-28T00:00:00Z"}), encoding="utf-8")
    (tmp_path / "backup.key").write_text("top-secret-backup-key", encoding="utf-8")
    alerts = []
    monkeypatch.setattr("core.alert_store.get_alert_store", lambda: type("S", (), {"record": lambda self, a: alerts.append(a)})())

    mod = _client_as(monkeypatch, "mod", "moderator", ["brand-a"])
    assert mod.post("/api/system/post-setup/backup-key").status_code == 403

    admin = _client_as(monkeypatch, "admin", "admin", password="AdminPassword123!")
    # Before acknowledgement, post-setup download works once and records audit + alert.
    first = admin.post("/api/system/post-setup/backup-key")
    assert first.status_code == 200 and first.text == "top-secret-backup-key"
    assert [a["type"] for a in alerts] == ["BACKUP_KEY_EXPORTED"]

    # After acknowledgement, password confirmation is mandatory.
    post_setup.acknowledge_backup_key()
    assert admin.post("/api/system/post-setup/backup-key").status_code == 403
    assert admin.post("/api/system/post-setup/backup-key", json={"password": "wrong"}).status_code == 403
    second = admin.post("/api/system/post-setup/backup-key", json={"password": "AdminPassword123!"})
    assert second.status_code == 200 and second.text == "top-secret-backup-key"


# ── A9: proxy та comfyui не монтують секрети хоста ────────────────────────────────────────────


def test_a9_compose_proxy_and_comfyui_do_not_mount_host_secrets():
    compose = yaml.safe_load((ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8"))
    proxy_vols = compose["services"]["proxy"]["volumes"]
    assert "./tls:/etc/vertep/tls:ro" not in proxy_vols
    assert "./config:/etc/vertep/revocation:ro" not in proxy_vols
    assert not any("node-ca.key" in str(v) for v in proxy_vols)
    assert any("vertep.crt:/etc/vertep/tls/vertep.crt:ro" in str(v) for v in proxy_vols)
    assert any("node-ca.crt:/etc/vertep/tls/node-ca.crt:ro" in str(v) for v in proxy_vols)
    assert "./config/node-revocation:/etc/vertep/revocation:ro" in proxy_vols
    assert compose["services"]["core"]["environment"]["NODE_CRL_PATH"] == "/data/config/node-revocation/node-ca.crl"

    comfy_vols = compose["services"]["comfyui"]["volumes"]
    assert "./config:/data/config:ro" not in comfy_vols
    assert "./config/comfyui-runtime:/data/runtime-report" in comfy_vols

    bootstrap_text = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
    assert "node-ca.crl" in bootstrap_text


# ── A25: web_domain, Content-Length, rate-limit за проксі, RBAC модератора GET ──────────────


def test_a25_web_domain_validation_and_malformed_content_length(monkeypatch, tmp_path):
    from core.app import app
    from core.first_run import complete_setup

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    for bad in ("bad.example;\nlocation / {}", "evil host", "$(id).example"):
        with pytest.raises(ValueError, match="Invalid web_domain"):
            complete_setup("Prod", "admin", "VerySecurePass1!", "VerySecurePass1!", "skip", web_domain=bad)

    monkeypatch.setenv("USERS_JSON", json.dumps({"admin": {"password_hash": "x", "role": "admin"}}))
    (tmp_path / "installation.json").write_text(json.dumps({"completed_at": "2026-11-28T00:00:00Z"}), encoding="utf-8")
    resp = TestClient(app, headers={"Authorization": "", "Content-Length": "not-an-int"}).get("/api/session")
    assert resp.status_code == 400


def test_a25_moderator_cannot_read_admin_diagnostics_or_other_brand_jobs(monkeypatch):
    from core.state import store

    job_a = store.create("Brand A job", "char-a", 1, "api", "image", 0, "brand-a")
    job_b = store.create("Brand B job", "char-b", 1, "api", "image", 0, "brand-b")
    mod = _client_as(monkeypatch, "mod", "moderator", ["brand-a"])

    for path in ("/api/logs", "/api/security/check", "/api/settings/secrets"):
        assert mod.get(path).status_code == 403, path

    listed = mod.get("/api/jobs").json()
    ids = {item["job_id"] for item in listed}
    assert job_a.job_id in ids and job_b.job_id not in ids
    assert mod.get(f"/api/jobs/{job_a.job_id}").status_code == 200
    assert mod.get(f"/api/jobs/{job_b.job_id}").status_code == 403
    assert mod.get(f"/api/jobs/{job_b.job_id}/events").status_code == 403


# ── A28: закриті публічні /docs, /redoc, /openapi.json на proxy та без дубліката OpenAPI ID ───


def test_a28_proxy_blocks_api_docs_and_openapi_has_no_duplicate_operation_ids():
    for rel in ("deploy/proxy.conf.template", "deploy/proxy.conf"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "location ~ ^/(docs|redoc$|openapi\\.json$)" in text
        assert "return 404;" in text

    from core.app import app
    app.openapi_schema = None
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        schema = app.openapi()
    duplicates = [str(w.message) for w in captured if "Duplicate Operation ID" in str(w.message)]
    assert duplicates == [], duplicates
    assert "/api/modules/{namespace}/v{major}/{path}" in schema["paths"]
