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
    (cfg / "diagnostic.txt").write_text("synthetic-diagnostic")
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
    assert secret.status_code == 403
    assert b"synthetic-secret-only" not in secret.content
    normal = client.get("/api/files/download", params={"scope": "config", "path": "diagnostic.txt"}, auth=auth)
    assert normal.content == b"synthetic-diagnostic"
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


def test_tls_files_only_public_certificates_and_audit(api, monkeypatch, tmp_path):
    import base64
    import datetime
    import json
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    client, share, audit = api
    # Disposable fixture only, never read installed private keys.
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test.invalid")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(1)
            .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM)
    der = cert.public_bytes(serialization.Encoding.DER)
    private = key.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    tls = tmp_path / "tls"
    alias = tmp_path / "install" / "tls"
    pki = tmp_path / "cfg" / "pki"
    pki_alias = tmp_path / "install" / "config" / "pki"
    for folder in (tls, alias, pki, pki_alias):
        folder.mkdir(parents=True)
        (folder / "vertep.crt").write_bytes(pem)
        (folder / "node-ca.crt").write_bytes(pem)
        (folder / "chain.pem").write_bytes(pem + pem)
        (folder / "der.crt").write_bytes(der)
        (folder / "vertep.key").write_bytes(private)
        (folder / "node-ca.key").write_bytes(private)
        (folder / "renamed.pem").write_bytes(private)
        (folder / "bundle.crt").write_bytes(pem + private)
        (folder / "trailing.crt").write_bytes(der + private)
        (folder / "embedded.pem").write_bytes(b"-----BEGIN CERTIFICATE-----\n"
             + base64.encodebytes(der + private) + b"-----END CERTIFICATE-----\n")
        (folder / "not-cert.pem").write_bytes(b"synthetic-not-a-cert")
        (folder / "hidden.txt").write_bytes(private)
        (folder / "fake.pdf").write_bytes(private)
        (folder / "linked.pem").symlink_to("vertep.key")
        (folder / "nested").mkdir()
        (folder / "nested" / "other.key").write_bytes(private)
        (folder / "nested" / "other.crt").write_bytes(pem)
        (folder / "linked-dir").symlink_to("nested", target_is_directory=True)
    for folder in (tmp_path / "cfg", tmp_path / "install", pki_alias.parent):
        (folder / "public.crt").write_bytes(pem)
        (folder / "mixed.crt").write_bytes(pem + private)
    monkeypatch.setenv("TLS_ROOT", str(tls))
    auth = ("admin", "Admin-pass-9")
    for scope, prefix in (("config", ""), ("opt", ""), ("opt", "config/")):
        result = client.get("/api/files", params={"scope": scope, "path": prefix.rstrip("/")}, auth=auth)
        filenames = {entry["name"] for entry in result.json()["entries"]}
        assert "public.crt" in filenames and "mixed.crt" not in filenames
        good = client.get("/api/files/download", params={"scope": scope, "path": prefix + "public.crt"}, auth=auth)
        bad = client.get("/api/files/download", params={"scope": scope, "path": prefix + "mixed.crt"}, auth=auth)
        assert good.status_code == 200 and good.content == pem
        assert bad.status_code == 403 and private not in bad.content
    for scope, prefix in (("tls", ""), ("opt", "tls/"), ("config", "pki/"), ("opt", "config/pki/")):
        result = client.get("/api/files", params={"scope": scope, "path": prefix.rstrip("/")}, auth=auth)
        assert result.status_code == 200 and not result.json()["writable"]
        assert {row["name"] for row in result.json()["entries"]} == {
            "vertep.crt", "node-ca.crt", "chain.pem", "der.crt", "nested"}
        nested = client.get("/api/files", params={"scope": scope, "path": prefix + "nested"}, auth=auth)
        assert [row["name"] for row in nested.json()["entries"]] == ["other.crt"]
        for filename, expected in (("vertep.crt", pem), ("node-ca.crt", pem),
                                   ("chain.pem", pem + pem), ("der.crt", der),
                                   ("nested/other.crt", pem)):
            r = client.get("/api/files/download", params={"scope": scope, "path": prefix + filename}, auth=auth)
            assert r.status_code == 200 and r.content == expected
        for filename in ("vertep.key", "node-ca.key", "renamed.pem", "bundle.crt",
                         "trailing.crt", "embedded.pem", "not-cert.pem", "hidden.txt", "fake.pdf",
                         "linked.pem", "nested/other.key", "linked-dir/other.crt", "../tls/vertep.key"):
            r = client.get("/api/files/download", params={"scope": scope, "path": prefix + filename}, auth=auth)
            assert r.status_code in {403, 404}, (scope, filename, r.status_code)
            assert private not in r.content
        preview = client.get("/api/files/book", params={"scope": scope, "path": prefix + "fake.pdf"}, auth=auth)
        assert preview.status_code == 403
    assert client.get("/api/files", params={"scope": "tls"}, auth=("editor", "Editor-pass-1")).status_code == 403
    rows = [json.loads(line) for line in audit.read_text().splitlines()]
    assert "PRIVATE KEY" not in audit.read_text()
    for scope in ("tls", "opt", "config"):
        assert any(row["action"] == "files.download" and row["outcome"] == "denied"
                   and row["scope"] == scope for row in rows)


def test_system_scopes_hide_and_deny_secrets_711(api, tmp_path, monkeypatch):
    import json
    client, share, audit_file = api
    install = tmp_path / "install"
    config = tmp_path / "cfg"
    config_alias = install / "config"
    config_alias.mkdir()
    # A configured private file may have no conventional secret suffix.
    monkeypatch.setenv("LAB_IDENTITY_KEY_FILE", str(config / "runtime-material.bin"))
    # Synthetic markers only; never make real secret files or read host data.
    sentinel = b"synthetic-711-marker-never-return"
    secrets = (".env", ".env.old", "backup.key", "postgres.password",
               "redis.password", "secret-store.key", "secret-store.passphrase",
               "lab-identity.key", "moneyprinter-api.key", "node-credentials.json",
               ".node-credentials.json.tmp", "users.json", "installation.json",
               "node-registry.json", "bootstrap-secrets.json", "secrets.enc.json",
               "secret-store.key.prev", ".secret-store.key.123.tmp", "secret.txt",
               "LAB.KEY", "other.passphrase.bak", "credential.p12", "id_ed25519", ".env~")
    for folder in (install, config, config_alias):
        for name in secrets:
            if not (folder / name).exists():
                (folder / name).write_bytes(sentinel)
        (folder / "operational.json").write_text('{"ready":true}')
        (folder / "ordinary.txt").write_bytes(b"ordinary")
        (folder / "fake.crt").write_bytes(sentinel)
        (folder / "private.pem").write_bytes(sentinel)
        (folder / "secrets").mkdir()
        (folder / "secrets" / "innocent.txt").write_bytes(sentinel)
        (folder / "samba").mkdir(exist_ok=True)
        (folder / "samba" / "accounts.json").write_bytes(sentinel)
        (folder / "samba" / "smbpasswd").write_bytes(sentinel)
        (folder / "samba" / "settings.json").write_bytes(b"safe")
        backup = folder / ".update-backup-open.x"
        backup.mkdir()
        for name in ("core-config.tar.gz", "application.tar.gz", "storage.tar.gz", "postgres.sql", "redis.rdb"):
            (backup / name).write_bytes(sentinel)
        (backup / "backup.tar.enc").write_bytes(b"encrypted")
        (folder / "local-worker-enrollment.json").write_bytes(sentinel)
        (folder / "application-module-tokens.json").write_bytes(sentinel)
        (folder / "application-modules").mkdir()
        for name in ("request.json", "request.tmp", ".request.json.1.tmp"):
            (folder / "application-modules" / name).write_bytes(sentinel)
        (folder / "application-modules" / "state.json").write_bytes(b"safe")
    for folder in (config, config_alias):
        (folder / "runtime-material.bin").write_bytes(sentinel)
    auth = ("admin", "Admin-pass-9")
    for scope, prefix in (("opt", ""), ("opt", "config/"), ("config", "")):
        listed = client.get("/api/files", params={"scope": scope, "path": prefix.rstrip("/")}, auth=auth)
        assert listed.status_code == 200 and not listed.json()["writable"]
        names = {row["name"] for row in listed.json()["entries"]}
        assert not names.intersection((*secrets, "fake.crt", "private.pem", "secrets"))
        assert {"operational.json", "ordinary.txt", "samba"} <= names
        configured = () if scope == "opt" and not prefix else ("runtime-material.bin",)
        assert not names.intersection(configured)
        for name in (*secrets, *configured, "fake.crt", "private.pem", "secrets/innocent.txt",
                     "samba/accounts.json", "samba/smbpasswd", "application-module-tokens.json",
                     "application-modules/request.json", "application-modules/request.tmp",
                     "application-modules/.request.json.1.tmp", "local-worker-enrollment.json",
                     *(f".update-backup-open.x/{part}" for part in (
                         "core-config.tar.gz", "application.tar.gz", "storage.tar.gz", "postgres.sql", "redis.rdb"))):
            denied = client.get("/api/files/download", params={"scope": scope, "path": prefix + name}, auth=auth)
            assert denied.status_code == 403, (scope, name, denied.status_code)
            assert sentinel not in denied.content
        for name in ("ordinary.txt", "operational.json", "samba/settings.json", ".update-backup-open.x/backup.tar.enc"):
            assert client.get("/api/files/download", params={"scope": scope, "path": prefix + name}, auth=auth).status_code == 200
        assert client.get("/api/files", params={"scope": scope, "path": prefix + "secrets"}, auth=auth).status_code == 403
        samba = client.get("/api/files", params={"scope": scope, "path": prefix + "samba"}, auth=auth)
        samba_names = {row["name"] for row in samba.json()["entries"]}
        assert "settings.json" in samba_names and not {"accounts.json", "smbpasswd"} & samba_names
        modules = client.get("/api/files", params={"scope": scope, "path": prefix + "application-modules"}, auth=auth)
        assert {row["name"] for row in modules.json()["entries"]} == {"state.json"}
        # Book preview is also guarded by the same root before opening any bytes.
        private_book = config / "something.key.pdf"
        private_book.write_bytes(sentinel)
        assert client.get("/api/files/book", params={"scope": scope, "path": prefix + "something.key.pdf"}, auth=auth).status_code == 403
    # The shared media root has its existing access rules, not the appliance
    # credential filename policy. Arbitrary ordinary uploads must still work.
    shared = share / "inbox" / "public.token"
    shared.write_bytes(b"shared test material")
    assert client.get("/api/files/download", params={"path": "inbox/public.token"}, auth=auth).content == b"shared test material"
    lines = audit_file.read_text()
    assert sentinel.decode() not in lines
    assert any(row["action"] == "files.download" and row["outcome"] == "denied"
               for row in map(json.loads, lines.splitlines()))
