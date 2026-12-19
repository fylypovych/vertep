"""CORE route -> stock Worker transport -> platform adapters -> durable receipts."""

from datetime import datetime, timedelta, timezone
import time
from urllib.parse import urlsplit

import httpx
from fastapi.testclient import TestClient

from core import node_registry, photo_post_meta, photo_post_policy, photo_post_runtime
from core.api import photo_post_media, photo_post_tasks, photo_posts
from core.app import app
from core.models import Channel
from core.module import navigation
from core.version import WORKER_API
from publishers.photo_delivery import execute_claimed_photo
from publishers.transport import FakeTransport
from tests.media_harness import enroll_fixture_node, node_worker_headers
from tests.test_photo_post_import import archive, document, jpeg  # noqa: F401
from worker import photo_posts as worker_photo

CLAIM = "/api/tasks/claim/photo-post"
RESULT = "/api/tasks/result/photo-post"
API = "/api/publisher/photo-posts"


def test_photo_posts_through_stock_worker_with_exact_rights_and_durable_receipts(monkeypatch, tmp_path, jpeg):
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("NODE_REGISTRY_BACKEND", "file")
    monkeypatch.setenv("NODE_MTLS_REQUIRED", "false")  # TLS transport covered by the existing proxy/fence contract.
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("PUBLISHER_MOCK", "false")
    monkeypatch.setenv("PHOTO_POST_MEDIA_ORIGIN", "https://photos.vertep.test")
    monkeypatch.setenv("PHOTO_POST_MEDIA_SIGNING_KEY", bytes(range(32)).hex())
    monkeypatch.setenv("PHOTO_POST_META_APP_ID", "789")
    monkeypatch.setenv("PHOTO_POST_META_APP_ACCESS_TOKEN", "test-app-token")
    monkeypatch.setenv("NODE_API_TOKEN", "legacy-shared-fixture")
    monkeypatch.setenv("PHOTO_POST_DELIVERY_ENABLED", "true")
    (tmp_path / "installation.json").write_text('{"completed_at":"2026-01-01"}')
    (tmp_path / "users.json").write_text("{}")
    monkeypatch.setattr(navigation, "module_ready", lambda _: True)
    monkeypatch.setattr(photo_post_runtime, "module_ready", lambda _: True)
    monkeypatch.setattr(photo_post_tasks, "module_ready", lambda _: True)
    monkeypatch.setattr(photo_post_runtime, "binding", lambda *args: {"module_name": "publisher"})
    monkeypatch.setattr(photo_posts.store, "root", tmp_path)
    monkeypatch.setattr(photo_post_policy.brand_store, "module_active", lambda: False)
    monkeypatch.setattr(photo_post_policy.brand_store, "get_brand", lambda brand: {
        "id": brand, "enabled": True, "publication_policy": "approval_required",
    })
    channels = [Channel(brand_id="alpha", channel_id="fb-main", channel_type="facebook", target="123"),
                Channel(brand_id="alpha", channel_id="ig-main", channel_type="instagram", target="456")]
    monkeypatch.setattr(photo_post_policy.brand_store, "list_channels", lambda brand: channels if brand == "alpha" else [])
    tokens = {"channel:fb-main:facebook_access_token": "fixture-fb", "channel:ig-main:instagram_access_token": "fixture-ig"}
    monkeypatch.setattr(photo_post_policy, "ensure_secret_store", lambda: dict(tokens))
    clock = [datetime.now(timezone.utc)]
    real_datetime = datetime

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime.fromtimestamp(clock[0].timestamp(), tz=tz)

    monkeypatch.setattr(photo_post_tasks, "datetime", FrozenDateTime)
    monkeypatch.setattr(photo_post_runtime, "datetime", FrozenDateTime)
    monkeypatch.setattr(photo_posts, "datetime", FrozenDateTime)
    monkeypatch.setattr(photo_post_media, "_now", lambda: clock[0])
    grants = {"fixture-fb": "123", "fixture-ig": "456"}

    def debug_token(_url, *, params, **kwargs):
        token = params["input_token"]
        target = grants.get(token)
        facebook = token == "fixture-fb"
        scope = "pages_manage_posts" if facebook else "instagram_content_publish"
        return {"data": {"is_valid": target is not None, "expires_at": int(time.time()) + 600,
                         "app_id": "789", "type": "PAGE", "profile_id": "123",
                         "scopes": [scope, "pages_read_engagement", "instagram_basic"],
                         "granular_scopes": [{"scope": scope, "target_ids": [target]}]}}

    monkeypatch.setattr(photo_post_meta, "_graph_get", debug_token)
    owner, other = "photo-worker", "other-worker"
    for node in (owner, other):
        enroll_fixture_node(node)
        node_registry.set_node_capabilities(node, ["publishing"])

    admin = TestClient(app)
    clients = {node: TestClient(app, headers=node_worker_headers(node)) for node in (owner, other)}

    def heartbeat(node=owner, supports=True):
        # CORE stamps its own last_seen; override the stored test time after that real endpoint.
        reply = clients[node].post("/api/workers/heartbeat", json={"node_name": node,
            "photo_post_delivery_v1": supports, "worker_api": WORKER_API, "status": "READY",
            "supported_tasks": ["publish"], "capabilities": ["publishing"],
            "detected_capabilities": ["publishing"],
            "self_test": {"status": "PASSED", "checked_at": clock[0].isoformat(),
                          "module_results": {"publisher": {"status": "PASSED"}}}})
        assert reply.status_code == 200, reply.text
        row = photo_posts.store.workers[node]
        row["last_seen"] = clock[0].isoformat()
        photo_posts.store.save_worker(row)

    heartbeat(supports=False)
    assert admin.get(API, params={"brand_id": "alpha"}).json()["scheduling_available"] is False
    assert admin.post(CLAIM, json={"node_name": owner}, headers={"x-vertep-token": "legacy-shared-fixture"}).status_code == 401
    heartbeat()
    assert admin.get(API, params={"brand_id": "alpha"}).json()["scheduling_available"] is True
    drafts = [(f"{index}.jpg", f"Caption {index}") for index in range(100)]
    imported = admin.post(API + "/import/commit", data={"brand_id": "alpha"}, files={
        "document": ("posts.docx", document(drafts)),
        "images": ("photos.zip", archive([(name, jpeg) for name, _ in drafts])),
    })
    assert imported.status_code == 200, imported.text
    ids = imported.json()["draft_ids"]
    assert len(ids) == 100
    assert admin.post(API + "/approve", json={"brand_id": "alpha", "ids": ids}).status_code == 200
    scheduled = clock[0] + timedelta(seconds=2)
    schedule = {"brand_id": "alpha", "ids": ids, "channel_ids": ["fb-main", "ig-main"],
                "scheduled_at": scheduled.isoformat()}
    grants["fixture-ig"] = "999"
    assert admin.post(API + "/schedule", json=schedule).json()["detail"] == "channel_permissions_not_verified"
    grants["fixture-ig"] = "456"
    assert admin.post(API + "/schedule", json=schedule).status_code == 200
    assert worker_photo.claim_photo_batch(clients[owner], "http://testserver", owner) is None
    clock[0] = scheduled + timedelta(seconds=1)
    heartbeat()
    # Revocation after scheduling is checked before any claim or credential handoff.
    grants.pop("fixture-ig")
    assert worker_photo.claim_photo_batch(clients[owner], "http://testserver", owner) is None
    grants["fixture-ig"] = "456"
    attempts = []
    unknown_caption = None

    def send(platform, target, caption, **kwargs):
        attempts.append((platform, target, caption))
        if platform == "instagram":
            assert admin.get(kwargs["image_url"], headers={"Host": "photos.vertep.test"}).content == jpeg
            transport = FakeTransport([httpx.Response(200, json={"id": "102"}),
                httpx.Response(200, json={"status_code": "FINISHED"}),
                httpx.Response(503) if caption == unknown_caption else
                httpx.Response(400, json={"error": {"code": 190}})])
        else:
            assert kwargs["jpeg"] == jpeg
            transport = FakeTransport([httpx.Response(200, json={"id": "123_456"}),
                httpx.Response(200, json={"permalink_url": "https://www.facebook.com/123_456"})])
        return execute_claimed_photo(platform, target, caption, transport=transport, **kwargs)

    monkeypatch.setattr(worker_photo, "execute_claimed_photo", send)
    batch = worker_photo.claim_photo_batch(clients[owner], "http://testserver", owner)
    assert batch is not None and batch.jpeg == jpeg
    # Even if the latest heartbeat no longer reports BUSY, the durable lease
    # prevents double scheduling and premature completion of a drain.
    heartbeat()
    assert worker_photo.claim_photo_batch(clients[owner], "http://testserver", owner) is None
    assert clients[owner].post("/api/tasks/claim", json={"node_name": owner, "vram_mb": 0}).json()["worker_state"] == "BUSY"
    assert owner in admin.get("/api/system/update/readiness").json()["busy_workers"]
    fb = next(item for item in batch.deliveries if item.platform == "facebook")
    receipt = {"node_name": other, "brand_id": "alpha", "post_id": batch.post_id,
               "channel_id": fb.channel_id, "attempt": fb.attempt, "status": "published", "external_id": "123_456",
               "url": "https://www.facebook.com/123_456"}
    assert clients[other].post(RESULT, json=receipt).status_code == 409
    worker_photo.execute_photo_batch(clients[owner], "http://testserver", owner, batch)
    assert clients[owner].post(RESULT, json={**receipt, "node_name": owner}).status_code == 200
    first = next(row for row in photo_posts._posts().list("alpha") if row["id"] == batch.post_id)
    assert {item["id"]: item["status"] for item in first["channels"]} == {"fb-main": "published", "ig-main": "failed"}
    assert sorted(x[0] for x in attempts) == ["facebook", "instagram"]
    assert admin.post(API + f"/{batch.post_id}/retry", json={"brand_id": "alpha", "channel_id": "fb-main"}).status_code == 409
    assert admin.post(API + f"/{batch.post_id}/retry", json={"brand_id": "alpha", "channel_id": "ig-main"}).status_code == 200
    seen = {batch.post_id}
    retried = False
    unknown_post = None
    while len(seen) < 100 or not retried:
        heartbeat()
        delivery = worker_photo.claim_photo_batch(clients[owner], "http://testserver", owner)
        assert delivery is not None
        if delivery.post_id == batch.post_id:
            assert not retried and [d.platform for d in delivery.deliveries] == ["instagram"]
            assert delivery.jpeg is None
            retried = True
        else:
            assert delivery.post_id not in seen and len(delivery.deliveries) == 2
            seen.add(delivery.post_id)
            if unknown_post is None:
                unknown_caption, unknown_post = delivery.caption, delivery.post_id
        worker_photo.execute_photo_batch(clients[owner], "http://testserver", owner, delivery)
    heartbeat()
    assert worker_photo.claim_photo_batch(clients[owner], "http://testserver", owner) is None
    assert sum(platform == "facebook" for platform, *_ in attempts) == 100
    assert sum(platform == "instagram" for platform, *_ in attempts) == 101
    uncertain = next(row for row in photo_posts._posts().list("alpha") if row["id"] == unknown_post)
    assert {item["id"]: item["status"] for item in uncertain["channels"]} == {
        "fb-main": "published", "ig-main": "unknown",
    }
    assert admin.post(API + f"/{unknown_post}/retry", json={"brand_id": "alpha", "channel_id": "ig-main"}).status_code == 409
