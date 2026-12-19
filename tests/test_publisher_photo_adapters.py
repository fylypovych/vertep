import httpx
import pytest

from publishers.base import PhotoOutcomeUnknown, PhotoRejected
from publishers.facebook import FacebookPublisher
from publishers.instagram import InstagramPublisher
from publishers.transport import FakeTransport


def ok(**body):
    return httpx.Response(200, json=body)


def test_facebook_photo_uses_exact_page_and_closes_file(tmp_path, monkeypatch):
    monkeypatch.setenv("FACEBOOK_ACCESS_TOKEN", "test-token")
    monkeypatch.setenv("FACEBOOK_PAGE_ID", "999")
    photo = tmp_path / "post.jpg"
    photo.write_bytes(b"fixture")
    fake = FakeTransport([ok(id="31", post_id="10_42"),
                          ok(permalink_url="https://www.facebook.com/10/posts/42")])
    result = FacebookPublisher(transport=fake).publish_photo(str(photo), "Текст", page_id="10")
    method, url, kwargs = fake.requests[0]
    assert (method, url) == ("POST", "https://graph.facebook.com/v21.0/10/photos")
    assert kwargs["data"]["message"] == "Текст"
    assert kwargs["files"]["source"][1].closed
    assert result["remote_id"] == "10_42"


def test_instagram_photo_not_reel_and_missing_permalink_is_not_failure(monkeypatch):
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", "test-token")
    fake = FakeTransport([ok(id="31"), ok(status_code="FINISHED"), ok(id="51"),
                          httpx.Response(503)])
    result = InstagramPublisher(transport=fake).publish_photo(
        "https://media.example.test/one.jpg?signature=test", "Текст", user_id="10")
    assert fake.requests[0][2]["data"]["image_url"].endswith("signature=test")
    assert "media_type" not in fake.requests[0][2]["data"]
    assert fake.requests[2][1].endswith("/10/media_publish")
    assert result["status"] == "PUBLISHED" and result["remote_id"] == "51"
    assert not result["permalink_available"]


def test_instagram_lost_publish_ack_is_unknown(monkeypatch):
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", "test-token")

    def timeout():
        raise httpx.ReadTimeout("test")

    fake = FakeTransport([ok(id="31"), ok(status_code="FINISHED"), timeout])
    with pytest.raises(PhotoOutcomeUnknown, match="acknowledgement"):
        InstagramPublisher(transport=fake).publish_photo(
            "https://media.example.test/one.jpg", "Текст", user_id="10")
    assert len(fake.requests) == 3


def test_facebook_2xx_without_id_is_unknown(monkeypatch, tmp_path):
    monkeypatch.setenv("FACEBOOK_ACCESS_TOKEN", "test-token")
    photo = tmp_path / "post.jpg"
    photo.write_bytes(b"fixture")
    with pytest.raises(PhotoOutcomeUnknown, match="ID"):
        FacebookPublisher(transport=FakeTransport([ok()])).publish_photo(str(photo), "Текст", page_id="10")


@pytest.mark.parametrize("response, outcome", [
    (httpx.Response(400, json={"error": {"code": 100, "message": "do not persist"}}), PhotoRejected),
    (httpx.Response(403, text="proxy rejected"), PhotoOutcomeUnknown),
    (httpx.Response(500, json={"error": {"code": 1}}), PhotoOutcomeUnknown),
    (httpx.Response(400, json={"error": {"code": 1}}), PhotoOutcomeUnknown),
    (httpx.Response(400, json={"error": {"code": 100, "is_transient": True}}), PhotoOutcomeUnknown),
    (httpx.Response(429, json={"error": {"code": 100}}), PhotoOutcomeUnknown),
    (httpx.Response(408, json={"error": {"code": 100}}), PhotoOutcomeUnknown),
])
def test_facebook_photo_distinguishes_graph_rejection_from_ambiguous_response(monkeypatch, tmp_path,
                                                                               response, outcome):
    monkeypatch.setenv("FACEBOOK_ACCESS_TOKEN", "test-token")
    photo = tmp_path / "post.jpg"
    photo.write_bytes(b"fixture")
    backend = FakeTransport([response])
    with pytest.raises(outcome) as error:
        FacebookPublisher(transport=backend).publish_photo(str(photo), "Текст", page_id="10")
    assert "do not persist" not in str(error.value)
    assert len(backend.requests) == 1


def test_claimed_destinations_start_independently_and_save_separate_results():
    from threading import Barrier

    from publishers.photo_delivery import send_claimed_photo_channels

    both_in_send = Barrier(2)
    seen = {}

    def send(channel):
        both_in_send.wait(timeout=2)
        if channel == "instagram":
            raise PhotoOutcomeUnknown("reply lost")
        return {"status": "PUBLISHED", "remote_id": "10_42"}

    send_claimed_photo_channels(["facebook", "instagram"], send, seen.__setitem__)
    assert seen["facebook"].status == "published" and seen["facebook"].external_id == "10_42"
    assert seen["instagram"].status == "unknown"


def test_claimed_photo_requires_explicit_credential_and_matching_media_origin(monkeypatch):
    from publishers.photo_delivery import execute_claimed_photo

    monkeypatch.setenv("FACEBOOK_ACCESS_TOKEN", "must-never-use-env")
    transport = FakeTransport([ok(id="1"), ok(permalink_url="https://example.test/")])
    with pytest.raises(PhotoRejected, match="no task credential"):
        execute_claimed_photo("facebook", "123", "caption", task_token="", jpeg=b"fixture", transport=transport)
    with pytest.raises(PhotoRejected, match="outside the configured media origin"):
        execute_claimed_photo("instagram", "456", "caption", task_token="scoped",
            media_origin="https://media.example.test", image_url="https://other.example.test/1.jpg", transport=transport)
    with pytest.raises(PhotoRejected, match="outside the configured media origin"):
        execute_claimed_photo("instagram", "456", "caption", task_token="scoped",
            media_origin="https://media.example.test", image_url="https://media.example.test/1.jpg", transport=transport)
    assert transport.requests == []
    receipt = execute_claimed_photo("facebook", "123", "caption", task_token="scoped", jpeg=b"fixture", transport=transport)
    assert receipt["remote_id"] == "1"
    assert transport.requests[0][2]["data"]["access_token"] == "scoped"


@pytest.mark.parametrize("flag", ["PUBLISHER_MOCK", "DEMO_MODE"])
def test_claimed_photo_never_uses_implicit_live_transport_in_mock_or_demo_mode(monkeypatch, flag):
    from publishers.photo_delivery import execute_claimed_photo

    monkeypatch.setenv(flag, "true")
    with pytest.raises(PhotoRejected, match="disabled in mock or demo mode"):
        execute_claimed_photo("facebook", "123", "caption", task_token="fixture", jpeg=b"fixture")
