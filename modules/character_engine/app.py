"""Loopback-only HTTP entry point for Character Engine CE4."""

import argparse
import hmac
import json
import os
import re
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .package import MAX_ARCHIVE_BYTES, load_seed
from .store import Conflict, NotFound, Store

UI = Path(__file__).with_name("ui")
STATIC = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/styles.css": ("styles.css", "text/css"),
}
ITEM = re.compile(r"/api/instances/([a-f0-9]{32})(/events)?")


class RequestError(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code


def pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def invalid_constant(_):
    raise ValueError("invalid JSON constant")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def setup(self):
        self.request.settimeout(8)
        super().setup()

    def send_data(self, status, body, mime="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src 'self'; frame-ancestors 'none'; "
                         "form-action 'self'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def reply(self, status, data):
        self.send_data(status, json.dumps(data, ensure_ascii=True, allow_nan=False).encode())

    def body(self, mime, maximum):
        if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
            raise RequestError(400, "invalid_length")
        length = self.headers["Content-Length"]
        if not re.fullmatch(r"[0-9]{1,9}", length):
            raise RequestError(400, "invalid_length")
        n = int(length)
        if n > maximum:
            raise RequestError(413, "body_too_large")
        if n == 0:
            raise RequestError(400, "empty_body")
        if self.headers.get_content_type() != mime:
            raise RequestError(415, "unsupported_media_type")
        result = self.rfile.read(n)
        if len(result) != n:
            raise RequestError(400, "truncated_body")
        return result

    def dispatch(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get_all("Host") != [host]:
            raise RequestError(403, "invalid_host")
        origin = self.headers.get_all("Origin")
        if origin is not None and origin != ["http://" + host]:
            raise RequestError(403, "invalid_origin")

        url = urlsplit(self.path)
        if url.scheme or url.netloc or url.fragment:
            raise RequestError(400, "invalid_path")
        get = self.command == "GET"
        if get and url.path == "/api/health" and not url.query:
            return self.reply(200, {"status": "ok", "mode": "local_synthetic"})

        if url.path.startswith("/api/") or url.path == "/api":
            auth = self.headers.get_all("Authorization", [])
            if len(auth) != 1 or not hmac.compare_digest(auth[0].encode("utf-8"), self.server.auth):
                raise RequestError(401, "unauthorized")
            if not get and url.path == "/api/instances":
                query = parse_qs(url.query, keep_blank_values=True, strict_parsing=True, max_num_fields=1)
                if set(query) != {"character_ref"} or len(query["character_ref"]) != 1:
                    raise RequestError(400, "invalid_character_ref")
                seed = load_seed(self.body("application/zip", MAX_ARCHIVE_BYTES))
                return self.reply(201, self.server.store.create(query["character_ref"][0], seed))
            match = ITEM.fullmatch(url.path)
            if match and not url.query:
                if get and not match[2]:
                    return self.reply(200, self.server.store.get(match[1]))
                if not get and match[2]:
                    body = json.loads(self.body("application/json", 4096).decode("utf-8"),
                                      object_pairs_hook=pairs, parse_constant=invalid_constant)
                    return self.reply(200, self.server.store.event(match[1], body))
        elif get and not url.query and url.path in STATIC:
            name, mime = STATIC[url.path]
            return self.send_data(200, (UI / name).read_bytes(), mime)
        raise RequestError(404, "not_found")

    def respond(self):
        try:
            return self.dispatch()
        except RequestError as error:
            status, code = error.status, error.code
        except Conflict as error:
            status, code = 409, str(error)
        except (NotFound, FileNotFoundError):
            status, code = 404, "not_found"
        except (ValueError, RecursionError):
            status, code = 422, "invalid_input"
        except TimeoutError:
            status, code = 408, "request_timeout"
        except sqlite3.Error:
            status, code = 503, "storage_unavailable"
        self.reply(status, {"error": code})

    do_GET = do_POST = respond


class Server(ThreadingHTTPServer):
    def handle_error(self, *_):
        pass  # Do not log request content.


def main():
    parser = argparse.ArgumentParser(description="Offline synthetic Character Engine harness")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    token = os.environ.get("VERTEP_CE4_TOKEN", "")
    if not re.fullmatch(r"[!-~]{32,256}", token):
        parser.error("set VERTEP_CE4_TOKEN to a private 32–256-character token")
    os.umask(0o077)
    store = Store(args.db)
    with Server(("127.0.0.1", args.port), Handler) as server:
        server.auth = b"Bearer " + token.encode("ascii")
        server.store = store
        print(f"http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
