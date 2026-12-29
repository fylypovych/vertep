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
    monkeypatch.setenv("VERTEP_INSTALL_ROOT", str(tmp_path / "install"))
    (tmp_path / "install").mkdir()
    (tmp_path / "install" / "test.cfg").write_text("synthetic-install-data")
    monkeypatch.setenv("ADMIN_PASSWORD", "Admin-pass-9")
    monkeypatch.setenv("VERTEP_MODULE_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    save_user("editor", {"role": "moderator", "password_hash": password_hash("Editor-pass-1"), "brands": ["brand-a"]})
    share = tmp_path / "share"
    stage = share / "tmp_work/tmp"
    for folder in ("library/alpha/hero/day", "library/beta/hero/day", "inbox", "system/storage"):
        (share / folder).mkdir(parents=True)
    stage.mkdir(parents=True)
    monkeypatch.setattr(shared_storage, "SHARE_ROOT", share)
    monkeypatch.setattr(shared_storage, "VERT_EP_TMP", stage)
    claim_brand_folder("brand-a", "alpha")
    claim_brand_folder("brand-b", "beta")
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
    opt = client.get("/api/files", params={"scope": "opt"}, auth=auth)
    assert opt.status_code == 200 and not opt.json()["writable"]
    assert [row["name"] for row in opt.json()["entries"]] == ["test.cfg"]
    assert client.get("/api/files/download", params={"scope": "opt", "path": "test.cfg"}, auth=auth).content == b"synthetic-install-data"
    for action in ("mkdir", "delete", "rename"):
        assert client.post(f"/api/files/{action}", json={"scope": "opt", "path": "test.cfg", "name": "x"}, auth=auth).status_code == 403
    assert client.post("/api/files/upload", params={"scope": "opt", "path": "test.cfg"}, files={"file": ("test.cfg", b"bad")}, auth=auth).status_code == 403
    assert "synthetic-install-data" not in audit.read_text()
    assert '"scope": "opt"' in audit.read_text()


def test_api_moderator_scope_and_managed_write_denial(api):
    client, share, audit = api
    auth = ("editor", "Editor-pass-1")
    assert client.get("/api/files", auth=auth).json()["scopes"] == ["share"]
    result = client.get("/api/files", params={"path":"library"}, auth=auth)
    assert [row["name"] for row in result.json()["entries"]] == ["alpha"]
    for path in ("library/beta", "system", "ai", "tmp_work", "inbox", "../cfg"):
        assert client.get("/api/files", params={"path":path}, auth=auth).status_code == 403
    assert client.get("/api/files/download", params={"scope":"config","path":"secret.txt"}, auth=auth).status_code == 403
    assert client.get("/api/files/download", params={"scope":"opt","path":"test.cfg"}, auth=auth).status_code == 403
    assert client.post("/api/files/mkdir", json={"path":"library/alpha/hero/day/folder"}, auth=auth).status_code == 200
    assert client.post("/api/files/mkdir", json={"path":"library/beta/hero/day/folder"}, auth=auth).status_code == 403
    assert client.post("/api/files/mkdir", json={"path":"library/alpha/hero/references"}, auth=auth).status_code == 409


def test_legacy_duplicate_brand_folder_is_hidden_and_denied(api):
    import json
    from core import share_settings as ss
    client, share, _ = api
    # Prior releases could allocate the same suffixed directory to two brands.
    (ss.samba_root() / "brand-folders.json").write_text(json.dumps({"brand-a":["alpha"],"brand-b":["alpha","beta"]}))
    (share / "library/alpha/hero/day/private.txt").write_text("synthetic")
    auth = ("editor","Editor-pass-1")
    visible = client.get("/api/files",params={"path":"library"},auth=auth)
    assert visible.status_code == 200 and visible.json()["entries"] == []
    assert client.get("/api/files/download",params={"path":"library/alpha/hero/day/private.txt"},auth=auth).status_code == 403
    assert client.post("/api/files/mkdir",json={"path":"library/alpha/hero/day/folder"},auth=auth).status_code == 403


def test_managed_files_delegate_and_filter_knowledge(api, monkeypatch):
    import base64
    from core.api import files
    from fastapi import HTTPException
    client, share, audit = api
    calls = []
    profiles = {"hero": {"owner_brand_id": "brand-a", "active": False},
                "friend": {"owner_brand_id": "brand-b", "active": True},
                "private": {"owner_brand_id": "brand-b", "active": False}}
    for character in profiles:
        directory = share / "knowledge" / character
        directory.mkdir(parents=True)
        (directory / "document.txt").write_bytes(b"old")
    references = share / "library/alpha/hero/references"
    references.mkdir()
    (references / "image.png").write_bytes(b"old")

    def module(request, method, route, *, params=None, json_body=None):
        character = route.split("/")[2]
        if method == "GET":
            return {"id": character, **profiles[character]}
        calls.append((character, params["brand_id"], json_body))
        assert route == f"/characters/{character}/managed-files"
        if json_body["action"] == "delete" and json_body["filename"] == "document.txt":
            raise HTTPException(409, "Shared document cannot be deleted")
        return {"allowed": True} if json_body["action"] == "access" else {"ok": True}

    monkeypatch.setattr(files, "_call", module)
    auth = ("editor", "Editor-pass-1")
    listed = client.get("/api/files", params={"path": "knowledge"}, auth=auth)
    assert listed.status_code == 200, listed.text
    assert [row["name"] for row in listed.json()["entries"]] == ["friend", "hero"]
    assert client.get("/api/files/download", params={"path": "knowledge/private/document.txt"}, auth=auth).status_code == 403
    listed = client.get("/api/files", params={"path": "knowledge/friend"}, auth=auth)
    assert listed.json()["writable"] and not listed.json()["mkdir_allowed"]
    assert client.post("/api/files/rename", json={"path": "knowledge/friend/document.txt", "name": "renamed.txt"}, auth=auth).status_code == 200
    assert calls[-1] == ("friend", "brand-a", {"action": "rename", "kind": "knowledge", "filename": "document.txt", "name": "renamed.txt"})
    outcome = client.post("/api/files/delete", json={"path": "knowledge/friend/document.txt"}, auth=auth)
    assert outcome.status_code == 409 and "Shared document" in outcome.json()["detail"]
    assert client.post("/api/files/upload", params={"path": "library/alpha/hero/references/image.png"}, files={"file": ("image.png", b"new")}, auth=auth).status_code == 200
    assert calls[-1][2] == {"kind": "references", "filename": "image.png", "action": "upload", "data_base64": base64.b64encode(b"new").decode()}
    # The file manager itself never writes bytes behind the module's back.
    assert (references / "image.png").read_bytes() == b"old"
    assert (share / "knowledge/friend/document.txt").read_bytes() == b"old"
    assert client.post("/api/files/delete", json={"path": "knowledge/hero"}, auth=auth).status_code == 409
    assert client.post("/api/files/mkdir", json={"path": "knowledge/hero/nested"}, auth=auth).status_code == 409
    assert client.post("/api/files/upload", params={"path": "knowledge/private/document.txt"}, files={"file": ("doc.txt", b"new")}, auth=auth).status_code == 403
    assert "data_base64" not in audit.read_text()


def test_upload_obeys_the_administrators_file_limit(api, monkeypatch):
    from core import request_limit
    client, share, _ = api
    auth = ("admin", "Admin-pass-9")
    monkeypatch.setattr(request_limit, "_cached", None)

    def send():
        return client.post("/api/files/upload", params={"path": "inbox/big.bin"},
                           files={"file": ("big.bin", b"x" * (request_limit.MB + 1))}, auth=auth).status_code

    limits = {"max_request_mb": 256, "max_file_mb": 1, "max_knowledge_mb": 25}
    assert client.put("/api/settings/request-limit", json=limits, auth=auth).status_code == 200
    assert send() == 413 and not (share / "inbox/big.bin").exists()
    saved = client.put("/api/settings/request-limit", json={**limits, "max_file_mb": 2}, auth=auth).json()
    assert saved["max_file_mb"] == 2 and send() == 200
