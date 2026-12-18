"""Durable delivery state for reviewed photo drafts; no platform calls live in CORE."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from .photo_post_store import PhotoPostStore


class PhotoScheduleError(ValueError):
    """Invalid or no longer permitted photo-post state transition."""


@dataclass(frozen=True)
class Destination:
    channel_id: str
    platform: str
    target: str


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
                attempt TEXT, lease_until REAL, external_id TEXT, url TEXT, error TEXT,
                PRIMARY KEY (brand_id, post_id, channel_id)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS photo_approvals (
                brand_id TEXT NOT NULL, post_id TEXT NOT NULL, actor TEXT NOT NULL,
                approved_at REAL NOT NULL, PRIMARY KEY (brand_id, post_id)
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS photo_plans_due ON photo_plans(cancelled, scheduled_at)")


    def approve(self, brand_id: str, post_ids: list[str], actor: str, now: datetime) -> None:
        """Record approval of immutable imported content, never a dispatch by itself."""
        if not actor or not post_ids or len(set(post_ids)) != len(post_ids):
            raise PhotoScheduleError("invalid_approval")
        timestamp = utc_timestamp(now)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for post_id in post_ids:
                key = (brand_id, post_id)
                if db.execute("SELECT 1 FROM photo_drafts WHERE brand_id=? AND id=?", key).fetchone() is None:
                    raise PhotoScheduleError("draft_not_found")
                db.execute(
                    "INSERT INTO photo_approvals VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(brand_id,post_id) DO NOTHING", (*key, actor, timestamp),
                )

    def schedule(self, brand_id: str, post_ids: list[str], destinations: list[Destination],
                 scheduled_at: datetime, now: datetime, *, approval_required: bool = True) -> None:
        """Atomic batch scheduling. The caller must enforce brand policy and exact credentials."""
        timestamp = utc_timestamp(scheduled_at)
        if timestamp <= utc_timestamp(now):
            raise PhotoScheduleError("future_time_required")
        if not post_ids or len(set(post_ids)) != len(post_ids):
            raise PhotoScheduleError("invalid_draft_ids")
        if (not destinations or len({d.channel_id for d in destinations}) != len(destinations)
                or any(d.platform not in {"facebook", "instagram"} for d in destinations)):
            raise PhotoScheduleError("invalid_channels")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for post_id in post_ids:
                key = (brand_id, post_id)
                if db.execute("SELECT 1 FROM photo_drafts WHERE brand_id=? AND id=?", key).fetchone() is None:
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

    def claim(self, now: datetime, *, lease_seconds: int = 900) -> list[Delivery]:
        """Claim every pending target of one due post atomically; crash expiry is unknown, not retry."""
        if lease_seconds < 1:
            raise PhotoScheduleError("invalid_lease")
        timestamp = utc_timestamp(now)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE photo_deliveries SET status='unknown', lease_until=NULL, error='lease_expired' "
                       "WHERE status='sending' AND lease_until <= ?", (timestamp,))
            post = db.execute(
                "SELECT p.brand_id, p.post_id, f.text, f.photo FROM photo_plans p "
                "JOIN photo_drafts f ON p.brand_id=f.brand_id AND p.post_id=f.id "
                "WHERE p.cancelled=0 AND p.scheduled_at<=? AND EXISTS (SELECT 1 FROM photo_deliveries d "
                "WHERE p.brand_id=d.brand_id AND p.post_id=d.post_id AND d.status='pending') "
                "ORDER BY p.scheduled_at, p.brand_id, p.post_id LIMIT 1", (timestamp,),
            ).fetchone()
            if post is None:
                return []
            key = (post["brand_id"], post["post_id"])
            result = []
            for item in db.execute(
                "SELECT channel_id, platform, target FROM photo_deliveries "
                "WHERE brand_id=? AND post_id=? AND status='pending' ORDER BY channel_id", key,
            ).fetchall():
                attempt = uuid4().hex
                db.execute(
                    "UPDATE photo_deliveries SET status='sending', attempt=?, lease_until=? "
                    "WHERE brand_id=? AND post_id=? AND channel_id=?",
                    (attempt, timestamp + lease_seconds, *key, item["channel_id"]),
                )
                result.append(Delivery(*key, item["channel_id"], item["platform"], item["target"],
                                       attempt, post["text"], post["photo"]))
            return result

    def finish(self, delivery: Delivery, status: str, *, external_id: str | None = None,
               url: str | None = None, error: str | None = None) -> bool:
        """Fence stale receipts; accept a late result while its unchanged attempt is still unknown."""
        if status not in {"published", "failed", "unknown"} or (status == "published" and not external_id):
            raise PhotoScheduleError("invalid_receipt")
        with self._connect() as db:
            return bool(db.execute(
                "UPDATE photo_deliveries SET status=?, external_id=?, url=?, error=?, lease_until=NULL "
                "WHERE brand_id=? AND post_id=? AND channel_id=? AND attempt=? AND status IN ('sending','unknown')",
                (status, external_id, url, error, delivery.brand_id, delivery.post_id, delivery.channel_id,
                 delivery.attempt),
            ).rowcount)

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
                "UPDATE photo_deliveries SET status='pending', attempt=NULL, error=NULL "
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
