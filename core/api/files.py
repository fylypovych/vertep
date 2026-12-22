"""Web UI file operations for #651. Domain-owned writes fail closed until the
corresponding module has a metadata transaction; never edit references or
Knowledge behind Characters' back.
"""
from __future__ import annotations

import errno
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from core import file_store, shared_storage
from core.first_run import config_root
from core.module.gateway import audit
from core.share_settings import _brand_folders

router = APIRouter(prefix="/api/files")
_ERRORS = {403: "Доступ заборонено", 404: "Файл або теку не знайдено", 409: "Назву вже зайнято або тека не порожня",
           507: "Недостатньо вільного місця"}


def _identity(request: Request):
    identity = getattr(request.state, "vertep_identity", None)
    if not identity or identity[1] not in {"admin", "moderator"}:
        raise HTTPException(403, "Доступ заборонено")
    return identity


def _root(request, scope: str, path: str, *, write=False):
    actor, role = _identity(request)
    names = file_store.parts(path)
    if scope in {"config", "tls"}:
        if role != "admin" or write:
            raise PermissionError
        from os import getenv
        root = config_root() if scope == "config" else Path(getenv("TLS_ROOT", "/data/tls"))
        return root, names
    if scope != "share":
        raise PermissionError
    allowed = {"library", "knowledge", "ai", "tmp_work", "inbox", "system"}
    if names and names[0] not in allowed:
        raise PermissionError
    if role == "moderator":
        if names and names[0] != "library":
            raise PermissionError
        if len(names) >= 2:
            brands = getattr(request.state, "vertep_brands", ()) or ()
            folders = _brand_folders()
            if names[1] not in {folder for brand in brands for folder in folders.get(brand, [])}:
                raise PermissionError
        if write and len(names) < 3:
            raise PermissionError
    if write:
        if not names or len(names) == 1:
            raise PermissionError
        # The old and new Characters/Brands stores must never diverge as a
        # consequence of a raw file-manager request. Do not rename their parent
        # directories either. Until coordinated cutover, these are read-only.
        if (names[0] == "knowledge"
                or names[0] == "library" and (
                    len(names) < 4 or "references" in names or names[-1] == "brand.json"
                )
                or names[:2] == ("system", "sprites")):
            raise HTTPException(409, "Цими файлами керує модуль, змінити їх тут не можна")
    return shared_storage.SHARE_ROOT, names


def _perform(request, action, scope, path, operation, *, write=False):
    actor, _ = _identity(request)
    try:
        root, names = _root(request, scope, path, write=write)
        # Audit before any data access; a failed audit must not expose contents.
        audit("files." + action, "started", actor=actor, scope=scope, path="/".join(names))
        result = operation(root, names)
    except HTTPException:
        audit("files." + action, "denied", actor=actor, scope=scope)
        raise
    except (ValueError, PermissionError):
        audit("files." + action, "denied", actor=actor, scope=scope)
        raise HTTPException(403, "Доступ заборонено") from None
    except OverflowError:
        audit("files." + action, "failed", actor=actor, scope=scope)
        raise HTTPException(413, "Файл перевищує дозволений розмір") from None
    except OSError as error:
        audit("files." + action, "failed", actor=actor, scope=scope)
        status = {errno.ENOENT: 404, errno.ENOTDIR: 404, errno.ELOOP: 403,
                  errno.ENOSPC: 507, errno.EEXIST: 409, errno.ENOTEMPTY: 409,
                  errno.EISDIR: 409, errno.EXDEV: 409}.get(error.errno, 500)
        raise HTTPException(status, _ERRORS.get(status, "Не вдалося виконати дію з файлом")) from None
    audit("files." + action, "allowed", actor=actor, scope=scope, path="/".join(names))
    return result


@router.get("")
def listing(request: Request, scope: str = "share", path: str = ""):
    _, role = _identity(request)

    def operation(root, names):
        entries = file_store.list_entries(root, names)
        if scope == "share" and not names:
            allowed = {"library"} if role == "moderator" else {"library", "knowledge", "ai", "tmp_work", "inbox", "system"}
            entries = [item for item in entries if item["name"] in allowed]
        if scope == "share" and names == ("library",) and role == "moderator":
            brands = getattr(request.state, "vertep_brands", ()) or ()
            folders = _brand_folders()
            allowed = {folder for brand in brands for folder in folders.get(brand, [])}
            entries = [item for item in entries if item["name"] in allowed]
        for item in entries:
            try:
                _root(request, scope, "/".join((*names, item["name"])), write=True)
                item["writable"] = True
            except (PermissionError, HTTPException, ValueError):
                item["writable"] = False
        return entries

    entries = _perform(request, "list", scope, path, operation)
    try:
        _root(request, scope, path, write=True)
        writable = True
    except (PermissionError, HTTPException, ValueError):
        # Inbox/AI/etc. roots are protected from deletion but may accept files.
        writable = scope == "share" and role == "admin" and path in {"inbox", "ai", "tmp_work", "system"}
    return JSONResponse({"entries": entries, "writable": writable,
                         "scopes": ["share", "config", "tls"] if role == "admin" else ["share"]},
                        headers={"Cache-Control": "no-store"})


@router.get("/download")
def download(request: Request, path: str = Query(...), scope: str = "share"):
    handle = _perform(request, "download", scope, path, file_store.open_download)

    def chunks():
        with handle:
            yield from iter(lambda: handle.read(1024 * 1024), b"")

    return StreamingResponse(chunks(), media_type="application/octet-stream", background=BackgroundTask(handle.close),
                             headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(path.split("/")[-1], safe=""),
                                      "Cache-Control": "no-store"})


@router.post("/upload")
def upload(request: Request, path: str, file: UploadFile = File(...)):
    def operation(root, names):
        stage = root / "tmp_work" / "tmp"
        # Do not silently fall back to the abandoned staging path. Create the
        # approved layout descriptor-relatively without following links.
        for folder in (("tmp_work",), ("tmp_work", "tmp")):
            try:
                file_store.mkdir(root, folder)
            except FileExistsError:
                pass
            with file_store.directory(root, folder):
                pass
        return file_store.upload(root, names, file.file, stage)
    return _perform(request, "upload", "share", path, operation, write=True)


class FileAction(BaseModel):
    path: str
    name: str | None = None


@router.post("/mkdir")
def mkdir(request: Request, body: FileAction):
    return _perform(request, "mkdir", "share", body.path, file_store.mkdir, write=True)


@router.post("/delete")
def delete(request: Request, body: FileAction):
    return _perform(request, "delete", "share", body.path, file_store.remove, write=True)


@router.post("/rename")
def rename(request: Request, body: FileAction):
    def operation(root, names):
        if not body.name or len(file_store.parts(body.name)) != 1:
            raise ValueError
        _root(request, "share", "/".join((*names[:-1], body.name)), write=True)
        return file_store.rename(root, names, body.name)
    return _perform(request, "rename", "share", body.path, operation, write=True)
