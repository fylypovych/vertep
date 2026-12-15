"""Read-only synthetic adapter for a private Vertep Worker module network."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import ipaddress
import os
import re
import socket
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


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
_PRIVATE_NETWORKS = tuple(
    ipaddress.IPv4Network(cidr)
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def _one(headers: Message, name: str) -> str | None:
    values = headers.get_all(name, [])
    return values[0] if len(values) == 1 else None


def dispatch(
    method: str, path: str, headers: Message, *, token: bytes, ui: bytes,
) -> tuple[int, str, bytes]:
    """Socket-free routing. Token and signed asset bytes are validated at startup."""
    if method != "GET":
        return 405, JSON, METHOD_NOT_ALLOWED
    if path == "/health":
        return 200, JSON, READY
    if path not in {"/ui/index.html", "/status"}:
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
                                              token=self.server.module_token, ui=self.server.ui_asset)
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
    def __init__(self, address: tuple[str, int], *, token: bytes, ui: bytes) -> None:
        self.module_token = token
        self.ui_asset = ui
        super().__init__(address, Handler)

    def handle_error(self, *_: object) -> None:
        pass


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Synthetic status-only Vertep module")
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
    with Server((bind, PORT), token=token.encode("ascii"), ui=ui) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
