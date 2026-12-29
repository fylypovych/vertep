"""Narrow CORE-owned file transport for the Characters module (#651 A1).

The caller cannot provide a filesystem path or a brand scope. CORE resolves the
registered character through its module and generates the destination.
"""
from __future__ import annotations

import base64
import hashlib
import io
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from core import file_store, shared_storage
from core.module import gateway
from core.request_limit import FILE_LIMITS, MB

router = APIRouter(prefix="/api/modules/self/character-files")
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{1,63}")
_REF = re.compile(r"[a-f0-9]{16}\.(png|jpg|webp)")
_BOOK = re.compile(r"[a-z0-9][a-z0-9_-]{1,100}_v[0-9]+\.(txt|md|pdf|docx|html)")
def _valid_filename(kind: str, filename: str) -> bool:
    try:
        if len(file_store.parts(filename)) != 1 or filename.startswith("."):
            return False
    except ValueError:
        return False
    ext = filename.rsplit(".", 1)[-1].lower()
    return "." in filename and ext in (
        {"png", "jpg", "jpeg", "webp", "gif"} if kind == "references" else {"txt", "md", "pdf", "docx", "html"}
    )


# Transport ceiling, not the administrator's upload limit: files saved before the limit was lowered stay readable.
MAX = {"references": 10 * 1024 * 1024, "knowledge": FILE_LIMITS["max_knowledge_mb"][1] * MB}


class Upload(BaseModel):
    data_base64: str = Field(max_length=MAX["knowledge"] * 4 // 3 + 8)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


def _authorized(request, character, kind, filename, *, write=False):
    registry = gateway._registry()
    migration = (gateway.character_migration_caller(request, registry)
                 if request.method in {"GET", "POST"} else None)
    caller = migration or gateway._caller_module(request, registry)
    if (caller is None or caller.module_id != "characters"
            or "characters.files" not in caller.manifest.permissions):
        gateway.audit("module.character_files", "denied", module=getattr(caller, "module_id", None))
        raise HTTPException(403, "Characters file storage permission required")
    if not _ID.fullmatch(character) or not _valid_filename(kind, filename):
        raise HTTPException(422, "Invalid file identity")
    # Keep Characters authoritative; don't query its database or filesystem from CORE.
    answer = (gateway.character_migration_profile(migration, character) if migration
              else gateway.call_module("characters", "GET", "/characters/" + character))
    if not answer or answer[0] != 200 or not isinstance(answer[1], dict):
        raise HTTPException(404, "Character unavailable")
    profile = answer[1]
    brand = str(profile.get("owner_brand_id", ""))
    if not _ID.fullmatch(brand) or profile.get("id") != character:
        raise HTTPException(409, "Character owner unavailable")
    if kind == "references":
        from core.share_settings import storage_brand_folder
        names = ("library", storage_brand_folder(brand), character, "references", filename)
    else:
        names = ("knowledge", character, filename)
    gateway.audit("module.character_files", "started", module="characters", character=character,
                  kind=kind, filename=filename, write=write)
    return names


def _prepare(root, names):
    # Descriptor-relative directory creation, never traverse links.
    for index in range(1, len(names)):
        try:
            file_store.mkdir(root, names[:index])
        except FileExistsError:
            pass
        with file_store.directory(root, names[:index]):
            pass


@router.post("/{character}/{kind}/{filename}")
def put(request: Request, character: str, kind: Literal["references", "knowledge"],
        filename: str, upload: Upload):
    names = _authorized(request, character, kind, filename, write=True)
    if not (_REF if kind == "references" else _BOOK).fullmatch(filename):
        raise HTTPException(422, "Invalid canonical file identity")
    try:
        data = base64.b64decode(upload.data_base64, validate=True)
    except ValueError:
        raise HTTPException(422, "Invalid file data") from None
    if not 0 < len(data) <= MAX[kind]:
        raise HTTPException(413, "File size exceeds limit")
    if upload.sha256 != hashlib.sha256(data).hexdigest():
        raise HTTPException(422, "File checksum mismatch")
    if kind == "references" and not filename.startswith(upload.sha256[:16]):
        raise HTTPException(422, "Reference filename must match its checksum")
    root = shared_storage.SHARE_ROOT
    try:
        _prepare(root, names)
        _prepare(root, ("tmp_work", "tmp", "_"))
        try:
            result = file_store.upload(root, names, io.BytesIO(data), root / "tmp_work/tmp",
                                       limit=MAX[kind], overwrite=False)
        except FileExistsError:
            # Retry a verified identical upload, never overwrite a domain file.
            with file_store.open_download(root, names) as handle:
                existing = handle.read(MAX[kind] + 1)
            if existing != data:
                raise HTTPException(409, "Shared storage file already differs") from None
            result = {"sha256": upload.sha256, "size": len(existing)}
    except OSError:
        raise HTTPException(409, "Shared storage write failed") from None
    gateway.audit("module.character_files", "allowed", module="characters", character=character,
                  kind=kind, filename=filename)
    return {**result, "path": "/".join(names)}


@router.get("/{character}/{kind}/{filename}")
def get(request: Request, character: str, kind: Literal["references", "knowledge"], filename: str):
    names = _authorized(request, character, kind, filename)
    try:
        with file_store.open_download(shared_storage.SHARE_ROOT, names) as handle:
            data = handle.read(MAX[kind] + 1)
    except FileNotFoundError:
        raise HTTPException(404, "File not found") from None
    except OSError:
        raise HTTPException(409, "Shared storage read failed") from None
    if len(data) > MAX[kind]:
        raise HTTPException(413, "File size exceeds limit")
    gateway.audit("module.character_files", "allowed", module="characters", character=character,
                  kind=kind, filename=filename)
    return {"data_base64": base64.b64encode(data).decode(),
            "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "path": "/".join(names)}


@router.delete("/{character}/{kind}/{filename}")
def delete(request: Request, character: str, kind: Literal["references", "knowledge"], filename: str):
    names = _authorized(request, character, kind, filename, write=True)
    try:
        file_store.remove(shared_storage.SHARE_ROOT, names)
    except FileNotFoundError:
        pass
    except OSError:
        raise HTTPException(409, "Shared storage deletion failed") from None
    gateway.audit("module.character_files", "allowed", module="characters", character=character,
                  kind=kind, filename=filename)
    return {"deleted": True}


class ManagedUpload(Upload):
    expected_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class Rename(BaseModel):
    name: str
    expected_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


def _verify_existing(root, names, expected, limit):
    try:
        with file_store.open_download(root, names) as handle:
            existing = handle.read(limit + 1)
    except FileNotFoundError:
        if expected is not None:
            raise HTTPException(409, "Managed storage file is missing") from None
        return
    if expected is None or len(existing) > limit or hashlib.sha256(existing).hexdigest() != expected:
        raise HTTPException(409, "Managed storage file already differs")


@router.put("/{character}/{kind}/{filename}")
def replace(request: Request, character: str, kind: Literal["references", "knowledge"],
            filename: str, upload: ManagedUpload):
    """Manager mutation authorized by Characters against its registered metadata."""
    names = _authorized(request, character, kind, filename, write=True)
    try:
        data = base64.b64decode(upload.data_base64, validate=True)
    except ValueError:
        raise HTTPException(422, "Invalid file data") from None
    if not 0 < len(data) <= MAX[kind] or upload.sha256 != hashlib.sha256(data).hexdigest():
        raise HTTPException(422, "Invalid file size or checksum")
    root = shared_storage.SHARE_ROOT
    try:
        _prepare(root, names)
        _prepare(root, ("tmp_work", "tmp", "_"))
        _verify_existing(root, names, upload.expected_sha256, MAX[kind])
        result = file_store.upload(root, names, io.BytesIO(data), root / "tmp_work/tmp",
                                   limit=MAX[kind], overwrite=upload.expected_sha256 is not None)
    except OSError:
        raise HTTPException(409, "Managed storage write failed") from None
    gateway.audit("module.character_files", "allowed", module="characters", character=character,
                  kind=kind, filename=filename)
    return {**result, "path": "/".join(names)}


@router.patch("/{character}/{kind}/{filename}")
def rename(request: Request, character: str, kind: Literal["references", "knowledge"],
           filename: str, body: Rename):
    names = _authorized(request, character, kind, filename, write=True)
    if not _valid_filename(kind, body.name):
        raise HTTPException(422, "Invalid managed filename")
    root = shared_storage.SHARE_ROOT
    try:
        _verify_existing(root, names, body.expected_sha256, MAX[kind])
        file_store.rename(root, names, body.name)
    except OSError:
        raise HTTPException(409, "Managed storage rename failed") from None
    gateway.audit("module.character_files", "allowed", module="characters", character=character,
                  kind=kind, filename=filename)
    return {"renamed": True, "path": "/".join((*names[:-1], body.name))}
