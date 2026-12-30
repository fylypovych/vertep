"""Durable delivery state for reviewed photo drafts; no platform calls live in CORE."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import sqlite3
from uuid import uuid4

from modules.publisher.photo_post_store import PhotoPostStore
from publishers.photo_contract import MAX_PHOTO_DESTINATIONS


class PhotoScheduleError(ValueError):
    """Invalid or no longer permitted photo-post state transition."""


@dataclass(frozen=True)
class Destination:
    channel_id: str
    platform: str
    target: str


@dataclass(frozen=True)
class DuePhotoPost:
    brand_id: str
    post_id: str
    scheduled_at: float
    destinations: tuple[Destination, ...]


@dataclass(frozen=True)
class Delivery:
    brand_id: str
    post_id: str
    channel_id: str
    platform: str
    target: str
    attempt: str
    caption: str
    photo: bytes


def utc_timestamp(value: datetime) -> float:
    if value.tzinfo is None or value.utcoffset() is None:
        raise PhotoScheduleError("timezone_required")
    return value.timestamp()


class PhotoSchedule(PhotoPostStore):
    def _create_tables(self, db):
        super()._create_tables(db)
        db.execute("""
            CREATE TABLE IF NOT EXISTS photo_plans (
                brand_id TEXT NOT NULL, post_id TEXT NOT NULL, scheduled_at REAL NOT NULL,
                requested_time TEXT NOT NULL, cancelled INT NOT NULL DEFAULT 0,
                PRIMARY KEY (brand_id, post_id)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS photo_deliveries (
                brand_id TEXT NOT NULL, post_id TEXT NOT NULL, channel_id TEXT NOT NULL,
                platform TEXT NOT NULL, target TEXT NOT NULL, status TEXT NOT NULL,
                attempt TEXT, lease_until REAL, external_id TEXT, url TEXT, error TEXT, claimed_by TEXT,
                PRIMARY KEY (brand_id, post_id, channel_id)
            )
        """)
        def has_owner_column():
            return any(row["name"] == "claimed_by" for row in db.execute("PRAGMA table_info(photo_deliveries)"))

        if not has_owner_column():
            try:
                db.execute("ALTER TABLE photo_deliveries ADD COLUMN claimed_by TEXT")
            except sqlite3.OperationalError as exc:
                # A concurrent first connection can add the column after our check.
                if "duplicate column name" not in str(exc) or not has_owner_column():
                    raise

        db.execute("""
            CREATE TABLE IF NOT EXISTS photo_approvals (
                brand_id TEXT NOT NULL, post_id TEXT NOT NULL, actor TEXT NOT NULL,
                approved_at REAL NOT NULL, PRIMARY KEY (brand_id, post_id)
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS photo_plans_due ON photo_plans(cancelled, scheduled_at)")
        db.execute("CREATE INDEX IF NOT EXISTS photo_deliveries_live_worker ON photo_deliveries"
                   "(claimed_by, lease_until) WHERE status='sending'")


    def approve(self, brand_id: str, post_ids: list[str], actor: str, now: datetime) -> None:
        """Record approval of immutable imported content, never a dispatch by itself."""
        if not actor or not post_ids or len(set(post_ids)) != len(post_ids):
            raise PhotoScheduleError("invalid_approval")
        timestamp = utc_timestamp(now)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for post_id in post_ids:
                key = (brand_id, post_id)
                if not self.draft_exists(db, *key):
                    raise PhotoScheduleError("draft_not_found")
                db.execute(
                    "INSERT INTO photo_approvals VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(brand_id,post_id) DO NOTHING", (*key, actor, timestamp),
                )

    def replace_photo(self, brand_id: str, post_id: str, filename: str, photo: bytes) -> str:
        """Only a draft nobody has approved or planned may change. The draft gets a new id, so an approval
        sent by someone who still sees the previous photo finds nothing to approve."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            key = (brand_id, post_id)
            if not self.draft_exists(db, *key):
                raise PhotoScheduleError("draft_not_found")
            if (db.execute("SELECT 1 FROM photo_approvals WHERE brand_id=? AND post_id=?", key).fetchone()
                    or db.execute("SELECT 1 FROM photo_plans WHERE brand_id=? AND post_id=? AND cancelled=0", key).fetchone()):
                raise PhotoScheduleError("photo_already_approved_or_planned")
            new_id = sha256(uuid4().bytes).hexdigest()
            for table in ("photo_deliveries", "photo_plans"):  # what a cancelled plan left behind
                db.execute(f"DELETE FROM {table} WHERE brand_id=? AND post_id=?", key)
            db.execute("UPDATE photo_drafts SET id=?, photo=?, filename=? WHERE brand_id=? AND id=?",
                       (new_id, photo, filename, *key))
            return new_id

    def schedule(self, brand_id: str, post_ids: list[str], destinations: list[Destination],
                 scheduled_at: datetime, now: datetime, *, approval_required: bool = True) -> None:
        """Atomic batch scheduling. The caller must enforce brand policy and exact credentials."""
        timestamp = utc_timestamp(scheduled_at)
        if timestamp <= utc_timestamp(now):
            raise PhotoScheduleError("future_time_required")
        if not post_ids or len(set(post_ids)) != len(post_ids):
            raise PhotoScheduleError("invalid_draft_ids")
        if (not 0 < len(destinations) <= MAX_PHOTO_DESTINATIONS
                or len({d.channel_id for d in destinations}) != len(destinations)
                or any(d.platform not in {"facebook", "instagram"} for d in destinations)):
            raise PhotoScheduleError("invalid_channels")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for post_id in post_ids:
                key = (brand_id, post_id)
                if not self.draft_exists(db, *key):
                    raise PhotoScheduleError("draft_not_found")
                if approval_required and db.execute(
                    "SELECT 1 FROM photo_approvals WHERE brand_id=? AND post_id=?", key,
                ).fetchone() is None:
                    raise PhotoScheduleError("approval_required")
                if db.execute(
                    "SELECT 1 FROM photo_deliveries WHERE brand_id=? AND post_id=? AND status <> 'pending'", key
                ).fetchone():
                    raise PhotoScheduleError("already_dispatched")
                db.execute(
                    "INSERT INTO photo_plans VALUES (?, ?, ?, ?, 0) "
                    "ON CONFLICT(brand_id, post_id) DO UPDATE SET scheduled_at=excluded.scheduled_at, "
                    "requested_time=excluded.requested_time, cancelled=0",
                    (*key, timestamp, scheduled_at.isoformat()),
                )
                db.execute("DELETE FROM photo_deliveries WHERE brand_id=? AND post_id=?", key)
                db.executemany("INSERT INTO photo_deliveries"
                               "(brand_id,post_id,channel_id,platform,target,status) VALUES (?, ?, ?, ?, ?, 'pending')",
                               [(*key, item.channel_id, item.platform, item.target) for item in destinations])

    def cancel(self, brand_id: str, post_id: str) -> None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            key = (brand_id, post_id)
            changed = db.execute(
                "UPDATE photo_plans SET cancelled=1 WHERE brand_id=? AND post_id=? AND cancelled=0 "
                "AND NOT EXISTS (SELECT 1 FROM photo_deliveries d WHERE d.brand_id=photo_plans.brand_id "
                "AND d.post_id=photo_plans.post_id AND d.status <> 'pending')", key,
            ).rowcount
            if not changed:
                raise PhotoScheduleError("not_cancellable")

    @staticmethod
    def _expire_leases(db, timestamp: float) -> None:
        db.execute("UPDATE photo_deliveries SET status='unknown', lease_until=NULL, error='lease_expired' "
                   "WHERE status='sending' AND lease_until <= ?", (timestamp,))

    @staticmethod
    def _pending_destinations(db, key: tuple[str, str]) -> tuple[Destination, ...]:
        return tuple(Destination(row["channel_id"], row["platform"], row["target"]) for row in db.execute(
            "SELECT channel_id, platform, target FROM photo_deliveries "
            "WHERE brand_id=? AND post_id=? AND status='pending' ORDER BY channel_id", key,
        ))

    @staticmethod
    def _claim_destinations(db, key, draft, destinations, timestamp, lease_seconds, worker_id):
        result = []
        for item in destinations:
            attempt = uuid4().hex
            db.execute(
                "UPDATE photo_deliveries SET status='sending', attempt=?, lease_until=?, claimed_by=? "
                "WHERE brand_id=? AND post_id=? AND channel_id=? AND status='pending'",
                (attempt, timestamp + lease_seconds, worker_id, *key, item.channel_id),
            )
            result.append(Delivery(*key, item.channel_id, item.platform, item.target, attempt,
                                   draft["text"], draft["photo"]))
        return result

    def due_for_worker(self, now: datetime, *, limit: int = 100,
                       after: tuple[float, str, str] | None = None) -> list[DuePhotoPost]:
        """Page through due metadata; skipping an unverified target does not block later plans."""
        if not 0 < limit <= 1000:
            raise PhotoScheduleError("invalid_candidate_limit")
        timestamp = utc_timestamp(now)
        page = "AND (p.scheduled_at, p.brand_id, p.post_id) > (?, ?, ?) " if after is not None else ""
        params = (timestamp, *(after or ()), limit)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire_leases(db, timestamp)
            posts = db.execute(
                "SELECT p.brand_id, p.post_id, p.scheduled_at FROM photo_plans p "
                "WHERE p.cancelled=0 AND p.scheduled_at<=? AND EXISTS (SELECT 1 FROM photo_deliveries d "
                "WHERE p.brand_id=d.brand_id AND p.post_id=d.post_id AND d.status='pending') "
                + page + "ORDER BY p.scheduled_at, p.brand_id, p.post_id LIMIT ?", params,
            ).fetchall()
            return [DuePhotoPost(row["brand_id"], row["post_id"], row["scheduled_at"],
                                 self._pending_destinations(db, (row["brand_id"], row["post_id"])))
                    for row in posts]

    @staticmethod
    def _worker_claim_live(db, worker_id: str, timestamp: float) -> bool:
        return db.execute(
            "SELECT 1 FROM photo_deliveries WHERE claimed_by=? AND status='sending' AND lease_until>? LIMIT 1",
            (worker_id, timestamp),
        ).fetchone() is not None

    def has_live_worker_claim(self, worker_id: str, now: datetime) -> bool:
        """Check a Worker's live batch without creating, migrating or changing the queue."""
        timestamp = utc_timestamp(now)
        if not worker_id or not self.path.is_file():
            return False
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as db:
            if not any(row[1] == "claimed_by" for row in db.execute("PRAGMA table_info(photo_deliveries)")):
                return False
            return self._worker_claim_live(db, worker_id, timestamp)

    def live_claim_workers(self, now: datetime) -> set[str]:
        """Durable photo holders also block system drain if their heartbeat disappeared."""
        if not self.path.is_file():
            return set()
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as db:
            if not any(row[1] == "claimed_by" for row in db.execute("PRAGMA table_info(photo_deliveries)")):
                return set()
            return {row[0] for row in db.execute("SELECT DISTINCT claimed_by FROM photo_deliveries "
                "WHERE claimed_by IS NOT NULL AND status='sending' AND lease_until>?", (utc_timestamp(now),))}

    def claim_for_worker(self, worker_id: str, candidate: DuePhotoPost, now: datetime, *,
                         lease_seconds: int = 900, approval_required: bool = True) -> list[Delivery]:
        """Claim a CORE-verified batch only if the schedule, targets, and approval still match."""
        if not worker_id or lease_seconds < 1:
            raise PhotoScheduleError("invalid_lease")
        timestamp = utc_timestamp(now)
        key = (candidate.brand_id, candidate.post_id)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire_leases(db, timestamp)
            if self._worker_claim_live(db, worker_id, timestamp):
                return []
            plan = db.execute(
                "SELECT 1 FROM photo_plans WHERE brand_id=? AND post_id=? "
                "AND cancelled=0 AND scheduled_at=? AND scheduled_at<=?",
                (*key, candidate.scheduled_at, timestamp),
            ).fetchone()
            if plan is None:
                return []
            destinations = self._pending_destinations(db, key)
            if not destinations or destinations != candidate.destinations:
                return []
            if approval_required and db.execute(
                "SELECT 1 FROM photo_approvals WHERE brand_id=? AND post_id=?", key,
            ).fetchone() is None:
                return []
            draft = self.draft_content(db, *key)
            if draft is None:
                return []
            return self._claim_destinations(db, key, draft, destinations, timestamp, lease_seconds, worker_id)

    def claim(self, now: datetime, *, lease_seconds: int = 900) -> list[Delivery]:
        """Claim every pending target of one due post atomically; crash expiry is unknown, not retry."""
        if lease_seconds < 1:
            raise PhotoScheduleError("invalid_lease")
        timestamp = utc_timestamp(now)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire_leases(db, timestamp)
            post = db.execute(
                "SELECT p.brand_id, p.post_id FROM photo_plans p "
                "WHERE p.cancelled=0 AND p.scheduled_at<=? AND EXISTS (SELECT 1 FROM photo_deliveries d "
                "WHERE p.brand_id=d.brand_id AND p.post_id=d.post_id AND d.status='pending') "
                "ORDER BY p.scheduled_at, p.brand_id, p.post_id LIMIT 1", (timestamp,),
            ).fetchone()
            if post is None:
                return []
            key = (post["brand_id"], post["post_id"])
            draft = self.draft_content(db, *key)
            if draft is None:
                raise PhotoScheduleError("draft_not_found")
            return self._claim_destinations(db, key, draft, self._pending_destinations(db, key),
                                            timestamp, lease_seconds, None)

    def finish(self, delivery: Delivery, status: str, *, external_id: str | None = None,
               url: str | None = None, error: str | None = None) -> bool:
        """Finish a legacy unowned receipt; this cannot acknowledge a remote Worker's batch."""
        return self._finish(None, delivery.brand_id, delivery.post_id, delivery.channel_id, delivery.attempt,
                            status, external_id, url, error)

    def finish_for_worker(self, worker_id: str, brand_id: str, post_id: str, channel_id: str,
                          attempt: str, status: str, *, external_id: str | None = None,
                          url: str | None = None, error: str | None = None) -> bool:
        """Acknowledge this authenticated Worker's exact attempt, including idempotent repeats."""
        if not worker_id:
            return False
        return self._finish(worker_id, brand_id, post_id, channel_id, attempt, status, external_id, url, error)

    def _finish(self, worker_id, brand_id, post_id, channel_id, attempt, status, external_id, url, error):
        if (status not in {"published", "failed", "unknown"} or (status == "published" and not external_id)
                or error == "lease_expired"):
            raise PhotoScheduleError("invalid_receipt")
        key = (brand_id, post_id, channel_id, attempt, worker_id)
        outcome = (status, external_id, url, error)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT status, external_id, url, error FROM photo_deliveries "
                "WHERE brand_id=? AND post_id=? AND channel_id=? AND attempt=? AND claimed_by IS ?", key,
            ).fetchone()
            if row is None:
                return False
            if tuple(row) == outcome:
                return True
            if row["status"] != "sending" and not (row["status"] == "unknown" and row["error"] == "lease_expired"):
                return False
            # A late receipt from the original owner can resolve an expired (unknown) lease;
            # a conflicting repeat of an already recorded receipt cannot change it.
            db.execute(
                "UPDATE photo_deliveries SET status=?, external_id=?, url=?, error=?, lease_until=NULL "
                "WHERE brand_id=? AND post_id=? AND channel_id=? AND attempt=? AND claimed_by IS ?",
                (*outcome, *key),
            )
            return True

    def instagram_delivery_photo(self, brand_id: str, post_id: str, channel_id: str,
                                 attempt: str, now: datetime) -> bytes | None:
        """Resolve one photo only while its exact Instagram delivery lease is active."""
        with self._connect() as db:
            db.execute("BEGIN")
            active = db.execute(
                "SELECT 1 FROM photo_deliveries d JOIN photo_plans p "
                "ON p.brand_id=d.brand_id AND p.post_id=d.post_id "
                "WHERE d.brand_id=? AND d.post_id=? AND d.channel_id=? AND d.attempt=? "
                "AND d.platform='instagram' AND d.status='sending' AND d.lease_until>? AND p.cancelled=0",
                (brand_id, post_id, channel_id, attempt, utc_timestamp(now)),
            ).fetchone()
            if active is None:
                return None
            draft = self.draft_content(db, brand_id, post_id)
            return draft["photo"] if draft is not None else None

    def retry_failed(self, brand_id: str, post_id: str, channel_id: str, *,
                     expected: Destination | None = None, approval_required: bool = True) -> None:
        """Retry only confirmed failure against the same target, under the current policy."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            key = (brand_id, post_id, channel_id)
            channel = db.execute(
                "SELECT platform, target, status FROM photo_deliveries "
                "WHERE brand_id=? AND post_id=? AND channel_id=?", key,
            ).fetchone()
            if channel is None or channel["status"] != "failed":
                raise PhotoScheduleError("not_confirmed_failed")
            if expected is not None and expected != Destination(channel_id, channel["platform"], channel["target"]):
                raise PhotoScheduleError("publication_target_changed")
            if approval_required and db.execute(
                "SELECT 1 FROM photo_approvals WHERE brand_id=? AND post_id=?", (brand_id, post_id),
            ).fetchone() is None:
                raise PhotoScheduleError("approval_required")
            db.execute(
                "UPDATE photo_deliveries SET status='pending', attempt=NULL, claimed_by=NULL, lease_until=NULL, external_id=NULL, url=NULL, error=NULL "
                "WHERE brand_id=? AND post_id=? AND channel_id=?", key,
            )

    def list(self, brand_id: str) -> list[dict]:
        drafts = super().list(brand_id)
        with self._connect() as db:
            plans = {p["post_id"]: p for p in db.execute(
                "SELECT post_id, requested_time, cancelled FROM photo_plans WHERE brand_id=?", (brand_id,),
            )}
            approved = {row["post_id"] for row in db.execute(
                "SELECT post_id FROM photo_approvals WHERE brand_id=?", (brand_id,),
            )}
            channels: dict[str, list[dict]] = {}
            for row in db.execute(
                "SELECT post_id, channel_id AS id, platform, status, external_id, url, error "
                "FROM photo_deliveries WHERE brand_id=? ORDER BY channel_id", (brand_id,),
            ):
                channel = dict(row)
                channels.setdefault(channel.pop("post_id"), []).append(channel)
        for draft in drafts:
            plan = plans.get(draft["id"])
            if plan is None:
                if draft["id"] in approved:
                    draft["state"] = "approved"
                continue
            draft["scheduled_at"] = plan["requested_time"]
            entries = channels.get(draft["id"], [])
            draft["channels"] = entries
            if plan["cancelled"]:
                draft["state"] = "cancelled"
                for channel in entries:
                    channel["status"] = "cancelled"
            else:
                draft["state"] = "scheduled" if any(
                    x["status"] in {"pending", "sending"} for x in entries
                ) else "completed"
        return drafts
