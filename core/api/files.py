"""Web UI shared-file operations. Managed writes are owned by Characters.

Root and exact-path authorization apply before bytes are read or changed.
"""
from __future__ import annotations

import base64
import errno
import io
import os
import re
from pathlib import Path
from urllib.parse import quote

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.serialization import Encoding
from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from core import book_info, file_store, shared_storage
from core.first_run import config_root
from core.module.gateway import audit
from core.request_limit import max_file_bytes, max_knowledge_bytes
from core.share_settings import _brand_folders
from core.configuration import SAFE_ID
from .characters import _call, _segment

router = APIRouter(prefix="/api/files")
_SYSTEM_SCOPES = frozenset({"opt", "config", "tls"})
# These are appliance credentials, not files that the Web UI should serve.
# Match components (including temporary/rotation copies), not just the final
# extension; the same policy applies through either mapped system root.
_SECRET_COMPONENT = re.compile(
    r"(?:^|[.])(?:env|key|password|passphrase|token|secret|secrets|p12|pfx|pkcs12|jks|keystore)(?:[.~]|$)",
    re.IGNORECASE,
)
_SECRET_RECORD = re.compile(
    r"^\.*(?:node-credentials\.json|users\.json|installation\.json|node-registry\.json|"
    r"lab-connection\.json|accounts\.json|smbpasswd|bootstrap-secrets\.json|"
    r"secrets\.json|secrets\.enc\.json|application-module-tokens|local-worker-enrollment\.json|"
    # Unencrypted backup parts carry the whole config or database.
    r"(?:core-config|application|storage|config)\.tar|postgres\.sql|redis\.rdb|id_rsa|id_ed25519|\.netrc)(?:[.~]|$)",
    re.IGNORECASE,
)


# Runtime-supported overrides can place these secrets under a custom basename.
_SECRET_FILE_ENV = (
    "SECRET_STORE_PASSPHRASE_FILE", "POSTGRES_PASSWORD_FILE",
    "REDIS_PASSWORD_FILE", "LAB_IDENTITY_KEY_FILE",
    "PHOTO_POST_MEDIA_SIGNING_KEY_FILE", "NODE_CA_KEY_PATH", "CORE_KEY_PATH",
)


def _absolute(path):
    return Path(os.path.abspath(path))


def _system_aliases(path):
    """Known mount aliases, without walking or resolving untrusted symlinks."""
    path = _absolute(path)
    install = _absolute(os.getenv("VERTEP_INSTALL_ROOT", "/opt/vertep"))
    aliases = {path}
    for actual, alias in ((_absolute(config_root()), install / "config"),
                          (_absolute(os.getenv("TLS_ROOT", "/data/tls")), install / "tls")):
        if path.is_relative_to(actual):
            aliases.add(alias / path.relative_to(actual))
        if path.is_relative_to(alias):
            aliases.add(actual / path.relative_to(alias))
    return aliases


def _private_system_path(root, names):
    if any(_SECRET_COMPONENT.search(name) or _SECRET_RECORD.search(name) for name in names):
        return True
    # The Worker hands module tokens to the host through this request file.
    if any(parent == "application-modules" and name.lstrip(".").startswith("request.")
           for parent, name in zip(names, names[1:])):
        return True
    candidates = _system_aliases(root.joinpath(*names))
    return any(candidates & _system_aliases(value)
               for key in _SECRET_FILE_ENV if (value := os.getenv(key)))

_ERRORS = {403: "Доступ заборонено", 404: "Файл або теку не знайдено", 409: "Назву вже зайнято або тека не порожня",
           507: "Недостатньо вільного місця"}


def _identity(request: Request):
    identity = getattr(request.state, "vertep_identity", None)
    if not identity or identity[1] not in {"admin", "moderator"}:
        raise HTTPException(403, "Доступ заборонено")
    return identity


def _managed(names):
    """Return the domain identity without trusting a client-supplied brand."""
    if len(names) >= 2 and names[0] == "knowledge":
        if len(names) > 3 or not SAFE_ID.fullmatch(names[1]):
            raise PermissionError
        return names[1], "knowledge", names[2] if len(names) == 3 else None
    if len(names) >= 4 and names[0] == "library" and names[3] == "references":
        if len(names) > 5 or not SAFE_ID.fullmatch(names[2]):
            raise PermissionError
        return names[2], "references", names[4] if len(names) == 5 else None
    return None


def _managed_call(request, names, action, **payload):
    character, kind, filename = _managed(names)
    _, role = _identity(request)
    profile = _call(request, "GET", f"/characters/{_segment(character)}")
    if not isinstance(profile, dict) or profile.get("id") != character:
        raise PermissionError
    owner = profile.get("owner_brand_id")
    if not isinstance(owner, str) or not SAFE_ID.fullmatch(owner):
        raise PermissionError
    if kind == "references" and names[1] not in _brand_folders().get(owner, []):
        raise PermissionError
    brands = getattr(request.state, "vertep_brands", ()) or ()
    if role == "admin" or owner in brands:
        candidates = [owner]
    elif kind == "knowledge" and brands and profile.get("active"):
        # Never choose an arbitrary foreign brand or retry a mutation. Let the
        # module authorize each user's actual collaboration before selecting it.
        candidates = sorted(brand for brand in brands if SAFE_ID.fullmatch(brand))
    else:
        raise PermissionError
    route = f"/characters/{_segment(character)}/managed-files"
    access = {"action": "access", "kind": kind,
              "filename": None if action == "upload" else filename}
    for brand in candidates:
        try:
            allowed = _call(request, "POST", route, params={"brand_id": brand}, json_body=access)
        except HTTPException as error:
            if error.status_code in {403, 404} and len(candidates) > 1:
                continue
            raise
        if not isinstance(allowed, dict) or allowed.get("allowed") is not True:
            continue
        if action == "access":
            return allowed
        return _call(request, "POST", route, params={"brand_id": brand},
                     json_body={"action": action, "kind": kind, "filename": filename, **payload})
    raise PermissionError


def _root(request, scope: str, path: str, *, write=False, action=None):
    _, role = _identity(request)
    names = file_store.parts(path)
    if scope in _SYSTEM_SCOPES:
        if role != "admin" or write:
            raise PermissionError
        root = {"opt": Path(os.getenv("VERTEP_INSTALL_ROOT", "/opt/vertep")),
                "config": config_root(), "tls": Path(os.getenv("TLS_ROOT", "/data/tls"))}[scope]
        if _private_system_path(root, names):
            raise PermissionError
        return root, names
    if scope != "share":
        raise PermissionError
    allowed = {"library", "knowledge", "ai", "tmp_work", "inbox", "system"}
    if names and names[0] not in allowed:
        raise PermissionError
    managed = _managed(names)
    if role == "moderator":
        if names and names[0] not in {"library", "knowledge"}:
            raise PermissionError
        if names and names[0] == "library" and len(names) >= 2:
            brands = getattr(request.state, "vertep_brands", ()) or ()
            folders = _brand_folders()
            if names[1] not in {folder for brand in brands for folder in folders.get(brand, [])}:
                raise PermissionError
        if managed and not write:
            _managed_call(request, names, "access")
    if write:
        if not names or len(names) == 1:
            raise PermissionError
        if managed:
            # Domain directory entries are not movable/deletable and new files
            # must be registered by the module, not written to disk behind it.
            if action == "mkdir" or managed[2] is None and action != "contents":
                raise HTTPException(409, "Цими файлами керує модуль, змінити їх тут не можна")
            if action in {"upload", "delete", "rename", "contents", "entry"}:
                # Actual mutation rechecks permissions inside the module.
                access_names = names[:-1] if action == "upload" else names
                _managed_call(request, access_names, "access")
            return shared_storage.SHARE_ROOT, names
        if names[0] == "library" and (len(names) < 4 or names[-1] == "brand.json"):
            raise HTTPException(409, "Цими файлами керує модуль, змінити їх тут не можна")
    return shared_storage.SHARE_ROOT, names



# A certificate may be a PEM chain or DER, but it must never contain trailing
# data (including a private key). Validate a bounded snapshot and serve that
# same snapshot: reopening or streaming a mutable file would undo the check.
_TLS_CERT_LIMIT = 1024 * 1024
_PEM_CERT = re.compile(
    rb"-----BEGIN CERTIFICATE-----\r?\n(?:[A-Za-z0-9+/=]+\r?\n)+-----END CERTIFICATE-----"
)


def _tls_path(root, names):
    path = Path(os.path.abspath(root.joinpath(*names)))
    # Compose exposes ./tls both directly and under the read-only installation
    # root. The alternate scope must not bypass the certificate-only policy.
    install = Path(os.getenv("VERTEP_INSTALL_ROOT", "/opt/vertep"))
    # PKI has the same certificate-only policy through the config mount and
    # installation alias. Never trust a PEM/CRT extension as proof of content.
    tls_roots = (
        Path(os.getenv("TLS_ROOT", "/data/tls")),
        install / "tls",
        Path("/opt/vertep/tls"),
        config_root() / "pki",
        config_root() / "tls",
        install / "config" / "pki",
        install / "config" / "tls",
    )
    return any(path.is_relative_to(Path(os.path.abspath(tls_root))) for tls_root in tls_roots)


def _certificate_bytes(data):
    if not data or len(data) > _TLS_CERT_LIMIT:
        raise PermissionError
    try:
        # Match every PEM block, with only whitespace between and around them.
        # A parser alone may silently ignore non-certificate PEM blocks.
        if data.lstrip().startswith(b"-----BEGIN "):
            end = 0
            found = False
            for match in _PEM_CERT.finditer(data):
                if data[end:match.start()].strip():
                    raise PermissionError
                encoded = b"".join(match.group().splitlines()[1:-1])
                der = base64.b64decode(encoded, validate=True)
                if (base64.b64encode(der) != encoded
                        or x509.load_der_x509_certificate(der).public_bytes(Encoding.DER) != der):
                    raise PermissionError
                found = True
                end = match.end()
            if not found or data[end:].strip():
                raise PermissionError
        elif x509.load_der_x509_certificate(data).public_bytes(Encoding.DER) != data:
            raise PermissionError
    except (ValueError, UnsupportedAlgorithm):
        raise PermissionError from None
    return data


def _certificate_file(root, names):
    if _tls_path(root, names):
        return True
    # Outside PKI/TLS, a system file with a certificate extension must also
    # be a public certificate, not a private key or a mixed PEM bundle.
    system_roots = (Path(os.getenv("VERTEP_INSTALL_ROOT", "/opt/vertep")), config_root())
    return (bool(names) and Path(names[-1]).suffix.lower() in {".crt", ".pem"}
            and any(Path(os.path.abspath(root)) == Path(os.path.abspath(candidate))
                    for candidate in system_roots))


def _open_visible_file(root, names):
    if not _certificate_file(root, names):
        return file_store.open_download(root, names)
    if not names or Path(names[-1]).suffix.lower() not in {".crt", ".pem"}:
        raise PermissionError
    with file_store.open_download(root, names) as handle:
        return io.BytesIO(_certificate_bytes(handle.read(_TLS_CERT_LIMIT + 1)))


def _perform(request, action, scope, path, operation, *, write=False):
    actor, _ = _identity(request)
    try:
        names = file_store.parts(path)
        # Audit before any data access, including the module authorization lookup;
        # a failed audit must not expose contents.
        audit("files." + action, "started", actor=actor, scope=scope, path="/".join(names))
        root, names = _root(request, scope, path, write=write, action=action)
        result = operation(root, names)
    except HTTPException as error:
        audit("files." + action, "denied", actor=actor, scope=scope)
        if error.status_code >= 500:
            raise HTTPException(error.status_code, "Модуль або сховище недоступні") from None
        if error.status_code in {403, 404}:
            raise HTTPException(error.status_code, _ERRORS[error.status_code]) from None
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
            allowed = {"library", "knowledge"} if role == "moderator" else {"library", "knowledge", "ai", "tmp_work", "inbox", "system"}
            entries = [item for item in entries if item["name"] in allowed]
        if scope == "share" and names == ("library",) and role == "moderator":
            brands = getattr(request.state, "vertep_brands", ()) or ()
            folders = _brand_folders()
            allowed = {folder for brand in brands for folder in folders.get(brand, [])}
            entries = [item for item in entries if item["name"] in allowed]
        visible = []
        for item in entries:
            child_names = (*names, item["name"])
            child = "/".join(child_names)
            if scope in _SYSTEM_SCOPES and _private_system_path(root, child_names):
                continue
            if not item["directory"] and _certificate_file(root, child_names):
                try:
                    with _open_visible_file(root, child_names):
                        pass
                except (OSError, ValueError):
                    continue
            if role == "moderator" and scope == "share" and names[:1] == ("knowledge",):
                try:
                    _root(request, scope, child)
                except (PermissionError, ValueError):
                    continue
                except HTTPException as error:
                    if error.status_code in {403, 404}:
                        continue
                    raise
            visible.append(item)
            try:
                _root(request, scope, child, write=True, action="entry")
                item["writable"] = True
            except (PermissionError, HTTPException, ValueError):
                item["writable"] = False
        return visible

    entries = _perform(request, "list", scope, path, operation)
    try:
        _root(request, scope, path, write=True, action="contents")
        writable = True
    except (PermissionError, HTTPException, ValueError):
        # Inbox/AI/etc. roots are protected from deletion but may accept files.
        writable = scope == "share" and role == "admin" and path in {"inbox", "ai", "tmp_work", "system"}
    return JSONResponse({"entries": entries, "writable": writable,
                         "mkdir_allowed": writable and not (scope == "share" and _managed(file_store.parts(path))),
                         "scopes": ["share", "opt", "config", "tls"] if role == "admin" else ["share"]},
                        headers={"Cache-Control": "no-store"})


@router.get("/download")
def download(request: Request, path: str = Query(...), scope: str = "share"):
    handle = _perform(request, "download", scope, path, _open_visible_file)

    def chunks():
        with handle:
            yield from iter(lambda: handle.read(1024 * 1024), b"")

    return StreamingResponse(chunks(), media_type="application/octet-stream", background=BackgroundTask(handle.close),
                             headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(path.split("/")[-1], safe=""),
                                      "Cache-Control": "no-store"})


@router.get("/book")
def book(request: Request, path: str = Query(...), scope: str = "share"):
    """Title data and a small cover of one document, for the library view."""
    extension = path.rsplit(".", 1)[-1].lower()
    if extension not in book_info.EXTENSIONS:
        raise HTTPException(415, "Для цього формату немає даних книги")
    with _perform(request, "preview", scope, path, _open_visible_file) as handle:
        return JSONResponse(book_info.read(handle, extension), headers={"Cache-Control": "no-store"})


@router.post("/upload")
def upload(request: Request, path: str, file: UploadFile = File(...), scope: str = "share"):
    def operation(root, names):
        managed = _managed(names)
        if managed:
            limit = 10 * 1024 * 1024 if managed[1] == "references" else max_knowledge_bytes()
            data = file.file.read(limit + 1)
            if not data or len(data) > limit:
                raise OverflowError
            return _managed_call(request, names, "upload", data_base64=base64.b64encode(data).decode("ascii"))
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
        return file_store.upload(root, names, file.file, stage, max_file_bytes())
    return _perform(request, "upload", scope, path, operation, write=True)


class FileAction(BaseModel):
    path: str
    name: str | None = None
    scope: str = "share"


@router.post("/mkdir")
def mkdir(request: Request, body: FileAction):
    return _perform(request, "mkdir", body.scope, body.path, file_store.mkdir, write=True)


@router.post("/delete")
def delete(request: Request, body: FileAction):
    def operation(root, names):
        if _managed(names):
            return _managed_call(request, names, "delete")
        return file_store.remove(root, names)
    return _perform(request, "delete", body.scope, body.path, operation, write=True)


@router.post("/rename")
def rename(request: Request, body: FileAction):
    def operation(root, names):
        if not body.name or len(file_store.parts(body.name)) != 1:
            raise ValueError
        if _managed(names):
            return _managed_call(request, names, "rename", name=body.name)
        _root(request, "share", "/".join((*names[:-1], body.name)), write=True, action="rename")
        return file_store.rename(root, names, body.name)
    return _perform(request, "rename", body.scope, body.path, operation, write=True)
