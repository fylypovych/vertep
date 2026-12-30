"""#673 Q6: a brand picture is cleaned by CORE and kept in the Brands module."""
import base64
from io import BytesIO

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from core import brand_store
from core.api import resources


@pytest.fixture
def api(monkeypatch):
    brand = {"id": "acme", "name": "Acme", "metadata": {"watermark": "/w.png"}}
    monkeypatch.setattr(brand_store, "get_brand", lambda brand_id: dict(brand) if brand_id == "acme" else None)
    monkeypatch.setattr(brand_store, "update_brand", lambda _id, body: brand.update(body) or dict(brand))
    app = FastAPI()
    app.include_router(resources.router)
    for route in app.routes:
        for dependency in getattr(route, "dependencies", []):
            app.dependency_overrides[dependency.dependency] = lambda: None
    return TestClient(app)


def _picture(size=(600, 300)) -> bytes:
    output = BytesIO()
    Image.new("RGB", size, "red").save(output, "JPEG")
    return output.getvalue()


def test_logo_is_reduced_kept_beside_other_metadata_and_removed(api):
    answer = api.put("/api/brands/acme/logo", content=_picture(), headers={"content-type": "image/jpeg"})
    assert answer.status_code == 200, answer.text
    metadata = answer.json()["metadata"]
    kind, encoded = metadata["logo"].split(",", 1)
    assert kind == "data:image/png;base64" and metadata["watermark"] == "/w.png"
    assert max(Image.open(BytesIO(base64.b64decode(encoded))).size) == 160
    assert api.delete("/api/brands/acme/logo").json()["metadata"] == {"watermark": "/w.png"}


@pytest.mark.parametrize("content,kind,status", [
    (b"<svg/>", "image/svg+xml", 415), (b"not a picture", "image/png", 422), (b"0" * (2 * 1024 * 1024 + 1), "image/png", 413)])
def test_unsafe_logo_is_refused(api, content, kind, status):
    assert api.put("/api/brands/acme/logo", content=content, headers={"content-type": kind}).status_code == status


def test_logo_of_an_unknown_brand_is_not_found(api):
    assert api.put("/api/brands/ghost/logo", content=_picture(), headers={"content-type": "image/jpeg"}).status_code == 404
