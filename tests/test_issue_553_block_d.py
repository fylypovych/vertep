"""Regression tests for Issue #553 Block D (D5, D16, D17, D27)."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient

from core import lab_identity
from lab import identity, qualification_run, role_service, settings as lab_settings
from lab.api import create_app
from lab.policy import PolicyGate
from lab.qualification import STATUS_PASS, build_row

ROOT = Path(__file__).resolve().parents[1]


# ── D16: LAB run_r5() TypeError and os.environ race ──────────────────────


def test_d16_run_r5_calls_gate_grants_and_counts_registered_grants(tmp_path, monkeypatch):
    evidence = tmp_path / "evidence"
    state = tmp_path / "state"
    evidence.mkdir()
    state.mkdir()
    (evidence / "r5-schedule.json").write_text("{}", encoding="utf-8")
    (evidence / "r5-notifications.json").write_text("{}", encoding="utf-8")

    monkeypatch.setenv("LAB_POLICY_GATE_ACTIVE", "true")
    gate = PolicyGate(state_dir=state / "policy")
    gate.register_grant(
        actor="lab",
        action="create_lab_issue",
        subject="lab.0.0.0.1",
        approved_by="owner",
        expires_at="2099-01-01T00:00:00+00:00",
    )

    class _FakeClient:
        def status(self):
            return {"enabled": True, "sharing": False}

    monkeypatch.setattr(qualification_run, "_lease_client", lambda _ctx: _FakeClient())
    monkeypatch.setattr(
        qualification_run,
        "_base_facts",
        lambda _ctx: {
            "version": "0.0.4.70",
            "git_sha": "a" * 40,
            "image_digests": [{"image": "ghcr.io/fylypovych/vertep-lab:0.0.4.70", "id": "sha256:" + "b" * 64}],
            "environment": {"host": {"cpu_count": 4, "os_release": {"ID": "ubuntu"}}},
            "audit": {"records": 1, "valid": True},
        },
    )

    ctx = qualification_run.QualificationContext(
        repo_root=ROOT,
        evidence_dir=evidence,
        state_dir=state,
    )
    previous = [
        build_row(cid, status=STATUS_PASS, actual="ok", facts={"metrics": {"problems": []}})
        for cid in ("R1", "R2", "R3", "R4")
    ]
    row = qualification_run.run_r5(ctx, previous)
    assert row["criterion"] == "R5"
    assert row["status"] == STATUS_PASS
    assert row["facts"]["activation"]["grants"] == 1


def test_d16_concurrent_settings_and_call_model_do_not_race_os_environ(tmp_path, monkeypatch):
    monkeypatch.setenv("LAB_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("LAB_RESOURCE_URL", "https://base.example")
    monkeypatch.setenv("LAB_RESOURCE_TOKEN", "base-token")
    monkeypatch.delenv("LAB_RESOURCE_CA_FILE", raising=False)
    monkeypatch.setattr(lab_settings, "_overlaid", {})

    gate = PolicyGate(state_dir=tmp_path)
    ls = lab_settings.LabSettings(gate, tmp_path)
    ls.update({"resource_url": "https://stored.example", "resource_token": "stored-token"}, actor="owner")

    observed_urls = []
    errors = []

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"response":"ok","eval_count":1}'

    def _fake_urlopen(req, timeout=None, context=None):
        observed_urls.append((req.full_url, req.get_header("X-vertep-lab-token")))
        return _FakeResp()

    monkeypatch.setattr(role_service.urllib.request, "urlopen", _fake_urlopen)

    def _worker(i: int):
        try:
            for _ in range(10):
                env = lab_settings.effective_environment(tmp_path)
                assert env["LAB_RESOURCE_URL"] == "https://stored.example"
                assert env["LAB_RESOURCE_TOKEN"] == "stored-token"
                lab_settings.apply_environment(tmp_path)
                assert os.environ.get("LAB_RESOURCE_URL") == "https://stored.example"
                role_service._call_model("qwen", "hi", f"lease-{i}", {})
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(_worker, idx) for idx in range(6)]
        for f in futures:
            f.result()

    assert errors == []
    assert observed_urls
    assert all(url == "https://stored.example/inference/api/generate" and tok == "stored-token"
               for url, tok in observed_urls)


# ── D27: LAB identity error/TTL, compare_digest, Issues UI, legacy CDN ───


def test_d27_identity_handles_http_errors_and_expires_cached_key(tmp_path, monkeypatch):
    monkeypatch.delenv("LAB_VERTEP_IDENTITY_KEY", raising=False)
    monkeypatch.setenv("LAB_RESOURCE_URL", "https://core.example:8443")
    monkeypatch.setenv("LAB_RESOURCE_TOKEN", "res-tok")
    identity.reset_cache()

    def _raise_http(*args, **kwargs):
        raise httpx.ConnectError("upstream unreachable")

    monkeypatch.setattr(httpx, "get", _raise_http)
    with pytest.raises(identity.IdentityError, match="Failed to fetch Vertep identity key"):
        identity.verify("a.b")

    # Upstream failure in LAB API yields clean 401 instead of 500.
    client = TestClient(create_app(state_dir=tmp_path / "s", workspace_root=tmp_path / "ws"))
    res = client.get("/api/lab/status", headers={"X-Vertep-Identity": "a.b"})
    assert res.status_code == 401

    # Key cache refreshes after TTL expires without restart.
    key1 = Ed25519PrivateKey.generate()
    key2 = Ed25519PrivateKey.generate()
    pem1 = key1.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()
    pem2 = key2.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()
    served = {"pem": pem1, "calls": 0}
    fake_now = {"t": 100.0}

    class _KeyResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"algorithm": "Ed25519", "audience": "vertep-lab", "public_key": served["pem"]}

    def _get_key(*args, **kwargs):
        served["calls"] += 1
        return _KeyResp()

    monkeypatch.setenv("LAB_IDENTITY_KEY_TTL_SECONDS", "10")
    monkeypatch.setattr(httpx, "get", _get_key)
    monkeypatch.setattr(identity.time, "monotonic", lambda: fake_now["t"])
    identity.reset_cache()

    loaded1 = identity._public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()
    assert loaded1 == pem1 and served["calls"] == 1

    # Before TTL expires -> cached.
    fake_now["t"] = 105.0
    served["pem"] = pem2
    loaded_cached = identity._public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()
    assert loaded_cached == pem1 and served["calls"] == 1

    # After TTL expires -> re-fetches rotated key.
    fake_now["t"] = 115.0
    loaded2 = identity._public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()
    assert loaded2 == pem2 and served["calls"] == 2
    identity.reset_cache()


def test_d27_owner_token_uses_compare_digest_and_ui_fixes_applied():
    api_src = (ROOT / "lab" / "api.py").read_text(encoding="utf-8")
    assert "secrets.compare_digest(supplied, owner_token)" in api_src

    issues_ts = (ROOT / "deploy" / "lab" / "web" / "app" / "src" / "app" / "issues" / "issues.component.ts").read_text(
        encoding="utf-8"
    )
    assert "Готові до закриття власником" in issues_ts
    assert "Делеговані рішення" not in issues_ts and "делеговані рішення" not in issues_ts
    assert "item]?.['ready_at']" in issues_ts
    assert "runProbes()" in issues_ts
    # Passive load() must not spam audit.jsonl via automatic api.probe() calls.
    load_body = issues_ts.split("load(): void {", 1)[1].split("runProbes(): void {", 1)[0]
    assert "this.api.probe" not in load_body

    legacy_html = (ROOT / "modules" / "web-ui" / "ui" / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"https?://", legacy_html)
    assert "cdn.tailwindcss.com" not in legacy_html
    assert "cdn.jsdelivr.net" not in legacy_html
    assert "fonts.googleapis.com" not in legacy_html


# ── D5 & D17: legacy Backup UI, Publisher OAuth selectors, Module catalog refresh


def test_d5_and_d17_backup_availability_publishing_and_catalog_polling(monkeypatch):
    from core.app import app

    backup_ts = (ROOT / "web-v2" / "src" / "app" / "settings" / "sections" / "backup.section.ts").read_text(
        encoding="utf-8"
    )
    assert "modules.some(" not in backup_ts
    assert "this.ops.backups().subscribe" in backup_ts

    pub_ts = (ROOT / "web-v2" / "src" / "app" / "settings" / "sections" / "publishing.section.ts").read_text(
        encoding="utf-8"
    )
    assert 'data-testid="settings-publishing"' in pub_ts
    assert 'data-testid="publishing-public-url"' in pub_ts

    mod_ts = (ROOT / "web-v2" / "src" / "app" / "modules" / "module-management.controller.ts").read_text(
        encoding="utf-8"
    )
    assert "this.api.catalog()" in mod_ts.split("private refreshRuntime(): void", 1)[1].split("load(): void", 1)[0]

    # Legacy backup role works via BACKUP_URL without backup module in ModuleLifecycle.
    class _Ok:
        status_code = 200

    async def _get(self, url, **kwargs):
        return _Ok()

    monkeypatch.setenv("BACKUP_URL", "http://backup-service:8092")
    monkeypatch.setattr(httpx.AsyncClient, "get", _get)
    client = TestClient(app)
    resp = client.get("/api/system/backups/available")
    assert resp.status_code == 200 and resp.json() == {"available": True}
