import base64
import hashlib
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from core import shared_storage
from core.module import character_files as files


@pytest.fixture
def gateway_api(monkeypatch, tmp_path):
    from fastapi import FastAPI
    app = FastAPI()
    app.include_router(files.router)
    root = tmp_path / "share"
    root.mkdir()
    monkeypatch.setattr(shared_storage, "SHARE_ROOT", root)
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path / "config"))
    monkeypatch.setattr(files.gateway, "_registry", lambda: None)
    caller = SimpleNamespace(module_id="characters", manifest=SimpleNamespace(permissions=["characters.files"]))
    monkeypatch.setattr(files.gateway, "_caller_module", lambda *_: caller)
    monkeypatch.setattr(files.gateway, "call_module", lambda *a, **k: (200, {"id": a[2].split("/")[-1], "owner_brand_id": "brand-a"}))
    return TestClient(app), root, caller


def test_scoped_reference_and_knowledge_transport(gateway_api):
    api, root, caller = gateway_api
    data = b"example document"
    digest = hashlib.sha256(data).hexdigest()
    body = {"data_base64": base64.b64encode(data).decode(), "sha256": digest}
    filename = digest[:16] + ".png"
    ref = f"/api/modules/self/character-files/hero/references/{filename}"
    saved = api.post(ref, json=body)
    assert saved.status_code == 200, saved.text
    assert (root / "library/brand-a/hero/references" / filename).read_bytes() == data
    assert api.get(ref).json()["sha256"] == digest
    book = "/api/modules/self/character-files/hero/knowledge/src-123_v1.pdf"
    assert api.post(book, json=body).status_code == 200
    assert (root / "knowledge/hero/src-123_v1.pdf").read_bytes() == data
    assert api.delete(ref).status_code == 200
    assert api.get(ref).status_code == 404
    caller.module_id = "publisher"
    assert api.get(book).status_code == 403
    caller.module_id = "characters"
    caller.manifest.permissions = []
    assert api.get(book).status_code == 403


def test_checksum_mismatch_and_unavailable_owner(gateway_api, monkeypatch):
    api, root, caller = gateway_api
    path = "/api/modules/self/character-files/hero/knowledge/src-123_v1.pdf"
    assert api.post(path,json={"data_base64":"YWJj","sha256":"0"*64}).status_code == 422
    monkeypatch.setattr(files.gateway,"call_module",lambda *_: (200, {"id":"hero","owner_brand_id":"../bad"}))
    assert api.get(path).status_code == 409
    assert not list(root.iterdir())


def test_module_upload_is_idempotent_but_cannot_overwrite(gateway_api):
    api, root, _ = gateway_api
    path = "/api/modules/self/character-files/hero/knowledge/src-123_v1.txt"
    def body(data):
        return {"sha256": hashlib.sha256(data).hexdigest(),
                "data_base64": base64.b64encode(data).decode()}
    assert api.post(path, json=body(b"abc")).status_code == 200
    assert api.post(path, json=body(b"abc")).status_code == 200
    assert api.post(path, json=body(b"def")).status_code == 409
    assert (root / "knowledge/hero/src-123_v1.txt").read_bytes() == b"abc"
