"""Vertep module liveness and deny-by-default scoped CE5 revision view."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import ipaddress
import json
import os
import re
import socket
import urllib.request
from dataclasses import dataclass
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .ce5_runtime import _scope_key
from .characters_gateway import CharactersGateway, CharactersUnavailable, GRANT_HEADER, PROFILE_ROUTE
from .memory import Scope


MODULE_ID = "character_engine"
UI_PATH = Path(__file__).with_name("extension") / "index.html"
UI_DIGEST_PATH = UI_PATH.with_name("index.html.sha256")
HOSTS_PATH = Path("/etc/hosts")
PORT = 8080
MAX_HOSTS_BYTES = 64 * 1024
MAX_UI_BYTES = 256 * 1024
JSON = "application/json; charset=utf-8"
HTML = "text/html; charset=utf-8"
READY = b'{"ready":true}'
STATUS = b'{"mode":"synthetic_staging","status":"available"}'
NOT_FOUND = b'{"error":"not_found"}'
METHOD_NOT_ALLOWED = b'{"error":"method_not_allowed"}'
UNAUTHORIZED = b'{"error":"unauthorized"}'
FORBIDDEN = b'{"error":"forbidden"}'
UNAVAILABLE = b'{"error":"ce5_unavailable"}'
_INSTANCE_ROUTE = re.compile(r"/ce5/([A-Za-z0-9][A-Za-z0-9._-]{0,127})/revision")
_SCOPE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
_DB_NAMESPACE = "mod_character_engine"


@dataclass(frozen=True)
class VerifiedGrant:
    """Trusted resolver output, never constructed from raw client input."""
    brand_id: str
    character_id: str
    scope: Scope


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _db_connection(core_url, token):
    base = urlsplit(core_url)
    if (base.scheme not in {"http", "https"} or not base.hostname or base.username is not None
            or base.password is not None or base.path not in {"", "/"} or base.query or base.fragment):
        raise ValueError("invalid configured CORE origin")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    request = urllib.request.Request(core_url.rstrip("/") + "/api/modules/self/database",
                                     headers={"x-vertep-module-token": token.decode("ascii")})
    with opener.open(request, timeout=3) as response:
        payload = response.read(8193)
    if len(payload) > 8192:
        raise ValueError("oversized database credential response")
    credential = json.loads(payload)
    if (credential["schema"] != _DB_NAMESPACE or credential["role"] != _DB_NAMESPACE
            or type(credential["port"]) is not int or not 1 <= credential["port"] <= 65535
            or any(not isinstance(credential[key], str) or not credential[key]
                   for key in ("host", "database", "password"))):
        raise ValueError("invalid module database credential response")
    import pg8000.dbapi
    return pg8000.dbapi.connect(user=credential["role"], password=credential["password"],
                                host=credential["host"], port=credential["port"],
                                database=credential["database"], timeout=3)


class Runtime:
    def __init__(self, *, connect, resolve=None, characters=None):
        self.connect, self.resolve, self.characters = connect, resolve, characters

    def revision(self, *, instance, actor, brands):
        if self.resolve is None:
            return 503, JSON, UNAVAILABLE
        grant = self.resolve(actor, instance)
        if (type(grant) is not VerifiedGrant or type(grant.scope) is not Scope
                or grant.scope.actor_id != actor or grant.scope.principal_id != actor
                or grant.scope.instance_id != instance
                or not _SCOPE_ID.fullmatch(grant.brand_id) or not _SCOPE_ID.fullmatch(grant.character_id)
                or (brands != {"*"} and grant.brand_id not in brands)):
            return 403, JSON, FORBIDDEN
        try:
            connection = self.connect()
            try:
                cursor = connection.cursor()
                try:
                    scope = grant.scope
                    cursor.execute("SET TRANSACTION READ ONLY")
                    cursor.execute("""
                        SELECT revision, policy_revision FROM mod_character_engine.ce5_snapshot
                        WHERE brand_id=%s AND character_id=%s AND scope_digest=%s
                        AND instance_id=%s AND timeline_id=%s AND principal_id=%s AND actor_id=%s
                    """, (grant.brand_id, grant.character_id, _scope_key(scope), scope.instance_id,
                            scope.timeline_id, scope.principal_id, scope.actor_id))
                    row = cursor.fetchone()
                finally:
                    cursor.close()
            finally:
                connection.close()
        except Exception:
            return 503, JSON, UNAVAILABLE
        if row is None:
            return 404, JSON, NOT_FOUND
        return 200, JSON, json.dumps({"revision": row[0], "policy_revision": row[1]}).encode()


_PRIVATE_NETWORKS = tuple(
    ipaddress.IPv4Network(cidr)
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def _one(headers: Message, name: str) -> str | None:
    values = headers.get_all(name, [])
    return values[0] if len(values) == 1 else None


def dispatch(
    method: str, path: str, headers: Message, *, token: bytes, ui: bytes, runtime: Runtime | None = None,
) -> tuple[int, str, bytes]:
    """Socket-free routing. Token and signed asset bytes are validated at startup."""
    if method != "GET":
        return 405, JSON, METHOD_NOT_ALLOWED
    if path == "/health":
        return 200, JSON, READY
    revision_route = _INSTANCE_ROUTE.fullmatch(path)
    profile_route = PROFILE_ROUTE.fullmatch(path)
    if path not in {"/ui/index.html", "/status"} and revision_route is None and profile_route is None:
        return 404, JSON, NOT_FOUND

    supplied = _one(headers, "x-vertep-module-token")
    if (not token or supplied is None or not supplied.isascii()
            or not hmac.compare_digest(supplied.encode("ascii"), token)):
        return 401, JSON, UNAUTHORIZED
    if path == "/ui/index.html":
        return 200, HTML, ui

    # Gateway forwards either human context or module identity, never both.
    # This is not a scoped authorization grant for private data or other modules.
    actor = _one(headers, "x-vertep-user")
    role = _one(headers, "x-vertep-role")
    if (actor is None or not actor.strip() or len(actor) > 256 or not actor.isprintable()
            or role not in {"admin", "moderator"}
            or headers.get_all("x-vertep-caller") or headers.get_all("x-vertep-caller-module")):
        return 403, JSON, FORBIDDEN
    if profile_route is not None:
        grant = _one(headers, GRANT_HEADER)
        if grant is None:
            return 403, JSON, FORBIDDEN
        if runtime is None or runtime.characters is None:
            return 503, JSON, UNAVAILABLE
        try:
            profile = runtime.characters.read_profile(brand_id=profile_route[1],
                                                      character_id=profile_route[2], grant=grant)
        except CharactersUnavailable:
            return 403, JSON, FORBIDDEN
        return 200, JSON, json.dumps(profile, ensure_ascii=False).encode("utf-8")
    if revision_route is not None:
        raw = _one(headers, "x-vertep-brands")
        if (raw is None or not raw or len(raw) > 4096
                or (raw == "*" and role != "admin")
                or (raw != "*" and any(not _SCOPE_ID.fullmatch(item) for item in raw.split(",")))):
            return 403, JSON, FORBIDDEN
        if runtime is None:
            return 503, JSON, UNAVAILABLE
        try:
            return runtime.revision(instance=revision_route[1], actor=actor, brands=set(raw.split(",")))
        except Exception:  # no backend or resolver details in responses
            return 503, JSON, UNAVAILABLE
    return 200, JSON, STATUS


def _container_ipv4(hostname: str, hosts: str) -> str:
    """Resolve the kernel hostname from the local hosts file, never DNS."""
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", hostname) is None:
        raise ValueError("invalid container hostname")
    hostname = hostname.lower()
    addresses: set[ipaddress.IPv4Address] = set()
    for line in hosts.splitlines():
        fields = line.partition("#")[0].split()
        if len(fields) < 2 or hostname not in {name.lower() for name in fields[1:]}:
            continue
        try:
            address = ipaddress.IPv4Address(fields[0])
        except ValueError as error:
            raise ValueError("container hostname has a non-IPv4 hosts entry") from error
        if not any(address in network for network in _PRIVATE_NETWORKS):
            raise ValueError("container hostname has a non-private IPv4 address")
        addresses.add(address)
    if len(addresses) != 1:
        raise ValueError("container hostname must have exactly one private IPv4 address")
    return str(next(iter(addresses)))


def _local_container_ipv4() -> str:
    with HOSTS_PATH.open("rb") as source:
        payload = source.read(MAX_HOSTS_BYTES + 1)
    if len(payload) > MAX_HOSTS_BYTES:
        raise ValueError("container hosts file is too large")
    return _container_ipv4(socket.gethostname(), payload.decode("ascii"))


def _packaged_digest() -> str:
    with UI_DIGEST_PATH.open("rb") as source:
        payload = source.read(66)
    if re.fullmatch(rb"[a-f0-9]{64}\n?", payload) is None:
        raise ValueError("packaged module UI SHA-256 is invalid")
    return payload.rstrip(b"\n").decode("ascii")


def _verified_ui(expected_sha256: str) -> bytes:
    if re.fullmatch(r"[a-f0-9]{64}", expected_sha256) is None:
        raise ValueError("require the UI SHA-256 from the trusted package")
    with UI_PATH.open("rb") as asset:
        payload = asset.read(MAX_UI_BYTES + 1)
    if not payload or len(payload) > MAX_UI_BYTES:
        raise ValueError("module UI asset is empty or too large")
    if not hmac.compare_digest(hashlib.sha256(payload).hexdigest(), expected_sha256):
        raise ValueError("module UI digest mismatch")
    return payload


class Handler(BaseHTTPRequestHandler):
    def setup(self) -> None:
        self.request.settimeout(5)
        super().setup()

    def log_message(self, *_: object) -> None:
        pass

    def handle_expect_100(self) -> bool:
        self.send_error(417)
        return False

    def _respond(self) -> None:
        status, content_type, body = dispatch(self.command, self.path, self.headers,
                                              token=self.server.module_token, ui=self.server.ui_asset, runtime=self.server.runtime)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if status == 405:
            self.send_header("Allow", "GET")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _respond


class Server(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], *, token: bytes, ui: bytes, runtime: Runtime | None = None) -> None:
        self.module_token = token
        self.ui_asset = ui
        self.runtime = runtime
        super().__init__(address, Handler)

    def handle_error(self, *_: object) -> None:
        pass


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Vertep Character Engine module")
    parser.parse_args(argv)
    if os.environ.get("VERTEP_MODULE_ID") != MODULE_ID:
        parser.error("incorrect VERTEP_MODULE_ID")
    token = os.environ.get("VERTEP_MODULE_TOKEN", "")
    if re.fullmatch(r"[!-~]{32,256}", token) is None:
        parser.error("missing or invalid VERTEP_MODULE_TOKEN")
    try:
        ui = _verified_ui(_packaged_digest())
        bind = _local_container_ipv4()
    except OSError:
        parser.error("container hosts file or packaged UI is missing or unreadable")
    except ValueError as error:
        parser.error(str(error))
    core = os.environ.get("VERTEP_CORE_URL")
    auth = token.encode("ascii")
    params = {} if not core else {
        "runtime": Runtime(connect=lambda: _db_connection(core, auth),
                           characters=CharactersGateway(core_url=core, token=auth)),
    }
    # CORE only provisions module-role access after READY. Healthy is process/UI
    # liveness; the CE5 route remains unavailable without trusted delegation.
    with Server((bind, PORT), token=token.encode("ascii"), ui=ui, **params) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
