import json
import threading
import time
from base64 import b64encode
from types import SimpleNamespace

import httpx
import pytest

from publishers.base import PhotoOutcomeUnknown
from worker import photo_posts


def _wire_batch():
    return {"brand_id": "brand", "post_id": "a" * 64, "caption": "Тестовий допис",
            "jpeg_base64": b64encode(b"mock-jpeg").decode("ascii"), "deliveries": [
                {"channel_id": "fb", "platform": "facebook", "target": "101", "attempt": "b" * 32,
                 "task_token": "fixture-fb"},
                {"channel_id": "ig", "platform": "instagram", "target": "202", "attempt": "c" * 32,
                 "task_token": "fixture-ig", "image_url": "https://photos.invalid/signed.jpg",
                 "media_origin": "https://photos.invalid"},
            ]}


@pytest.mark.parametrize("status", [404, 405])
def test_older_core_does_not_break_worker_claims(status):
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(status))) as client:
        assert photo_posts.claim_photo_batch(client, "https://core.invalid", "node") is None


def test_photo_claim_parser_rejects_duplicate_destination_and_bad_jpeg():
    payload = _wire_batch()
    payload["deliveries"].append(payload["deliveries"][0].copy())
    with pytest.raises(photo_posts.PhotoBatchProtocolError, match="Invalid CORE photo batch"):
        photo_posts._read_batch(payload)
    payload = _wire_batch()
    payload["jpeg_base64"] = "not_base64"
    with pytest.raises(photo_posts.PhotoBatchProtocolError, match="Invalid CORE photo batch"):
        photo_posts._read_batch(payload)


def test_worker_reports_independent_channels_and_only_retries_core_receipt(monkeypatch):
    barrier = threading.Barrier(2)
    meta = []
    receipts = []

    def fake_meta(platform, target, caption, **kwargs):
        meta.append((platform, target, caption, kwargs))
        barrier.wait(3)
        if platform == "instagram":
            raise PhotoOutcomeUnknown("test lost acknowledgement")
        return {"status": "PUBLISHED", "remote_id": "123", "url": "https://posts.invalid/123"}

    def fake_core(request):
        assert request.headers["X-Vertep-Token"] == "worker-credential"
        body = json.loads(request.content)
        if request.url.path == "/api/tasks/claim/photo-post":
            assert body == {"node_name": "worker"}
            return httpx.Response(200, json={"photo_batch": _wire_batch()})
        assert request.url.path == "/api/tasks/result/photo-post"
        receipts.append(body)
        if body["channel_id"] == "fb" and sum(receipt["channel_id"] == "fb" for receipt in receipts) == 1:
            raise httpx.ReadTimeout("lost CORE receipt reply", request=request)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(photo_posts, "execute_claimed_photo", fake_meta)
    with httpx.Client(headers={"X-Vertep-Token": "worker-credential"}, transport=httpx.MockTransport(fake_core)) as client:
        batch = photo_posts.claim_photo_batch(client, "https://core.invalid", "worker")
        assert "fixture" not in repr(batch) and "signed.jpg" not in repr(batch)
        photo_posts.execute_photo_batch(client, "https://core.invalid", "worker", batch)
    assert sorted(item[:2] for item in meta) == [("facebook", "101"), ("instagram", "202")]
    sent = {item[0]: item[-1] for item in meta}
    assert sent["facebook"]["jpeg"] == b"mock-jpeg" and sent["facebook"]["task_token"] == "fixture-fb"
    assert sent["instagram"]["jpeg"] is None and sent["instagram"]["task_token"] == "fixture-ig"
    fb = [result for result in receipts if result["channel_id"] == "fb"]
    assert len(fb) == 2 and fb[0] == fb[1] and fb[0]["status"] == "published"
    (ig,) = [result for result in receipts if result["channel_id"] == "ig"]
    assert ig["status"] == "unknown" and ig["attempt"] == "c" * 32
    assert all("fixture" not in repr(result) and "signed.jpg" not in repr(result) for result in receipts)


@pytest.mark.parametrize("allowed", [True, False])
def test_stock_poll_loop_advertises_photo_support_and_keeps_heartbeating(monkeypatch, tmp_path, allowed):
    from worker import application_supervisor, service

    real_client = httpx.Client
    release = threading.Event()
    claim_started = threading.Event()
    claim_released_by_heartbeat = threading.Event()
    started = threading.Event()
    completed = threading.Event()
    requests = []
    heartbeats = []

    def fake_meta(platform, target, caption, **kwargs):
        started.set()
        assert release.wait(5)
        return {"status": "PUBLISHED", "remote_id": "123"}

    def fake_core(request):
        path = request.url.path
        requests.append(path)
        if path == "/api/workers/heartbeat":
            payload = json.loads(request.content)
            heartbeats.append(payload)
            assert payload["photo_post_delivery_v1"] is True
            if claim_started.is_set() and not claim_released_by_heartbeat.is_set():
                assert payload["status"] == "READY"
                claim_released_by_heartbeat.set()
            if payload["status"] == "BUSY" and started.is_set():
                assert payload["current_job"] is None and payload["current_task"] is None
                release.set()
            return httpx.Response(200, json={"configuration": {"allowed_capabilities": ["publishing"] if allowed else []}})
        if path == "/api/tasks/claim":
            return httpx.Response(200, json={"task": None})
        if path == "/api/tasks/claim/photo-post":
            if requests.count(path) == 1:
                claim_started.set()
                assert claim_released_by_heartbeat.wait(5)
                return httpx.Response(200, json={"photo_batch": _wire_batch()})
            return httpx.Response(200, json={"photo_batch": None})
        if path == "/api/tasks/result/photo-post":
            assert request.headers["X-Vertep-Token"] == "worker-credential"
            if requests.count(path) == 2:
                completed.set()
            return httpx.Response(200, json={"ok": True})
        raise AssertionError(f"Unexpected Worker route: {path}")

    class StopWorker(BaseException):
        pass

    ticks = []

    def sleep(_):
        ticks.append(1)
        if len(ticks) == 2 and allowed:
            assert claim_started.wait(3)
        if completed.is_set() and any(item["status"] == "READY" for item in heartbeats[2:]):
            raise StopWorker()
        if len(ticks) >= 50 or (not allowed and len(ticks) >= 3):
            raise StopWorker()
        time.sleep(0.01)

    monkeypatch.setenv("CORE_ADDRESS", "http://core.invalid")
    monkeypatch.setenv("NODE_CONFIG_PATH", str(tmp_path / "node.json"))
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=time.monotonic, sleep=sleep))
    monkeypatch.setattr(service.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(fake_core), **kwargs))
    monkeypatch.setattr(service, "gpu_info", lambda: {"gpu_available": False, "gpu_name": "none", "vram_mb": 0})
    monkeypatch.setattr(service, "worker_self_test", lambda *a, **k: {"status": "PASSED", "module_results": {}})
    monkeypatch.setattr(service, "detect_hardware_capabilities", lambda *a: ["publishing"])
    monkeypatch.setattr(service, "supported_tasks", lambda: ["publish"])
    monkeypatch.setattr(service, "enroll", lambda *a: "worker-credential")
    monkeypatch.setattr(service, "renew_if_needed", lambda *a: "worker-credential")
    monkeypatch.setattr(service, "refresh_node_token", lambda *a: "worker-credential")
    monkeypatch.setattr(service, "text_model_catalog", lambda: [])
    monkeypatch.setattr(service, "host_metrics", lambda: {})
    monkeypatch.setattr(application_supervisor, "enabled", lambda: False)
    monkeypatch.setattr(photo_posts, "execute_claimed_photo", fake_meta)
    try:
        with pytest.raises(StopWorker):
            service.main()
    finally:
        claim_released_by_heartbeat.set()
        release.set()
    assert "/api/tasks/result" not in requests
    if allowed:
        assert claim_released_by_heartbeat.is_set()
        assert completed.is_set()
        assert requests.index("/api/tasks/claim") < requests.index("/api/tasks/claim/photo-post")
        assert requests.index("/api/tasks/claim/photo-post") < requests.index("/api/tasks/result/photo-post")
        assert any(item["status"] == "BUSY" for item in heartbeats)
    else:
        assert "/api/tasks/claim/photo-post" not in requests and not started.is_set()
