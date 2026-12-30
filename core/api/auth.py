from __future__ import annotations

from core.first_run import configured_user
from core.first_run import is_configured
from core.photo_post_media import PHOTO_MEDIA_PREFIX, is_photo_media_request
from core.security import _authenticate_user
from core.security import _remember_share_password
from core.security import _session_token
from core.security import _valid_session
from core.security import account_avatar_png, save_account_avatar_png
from core.security import account_password_matches
from core.security import account_profile
from core.security import password_policy
from core.security import password_policy_violations
from core.security import profile_field_violations
from core.security import save_account_profile
from core.security import session_response
from core.security import session_ttl
from core.security import set_account_password
from core.state import logger
from core.state import request_windows
from core.state import setup_request_windows
from core.system_state import get_system_state
from core.system_state import operation_allowed
from datetime import datetime
from datetime import timezone
from fastapi.responses import JSONResponse
from fastapi import Request
from io import BytesIO
from PIL import Image, ImageOps, UnidentifiedImageError
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response
import base64
import base64 as basic64
import binascii
import hashlib
import hmac
import ipaddress
import json
import socket
import os
import re
import secrets
import time
from fastapi import APIRouter
router = APIRouter()

_SETUP_ALL_CLIENTS = "*all-clients*"
_TRUSTED_PROXY_CACHE: dict[str, tuple[float, set[str]]] = {}


def _trusted_proxy_addresses() -> set[str]:
    """Addresses of the reverse proxy whose ``X-Real-IP`` is trusted.

    ``TRUSTED_PROXY_HOSTS`` (default ``proxy``, the shipped compose service) lists
    host names, IPs or CIDRs; names are resolved and cached for a minute. When
    nothing resolves, no forwarded header is trusted.
    """
    entries = [item.strip() for item in os.getenv("TRUSTED_PROXY_HOSTS", "proxy").split(",") if item.strip()]
    addresses: set[str] = set()
    now = time.monotonic()
    for entry in entries:
        try:
            ipaddress.ip_network(entry, strict=False)
            addresses.add(entry)
            continue
        except ValueError:
            pass
        cached = _TRUSTED_PROXY_CACHE.get(entry)
        if cached and cached[0] > now:
            addresses |= cached[1]
            continue
        try:
            resolved = {info[4][0] for info in socket.getaddrinfo(entry, None)}
        except OSError:
            resolved = set()
        _TRUSTED_PROXY_CACHE[entry] = (now + 60, resolved)
        addresses |= resolved
    return addresses


def _is_trusted_proxy(peer: str) -> bool:
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return False
    for entry in _trusted_proxy_addresses():
        try:
            if address in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue
    return False


def _setup_client_identity(request) -> str:
    """The client a setup attempt is counted for (i.0.0.4.82).

    ``X-Real-IP`` is honoured only from the trusted proxy, which overwrites it with
    the TLS peer; from anyone else it is ignored, so a forged header cannot pick
    another client's bucket or escape its own.
    """
    peer = request.client.host if request.client else "unknown"
    forwarded = request.headers.get("x-real-ip", "").strip()
    if forwarded and _is_trusted_proxy(peer):
        try:
            return str(ipaddress.ip_address(forwarded))
        except ValueError:
            return peer
    return peer


def _https_request(request) -> bool:
    """HTTPS as seen by the browser: direct TLS or the proxy's X-Forwarded-Proto.

    The shipped proxy overwrites ``X-Forwarded-Proto``; a forged value can only
    add ``Secure``, which never weakens the cookie (i.0.0.4.82).
    """
    return (request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https")


class AdminAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        # The wizard is a web-v2 page, so it also needs the files of the built application.
        setup_route = (request.url.path == "/setup" or
                       request.url.path.startswith(("/api/setup", "/api/health")) or
                       (request.method == "GET" and not request.url.path.startswith("/api/")
                        and "." in request.url.path.rsplit("/", 1)[-1]))
        configured = is_configured()
        setup_progress = (request.method == "GET" and request.url.path == "/api/setup/module-progress"
                          and bool(request.headers.get("x-vertep-setup-token"))
                          and bool(os.getenv("SETUP_TOKEN_HASH")))
        if not configured and not setup_route:
            if request.url.path == "/":
                return Response(status_code=307, headers={"Location": "/setup"})
            return Response("Complete the First Run Wizard", 503,
                            {"Retry-After": "30", "X-Vertep-Setup": "required"})
        if (not configured and setup_route) or setup_progress:
            expected_setup = os.getenv("SETUP_TOKEN_HASH", "")
            if expected_setup and request.url.path.startswith("/api/setup"):
                # i.0.0.4.82: attempts are counted per real client (trusted proxy
                # X-Real-IP) plus one installation-wide ceiling.
                client = _setup_client_identity(request)
                window = setup_request_windows[client]
                shared = setup_request_windows[_SETUP_ALL_CLIENTS]
                timestamp = time.time()
                for attempts in (window, shared):
                    while attempts and attempts[0] < timestamp - 600:
                        attempts.popleft()
                expires = os.getenv("SETUP_TOKEN_EXPIRES_AT", "")
                try:
                    expired = bool(expires) and datetime.fromisoformat(
                        expires.replace("Z", "+00:00")) <= datetime.now(timezone.utc)
                except ValueError:
                    return Response("Setup token expiry configuration is invalid", 503)
                if expired:
                    return Response("Setup code has expired", 410)
                valid_setup_code = secrets.compare_digest(
                    hashlib.sha256(request.headers.get("x-vertep-setup-token", "").encode()).hexdigest(),
                    expected_setup)
                if not valid_setup_code:
                    if (len(window) >= int(os.getenv("SETUP_RATE_LIMIT_PER_10_MINUTES", "10"))
                            or len(shared) >= int(os.getenv("SETUP_RATE_LIMIT_GLOBAL_PER_10_MINUTES", "100"))):
                        return Response("Setup attempts are temporarily locked", 429, {"Retry-After": "600"})
                    window.append(timestamp)
                    shared.append(timestamp)
                    return Response("Invalid setup code", 401)
            return self._secure(await call_next(request))
        if request.method != "GET":
            path = request.url.path
            operating_state = get_system_state()
            state_name = operating_state.get("state")
            restore_heartbeat = (
                state_name == "RECOVERING"
                and request.method == "POST"
                and path == "/api/workers/heartbeat"
            )
            if (str(operating_state.get("operation_id") or "").startswith("restore:")
                    and state_name in {"MAINTENANCE", "RECOVERING"}
                    and path not in {"/api/system/state", "/api/session"}
                    and not restore_heartbeat
                    and not (path.startswith("/api/system/backups/") and "/restore" in path)):
                return self._secure(Response("Restore is in progress; writes are blocked", 423))
            operation = None
            if path in {"/api/jobs", "/api/jobs/from-scenario"} and request.method == "POST":
                operation = "create_job"
            elif path.startswith("/api/jobs"):
                operation = "mutate_job"
            elif (path.startswith("/api/nodes") and path != "/api/nodes/register"
                  and not re.fullmatch(r"/api/nodes/[a-z0-9-]+/(renew|token)", path)):
                operation = "node_control"
            elif path.startswith("/api/settings"):
                operation = "configuration"
            elif path.startswith("/api/system/modules"):
                operation = "configuration"
            elif path == "/api/system/update/drain":
                operation = None  # called by the agent while the system is already in MAINTENANCE
            elif path.startswith("/api/system/update"):
                operation = "update"
            elif path.startswith("/api/system/recovery"):
                operation = "recovery"
            elif path.startswith("/api/system/restart"):
                operation = "restart"
            elif path.startswith("/api/system/test"):
                operation = "test"
            elif path.startswith("/api/system/backups/") and "/restore" in path and request.method == "POST":
                operation = "restore"
            elif path.startswith("/api/system/backups") and request.method == "POST":
                operation = "backup"
            elif path.startswith("/api/system/models") and request.method in {"POST", "DELETE"}:
                operation = "model_pull"
            elif path.startswith("/api/models/text") and request.method in {"POST", "DELETE"}:
                operation = "model_pull"
            elif path.startswith(("/api/characters", "/api/files/", "/api/modules/self/character-files/")):
                operation = "resource_management"
            elif path.startswith("/api/brands"):
                operation = "resource_management"
            elif path.startswith("/api/workflows"):
                operation = "resource_management"
            elif path.startswith("/api/channels"):
                operation = "resource_management"
            if operation and not operation_allowed(operation):
                if operation == "create_job":
                    return JSONResponse({"detail": "Створення завдань тимчасово вимкнено поточним станом системи. Спробуйте пізніше.", "operation": operation}, 423)
                return Response(f"Operation {operation} is blocked by system state", 423)
        client = _setup_client_identity(request)
        window = request_windows[client]
        now = time.time()
        while window and window[0] < now - 60:
            window.popleft()
        if len(window) >= int(os.getenv("RATE_LIMIT_PER_MINUTE", "300")):
            return Response("Rate limit exceeded", 429)
        window.append(now)
        raw_content_length = request.headers.get("content-length")
        if raw_content_length is not None and raw_content_length.strip() != "":
            try:
                content_length = int(raw_content_length)
            except ValueError:
                return Response("Invalid Content-Length", 400)
            if content_length < 0:
                return Response("Invalid Content-Length", 400)
            from core.request_limit import max_request_bytes
            if content_length > max_request_bytes():
                return Response("Request too large", 413)
        password = os.getenv("ADMIN_PASSWORD", "")
        machine = ("/api/workers/heartbeat", "/api/tasks/claim", "/api/tasks/renew",
                   "/api/tasks/cancellations", "/api/tasks/result", "/api/logs/ingest",
                   "/api/node/status", "/lab-lease/v1/")
        worker_input = request.method == "GET" and re.fullmatch(r"/api/tasks/[^/]+/(inputs|character-references)/.+", request.url.path)
        worker_secrets = (
            request.method in {"GET", "PUT"}
            and bool(re.fullmatch(r"/api/tasks/[^/]+/secrets", request.url.path))
        )
        # Worker-only routes that check the node token themselves; exact paths and
        # methods, so no sibling admin route is opened (audit-1511 В1).
        worker_exact = ((request.method, request.url.path) in {
            ("GET", "/api/tasks/publisher-readiness"),
            ("POST", "/api/workers/model-progress"),
            ("POST", "/api/watchdog/report"),
            # The LAB bootstrap's one-time connection token is checked in core/lab_connection.py.
            ("POST", "/api/lab/connect")}
            or (request.method == "POST"
                and re.fullmatch(r"/api/nodes/[a-z0-9-]+/self-test", request.url.path)))
        # Module-token calls and the Worker token issue validate themselves in
        # core/module/gateway.py. Signed module UI files are code, like the
        # public Web UI bundle, and carry no data (digest-checked, audited).
        module_machine = ((request.url.path.startswith("/api/modules/") and request.headers.get("x-vertep-module-token"))
                          or (request.method == "POST" and request.url.path in {"/api/modules/token", "/api/modules/node-assignments"})
                          or (request.method == "GET" and request.url.path.startswith("/api/modules/ui/")))
        # #561: the LAB runs the real-test scenarios on the stand with its connection token only.
        lab_runner = False
        if request.url.path.startswith("/api/real-tests/") and request.headers.get("x-vertep-lab-token"):
            from ..lab_connection import lab_token_valid
            lab_runner = lab_token_valid(request.headers["x-vertep-lab-token"])
        if (lab_runner or module_machine or worker_input or worker_secrets or worker_exact or request.url.path.startswith(machine)
                or re.fullmatch(r"/api/nodes/[a-z0-9-]+/(renew|token)", request.url.path)):
            # Machine routes validate and bind the token to node_name themselves.
            # Keeping that check in one place also supports hashed per-worker tokens.
            response = await call_next(request)
            return self._secure(response)
        internal_key = os.getenv("INTERNAL_API_KEY", "")
        internal_update_routes = {"/api/status", "/api/system/update", "/api/system/update/check", "/api/system/update/run",
                                  "/api/system/update/readiness", "/api/system/update/drain", "/api/system/recovery/normal",
                                  "/api/system/restart", "/api/system/test",
                                  "/api/system/backups", "/api/system/state"}
        internal_actions = request.url.path.startswith("/api/nodes/") and request.url.path.endswith("/actions")
        # The Fleet self-calls (Telegram restart/system handlers) read the node
        # listing and the node detail with the internal key; without that the
        # readiness poll could never observe the acknowledged restart.
        internal_node_read = (request.method == "GET"
                              and (request.url.path == "/api/nodes"
                                   or request.url.path.startswith("/api/nodes/")))
        internal_backup_restore = bool(re.fullmatch(
            r"/api/system/backups/[A-Za-z0-9_-]+/restore(?:/confirm|/progress)?", request.url.path))
        if ((request.url.path in internal_update_routes or internal_actions
                or internal_node_read or internal_backup_restore)
                and internal_key
                and secrets.compare_digest(request.headers.get("x-vertep-internal-key", ""), internal_key)):
            response = await call_next(request)
            return self._secure(response)
        public = ("/api/health", "/api/telegram/webhook", "/api/nodes/register", "/api/public/videos/")
        if (is_photo_media_request(request.method, request.url.path)
                or request.url.path.startswith(public) or request.url.path == "/api/nodes/register"):
            response = await call_next(request)
            return self._secure(response)
        if (request.method == "GET"
                and (request.url.path == "/api/setup/status"
                     or (request.url.path == "/api/setup"
                         and not request.cookies.get("vertep_session")
                         and not request.headers.get("authorization")))):
            # #553 A1: unauthenticated GET /api/setup returns minimal {configured, setup_action} only;
            # authenticated requests fall through so admin receives full sanitized status.
            response = await call_next(request)
            return self._secure(response)
        demo_mode = os.getenv("DEMO_MODE", "false").lower() == "true"
        demo_paths = {"/api/health", "/api/setup", "/api/setup/health"}
        if (
            demo_mode
            and not os.getenv("ADMIN_PASSWORD", "").strip()
            and not os.getenv("CONFIG_ROOT", "").strip()
            and request.url.path in demo_paths
        ):
            response = await call_next(request)
            return self._secure(response)
        if not configured_user() and not password and not os.getenv("USERS_JSON", "").strip(" {}"):
            # An installation that has not completed setup still answers the
            # session probe: the login page needs ``authenticated: false`` with a
            # 200, never a 401 that would trigger a native browser dialog (§75 S1).
            if request.method == "GET" and request.url.path == "/api/session":
                response = await call_next(request)
                return self._secure(response)
            return self._secure(Response("Authentication required", 401))
        spa_job_page = re.fullmatch(r"/jobs/[^/]+/?", request.url.path) is not None
        if request.method in {"GET", "HEAD"} and (
                not request.url.path.startswith(("/api/", "/jobs/")) or spa_job_page):
            # Issue #75 S1: the Web UI is a static bundle. An unauthenticated
            # visitor must be able to load /login, otherwise the guard redirect
            # has nothing to render. No Vertep data is served outside /api; under
            # /jobs/ only the SPA page /jobs/<id> is public, legacy asset downloads
            # (/jobs/{id}/files/...) stay authenticated (#553 A2).
            response = await call_next(request)
            return self._secure(response)
        expected_user = os.getenv("ADMIN_USER", "admin")
        header = request.headers.get("authorization", "")
        try:
            scheme, encoded = header.split(" ", 1)
            user, supplied = basic64.b64decode(encoded).decode().split(":", 1)
        except (ValueError, UnicodeError, binascii.Error):
            scheme, user, supplied = "", "", ""
        session_identity = _valid_session(request.cookies.get("vertep_session", ""))
        basic_role = _authenticate_user(user, supplied) if scheme.lower() == "basic" else None
        if not session_identity and not basic_role:
            # The Angular login form submits credentials explicitly. A Basic
            # challenge on its session probe opens a second, native browser login.
            return self._secure(Response("Authentication required", 401))
        actor, role = session_identity or (user, basic_role)
        from core.security import user_brands
        brands = user_brands(actor, role)
        if request.method != "GET" and role != "admin" and not _moderator_may_change(request, brands):
            # A moderator changes only brand-scoped resources; the brand itself is
            # checked where it is known (module APIs, job creation).
            return Response("Insufficient role", 403)
        if request.method in {"PUT", "DELETE"} and request.url.path.startswith(("/api/characters", "/api/brands", "/api/workflows")) and role != "admin":
            return Response("Administrator role required", 403)
        if request.method != "GET" and request.url.path.startswith(("/api/system/update", "/api/system/modules", "/api/system/recovery", "/api/system/restart", "/api/system/test", "/api/system/models")) and role != "admin":
            return Response("Administrator role required", 403)
        if (request.url.path.startswith("/api/system/backups") and role != "admin"
                and (request.method != "GET" or request.url.path.endswith("/download"))):
            return Response("Administrator role required", 403)
        if request.method != "GET" and request.url.path.startswith("/api/settings") and role != "admin":
            return Response("Administrator role required", 403)
        # The exact logs endpoint can return alert-only rows to non-admins.
        if (request.method == "GET" and role != "admin" and request.url.path != "/api/logs"
                and request.url.path.startswith(("/api/logs", "/api/security/check", "/api/settings/secrets"))):
            return Response("Administrator role required", 403)
        if request.url.path.startswith("/api/setup") and request.url.path not in {"/api/setup", "/api/setup/status"} and role != "admin":
            return Response("Administrator role required", 403)
        if (request.method != "GET" and request.url.path.startswith("/api/nodes")
                and request.url.path != "/api/nodes/register" and role != "admin"):
            return Response("Administrator role required", 403)
        if session_identity and not basic_role and request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.url.path != "/api/session":
            csrf = request.cookies.get("vertep_csrf", "")
            if not csrf or not secrets.compare_digest(csrf, request.headers.get("x-csrf-token", "")):
                return Response("Invalid CSRF token", 403)
        request.state.vertep_identity = (actor, role)
        request.state.vertep_brands = brands
        response = await call_next(request)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            path = request.url.path
            if path.startswith(PHOTO_MEDIA_PREFIX + "/"):
                path = PHOTO_MEDIA_PREFIX
            logger.info("Administrative action", extra={"action": f"{request.method} {path}",
                                                         "actor": actor})
        return self._secure(response)

    @staticmethod
    def _secure(response):
        if response.headers.get("content-security-policy", "").startswith("sandbox "):
            # Module UI extension: keep its sandbox CSP and same-origin framing only.
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "SAMEORIGIN"
            response.headers["Referrer-Policy"] = "no-referrer"
            return response
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data: blob:"
        return response


_MODERATOR_PATHS = ("/api/session", "/api/modules/")


# Job actions a moderator may take on jobs of its own brands (#500 AC2).
_MODERATOR_JOB_ACTIONS = re.compile(
    r"/api/jobs/(?P<job>[^/]+)/(approve|publish|pause|resume|cancel|retry|regenerate"
    r"|script/(approve|revision|regenerate)|video/(approve|revision|regenerate)|artifacts/verify)")


def _moderator_may_change(request, brands) -> bool:
    """Brand-scoped changes a moderator may request.

    Job creation and shared-content decisions check the brand in the endpoint
    (the brand is in the body); job actions check the job's own brand here.
    """
    path = request.url.path
    if path.startswith(_MODERATOR_PATHS):
        return not path.startswith(("/api/modules/token", "/api/modules/self"))
    if request.method != "POST":
        return False
    if path in {"/api/files/upload", "/api/files/mkdir", "/api/files/delete", "/api/files/rename"}:
        return True  # file manager rechecks each exact path and brand
    if path in {"/api/publisher/photo-posts", "/api/publisher/photo-posts/import/preview", "/api/publisher/photo-posts/import/commit",
                "/api/publisher/photo-posts/approve", "/api/publisher/photo-posts/schedule"} or re.fullmatch(
                    r"/api/publisher/photo-posts/[0-9a-f]{64}/(cancel|retry|photo)", path):
        return True  # each endpoint checks the brand and binds the exact draft
    if re.fullmatch(r"/api/characters/[^/]+/knowledge/upload(-pdf)?", path):
        return True  # the brand is checked in the endpoint
    if path in {"/api/jobs", "/api/jobs/from-scenario"} or re.fullmatch(r"/api/jobs/[^/]+/(shared-approval(/revoke)?|shared-publications)", path):
        return True
    match = _MODERATOR_JOB_ACTIONS.fullmatch(path)
    if match:
        from core.state import store
        job = store.jobs.get(match.group("job"))
        return job is not None and job.brand_id in (brands or set())
    return False


def _json_error(detail: str, status: int, **extra) -> Response:
    from core.logging_config import secret_redact
    body = {"detail": secret_redact(detail), **extra}
    return Response(content=json.dumps(body, ensure_ascii=False), status_code=status,
                    media_type="application/json")


@router.delete("/api/session")
def logout(request: Request, response: Response):
    from ..security import revoke_session
    revoke_session(request.cookies.get("vertep_session", ""))
    response.delete_cookie("vertep_session")
    response.delete_cookie("vertep_csrf")
    return {"authenticated": False}


@router.get("/api/session")
def session_info(request: Request):
    # Issue #75 S1: the canonical identity is decided once, on the server.
    return session_response(_valid_session(request.cookies.get("vertep_session", "")))


@router.post("/api/session")
def login(request: Request, response: Response, payload: dict | None = None):
    auth = request.headers.get("Authorization", "")
    if not auth:
        return _json_error("Missing Authorization", 401)
    scheme, _, b64 = auth.partition(" ")
    if scheme.lower() != "basic":
        return _json_error("Unsupported authentication scheme", 401)
    try:
        decoded = base64.b64decode(b64).decode("utf-8")
        user, supplied = decoded.split(":", 1)
    except Exception:
        return _json_error("Bad authentication header", 401)
    role = _authenticate_user(user, supplied)
    if role is None:
        return _json_error("Unauthorized", 401)
    _remember_share_password(user, supplied, role)
    ttl = session_ttl(bool((payload or {}).get("remember")))
    token = _session_token(user, role, ttl)
    secure = _https_request(request)
    response.set_cookie("vertep_session", token, httponly=True, samesite="Strict", max_age=ttl,
                        secure=secure)
    csrf = hmac.new(supplied.encode("utf-8"), token.encode("utf-8"), hashlib.sha256).hexdigest()
    response.set_cookie("vertep_csrf", csrf, samesite="Strict", max_age=ttl, secure=secure)
    return session_response((user, role))


def _session_identity(request: Request) -> Response | tuple[str, str]:
    """Return the validated identity or a ready-to-return 401 response."""
    identity = _valid_session(request.cookies.get("vertep_session", ""))
    profile = account_profile(*identity) if identity else None
    return profile or _json_error("Unauthorized", 401)


@router.put("/api/session/profile")
def update_profile(request: Request, payload: dict):
    """Issue #75 S3: self-service name/email fields for the own account."""
    identity = _session_identity(request)
    if isinstance(identity, Response):
        return identity
    updates = {field: payload.get(field) for field in ("display_name", "email")
               if field in payload}
    if not updates:
        return _json_error("Немає полів для оновлення", 400)
    violations = profile_field_violations(updates)
    if violations:
        return _json_error("Недійсні поля профілю", 422, fields=violations)
    if not save_account_profile(identity["user"], updates):
        return _json_error("User not found", 404)
    return account_profile(identity["user"], identity["role"])


_AVATAR_MAX_BYTES = 2 * 1024 * 1024
_AVATAR_MIME_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}
_AVATAR_ERROR = "Не вдалося прочитати зображення профілю"


def _normalize_avatar(data: bytes, expected_format: str) -> bytes:
    with Image.open(BytesIO(data), formats=[expected_format]) as source:
        if source.width > 4096 or source.height > 4096 or getattr(source, "is_animated", False):
            raise ValueError("Invalid avatar dimensions or animation")
        # Re-encode without original metadata, animation, or bytes after the image.
        cleaned = ImageOps.exif_transpose(source)
        cleaned.thumbnail((160, 160))
        pixels = Image.new("RGBA", cleaned.size)
        pixels.paste(cleaned.convert("RGBA"))
        output = BytesIO()
        pixels.save(output, "PNG")
        return output.getvalue()


@router.get("/api/session/profile/avatar")
def read_profile_avatar(request: Request):
    identity = _session_identity(request)
    if isinstance(identity, Response):
        return identity
    encoded = account_avatar_png(identity["user"])
    if not encoded:
        return Response(status_code=404, headers={"Cache-Control": "private, no-store"})
    return Response(base64.b64decode(encoded), media_type="image/png",
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.put("/api/session/profile/avatar")
async def update_profile_avatar(request: Request):
    identity = _session_identity(request)
    if isinstance(identity, Response):
        return identity
    expected = _AVATAR_MIME_FORMATS.get(request.headers.get("content-type", "").split(";", 1)[0].strip().lower())
    if not expected:
        return _json_error(_AVATAR_ERROR, 415)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > _AVATAR_MAX_BYTES:
            return _json_error("Зображення профілю має бути не більше 2 МБ", 413)
        data.extend(chunk)
    try:
        png = await run_in_threadpool(_normalize_avatar, bytes(data), expected)
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return _json_error(_AVATAR_ERROR, 422)
    if not await run_in_threadpool(save_account_avatar_png, identity["user"], base64.b64encode(png).decode("ascii")):
        return _json_error("User not found", 404)
    return Response(status_code=204)


@router.put("/api/session/password")
def change_password(request: Request, payload: dict):
    identity = _session_identity(request)
    if isinstance(identity, Response):
        return identity
    user = identity["user"]
    old_password = payload.get("old_password", "")
    new_password = payload.get("new_password", "")
    if not old_password or not new_password:
        return _json_error("Old and new passwords required", 400)
    violations = password_policy_violations(new_password, old_password)
    if violations:
        return _json_error(violations[0], 400)
    if not account_password_matches(user, old_password):
        # Issue #75 S3: a wrong current password stays a recoverable error —
        # no lockout, no partial write, the current session keeps working.
        return _json_error("Current password is incorrect", 400)
    if not set_account_password(user, new_password):
        return _json_error("User not found", 404)
    return {"ok": True, "message": "Password changed successfully",
            "password_policy": password_policy()}

