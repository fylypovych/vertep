import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core import shared_storage
from core.first_run import password_hash, save_user
from core.share_settings import claim_brand_folder


@pytest.fixture
def api(monkeypatch, tmp_path):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "installation.json").write_text('{"completed_at":"2026-01-01"}')
    (cfg / "secret.txt").write_text("synthetic-secret-only")
    monkeypatch.setenv("CONFIG_ROOT", str(cfg))
    monkeypatch.setenv("ADMIN_PASSWORD", "Admin-pass-9")
    monkeypatch.setenv("VERTEP_MODULE_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    save_user("editor", {"role": "moderator", "password_hash": password_hash("Editor-pass-1"), "brands": ["a"]})
    share = tmp_path / "share"
    stage = share / "tmp_work/tmp"
    for folder in ("library/alpha/hero/day", "library/beta/hero/day", "inbox", "system/storage"):
        (share / folder).mkdir(parents=True)
    stage.mkdir(parents=True)
    monkeypatch.setattr(shared_storage, "SHARE_ROOT", share)
    monkeypatch.setattr(shared_storage, "VERT_EP_TMP", stage)
    claim_brand_folder("a", "alpha")
    claim_brand_folder("b", "beta")
    from core.app import app
    return TestClient(app), share, tmp_path / "audit.jsonl"


def test_api_admin_upload_download_rename_delete_and_audit(api):
    client, share, audit = api
    auth = ("admin", "Admin-pass-9")
    response = client.post("/api/files/upload", params={"path":"inbox/a.txt"},
                           files={"file":("a.txt", b"sample")}, auth=auth)
    assert response.status_code == 200, response.text
    result = client.get("/api/files/download", params={"path":"inbox/a.txt"}, auth=auth)
    assert result.content == b"sample"
    assert result.headers["cache-control"] == "no-store"
    assert client.post("/api/files/mkdir", json={"path":"inbox/folder"}, auth=auth).status_code == 200
    assert client.post("/api/files/rename", json={"path":"inbox/a.txt","name":"b.txt"}, auth=auth).status_code == 200
    assert client.post("/api/files/delete", json={"path":"inbox/b.txt"}, auth=auth).status_code == 200
    assert not (share / "inbox/b.txt").exists()
    secret = client.get("/api/files/download", params={"scope":"config","path":"secret.txt"}, auth=auth)
    assert secret.content == b"synthetic-secret-only"
    assert "files.download" in audit.read_text()
    assert "synthetic-secret-only" not in audit.read_text()


def test_api_moderator_scope_and_managed_write_denial(api):
    client, share, audit = api
    auth = ("editor", "Editor-pass-1")
    assert client.get("/api/files", auth=auth).json()["scopes"] == ["share"]
    result = client.get("/api/files", params={"path":"library"}, auth=auth)
    assert [row["name"] for row in result.json()["entries"]] == ["alpha"]
    for path in ("library/beta", "system", "ai", "tmp_work", "inbox", "knowledge", "../cfg"):
        assert client.get("/api/files", params={"path":path}, auth=auth).status_code == 403
    assert client.get("/api/files/download", params={"scope":"config","path":"secret.txt"}, auth=auth).status_code == 403
    assert client.post("/api/files/mkdir", json={"path":"library/alpha/hero/day/folder"}, auth=auth).status_code == 200
    assert client.post("/api/files/mkdir", json={"path":"library/beta/hero/day/folder"}, auth=auth).status_code == 403
    assert client.post("/api/files/mkdir", json={"path":"library/alpha/hero/references"}, auth=auth).status_code == 409


def test_legacy_duplicate_brand_folder_is_hidden_and_denied(api):
    import json
    from core import share_settings as ss
    client, share, _ = api
    # Prior releases could allocate the same suffixed directory to two brands.
    (ss.samba_root() / "brand-folders.json").write_text(json.dumps({"a":["alpha"],"b":["alpha","beta"]}))
    (share / "library/alpha/hero/day/private.txt").write_text("synthetic")
    auth = ("editor","Editor-pass-1")
    visible = client.get("/api/files",params={"path":"library"},auth=auth)
    assert visible.status_code == 200 and visible.json()["entries"] == []
    assert client.get("/api/files/download",params={"path":"library/alpha/hero/day/private.txt"},auth=auth).status_code == 403
    assert client.post("/api/files/mkdir",json={"path":"library/alpha/hero/day/folder"},auth=auth).status_code == 403
