"""Remote Worker claim, receipt fencing and additive queue migration for #636."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import sqlite3
from threading import Barrier

import pytest

from modules.publisher.photo_post_import import ImportRow
from core.photo_post_queue import Destination, PhotoSchedule, PhotoScheduleError


NOW = datetime(2026, 12, 19, 20, tzinfo=timezone.utc)
DUE = NOW + timedelta(minutes=1)
TARGETS = (Destination("fb", "facebook", "page"), Destination("ig", "instagram", "user"))


def scheduled(queue, brand="a", post="draft", destinations=TARGETS, *, approved=True):
    queue.save(brand, [ImportRow(post, "Редакційний текст", "photo.jpg", "ready", photo=b"jpeg")])
    if approved:
        queue.approve(brand, [post], "editor", NOW)
    queue.schedule(brand, [post], list(destinations), DUE, NOW, approval_required=approved)


def receipt(queue, worker, delivery, status="published", **kwargs):
    return queue.finish_for_worker(worker, delivery.brand_id, delivery.post_id, delivery.channel_id,
                                   delivery.attempt, status, **kwargs)


def test_one_batch_per_worker_and_no_second_claim_in_a_concurrent_request(tmp_path):
    path = tmp_path / "queue.sqlite3"
    queue = PhotoSchedule(path)
    for post in ("first", "second", "third"):
        scheduled(queue, post=post)
    assert queue.due_for_worker(NOW) == []
    first, second, third = queue.due_for_worker(DUE)
    assert first.destinations == TARGETS and not hasattr(first, "photo")
    barrier = Barrier(2)

    def poll(candidate):
        barrier.wait()
        return PhotoSchedule(path).claim_for_worker("worker-1", candidate, DUE)

    with ThreadPoolExecutor(max_workers=2) as pool:
        contenders = [pool.submit(poll, candidate) for candidate in (first, second)]
        winner, = [claimed for future in contenders if (claimed := future.result())]
    assert len(winner) == 2 and winner[0].post_id == winner[1].post_id
    assert {item.channel_id for item in winner} == {"fb", "ig"}
    assert queue.claim_for_worker("worker-2", first if first.post_id == winner[0].post_id else second, DUE) == []
    assert queue.claim_for_worker("worker-1", third, DUE) == []
    assert len(queue.claim_for_worker("worker-2", third, DUE)) == 2


def test_claim_rechecks_exact_targets_schedule_and_current_policy(tmp_path):
    queue = PhotoSchedule(tmp_path / "queue.sqlite3")
    scheduled(queue, approved=False)
    initial, = queue.due_for_worker(DUE)
    assert queue.claim_for_worker("worker", initial, DUE) == []
    queue.approve("a", ["draft"], "editor", NOW)
    for candidate in (replace(initial, destinations=TARGETS[:1]),
                      replace(initial, destinations=(replace(TARGETS[0], target="wrong-page"), TARGETS[1]))):
        assert queue.claim_for_worker("worker", candidate, DUE) == []
    changed_targets = (replace(TARGETS[0], target="replacement"), TARGETS[1])
    queue.schedule("a", ["draft"], list(changed_targets), DUE, NOW)
    assert queue.claim_for_worker("worker", initial, DUE) == []
    updated, = queue.due_for_worker(DUE)
    later = DUE + timedelta(minutes=1)
    queue.schedule("a", ["draft"], list(changed_targets), later, NOW)
    assert queue.claim_for_worker("worker", updated, later) == []
    current, = queue.due_for_worker(later)
    assert current.destinations == changed_targets
    queue.cancel("a", "draft")
    assert queue.claim_for_worker("worker", current, later) == []


def test_worker_receipt_fences_all_scope_and_attempt_fields_and_is_idempotent(tmp_path):
    path = tmp_path / "queue.sqlite3"
    queue = PhotoSchedule(path)
    scheduled(queue, "a")
    scheduled(queue, "b")
    first, second = queue.due_for_worker(DUE)
    fb, ig = queue.claim_for_worker("worker-1", first, DUE)
    queue.claim_for_worker("worker-2", second, DUE)
    queue = PhotoSchedule(path)
    for wrong_worker, wrong_delivery in (
        ("worker-2", fb), ("worker-1", replace(fb, brand_id="b")),
        ("worker-1", replace(fb, post_id="not-the-post")), ("worker-1", replace(fb, channel_id="ig")),
        ("worker-1", replace(fb, attempt=ig.attempt)),
    ):
        assert not receipt(queue, wrong_worker, wrong_delivery, external_id="wrong")
    assert not queue.finish(fb, "published", external_id="no-legacy-owner")
    assert receipt(queue, "worker-1", fb, external_id="meta-id")
    assert receipt(queue, "worker-1", fb, external_id="meta-id")
    assert not receipt(queue, "worker-1", fb, external_id="different")
    assert receipt(queue, "worker-1", ig, "failed", error="graph_rejected")
    assert receipt(queue, "worker-1", ig, "failed", error="graph_rejected")
    queue.retry_failed("a", fb.post_id, ig.channel_id, expected=TARGETS[1])
    retry_candidate, = queue.due_for_worker(DUE)
    retry, = queue.claim_for_worker("worker-3", retry_candidate, DUE)
    assert retry.channel_id == ig.channel_id and retry.attempt != ig.attempt
    assert not receipt(queue, "worker-1", ig, external_id="old-ack")


def test_lost_or_expired_attempt_is_never_blindly_requeued(tmp_path):
    queue = PhotoSchedule(tmp_path / "queue.sqlite3")
    scheduled(queue)
    candidate, = queue.due_for_worker(DUE)
    fb, ig = queue.claim_for_worker("worker-1", candidate, DUE, lease_seconds=1)
    assert receipt(queue, "worker-1", fb, "unknown", error="meta_acknowledgement_unknown")
    assert receipt(queue, "worker-1", fb, "unknown", error="meta_acknowledgement_unknown")
    assert not receipt(queue, "worker-1", fb, "failed", error="wrong-repeat")
    assert queue.due_for_worker(DUE + timedelta(seconds=1)) == []
    assert [row["status"] for row in queue.list("a")[0]["channels"]] == ["unknown", "unknown"]
    for delivery in (fb, ig):
        with pytest.raises(PhotoScheduleError, match="not_confirmed_failed"):
            queue.retry_failed("a", delivery.post_id, delivery.channel_id)
    assert not receipt(queue, "worker-2", ig, external_id="late-but-wrong-owner")
    assert receipt(queue, "worker-1", ig, external_id="late-right-owner")
    assert receipt(queue, "worker-1", ig, external_id="late-right-owner")


def test_legacy_store_upgrade_keeps_approval_draft_and_existing_deliveries(tmp_path):
    path = tmp_path / "queue.sqlite3"
    queue = PhotoSchedule(path)
    scheduled(queue)
    with sqlite3.connect(path) as db:
        db.execute("DROP INDEX photo_deliveries_live_worker")
        db.execute("ALTER TABLE photo_deliveries DROP COLUMN claimed_by")
    reopened = PhotoSchedule(path)
    assert not reopened.has_live_worker_claim("worker", DUE)
    with sqlite3.connect(path) as db:
        assert all(row[1] != "claimed_by" for row in db.execute("PRAGMA table_info(photo_deliveries)"))
    candidate, = reopened.due_for_worker(DUE)
    fb, ig = reopened.claim_for_worker("worker", candidate, DUE)
    assert fb.photo == ig.photo == b"jpeg"
    assert receipt(reopened, "worker", fb, external_id="meta-id")
    assert reopened.list("a")[0]["channels"][0]["external_id"] == "meta-id"


def test_bounded_keyset_page_continues_past_unverified_oldest_plans(tmp_path):
    queue = PhotoSchedule(tmp_path / "queue.sqlite3")
    invalid = (Destination("bad", "facebook", "revoked"),)
    scheduled(queue, "a", "first", invalid)
    scheduled(queue, "b", "first", invalid)
    scheduled(queue, "b", "second")
    first = queue.due_for_worker(DUE, limit=2)
    assert [(item.brand_id, item.post_id) for item in first] == [("a", "first"), ("b", "first")]
    assert all(item.destinations == invalid for item in first)
    last = first[-1]
    second = queue.due_for_worker(DUE, limit=2, after=(last.scheduled_at, last.brand_id, last.post_id))
    assert [(item.brand_id, item.post_id) for item in second] == [("b", "second")]
    assert len(queue.claim_for_worker("worker", second[0], DUE)) == 2


def test_live_claim_read_leaves_expired_receipt_and_missing_store_untouched(tmp_path):
    path = tmp_path / "queue.sqlite3"
    queue = PhotoSchedule(path)
    assert not queue.has_live_worker_claim("worker", NOW)
    assert not path.exists()
    scheduled(queue)
    candidate, = queue.due_for_worker(DUE)
    deliveries = queue.claim_for_worker("worker", candidate, DUE, lease_seconds=1)
    assert queue.has_live_worker_claim("worker", DUE)
    assert not queue.has_live_worker_claim("other", DUE)
    assert not queue.has_live_worker_claim("worker", DUE + timedelta(seconds=1))
    assert {row["status"] for row in queue.list("a")[0]["channels"]} == {"sending"}
    for index, delivery in enumerate(deliveries):
        assert receipt(queue, "worker", delivery, external_id=str(index + 1))
    assert not queue.has_live_worker_claim("worker", DUE)
