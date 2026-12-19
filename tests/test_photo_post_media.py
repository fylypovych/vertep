"""The public-facing link contract is tested without opening a network route."""
from dataclasses import replace
from urllib.parse import urlsplit

import pytest

from core.photo_post_media import (
    MAX_PHOTO_MEDIA_TTL_SECONDS,
    PHOTO_MEDIA_PREFIX,
    PhotoMediaScope,
    build_photo_media_url,
    verify_photo_media_signature,
)


ORIGIN = "https://photos.vertep.test"
KEY = b"test-signing-key-not-for-production"
SCOPE = PhotoMediaScope("brand-01", "a" * 64, "ch-123", "b" * 32)
NOW = 1_800_000_000


def issue(**changes):
    defaults = {"origin": ORIGIN, "key": KEY, "scope": SCOPE,
                "now": NOW, "lease_expires_at": NOW + 900}
    return build_photo_media_url(**(defaults | changes))


def check(url, **changes):
    *_, expiration, file = urlsplit(url).path.split("/")
    defaults = {"origin": ORIGIN, "key": KEY, "scope": SCOPE, "method": "GET",
                "now": NOW, "expires_at": int(expiration), "signature": file.removesuffix(".jpg")}
    return verify_photo_media_signature(**(defaults | changes))


def test_link_is_exact_and_clipped_to_lease():
    url = issue(origin="https://PHOTOS.vertep.test:443/", lease_expires_at=NOW + 17)
    assert url.startswith(f"{ORIGIN}{PHOTO_MEDIA_PREFIX}/{SCOPE.brand_id}/{SCOPE.draft_id}/"
                          f"{SCOPE.channel_id}/{SCOPE.attempt}/{NOW + 17}/")
    assert url.endswith(".jpg")
    assert check(url)
    assert check(url, method="HEAD")
    assert check(url, now=NOW + 16)
    assert not check(url, now=NOW + 17)
    assert not check(url, method="POST")
    assert not check(url, expires_at=NOW + MAX_PHOTO_MEDIA_TTL_SECONDS + 1)


@pytest.mark.parametrize("changes", [
    {"scope": replace(SCOPE, brand_id="brand-02")},
    {"scope": replace(SCOPE, draft_id="c" * 64)},
    {"scope": replace(SCOPE, channel_id="ch-456")},
    {"scope": replace(SCOPE, attempt="d" * 32)},
    {"key": b"distinct-test-signing-key-not-for-production"},
    {"key": b"short"},
    {"origin": "https://another.vertep.test"},
    {"expires_at": NOW + 75},
    {"signature": "0" * 64},
    {"signature": "a" * 65},
])
def test_link_cannot_be_reused_with_changed_context(changes):
    assert not check(issue(), **changes)


@pytest.mark.parametrize("origin", [
    "",
    "http://photos.vertep.test",
    "https://photos.vertep.test/admin",
    "https://photos.vertep.test:0",
    "https://photos.vertep.test:",
    "https://photos.vertep.test?",
    "https://photos.vertep.test#",
    "https://user@photos.vertep.test",
    "https://photos.vertep.test\\path",
    "https://photos.vertep.test\n",
    "https://localhost",
    "https://127.0.0.1",
    "https://10.10.10.10",
    "https://[::1]",
    "https://photo.vertep.local",
])
def test_rejects_non_dedicated_https_origin(origin):
    with pytest.raises(ValueError, match="invalid_photo_media_origin"):
        issue(origin=origin)


@pytest.mark.parametrize("changes", [
    {"scope": replace(SCOPE, channel_id="../other")},
    {"scope": replace(SCOPE, draft_id="not-a-photo")},
    {"scope": replace(SCOPE, attempt="not-an-attempt")},
    {"key": b"short"},
    {"now": True},
    {"ttl": 0},
    {"ttl": MAX_PHOTO_MEDIA_TTL_SECONDS + 1},
    {"lease_expires_at": NOW},
])
def test_rejects_invalid_scope_key_or_expiry(changes):
    with pytest.raises(ValueError, match="invalid_photo_media"):
        issue(**changes)

@pytest.fixture
def media_api(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from io import BytesIO
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from PIL import Image

    from core.api import auth, photo_posts
    from core.api import photo_post_media as route
    from modules.publisher.photo_post_import import ImportRow
    from core.photo_post_queue import Destination

    monkeypatch.setattr(auth, "is_configured", lambda: True)
    monkeypatch.setenv("ADMIN_PASSWORD", "photo-route-test-not-production")
    monkeypatch.setenv("PHOTO_POST_MEDIA_ORIGIN", ORIGIN)
    monkeypatch.setenv("PHOTO_POST_MEDIA_SIGNING_KEY", KEY.hex())
    monkeypatch.setattr(photo_posts, "store", SimpleNamespace(root=tmp_path))
    now = datetime.fromtimestamp(NOW, timezone.utc)
    monkeypatch.setattr(route, "_now", lambda: now)
    schedule = photo_posts._posts()
    images = []
    for brand, color in [(SCOPE.brand_id, "red"), ("brand-02", "blue")]:
        with BytesIO() as data:
            Image.new("RGB", (4, 4), color).save(data, "JPEG")
            photo = data.getvalue()
        images.append(photo)
        schedule.save(brand, [ImportRow(SCOPE.draft_id, "caption", "photo.jpg", "ready", photo=photo)])
        schedule.schedule(brand, [SCOPE.draft_id],
                          [Destination(SCOPE.channel_id, "instagram", "123"), Destination("ch-fb", "facebook", "321")],
                          now - timedelta(seconds=1), now - timedelta(seconds=2), approval_required=False)
    claimed = schedule.claim(now, lease_seconds=60) + schedule.claim(now, lease_seconds=60)
    deliveries = {(d.brand_id, d.channel_id): d for d in claimed}
    app = FastAPI()
    app.add_middleware(auth.AdminAuthMiddleware)
    app.include_router(route.router)

    @app.get(PHOTO_MEDIA_PREFIX + "/admin-only")
    def admin_sibling():
        return {"private": True}

    client = TestClient(app, base_url=ORIGIN)
    return client, route, schedule, deliveries, images, now


def delivery_scope(delivery):
    return PhotoMediaScope(delivery.brand_id, delivery.post_id, delivery.channel_id, delivery.attempt)


def test_durable_media_route_get_and_head_then_receipt_revokes_access(media_api):
    client, _, queue, deliveries, photos, _ = media_api
    delivery = deliveries[(SCOPE.brand_id, SCOPE.channel_id)]
    url = issue(scope=delivery_scope(delivery), lease_expires_at=NOW + 60)
    received = client.get(url)
    assert received.status_code == 200
    assert received.content == photos[0]
    assert received.headers["content-type"] == "image/jpeg"
    assert received.headers["cache-control"] == "private, no-store"
    assert received.headers["x-content-type-options"] == "nosniff"
    head = client.head(url)
    assert head.status_code == 200 and not head.content
    assert head.headers["content-length"] == str(len(photos[0]))
    assert queue.finish(delivery, "published", external_id="1234")
    assert client.get(url).status_code == 404


def test_rejects_cross_brand_mismatched_attempt_and_non_instagram_delivery(media_api):
    client, _, _, deliveries, photos, _ = media_api
    first = deliveries[(SCOPE.brand_id, SCOPE.channel_id)]
    second = deliveries[("brand-02", SCOPE.channel_id)]
    facebook = deliveries[(SCOPE.brand_id, "ch-fb")]
    assert client.get(issue(scope=delivery_scope(second))).content == photos[1]
    malformed = (
        replace(delivery_scope(first), brand_id=second.brand_id),
        replace(delivery_scope(first), attempt=second.attempt),
        replace(delivery_scope(first), draft_id="c" * 64),
        replace(delivery_scope(first), channel_id="ch-other"),
        delivery_scope(facebook),
    )
    for scope in malformed:
        assert client.get(issue(scope=scope)).status_code == 404, scope


def test_rejects_expired_link_or_lease_and_nonmatching_host(media_api, monkeypatch):
    from datetime import timedelta

    client, route, _, deliveries, _, now = media_api
    scope = delivery_scope(deliveries[(SCOPE.brand_id, SCOPE.channel_id)])
    assert client.get(issue(scope=scope, ttl=30), headers={"Host": "vertep-admin.test", "X-Forwarded-Host": "photos.vertep.test"}).status_code == 404
    monkeypatch.setattr(route, "_now", lambda: now + timedelta(seconds=30))
    assert client.get(issue(scope=scope, ttl=30)).status_code == 404
    monkeypatch.setattr(route, "_now", lambda: now + timedelta(seconds=61))
    assert client.get(issue(scope=scope, ttl=120)).status_code == 404


def test_configuration_is_opt_in_and_auth_exemption_is_exact(media_api, monkeypatch):
    client, _, _, deliveries, _, _ = media_api
    scope = delivery_scope(deliveries[(SCOPE.brand_id, SCOPE.channel_id)])
    url = issue(scope=scope)
    assert client.post(url).status_code == 401
    assert client.get(PHOTO_MEDIA_PREFIX + "/admin-only").status_code == 401
    assert client.get(url + "?not_part_of_link=1").status_code == 404
    monkeypatch.delenv("PHOTO_POST_MEDIA_ORIGIN")
    monkeypatch.setenv("PUBLIC_URL", ORIGIN)
    assert client.get(url).status_code == 404
    monkeypatch.setenv("PHOTO_POST_MEDIA_ORIGIN", ORIGIN)
    monkeypatch.setenv("PHOTO_POST_MEDIA_SIGNING_KEY", "00" * 32)
    assert client.get(url).status_code == 404


def test_uvicorn_access_log_suppresses_media_urls_without_affecting_other_routes(monkeypatch):
    import logging
    from io import StringIO

    from core.photo_post_media import suppress_photo_media_access_logs

    suppress_photo_media_access_logs()
    logger = logging.getLogger("uvicorn.access")
    # Uvicorn configures propagate=False in the process/browser suite. Observe
    # the access logger's own sink, not the root logger used by caplog.
    sink = StringIO()
    monkeypatch.setattr(logger, "handlers", [logging.StreamHandler(sink)])
    monkeypatch.setattr(logger, "propagate", False)
    monkeypatch.setattr(logger, "disabled", False)
    template = '%s - "%s %s HTTP/%s" %d'
    path = urlsplit(issue()).path
    old_level = logger.level
    logger.setLevel(logging.INFO)
    try:
        logger.info(template, "client", "GET", path + "?sensitive=123", "1.1", 200)
        logger.info(template, "client", "POST", path, "1.1", 401)
        logger.info(template, "client", "GET", "/api/health", "1.1", 200)
    finally:
        logger.setLevel(old_level)
    assert sink.getvalue() == 'client - "GET /api/health HTTP/1.1" 200\n'

@pytest.mark.parametrize("filename", ["proxy.conf", "proxy.conf.template"])
def test_default_proxy_denies_photo_urls_without_logging(filename):
    from pathlib import Path
    import re

    config = (Path(__file__).resolve().parents[1] / "deploy" / filename).read_text()
    location = re.search(
        rf"location \^~ {re.escape(PHOTO_MEDIA_PREFIX)}/ \{{([^}}]+)\}}",
        config,
    )
    assert location
    assert "access_log off;" in location[1]
    assert "return 404;" in location[1]
    assert "proxy_pass" not in location[1]


def test_scoped_media_accepts_a_core_only_signing_file_and_rejects_conflict(monkeypatch, tmp_path):
    from core.photo_post_media import photo_media_config

    monkeypatch.setenv("PHOTO_POST_MEDIA_ORIGIN", "https://photos.vertep.test")
    monkeypatch.delenv("PHOTO_POST_MEDIA_SIGNING_KEY", raising=False)
    secret = tmp_path / "signing-key"
    key = bytes(range(32))
    secret.write_text(key.hex() + "\n")
    monkeypatch.setenv("PHOTO_POST_MEDIA_SIGNING_KEY_FILE", str(secret))
    assert photo_media_config().key == key
    monkeypatch.setenv("PHOTO_POST_MEDIA_SIGNING_KEY", key.hex())
    assert photo_media_config() is None
