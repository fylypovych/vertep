"""Persistent drafts for imported, ready-made Publisher photo posts."""

from contextlib import contextmanager, closing
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import sqlite3
from uuid import uuid4

from base64 import b64encode
from io import BytesIO

from PIL import Image

from .photo_post_import import ImportRow, parse_photo_import


class PhotoPostStore:
    """Publisher draft storage. Uniqueness is scoped to the owning brand."""

    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _connect(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.row_factory = sqlite3.Row
            self._create_tables(db)
            yield db

    def _create_tables(self, db):
        db.execute("""
            CREATE TABLE IF NOT EXISTS photo_drafts (
                brand_id TEXT NOT NULL, id TEXT NOT NULL,
                text TEXT NOT NULL, filename TEXT NOT NULL,
                photo BLOB NOT NULL, imported_at TEXT NOT NULL,
                PRIMARY KEY (brand_id, id)
            )
        """)

    def known(self, brand_id: str) -> set[str]:
        if not self.path.is_file():
            return set()
        with self._connect() as db:
            return {row[0] for row in db.execute(
                "SELECT id FROM photo_drafts WHERE brand_id = ?", (brand_id,)
            )}

    def save(self, brand_id: str, rows: list[ImportRow]) -> set[str]:
        now = datetime.now(timezone.utc).isoformat()
        added = set()
        with self._connect() as db:
            for row in rows:
                if row.status != "ready" or row.photo is None:
                    continue
                count = db.execute(
                    "INSERT INTO photo_drafts VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    (brand_id, row.key, row.text, row.filename, row.photo, now),
                ).rowcount
                if count:
                    added.add(row.key)
        return added

    def add(self, brand_id: str, row: ImportRow) -> str:
        """Save one post and return its ID; repeating the same request returns the same draft."""
        if not self.save(brand_id, [row]) and self.photo(brand_id, row.key) != row.photo:
            # The ID is taken by a draft whose photo was replaced since: this is another post.
            row = replace(row, key=sha256(uuid4().bytes).hexdigest())
            self.save(brand_id, [row])
        return row.key

    def list(self, brand_id: str) -> list[dict]:
        with self._connect() as db:
            return [dict(row, state="draft", scheduled_at=None, channels=[])
                    for row in db.execute(
                        "SELECT id, brand_id, text, filename, imported_at FROM photo_drafts "
                        "WHERE brand_id = ? ORDER BY imported_at DESC, id LIMIT 1000", (brand_id,)
                    )]

    def photo(self, brand_id: str, draft_id: str) -> bytes | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT photo FROM photo_drafts WHERE brand_id = ? AND id = ?", (brand_id, draft_id),
            ).fetchone()
            return row[0] if row is not None else None

    @staticmethod
    def draft_content(db, brand_id: str, draft_id: str):
        return db.execute(
            "SELECT text, photo FROM photo_drafts WHERE brand_id=? AND id=?", (brand_id, draft_id)
        ).fetchone()

    @staticmethod
    def draft_exists(db, brand_id: str, draft_id: str) -> bool:
        return db.execute(
            "SELECT 1 FROM photo_drafts WHERE brand_id=? AND id=?", (brand_id, draft_id)
        ).fetchone() is not None


def _thumbnail(photo: bytes) -> str:
    with Image.open(BytesIO(photo), formats=["JPEG"]) as image:
        image.thumbnail((128, 128))
        output = BytesIO()
        image.convert("RGB").save(output, "JPEG", quality=60)
    return b64encode(output.getvalue()).decode("ascii")


def process_import(posts: PhotoPostStore, brand_id: str, document: bytes, images: bytes, save: bool) -> dict:
    rows = parse_photo_import(document, images, posts.known(brand_id))
    added = posts.save(brand_id, rows) if save else set()
    public_rows = []
    thumbnails: dict[int, str] = {}
    for row in rows:
        status = "duplicate" if save and row.status == "ready" and row.key not in added else row.status
        item = {"key": row.key, "text": row.text, "filename": row.filename,
                "status": status, "error": row.error}
        if not save and row.status == "ready" and row.photo is not None:
            photo_key = id(row.photo)
            if photo_key not in thumbnails:
                thumbnails[photo_key] = _thumbnail(row.photo)
            item["thumbnail_base64"] = thumbnails[photo_key]
        public_rows.append(item)
    return {
        "rows": public_rows,
        "ready_count": sum(row["status"] == "ready" for row in public_rows),
        "duplicate_count": sum(row["status"] == "duplicate" for row in public_rows),
        "error_count": sum(row["status"] == "error" for row in public_rows),
        "committed": save,
        "draft_ids": sorted(added),
    }
