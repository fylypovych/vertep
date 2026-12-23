"""Copy legacy module files into shared storage without destroying rollback data.

Run only as a coordinated maintenance step while no character mutations execute.
The metadata switch is a single PostgreSQL transaction, after all receipts have
been checked. Failed attempts retain both the old files and any verified
immutable copies; retrying the same bytes is safe.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from . import characters_logic as cl, file_storage


def _read_legacy(root: Path, components: tuple[str, ...], sha: str, size: int, limit: int) -> bytes:
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid legacy Characters root")
    path = root
    for part in components:
        if not part or part in {".", ".."} or Path(part).name != part or "\\" in part:
            raise ValueError("Invalid legacy file metadata")
        path = path / part
        if path.is_symlink():
            raise ValueError("Legacy file must not be a symlink")
    if not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size != size or size > limit:
        raise RuntimeError("Legacy file size or type mismatch")
    data = path.read_bytes()
    if len(data) != size or hashlib.sha256(data).hexdigest() != sha:
        raise RuntimeError("Legacy file checksum mismatch")
    return data


def _reference_name(data: bytes, digest: str) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = "png"
    elif data.startswith(b"\xff\xd8\xff"):
        ext = "jpg"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        ext = "webp"
    else:
        raise ValueError("Legacy reference format is unsupported")
    return digest[:16] + "." + ext


@file_storage.serialized
def migrate_character(root: Path, character: str, *, lifecycle: bool = False) -> dict:
    refs = cl.query("SELECT filename, sha256, size FROM character_references "
                    "WHERE character_id = %s AND storage_filename IS NULL ORDER BY filename", (character,))
    books = cl.query("SELECT source_id, file_path, sha256, size_bytes FROM character_knowledge_sources "
                     "WHERE character_id = %s AND file_path IS NOT NULL AND NOT shared_file ORDER BY source_id",
                     (character,))
    copied_refs = []
    copied_books = []
    for logical, sha, size in refs:
        data = _read_legacy(root, (character, "references", logical), sha, size, file_storage._LIMITS["references"])
        stored = _reference_name(data, sha)
        file_storage.put(character, "references", stored, data)
        file_storage.read(character, "references", stored, sha, size)
        copied_refs.append((stored, character, logical, sha, size))
    for source, old_path, sha, size in books:
        parts = tuple(old_path.split("/"))
        if len(parts) != 3 or parts[:2] != ("knowledge", "sources"):
            raise ValueError("Unknown legacy Knowledge path")
        data = _read_legacy(root, (character, *parts), sha, size, file_storage._LIMITS["knowledge"])
        filename = parts[-1]
        file_storage.put(character, "knowledge", filename, data)
        file_storage.read(character, "knowledge", filename, sha, size)
        copied_books.append((f"knowledge/{character}/{filename}", character, source, old_path, sha, size))
    with cl._connection_from_pool() as conn:
        old_autocommit = conn.autocommit
        conn.autocommit = False
        cursor = conn.cursor()
        try:
            if lifecycle:
                # The lifecycle role defaults to read-only while inactive. Only
                # this verified metadata transaction opts back into writes.
                cursor.execute("SET TRANSACTION READ WRITE")
            for args in copied_refs:
                cursor.execute("UPDATE character_references SET storage_filename = %s "
                               "WHERE character_id = %s AND filename = %s AND sha256 = %s AND size = %s "
                               "AND storage_filename IS NULL RETURNING filename", args)
                if cursor.fetchone() is None:
                    raise RuntimeError("Reference metadata changed during migration")
            for args in copied_books:
                cursor.execute("UPDATE character_knowledge_sources SET file_path = %s, shared_file = TRUE "
                               "WHERE character_id = %s AND source_id = %s AND file_path = %s "
                               "AND sha256 = %s AND size_bytes = %s AND NOT shared_file RETURNING source_id", args)
                if cursor.fetchone() is None:
                    raise RuntimeError("Knowledge metadata changed during migration")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            cursor.close()
            conn.autocommit = old_autocommit
    return {"references": len(copied_refs), "knowledge": len(copied_books)}

@file_storage.serialized
def migrate_all(root: Path) -> dict:
    """Fenced lifecycle migration: require every character's verified receipt.

    Old file bytes stay in their volume; the lifecycle's database snapshot
    restores legacy metadata if any character fails.
    """
    refs = books = 0
    for (character,) in cl.query("SELECT id FROM characters ORDER BY id"):
        result = migrate_character(root, character, lifecycle=True)
        refs += result["references"]
        books += result["knowledge"]
    return {"verified": True, "references": refs, "knowledge": books}
