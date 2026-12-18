"""Persistent drafts for imported, ready-made Publisher photo posts."""

from contextlib import contextmanager, closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from .photo_post_import import ImportRow


class PhotoPostStore:
    """A local CORE-only ledger. Uniqueness is scoped to the owning brand."""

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
