"""Domain-owned file-manager mutations through Characters' bounded CORE transport."""
from __future__ import annotations

import base64
import hashlib
import uuid
from pathlib import Path
from urllib.error import HTTPError

from . import characters_logic as cl, file_storage
from .knowledge_logic import CharacterKnowledgeStore, KnowledgeError


def _access(store, character, kind, actor_brand, role):
    char = store._character_row(character)
    if role == "admin":
        return char
    if role != "moderator" or not actor_brand:
        raise KnowledgeError("Character file access denied", 403)
    if char["owner_brand_id"] == actor_brand:
        return char
    # Active generation is open across brands (#499), but the explicit
    # reciprocal Knowledge policy is required for cross-brand file access.
    # Do not revive the deprecated collaboration allowlist.
    if kind == "knowledge" and char["active"]:
        permitted = store.get_policy(character)["shared_with_characters"]
        for (own,) in cl.query("SELECT id FROM characters WHERE owner_brand_id=%s", (actor_brand,)):
            if own in permitted and character in store.get_policy(own)["shared_with_characters"]:
                return char
    raise KnowledgeError("Character file access denied", 403)



def _data(body, kind, filename):
    try:
        data = base64.b64decode(body.get("data_base64", ""), validate=True)
    except (ValueError, TypeError):
        raise KnowledgeError("Invalid file data", 422) from None
    if not 0 < len(data) <= file_storage._LIMITS[kind]:
        raise KnowledgeError("Managed file is empty or exceeds size limit", 413)
    if kind == "references":
        suffix = Path(filename).suffix.lower()
        valid = ((suffix == ".png" and data.startswith(b"\x89PNG\r\n\x1a\n"))
                 or (suffix in {".jpg", ".jpeg"} and data.startswith(b"\xff\xd8\xff"))
                 or (suffix == ".webp" and data[:4] == b"RIFF" and data[8:12] == b"WEBP"))
        if not valid:
            raise KnowledgeError("Reference content does not match image type", 422)
    return data


def _mutation(action, *args):
    try:
        return action(*args)
    except HTTPError as error:
        raise KnowledgeError("Managed storage operation failed", error.code) from None
    except ValueError as error:
        raise KnowledgeError(str(error), 422) from None


@file_storage.serialized
def execute(module, character, body, *, actor, actor_brand, actor_role):
    store = CharacterKnowledgeStore(module.characters_root)
    kind = body.get("kind")
    if kind not in {"knowledge", "references"}:
        raise KnowledgeError("Invalid managed file kind", 422)
    char = _access(store, character, kind, actor_brand, actor_role)
    action = body.get("action")
    filename = body.get("filename")
    if action == "access" and not filename:
        return {"allowed": True}
    if not file_storage.valid_filename(kind, filename):
        raise KnowledgeError("Invalid managed filename", 422)
    path = f"knowledge/{character}/{filename}"
    if kind == "knowledge":
        rows = cl.query("SELECT source_id, character_id, sha256, size_bytes FROM character_knowledge_sources "
                        "WHERE shared_file AND file_path = %s ORDER BY (character_id = %s) DESC", (path, character))
    else:
        rows = cl.query("SELECT filename, character_id, sha256, size FROM character_references "
                        "WHERE character_id = %s AND storage_filename = %s", (character, filename))
    if action == "access":
        if not rows:
            raise KnowledgeError("Managed file is not registered", 404)
        return {"allowed": True}
    if action not in {"upload", "delete", "rename"}:
        raise KnowledgeError("Invalid managed file action", 422)
    if action != "upload" and not rows:
        raise KnowledgeError("Managed file is not registered", 404)
    if rows and (any(row[2:] != rows[0][2:] for row in rows) or rows[0][1] != character):
        raise KnowledgeError("Inconsistent managed file metadata", 409)
    # A linked book may neither be deleted nor overwritten by a collaborator.
    # An owner/admin can update it with metadata for every linked source.
    if kind == "knowledge" and len(rows) > 1:
        if action == "delete":
            raise KnowledgeError("Knowledge file is linked to another source or character", 409)
        if actor_role != "admin" and actor_brand != char["owner_brand_id"]:
            raise KnowledgeError("Shared knowledge changes require its owner or administrator", 403)
    if action == "delete":
        if kind == "knowledge":
            result = store.apply_revocation(character, {"target_type": "source", "target_id": rows[0][0],
                              "action": "delete", "reason": "Deleted in file manager"},
                              actor=actor, actor_brand=actor_brand, actor_role=actor_role, _manager_authorized=True)
        else:
            for row in rows:
                module.delete_reference(character, char["owner_brand_id"], row[0])
            result = {}
        module._audit(character, "managed_file_delete", actor_brand, {"kind": kind, "filename": filename, "actor": actor})
        return {**result, "deleted": True}
    if action == "rename":
        name = body.get("name")
        if not file_storage.valid_filename(kind, name) or Path(name).suffix.lower() != Path(filename).suffix.lower():
            raise KnowledgeError("Managed file name must keep the original file type", 422)
        if name == filename:
            return {"renamed": True, "filename": filename}
        result = _mutation(file_storage.rename, character, kind, filename, name, rows[0][2])
        try:
            if kind == "knowledge":
                cl.execute("UPDATE character_knowledge_sources SET file_path=%s, updated_at=NOW() "
                           "WHERE shared_file AND file_path=%s", (f"knowledge/{character}/{name}", path))
            else:
                cl.execute("UPDATE character_references SET storage_filename=%s "
                           "WHERE character_id=%s AND storage_filename=%s", (name, character, filename))
        except Exception:
            file_storage.rename(character, kind, name, filename, rows[0][2])
            raise
        module._audit(character, "managed_file_rename", actor_brand, {"kind": kind, "filename": filename, "name": name, "actor": actor})
        return {**result, "filename": name}

    data = _data(body, kind, filename)
    digest = hashlib.sha256(data).hexdigest()
    old = file_storage.read(character, kind, filename, rows[0][2], rows[0][3]) if rows else None
    if old == data:
        return {"filename": filename, "sha256": digest, "size": len(data)}
    if kind == "references" and not rows:
        count = cl.query("SELECT COUNT(*) FROM character_references WHERE character_id=%s AND purpose='reference'", (character,))[0][0]
        if count >= 5:
            raise KnowledgeError("Maximum 5 references allowed", 409)
    receipt = _mutation(file_storage.replace, character, kind, filename, data, rows[0][2] if rows else None)
    try:
        if kind == "knowledge":
            source_type = {".txt": "text", ".md": "markdown", ".pdf": "pdf",
                           ".docx": "docx", ".html": "html"}[Path(filename).suffix.lower()]
            if rows:
                # Single atomic SQL statement: old extraction and approvals
                # are never exposed against the new digest. Worker results for
                # the previous sha are rejected by ingest_chunks.
                cl.execute(
                    "WITH changed AS (UPDATE character_knowledge_sources SET sha256=%s, size_bytes=%s, "
                    "version=version+1, page_count=0, rights_status='unverified', "
                    "quarantine_reason='File changed in file manager; verify rights again', "
                    "metadata=metadata || '{\"managed_replaced\": true}'::jsonb, updated_at=NOW() "
                    "WHERE shared_file AND file_path=%s RETURNING source_id), "
                    "removed AS (DELETE FROM character_knowledge_chunks WHERE source_id IN (SELECT source_id FROM changed)) "
                    "UPDATE character_knowledge_items SET status='deleted', content='[REDACTED]', "
                    "revocation_reason='Source changed in file manager', updated_at=NOW() "
                    "WHERE source_id IN (SELECT source_id FROM changed)", (digest, len(data), path))
                for _, other, _, _ in rows:
                    store._invalidate_cache(other)
                source_id = rows[0][0]
            else:
                source_id = f"src-{uuid.uuid4().hex[:12]}"
                cl.execute("INSERT INTO character_knowledge_sources (source_id,character_id,title,source_type,"
                           "sha256,rights_status,quarantine_reason,file_path,size_bytes,created_by,shared_file) "
                           "VALUES (%s,%s,%s,%s,%s,'unverified','Verify rights before extraction',%s,%s,%s,TRUE)",
                           (source_id, character, filename, source_type, digest, path, len(data), actor))
            receipt["source_id"] = source_id
        else:
            if rows:
                cl.execute("UPDATE character_references SET sha256=%s,size=%s "
                           "WHERE character_id=%s AND storage_filename=%s", (digest, len(data), character, filename))
            else:
                # A stable logical id survives subsequent storage renames and edits.
                logical = f"{digest[:16]}{Path(filename).suffix.lower()}"
                if cl.query("SELECT 1 FROM character_references WHERE character_id=%s AND filename=%s",
                            (character, logical)):
                    logical = f"{digest[:16]}-{uuid.uuid4().hex[:12]}{Path(filename).suffix.lower()}"
                cl.execute("INSERT INTO character_references (character_id,filename,sha256,size,storage_filename) "
                           "VALUES (%s,%s,%s,%s,%s)", (character, logical, digest, len(data), filename))
    except Exception:
        if old is None:
            file_storage.delete(character, kind, filename)
        else:
            file_storage.replace(character, kind, filename, old, digest)
        raise
    module._audit(character, "managed_file_upload", actor_brand, {"kind": kind, "filename": filename, "actor": actor})
    return {**receipt, "filename": filename}
