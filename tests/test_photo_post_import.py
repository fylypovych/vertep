from io import BytesIO
from xml.sax.saxutils import escape
from zipfile import ZipFile

import pytest
from PIL import Image

from modules.publisher.photo_post_import import PhotoImportError, parse_photo_import


def archive(items):
    output = BytesIO()
    with ZipFile(output, "w") as stream:
        for name, value in items:
            stream.writestr(name, value)
    return output.getvalue()


def document(rows):
    xml = ['<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">']
    xml.append("<w:body><w:tbl>")
    for fields in [("Файл", "Текст"), *rows]:
        xml.append("<w:tr>")
        for field in fields:
            xml.append(f"<w:tc><w:p><w:r><w:t>{escape(field)}</w:t></w:r></w:p></w:tc>")
        xml.append("</w:tr>")
    xml.append("</w:tbl></w:body></w:document>")
    return archive([("word/document.xml", "".join(xml))])


@pytest.fixture
def jpeg():
    output = BytesIO()
    Image.new("RGB", (4, 4), "red").save(output, "JPEG")
    return output.getvalue()


def test_hundred_rows_and_already_imported(jpeg):
    rows = [(f"{index}.jpg", f"Caption {index}") for index in range(100)]
    manifest = document(rows)
    photos = archive([(f"folder/{filename}", jpeg) for filename, _ in rows])
    result = parse_photo_import(manifest, photos, set())
    assert len(result) == 100
    assert all(row.status == "ready" and row.photo == jpeg for row in result)
    second = parse_photo_import(manifest, photos, {row.key for row in result})
    assert all(row.status == "duplicate" and row.photo is None for row in second)


def test_missing_ambiguous_corrupt_and_duplicate(jpeg):
    doc = document([("two.jpg", "A"), ("missing.jpg", "B"), ("bad.jpg", "C"),
                    ("present.jpg", "D"), ("Present.JPG", "D")])
    zip_bytes = archive([("a/two.jpg", jpeg), ("b/Two.jpg", jpeg),
                         ("bad.jpg", b"not a jpeg"), ("present.jpg", jpeg)])
    out = parse_photo_import(doc, zip_bytes, set())
    assert [row.error for row in out] == ["ambiguous_photo", "photo_not_found", "unsupported_image", None, None]
    assert [row.status for row in out] == ["error", "error", "error", "ready", "duplicate"]


def test_rejects_archive_traversal(jpeg):
    with pytest.raises(PhotoImportError, match="invalid_archive_path"):
        parse_photo_import(document([("test.jpg", "A")]), archive([("../test.jpg", jpeg)]), set())

def test_store_is_brand_isolated_and_persists(tmp_path, jpeg):
    from modules.publisher.photo_post_store import PhotoPostStore

    path = tmp_path / "drafts.sqlite3"
    database = PhotoPostStore(path)
    assert database.known("alpha") == set()
    assert not path.exists()
    doc = document([("post.jpg", "text")])
    photos = archive([("post.jpg", jpeg)])
    rows = parse_photo_import(doc, photos, set())
    key = rows[0].key
    assert database.save("alpha", rows) == {key}
    assert database.save("alpha", rows) == set()
    assert database.save("beta", rows) == {key}
    reopened = PhotoPostStore(path)
    assert reopened.photo("alpha", key) == jpeg
    assert reopened.photo("gamma", key) is None
    assert reopened.list("alpha")[0]["state"] == "draft"
    assert reopened.list("alpha")[0]["scheduled_at"] is None
    assert reopened.list("alpha")[0]["channels"] == []

def test_queue_survives_restart_and_retries_only_confirmed_failed(tmp_path, jpeg):
    from datetime import datetime, timedelta, timezone
    from core.photo_post_queue import Destination, PhotoSchedule, PhotoScheduleError

    path = tmp_path / "drafts.sqlite3"
    rows = parse_photo_import(document([("post.jpg", "text")]), archive([("post.jpg", jpeg)]), set())
    key = rows[0].key
    queue = PhotoSchedule(path)
    queue.save("brand", rows)
    now = datetime.now(timezone.utc)
    when = now + timedelta(hours=1)
    channels = [Destination("fb", "facebook", "page"), Destination("ig", "instagram", "user")]
    with pytest.raises(PhotoScheduleError, match="approval_required"):
        queue.schedule("brand", [key], channels, when, now)
    queue.approve("brand", [key], "editor", now)
    queue.schedule("brand", [key], channels, when, now)
    reopened = PhotoSchedule(path)
    assert reopened.claim(now) == []
    fb, ig = reopened.claim(when)
    assert (fb.channel_id, ig.channel_id) == ("fb", "ig")
    assert fb.photo == ig.photo == jpeg
    assert fb.caption == ig.caption == "text"
    assert reopened.claim(when) == []
    assert reopened.instagram_delivery_photo("brand", key, "ig", ig.attempt, when) == jpeg
    assert reopened.instagram_delivery_photo("brand", key, "fb", fb.attempt, when) is None
    assert reopened.instagram_delivery_photo("other-brand", key, "ig", ig.attempt, when) is None
    assert reopened.instagram_delivery_photo("brand", key, "ig", ig.attempt, when + timedelta(seconds=900)) is None
    assert reopened.finish(fb, "published", external_id="123")
    assert reopened.finish(ig, "failed", error="graph_rejected")
    assert reopened.instagram_delivery_photo("brand", key, "ig", ig.attempt, when) is None
    with pytest.raises(PhotoScheduleError, match="not_confirmed_failed"):
        reopened.retry_failed("brand", key, fb.channel_id)
    reopened.retry_failed("brand", key, ig.channel_id)
    (retried,) = reopened.claim(when)
    assert retried.channel_id == ig.channel_id and retried.attempt != ig.attempt
    assert not reopened.finish(ig, "published", external_id="stale")
    assert reopened.claim(when + timedelta(hours=1)) == []
    with pytest.raises(PhotoScheduleError, match="not_confirmed_failed"):
        reopened.retry_failed("brand", key, retried.channel_id)
    assert reopened.list("brand")[0]["channels"][1]["status"] == "unknown"


def test_queue_batch_is_atomic_and_respects_cancellation_and_timezones(tmp_path, jpeg):
    from datetime import datetime, timedelta, timezone
    from core.photo_post_queue import Destination, PhotoSchedule, PhotoScheduleError

    queue = PhotoSchedule(tmp_path / "drafts.sqlite3")
    rows = parse_photo_import(document([("post.jpg", "text")]), archive([("post.jpg", jpeg)]), set())
    key = rows[0].key
    queue.save("brand", rows)
    now = datetime.now(timezone.utc)
    when = now + timedelta(hours=1)
    target = [Destination("fb", "facebook", "page")]
    queue.approve("brand", [key], "editor", now)
    with pytest.raises(PhotoScheduleError, match="timezone_required"):
        queue.schedule("brand", [key], target, when.replace(tzinfo=None), now)
    with pytest.raises(PhotoScheduleError, match="draft_not_found"):
        queue.schedule("brand", [key, "not-draft"], target, when, now)
    assert queue.claim(when) == []
    queue.schedule("brand", [key], target, when, now)
    later = (when + timedelta(hours=1)).astimezone(timezone(timedelta(hours=2)))
    queue.schedule("brand", [key], target, later, now)
    assert queue.list("brand")[0]["scheduled_at"] == later.isoformat()
    assert queue.claim(when) == []
    queue.cancel("brand", key)
    assert queue.claim(later) == []
    assert queue.list("brand")[0]["state"] == "cancelled"

def test_import_endpoints_no_publication_and_brand_isolation(tmp_path, jpeg, monkeypatch):
    from types import SimpleNamespace
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    from core.api import photo_posts
    from core.module import navigation

    monkeypatch.setattr(photo_posts, "store", SimpleNamespace(root=tmp_path))
    monkeypatch.setattr(photo_posts.brand_store, "get_brand", lambda brand: {"id": brand, "enabled": True})
    monkeypatch.setattr(navigation, "module_ready", lambda module: True)
    app = FastAPI()

    @app.middleware("http")
    async def give_brand_scope(request: Request, call_next):
        request.state.vertep_identity = ("editor", "moderator")
        request.state.vertep_brands = {"alpha"}
        return await call_next(request)

    app.include_router(photo_posts.router)
    base = "/api/publisher/photo-posts"
    client = TestClient(app)
    manifest_rows = [(f"{i}.jpg", f"Caption {i}") for i in range(100)]
    manifest = document(manifest_rows)
    photos = archive([(f"folder/{filename}", jpeg) for filename, _ in manifest_rows])
    files = {"document": ("posts.docx", manifest), "images": ("photos.zip", photos)}

    preview = client.post(base + "/import/preview", data={"brand_id": "alpha"}, files=files)
    assert preview.status_code == 200, preview.text
    assert preview.json()["ready_count"] == 100
    assert preview.json()["committed"] is False
    assert preview.json()["draft_ids"] == []
    assert preview.json()["rows"][0]["thumbnail_base64"]
    assert client.get(base, params={"brand_id": "alpha"}).json() == {"items": [], "scheduling_available": False}

    saved = client.post(base + "/import/commit", data={"brand_id": "alpha"}, files=files)
    assert saved.status_code == 200, saved.text
    assert saved.json()["committed"] is True
    assert len(saved.json()["draft_ids"]) == 100
    second = client.post(base + "/import/commit", data={"brand_id": "alpha"}, files=files)
    assert second.status_code == 200, second.text
    assert second.json()["committed"] is True
    assert second.json()["duplicate_count"] == 100
    assert second.json()["draft_ids"] == []
    assert len(client.get(base, params={"brand_id": "alpha"}).json()["items"]) == 100

    draft_id = saved.json()["draft_ids"][0]
    assert client.get(base + f"/{draft_id}/photo", params={"brand_id": "alpha"}).content == jpeg
    assert client.get(base + f"/{draft_id}/photo", params={"brand_id": "beta"}).status_code == 403
    assert client.post(base + "/import/commit", data={"brand_id": "beta"}, files=files).status_code == 403

    folder = [("document", ("posts.docx", manifest))] + [
        ("image_files", (filename, jpeg)) for filename, _ in manifest_rows
    ]
    assert client.post(base + "/import/preview", data={"brand_id": "alpha"}, files=folder).json()["duplicate_count"] == 100
    assert all(item["state"] == "draft" and item["scheduled_at"] is None and not item["channels"]
               for item in client.get(base, params={"brand_id": "alpha"}).json()["items"])

def test_brand_policy_resolves_only_exact_channel_and_fails_closed(monkeypatch):
    from core import photo_post_policy as policy
    from core.models import Channel
    from core.photo_post_queue import PhotoScheduleError

    facebook = Channel(channel_id="fb", brand_id="brand", channel_type="facebook", target="123")
    instagram = Channel(channel_id="ig", brand_id="brand", channel_type="instagram", target="456")
    monkeypatch.setattr(policy.brand_store, "get_brand", lambda brand: {
        "id": brand, "enabled": True, "publication_policy": "automatic",
    })
    monkeypatch.setattr(policy.brand_store, "list_channels", lambda brand: [facebook, instagram])
    monkeypatch.setattr(policy.brand_store, "module_active", lambda: True)
    monkeypatch.setattr(policy, "call_module", lambda module, method, route: (200, {"policy": "approval_required"}))
    monkeypatch.setattr(policy, "ensure_secret_store", lambda: {
        "channel:fb:facebook_access_token": "fake-fb",
        "channel:ig:instagram_access_token": "fake-ig",
    })
    with pytest.raises(PhotoScheduleError, match="instagram_photo_host_unavailable"):
        policy.destination_plan("brand", ["fb", "ig"], instagram_media_ready=False)
    targets, approval = policy.destination_plan("brand", ["fb", "ig"], instagram_media_ready=True)
    assert [(item.channel_id, item.target) for item in targets] == [("fb", "123"), ("ig", "456")]
    assert approval is True
    with pytest.raises(PhotoScheduleError, match="unsupported_or_missing_channel"):
        policy.destination_plan("brand", ["different"], instagram_media_ready=True)
    monkeypatch.setattr(policy, "call_module", lambda *args: None)
    with pytest.raises(PhotoScheduleError, match="publication_policy_unavailable"):
        policy.destination_plan("brand", ["fb"], instagram_media_ready=False)

def test_schedule_routes_gate_delivery_and_use_real_brand_auth(tmp_path, jpeg, monkeypatch):
    from base64 import b64encode
    from dataclasses import replace
    from datetime import datetime, timedelta, timezone
    import json
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from core import photo_post_policy, security
    from core.api import auth, photo_posts
    from core.models import Channel
    from core.module import navigation
    from core.photo_post_queue import Destination

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    (tmp_path / "installation.json").write_text(json.dumps({"completed_at": "2026-01-01"}))
    (tmp_path / "users.json").write_text("{}")
    monkeypatch.setenv("ADMIN_PASSWORD", "photo-control-password")
    monkeypatch.setattr(auth, "_authenticate_user",
                        lambda user, password: "moderator" if (user, password) == ("editor", "password-test") else None)
    monkeypatch.setattr(security, "user_brands", lambda actor, role: {"alpha"})
    monkeypatch.setattr(photo_posts, "store", SimpleNamespace(root=tmp_path))
    monkeypatch.setattr(photo_posts.brand_store, "get_brand", lambda brand: {
        "id": brand, "enabled": True, "publication_policy": "approval_required",
    })
    monkeypatch.setattr(navigation, "module_ready", lambda module: True)

    fb = Destination("fb", "facebook", "123")
    ig = Destination("ig", "instagram", "456")
    configured = [
        Channel(channel_id=item.channel_id, channel_type=item.platform, brand_id="alpha", target=item.target)
        for item in (fb, ig)
    ]
    monkeypatch.setattr(photo_post_policy.brand_store, "list_channels", lambda brand: configured)
    monkeypatch.setattr(photo_post_policy.brand_store, "module_active", lambda: False)
    monkeypatch.setattr(photo_post_policy, "ensure_secret_store", lambda: {
        "channel:fb:facebook_access_token": "fake-fb",
        "channel:ig:instagram_access_token": "fake-ig",
    })
    app = FastAPI()
    app.add_middleware(auth.AdminAuthMiddleware)
    app.include_router(photo_posts.router)
    basic = b64encode(b"editor:password-test").decode("ascii")
    client = TestClient(app, headers={"Authorization": f"Basic {basic}"})
    base = "/api/publisher/photo-posts"
    queue = photo_posts._posts()
    rows = parse_photo_import(document([("one.jpg", "text"), ("two.jpg", "more")]),
                             archive([("one.jpg", jpeg), ("two.jpg", jpeg)]), set())
    ids = sorted(queue.save("alpha", rows))
    foreign_id = rows[0].key
    queue.save("beta", rows)
    when = (datetime.now(timezone.utc) + timedelta(hours=2)).astimezone(timezone(timedelta(hours=2)))
    body = {"brand_id": "alpha", "ids": ids, "scheduled_at": when.isoformat(), "channel_ids": ["fb", "ig"]}
    # #673 Q34/Q42: a post typed in the panel, and another photo before anybody approves it.
    other = BytesIO()
    Image.new("RGB", (8, 8), "blue").save(other, "JPEG")
    other = other.getvalue()
    def send(path, photo, **data):
        return client.post(base + path, data={"brand_id": "alpha", **data}, files={"photo": ("dir/new.jpg", photo)})
    created = send("", jpeg, text=" typed ")
    assert created.status_code == 200, created.text
    typed = created.json()["id"]
    assert send("", jpeg, text="typed").json()["id"] == typed  # a repeated request adds nothing
    assert len(queue.list("alpha")) == 3
    assert send("", jpeg, text="  ").status_code == 422
    assert send("", b"not a photo", text="x").status_code == 422
    assert client.post(base, data={"brand_id": "beta", "text": "x"}, files={"photo": ("a.jpg", jpeg)}).status_code == 403
    assert send(f"/{typed}/photo", b"not a photo").status_code == 422
    seen, typed = typed, send(f"/{typed}/photo", other).json()["id"]
    stale = client.post(base + "/approve", json={"brand_id": "alpha", "ids": [seen]})
    assert typed != seen and stale.status_code == 404  # approved while looking at the previous photo
    assert queue.photo("alpha", typed) == other
    assert send("", jpeg, text="typed").json()["id"] != typed  # never the draft that now shows another photo
    queue.approve("alpha", [typed], "editor", datetime.now(timezone.utc))
    assert send(f"/{typed}/photo", jpeg).json()["detail"] == "photo_already_approved_or_planned"
    assert queue.photo("alpha", typed) == other
    assert send(f"/{'0' * 64}/photo", jpeg).status_code == 404
    with queue._connect() as db:
        db.execute("DELETE FROM photo_drafts WHERE brand_id='alpha' AND id NOT IN (?, ?)", ids)

    no_auth = TestClient(app, headers={"Authorization": ""})
    assert no_auth.post(base + "/approve", json={"brand_id": "alpha", "ids": ids}).status_code == 401
    assert client.post(base + "/approve", json={"brand_id": "beta", "ids": [foreign_id]}).status_code == 403
    assert client.post(base + f"/{foreign_id}/cancel", json={"brand_id": "beta"}).status_code == 403
    assert client.post(base + f"/{foreign_id}/retry", json={"brand_id": "beta", "channel_id": "ig"}).status_code == 403
    assert client.get(base, params={"brand_id": "alpha"}).json()["scheduling_available"] is False
    assert client.post(base + "/schedule", json=body).status_code == 503
    assert client.post(base + f"/{ids[0]}/retry", json={"brand_id": "alpha", "channel_id": "ig"}).status_code == 503
    assert all(row["state"] == "draft" for row in queue.list("alpha"))

    monkeypatch.setattr(photo_posts, "_delivery_readiness", lambda: photo_posts.DeliveryReadiness(frozenset({fb}), True))
    assert client.post(base + "/schedule", json=body).json()["detail"] == "channel_permissions_not_verified"
    monkeypatch.setattr(photo_posts, "_delivery_readiness", lambda: photo_posts.DeliveryReadiness(frozenset({fb, ig}), True))
    assert client.post(base + "/schedule", json={**body, "channel_ids": ["other"]}).json()["detail"] == "unsupported_or_missing_channel"
    assert client.post(base + "/schedule", json={**body, "scheduled_at": 123}).status_code == 422
    assert client.post(base + "/schedule", json={
        **body, "scheduled_at": when.replace(tzinfo=None).isoformat(),
    }).status_code == 422
    assert client.post(base + "/schedule", json=body).json()["detail"] == "approval_required"
    assert client.post(base + "/approve", json={"brand_id": "alpha", "ids": ids}).status_code == 200
    assert all(row["state"] == "approved" for row in queue.list("alpha"))
    response = client.post(base + "/schedule", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["scheduled_at"] == when.isoformat()
    single_reschedule = {**body, "ids": ids[1:], "scheduled_at": (when + timedelta(hours=1)).isoformat()}
    assert client.post(base + "/schedule", json=single_reschedule).status_code == 200
    assert client.post(base + f"/{ids[1]}/cancel", json={"brand_id": "alpha"}).status_code == 200

    fb_delivery, ig_delivery = queue.claim(when)
    assert queue.finish(fb_delivery, "published", external_id="fake-remote-1")
    assert queue.finish(ig_delivery, "failed", error="graph_rejected")
    assert client.post(base + f"/{ids[0]}/retry", json={"brand_id": "alpha", "channel_id": "fb"}).json()["detail"] == "not_confirmed_failed"

    changed = replace(ig, target="789")
    configured[1].target = changed.target
    monkeypatch.setattr(photo_posts, "_delivery_readiness", lambda: photo_posts.DeliveryReadiness(frozenset({fb, changed}), True))
    assert client.post(base + f"/{ids[0]}/retry", json={
        "brand_id": "alpha", "channel_id": "ig",
    }).json()["detail"] == "publication_target_changed"
    configured[1].target = ig.target
    monkeypatch.setattr(photo_posts, "_delivery_readiness", lambda: photo_posts.DeliveryReadiness(frozenset({fb, ig}), True))
    assert client.post(base + f"/{ids[0]}/retry", json={"brand_id": "alpha", "channel_id": "ig"}).status_code == 200
    (retrial,) = queue.claim(when)
    assert retrial.channel_id == "ig"
    assert queue.finish(retrial, "unknown", error="network_timeout")
    assert client.post(base + f"/{ids[0]}/retry", json={
        "brand_id": "alpha", "channel_id": "ig",
    }).json()["detail"] == "not_confirmed_failed"
    assert queue.claim(when + timedelta(hours=5)) == []


def test_hundred_photo_posts_from_api_through_reopened_queue_and_meta_adapters(tmp_path, jpeg, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from threading import Barrier
    from types import SimpleNamespace

    import httpx
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    from core import photo_post_policy
    from core.api import photo_posts
    from core.models import Channel
    from core.module import navigation
    from core.photo_post_media import PhotoMediaScope, build_photo_media_url
    from core.photo_post_queue import Destination, PhotoSchedule
    from publishers.photo_delivery import execute_claimed_photo, send_claimed_photo_channels
    from publishers.transport import FakeTransport

    monkeypatch.setattr(photo_posts, "store", SimpleNamespace(root=tmp_path))
    monkeypatch.setattr(photo_posts.brand_store, "get_brand", lambda brand: {
        "id": brand, "enabled": True, "publication_policy": "approval_required",
    })
    monkeypatch.setattr(navigation, "module_ready", lambda module: True)
    targets = [Destination("fb", "facebook", "123"), Destination("ig", "instagram", "456")]
    monkeypatch.setattr(photo_post_policy.brand_store, "list_channels", lambda brand: [
        Channel(channel_id=dest.channel_id, channel_type=dest.platform, brand_id=brand, target=dest.target)
        for dest in targets
    ])
    monkeypatch.setattr(photo_post_policy.brand_store, "module_active", lambda: False)
    monkeypatch.setattr(photo_post_policy, "ensure_secret_store", lambda: {
        "channel:fb:facebook_access_token": "fixture-fb", "channel:ig:instagram_access_token": "fixture-ig",
    })
    # This fixture stands in for readiness verification; it deliberately does not enable stock runtime delivery.
    monkeypatch.setattr(photo_posts, "_delivery_readiness", lambda: photo_posts.DeliveryReadiness(frozenset(targets), True))

    app = FastAPI()

    @app.middleware("http")
    async def give_brand_scope(request: Request, call_next):
        request.state.vertep_identity = ("editor", "moderator")
        request.state.vertep_brands = {"alpha"}
        return await call_next(request)

    app.include_router(photo_posts.router)
    client = TestClient(app)
    base = "/api/publisher/photo-posts"
    drafts = [(f"{index}.jpg", f"Caption {index}") for index in range(100)]
    files = {"document": ("posts.docx", document(drafts)),
             "images": ("photos.zip", archive([(name, jpeg) for name, _ in drafts]))}
    imported = client.post(base + "/import/commit", data={"brand_id": "alpha"}, files=files)
    assert imported.status_code == 200, imported.text
    ids = imported.json()["draft_ids"]
    assert len(ids) == 100
    assert client.post(base + "/approve", json={"brand_id": "alpha", "ids": ids}).status_code == 200
    scheduled = datetime.now(timezone.utc) + timedelta(hours=1)
    assert client.post(base + "/schedule", json={"brand_id": "alpha", "ids": ids,
        "channel_ids": [str(i) for i in range(17)], "scheduled_at": scheduled.isoformat()}).status_code == 422
    response = client.post(base + "/schedule", json={"brand_id": "alpha", "ids": ids,
                           "channel_ids": ["fb", "ig"], "scheduled_at": scheduled.isoformat()})
    assert response.status_code == 200, response.text

    # Reopen the durable queue with no in-memory state, simulating downtime past the deadline.
    queue = PhotoSchedule(tmp_path / ".publisher-photo-posts.sqlite3")
    assert queue.claim(scheduled - timedelta(seconds=1)) == []
    resumed_at = scheduled + timedelta(hours=2)
    requests = []

    def ok(**body):
        return httpx.Response(200, json=body)

    def lost_ack():
        raise httpx.ReadTimeout("simulated acknowledgement loss")

    def send(delivery, together=None, ig_result=None):
        assert delivery.photo == jpeg
        if together is not None:
            together.wait(timeout=3)
        requests.append((delivery.post_id, delivery.platform, delivery.target, delivery.caption))
        if delivery.platform == "facebook":
            transport = FakeTransport([ok(id="101"), ok(permalink_url="https://example.test/fb")])
            receipt = execute_claimed_photo(delivery.platform, delivery.target, delivery.caption,
                task_token="fixture-fb", jpeg=delivery.photo, transport=transport)
            assert transport.requests[0][2]["data"]["access_token"] == "fixture-fb"
            return receipt
        transport = FakeTransport([ok(id="102"), ok(status_code="FINISHED"),
            ig_result if ig_result is not None else ok(id="103"), ok(permalink="https://example.test/ig")])
        now = int(resumed_at.timestamp())
        media_url = build_photo_media_url(origin="https://media.example.test", key=b"x" * 32,
            scope=PhotoMediaScope(delivery.brand_id, delivery.post_id, delivery.channel_id, delivery.attempt),
            now=now, lease_expires_at=now + 900)
        return execute_claimed_photo(delivery.platform, delivery.target, delivery.caption,
            task_token="fixture-ig", media_origin="https://media.example.test",
            image_url=media_url, transport=transport)

    def finish(delivery, result):
        assert queue.finish(delivery, result.status, external_id=result.external_id, url=result.url, error=result.error)

    rejected = httpx.Response(400, json={"error": {"code": 100, "message": "bad test target"}})
    for index in range(100):
        claim = queue.claim(resumed_at)
        assert len(claim) == 2 and claim[0].post_id == claim[1].post_id
        assert claim[0].caption == claim[1].caption
        if index == 0:
            failed_id = claim[0].post_id
        elif index == 1:
            unknown_id = claim[0].post_id
        together = Barrier(2)
        ig_result = rejected if index == 0 else lost_ack if index == 1 else None
        send_claimed_photo_channels(claim, lambda delivery: send(delivery, together, ig_result), finish)

    assert len(requests) == 200 and queue.claim(resumed_at) == []
    assert len({caption for _, _, _, caption in requests}) == 100
    assert client.post(base + f"/{unknown_id}/retry", json={"brand_id": "alpha", "channel_id": "ig"}).json()[
        "detail"] == "not_confirmed_failed"
    retry = client.post(base + f"/{failed_id}/retry", json={"brand_id": "alpha", "channel_id": "ig"})
    assert retry.status_code == 200, retry.text
    only_retry = queue.claim(resumed_at)
    assert [(delivery.post_id, delivery.platform) for delivery in only_retry] == [(failed_id, "instagram")]
    send_claimed_photo_channels(only_retry, send, finish)
    assert sum(platform == "facebook" for _, platform, _, _ in requests) == 100
    assert sum(platform == "instagram" for _, platform, _, _ in requests) == 101
    records = {row["id"]: row for row in client.get(base, params={"brand_id": "alpha"}).json()["items"]}
    assert {channel["status"] for channel in records[failed_id]["channels"]} == {"published"}
    assert {channel["status"] for channel in records[unknown_id]["channels"]} == {"published", "unknown"}
