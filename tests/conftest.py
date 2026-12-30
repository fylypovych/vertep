"""Shared isolation rules for the in-process API test suite."""

import base64
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

# Issue i.0.0.1.68 (#109/#114): AdminAuthMiddleware is fail-closed — a backend
# with no configured admin user serves only the pre-setup allowlist, and every
# other route needs real credentials per request.  The suite therefore runs
# with a known admin password and its TestClient instances carry a default
# ``Authorization: Basic`` header, so ordinary API tests authenticate exactly
# like a real client.  Tests that assert missing/invalid credentials simply
# override the header (or monkeypatch ADMIN_PASSWORD, which invalidates this
# fixed credential for the duration of that test).
_TEST_ADMIN_PASSWORD = "vertep-test-admin-secret"
_TEST_AUTH_HEADER = "Basic " + base64.b64encode(
    f"admin:{_TEST_ADMIN_PASSWORD}".encode("utf-8")).decode("ascii")

from fastapi.testclient import TestClient as _TestClient  # noqa: E402

_orig_test_client_init = _TestClient.__init__


def _test_client_init_with_auth(self, app, **kwargs):
    headers = dict(kwargs.pop("headers", None) or {})
    headers.setdefault("Authorization", _TEST_AUTH_HEADER)
    kwargs["headers"] = headers
    _orig_test_client_init(self, app, **kwargs)


_TestClient.__init__ = _test_client_init_with_auth

# v3 is the default panel; the browser suites here cover the v2 pages, so they choose v2 explicitly.
_PIN_V2_PANEL = "try { localStorage.setItem('vertep_ui_version', 'v2'); } catch (e) {}"
try:
    from playwright.sync_api import Browser as _Browser
except ImportError:  # browser suites skip without Playwright
    _Browser = None
if _Browser is not None:
    _orig_new_context, _orig_new_page = _Browser.new_context, _Browser.new_page

    def _new_context_with_v2_panel(self, *args, **kwargs):
        context = _orig_new_context(self, *args, **kwargs)
        context.add_init_script(_PIN_V2_PANEL)
        return context

    def _new_page_with_v2_panel(self, *args, **kwargs):
        page = _orig_new_page(self, *args, **kwargs)
        page.add_init_script(_PIN_V2_PANEL)
        return page

    _Browser.new_context = _new_context_with_v2_panel
    _Browser.new_page = _new_page_with_v2_panel


_TEST_STATE_ROOT: Path | None = None


def pytest_configure(config):
    """Select writable, isolated host paths before test modules import core.app."""
    global _TEST_STATE_ROOT
    config.addinivalue_line("markers", "stand_in: always render on the MPT stand-in runtime")
    config.addinivalue_line("markers", "strict_channel_credentials: no legacy channel allowance (#502)")
    config.addinivalue_line("markers", "strict_module_pages: module pages need a READY module")
    config.addinivalue_line("markers", "lease_seconds(n): CORE task lease for a process test")
    config.addinivalue_line("markers", "render_timeout_seconds(n): bridge render timeout for a process test")
    config.addinivalue_line("markers", "smb_integration: SMB integration test with real smbclient and Samba container")
    _TEST_STATE_ROOT = Path(tempfile.mkdtemp(prefix="vertep-tests-"))
    config_root_dir = _TEST_STATE_ROOT / "config"
    os.environ["JOB_ROOT"] = str(_TEST_STATE_ROOT / "jobs")
    os.environ["CONFIG_ROOT"] = str(config_root_dir)
    os.environ["STORAGE_ROOT"] = str(_TEST_STATE_ROOT / "storage")
    os.environ["UPDATE_STATE_DIR"] = str(_TEST_STATE_ROOT / "update")
    os.environ["SYSTEM_STATE_BACKEND"] = "file"
    # Code defaults DEMO_MODE to off (I-10); the test suite runs the dev stand-ins unless a test says otherwise.
    os.environ.setdefault("DEMO_MODE", "true")
    os.environ["RATE_LIMIT_PER_MINUTE"] = "10000"
    os.environ["REDIS_URL"] = "redis://127.0.0.1:1/15"
    # Fail-closed middleware needs a non-empty admin password before it will
    # evaluate session/Basic credentials at all; pair it with the default
    # Authorization header installed on TestClient above.
    os.environ["ADMIN_PASSWORD"] = _TEST_ADMIN_PASSWORD
    os.environ.pop("USERS_JSON", None)
    # i.0.0.1.4 (#104): the unit suite is a dev/demo environment — local
    # fallback paths are active only when LOCAL_WORKER_FALLBACK=true AND
    # VERTEP_DEMO=true. Individual tests still gate with the former.
    os.environ["VERTEP_DEMO"] = "true"
    # Mark the isolated installation as "configured but auth-open" so the
    # First-Run 503 guard in AdminAuthMiddleware is bypassed for the whole
    # suite, while every on-disk artifact stays hermetic (never /data/config).
    # is_configured() (core/first_run.py) treats a present CONFIG_ROOT with a
    # completed_at installation.json as configured.
    config_root_dir.mkdir(parents=True, exist_ok=True)
    (config_root_dir / "users.json").write_text("{}", encoding="utf-8")
    (config_root_dir / "installation.json").write_text(
        json.dumps({"completed_at": "2024-01-01T00:00:00Z"}, ensure_ascii=False),
        encoding="utf-8",
    )


def pytest_unconfigure(config):
    if _TEST_STATE_ROOT is not None:
        shutil.rmtree(_TEST_STATE_ROOT, ignore_errors=True)


def pytest_runtest_logreport(report):
    """CI diagnostics: print a failure as it happens, so a job that is cancelled or
    times out before the final summary still shows why each test failed."""
    if report.failed and os.getenv("VERTEP_STREAM_FAILURES") == "1":
        sys.stderr.write(f"\n=== FAILED {report.nodeid} ({report.when}) ===\n"
                         f"{report.longreprtext[-6000:]}\n")
        sys.stderr.flush()


@pytest.fixture
def character_database_pool(monkeypatch):
    """Keep Characters connections and cached credentials local to each test."""
    import pg8000.dbapi
    from modules.characters import characters_logic

    pool = {"connections": [], "credentials": None, "in_use": 0, "max_size": 5}
    monkeypatch.setattr(characters_logic, "_DB_POOL", pool)
    yield pool
    for connection in pool["connections"]:
        try:
            connection.close()
        except (pg8000.dbapi.Error, OSError):
            pass


def _finish_executor_work(pool) -> None:
    """Fence both existing worker threads, including their completion callbacks."""
    for _attempt in range(4):
        barrier = threading.Barrier(3)
        futures = [pool.submit(barrier.wait, 30) for _ in range(2)]
        try:
            barrier.wait(timeout=30)
            for future in futures:
                future.result(timeout=30)
            return
        except threading.BrokenBarrierError:
            continue
    raise threading.BrokenBarrierError


@pytest.fixture(autouse=True)
def restore_process_environment():
    """#439: a test must not leave the process environment changed for the next one.

    Some code under test writes os.environ for good (provider switch, worker config,
    deleted roots). Child CORE/Worker processes inherit it, so in one serial process a
    leaked MONEY_PRINTER_URL or TTS_PROVIDER broke unrelated process tests much later.
    """
    saved = dict(os.environ)
    # i.0.0.4.75: the suite runs with the configuration of .env.example, where the
    # default character is configured; tests of a missing default delete it.
    os.environ.setdefault("DEFAULT_CHARACTER", "did_samogon")
    yield
    for name in set(os.environ) - set(saved):
        os.environ.pop(name, None)
    for name, value in saved.items():
        if os.environ.get(name) != value:
            os.environ[name] = value


@pytest.fixture(autouse=True)
def restore_resource_roots():
    """CORE startup and some helpers set these for good; a later test would read an empty root."""
    names = ("CHARACTERS_ROOT", "BRANDS_ROOT", "WORKFLOWS_ROOT")
    saved = {name: os.environ.get(name) for name in names}
    yield
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


@pytest.fixture(autouse=True)
def clear_worker_pending_logs():
    """A failed task leaves entries that the next test's Worker loop would send to its CORE."""
    yield
    worker = sys.modules.get("worker.service")
    if worker is not None:
        worker.pending_logs.clear()


@pytest.fixture(autouse=True)
def reset_in_process_api_state(monkeypatch):
    """Do not leak process-local API state between otherwise isolated tests."""
    from core.state import executor, request_windows, setup_request_windows, store, task_queue
    from modules.real_tests.api import _run_executor

    def finish_background_work() -> None:
        _finish_executor_work(_run_executor)
        _finish_executor_work(executor)

    def reset() -> None:
        finish_background_work()
        request_windows.clear()
        setup_request_windows.clear()
        store.jobs.clear()
        store.workers.clear()
        # OAuth refresh/revoke now persists across provider instances. Every
        # test is a separate installation, while restarts inside a test keep it.
        from core.first_run import ensure_secret_store, _write_encrypted_secrets
        secrets = ensure_secret_store()
        oauth = secrets.pop("publisher_oauth", {})
        before_secrets = dict(secrets)
        for platform in ("youtube", "tiktok", "facebook", "instagram", "threads"):
            for suffix in ("access_token", "refresh_token", "client_id", "client_secret"):
                secrets.pop(f"{platform}_{suffix}", None)
        for credential in oauth:
            secrets.pop(credential.lower(), None)
            secrets.pop(credential.lower().replace("_access_token", "_refresh_token"), None)
        if oauth or secrets != before_secrets:
            _write_encrypted_secrets(secrets)
        # File-backed repository persists workers/channels to disk; drop those
        # so a worker written by one test cannot leak into another test's fleet.
        repository = getattr(store, "repository", None)
        for attribute in ("worker_file", "channel_file"):
            path = getattr(repository, attribute, None)
            if path is not None:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        if task_queue.backend == "redis":
            for key in task_queue._redis.scan_iter(match="vertep:*"):
                task_queue._redis.delete(key)
            task_queue._generation = 0
        else:
            with task_queue._lock:
                task_queue._local.clear()
                task_queue._inflight.clear()
                task_queue._cancellations.clear()
                task_queue._dead_letters.clear()
                task_queue._sequence = 0
                task_queue._generation = 0
        # A test that rebinds a module's ``store`` without monkeypatch must not hand the
        # next test a private store: every CORE module shares the one from core.state.
        for module in list(sys.modules.values()):
            if (getattr(module, "__name__", "").startswith("core.")
                    and isinstance(getattr(module, "store", None), type(store))
                    and module.store is not store):
                module.store = store
        # A provider switch rebuilds the cached registry from the env of its own test
        # (e.g. money-printer); drop it so the next test resolves its own engine.
        import adapters.providers as providers_module
        providers_module._providers = None
        # Очищення стану Telegram
        from core.telegram.handlers import _telegram_pending_brands
        from core.telegram.handlers import _telegram_pending_character
        from core.telegram.handlers import _telegram_system_callbacks
        _telegram_pending_brands.clear()
        _telegram_pending_character.clear()
        _telegram_system_callbacks.clear()
        # Persistent monitor alerts must not leak between tests.
        from core.alert_store import reset_alert_store
        reset_alert_store()
        # System operating state and update status are durable files; clear them
        # so a non-NORMAL state or failed update left by one test cannot create
        # alerts in another test's /api/alerts response (Issue #192.4).
        from core.system_state import _path as _system_state_path
        from core.update_manager import state_root as _update_state_root
        from core.first_run import config_root as _config_root
        try:
            _system_state_path().unlink(missing_ok=True)
        except OSError:
            pass
        _update_root = _update_state_root()
        for name in ("status.json",):
            try:
                (_update_root / name).unlink(missing_ok=True)
            except OSError:
                pass
        requests_dir = _update_root / "requests"
        if requests_dir.is_dir():
            for req in requests_dir.glob("*.json"):
                try:
                    req.unlink()
                except OSError:
                    pass
        try:
            (_config_root() / "deployment-status.json").unlink(missing_ok=True)
        except OSError:
            pass
        # The durable node registry (config_root()/node-registry.json) is read by
        # workers() via registered_nodes(); a node enrolled by one test (e.g.
        # text-ready from test_full_media_harness) must not leak into another
        # test's /api/alerts WORKER_OFFLINE reconciliation (Issue #192.4).
        try:
            (_config_root() / "node-registry.json").unlink(missing_ok=True)
        except OSError:
            pass

    reset()
    yield
    # Finish effects while their test transports/auth are still installed;
    # restore patches before normal state cleanup touches storage.
    finish_background_work()
    monkeypatch.undo()
    reset()


_DISPOSABLE_HOST_CONSUMER = '''#!/usr/bin/env python3
"""Disposable Vertep host consumer with the production request contract."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _layout():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "release_layout", ROOT / "scripts" / "release-layout.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _activation() -> dict:
    path = ROOT / ".activation.json"
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _extract(package: Path, staging: Path) -> Path:
    subprocess.run([sys.executable, str(ROOT / "scripts" / "safe-extract.py"),
                    str(package), str(staging)], check=True)
    if (staging / "VERSION").is_file():
        return staging
    children = sorted(item for item in staging.iterdir() if item.is_dir())
    if len(children) != 1:
        raise SystemExit("release payload is incomplete")
    return children[0]


def _prepare(payload: Path, version: str) -> None:
    releases = ROOT / "releases"
    releases.mkdir(parents=True, exist_ok=True)
    release = releases / version
    if release.exists():
        raise SystemExit(f"release already exists: {version}")
    try:
        _layout().prepare(ROOT, payload, version)
        return
    except OSError:
        shutil.rmtree(release, ignore_errors=True)
    shutil.copytree(payload, release)
    (release / ".release.json").write_text(
        json.dumps({"version": version, "sha256": ""}), encoding="utf-8")


def _activate_by_copy(version: str) -> None:
    release = ROOT / "releases" / version
    staged = ROOT / f".current.{os.getpid()}.tmp"
    if staged.exists():
        shutil.rmtree(staged)
    shutil.copytree(release, staged)
    current = ROOT / "current"
    replaced = ROOT / f".current.{os.getpid()}.previous"
    if current.exists():
        os.replace(current, replaced)
    os.replace(staged, current)
    shutil.rmtree(replaced, ignore_errors=True)


def _activate(version: str, previous) -> None:
    release = ROOT / "releases" / version
    if not (release / "VERSION").is_file():
        raise SystemExit("release is missing")
    try:
        _layout().activate(ROOT, version)
    except OSError:
        _activate_by_copy(version)
    shutil.copyfile(ROOT / "current" / "VERSION", ROOT / "VERSION")
    activation = {"current": version, "previous": previous}
    if previous:
        activation["transaction_id"] = os.environ.get("VERTEP_UPDATE_TRANSACTION_ID")
        activation["previous_digest"] = _layout().tree_digest(ROOT / "releases" / previous)
    (ROOT / ".activation.json").write_text(json.dumps(activation), encoding="utf-8")


def _runtime_record() -> dict:
    try:
        value = json.loads((ROOT / "runtime" / "instance.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _probe(record: dict):
    import urllib.request

    if not record.get("port"):
        return None
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{record['port']}/api/health", timeout=1) as response:
            return json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError):
        return None


def _stop_runtime() -> None:
    import signal
    import time

    record = _runtime_record()
    if not record.get("pid") or _probe(record) is None:
        return
    try:
        os.kill(int(record["pid"]), signal.SIGTERM)
    except OSError:
        pass
    deadline = time.monotonic() + 15
    while _probe(record) is not None:
        if time.monotonic() > deadline:
            raise SystemExit("running runtime instance did not stop")
        time.sleep(0.05)


def _operation_id() -> str:
    status = os.environ.get("VERTEP_UPDATE_STATUS_FILE")
    try:
        return str(json.loads(Path(status).read_text(encoding="utf-8")).get("request_id") or "")
    except (OSError, TypeError, ValueError):
        return ""


def _start_runtime() -> dict:
    import time

    previous = _runtime_record().get("instance")
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / "vertep-runtime.py"), str(ROOT), _operation_id()],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=os.name != "nt", creationflags=flags)
    expected = (ROOT / "current" / "VERSION").read_text(encoding="utf-8").strip()
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        record = _runtime_record()
        health = _probe(record) if record.get("instance") != previous else None
        if health and health.get("version") == expected:
            return health
        time.sleep(0.05)
    raise SystemExit("runtime health check failed")


def _restart_runtime() -> None:
    delay = ROOT / "restart-delay"
    if delay.is_file():
        import time
        time.sleep(float(delay.read_text(encoding="utf-8") or 0))
    _stop_runtime()
    _start_runtime()


def main() -> None:
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    if action == "apply-update":
        package = Path(sys.argv[2])
        version = sys.argv[3]
        if (ROOT / "fail-apply").exists():
            raise SystemExit(7)
        staging = ROOT / f".staging.{os.getpid()}"
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)
        payload = _extract(package, staging)
        _prepare(payload, version)
        _activate(version, _activation().get("current"))
        shutil.rmtree(staging, ignore_errors=True)
        if (ROOT / "fail-migration").exists():
            raise SystemExit(9)
        _restart_runtime()
    elif action == "verify-update-recovery":
        transaction_id, target = sys.argv[2:]
        activation = _activation()
        previous = activation.get("previous")
        if (not previous or not transaction_id or activation.get("transaction_id") != transaction_id
                or activation.get("current") != target
                or (ROOT / "current" / "VERSION").read_text().strip() != target):
            raise SystemExit("Update recovery does not match the active transaction")
        snapshot = ROOT / "releases" / previous
        if (not (snapshot / "VERSION").is_file()
                or _layout().tree_digest(snapshot) != activation.get("previous_digest")):
            raise SystemExit("Previous release is missing or changed")
    elif action == "rollback":
        previous = _activation().get("previous")
        if not previous:
            raise SystemExit("no immutable previous release is available")
        _activate(previous, None)
        _restart_runtime()
    elif action == "restart-runtime":
        _restart_runtime()
    elif action == "start-runtime":
        _start_runtime()
    elif action == "stop-runtime":
        _stop_runtime()
    else:
        raise SystemExit(f"unsupported action: {action}")


if __name__ == "__main__":
    main()
'''

_DISPOSABLE_RUNTIME = '''#!/usr/bin/env python3
"""Disposable running Vertep runtime: serves health for the active release."""

import json
import os
import sys
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(sys.argv[1])
RECORD = {"instance": uuid.uuid4().hex, "pid": os.getpid(),
          "version": (ROOT / "current" / "VERSION").read_text(encoding="utf-8").strip(),
          "operation_id": sys.argv[2] if len(sys.argv) > 2 else "",
          "started_at": datetime.now(timezone.utc).isoformat()}


class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"status": "ok", **RECORD}).encode("utf-8")
        self.send_response(200 if self.path == "/api/health" else 404)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return None


server = ThreadingHTTPServer(("127.0.0.1", 0), Health)
RECORD["port"] = server.server_address[1]
runtime = ROOT / "runtime"
runtime.mkdir(exist_ok=True)
temporary = runtime / f".instance.{os.getpid()}.tmp"
temporary.write_text(json.dumps(RECORD), encoding="utf-8")
os.replace(temporary, runtime / "instance.json")
server.serve_forever()
'''

_DISPOSABLE_BASH_CONSUMER = """#!/bin/bash
set -euo pipefail
ROOT=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
exec python3 "$ROOT/scripts/vertep-host.py" "$@"
"""


@pytest.fixture
def disposable_deployment():
    """Build a disposable Vertep installation with the host-consumer contract.

    The installation keeps immutable releases below ``releases/``, activates one
    of them as the active runtime instance and exposes its ``VERSION`` through
    ``current/VERSION``, exactly like the appliance release layout.  The host
    consumer performs the real instance switch, so the update agent observes a
    replaced runtime instead of a marker file.
    """

    def build(root: Path, current_version: str = "0.0.0.1") -> Path:
        root = Path(root)
        scripts = root / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        (scripts / "vertep-host.py").write_text(_DISPOSABLE_HOST_CONSUMER, encoding="utf-8")
        (scripts / "vertep-runtime.py").write_text(_DISPOSABLE_RUNTIME, encoding="utf-8")
        if os.name == "nt":
            (scripts / "vertep").write_text(_DISPOSABLE_HOST_CONSUMER, encoding="utf-8")
        else:
            consumer = scripts / "vertep"
            consumer.write_text(_DISPOSABLE_BASH_CONSUMER, encoding="utf-8")
            consumer.chmod(0o755)
        shutil.copyfile(Path(__file__).parents[1] / "scripts" / "safe-extract.py",
                        scripts / "safe-extract.py")
        shutil.copyfile(Path(__file__).parents[1] / "scripts" / "release-layout.py",
                        scripts / "release-layout.py")
        release = root / "releases" / current_version
        release.mkdir(parents=True, exist_ok=True)
        (release / "VERSION").write_text(current_version, encoding="utf-8")
        (release / "application.txt").write_text(f"runtime {current_version}", encoding="utf-8")
        layout_spec = importlib.util.spec_from_file_location("release_layout", scripts / "release-layout.py")
        layout = importlib.util.module_from_spec(layout_spec)
        layout_spec.loader.exec_module(layout)
        (release / ".release.json").write_text(
            json.dumps({"version": current_version, "sha256": layout.tree_digest(release)}), encoding="utf-8")
        (root / "VERSION").write_text(current_version, encoding="utf-8")
        current = root / "current"
        if os.name != "nt":
            current.symlink_to(Path("releases") / current_version, target_is_directory=True)
        else:
            shutil.copytree(release, current)
        (root / ".activation.json").write_text(
            json.dumps({"current": current_version, "previous": None}), encoding="utf-8")
        subprocess.run([sys.executable, str(scripts / "vertep-host.py"), "start-runtime"],
                       check=True, timeout=60)
        built.append(root)
        return root

    built: list[Path] = []
    yield build
    for root in built:
        subprocess.run([sys.executable, str(root / "scripts" / "vertep-host.py"), "stop-runtime"],
                       timeout=60)


class SignedUpdateServer:
    """A real HTTPS update origin publishing RSA-signed release manifests."""

    def __init__(self, root: Path):
        import datetime as _dt
        import functools
        import ipaddress
        import ssl
        from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        self.root = Path(root)
        self.files = self.root / "origin"
        self.files.mkdir(parents=True, exist_ok=True)
        self.sequence = 0
        from tests.release_signing import signing_key
        self._signing_key = signing_key()
        self.public_key = self.root / "update-public.pem"
        self.public_key.write_bytes(self._signing_key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        tls_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
        now = _dt.datetime.now(_dt.timezone.utc)
        certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                       .public_key(tls_key.public_key()).serial_number(x509.random_serial_number())
                       .not_valid_before(now - _dt.timedelta(minutes=5))
                       .not_valid_after(now + _dt.timedelta(days=1))
                       .add_extension(x509.SubjectAlternativeName(
                           [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
                       .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                       .sign(tls_key, hashes.SHA256()))
        self.certificate = self.root / "update-origin.crt"
        self.certificate.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        tls_key_path = self.root / "update-origin.key"
        tls_key_path.write_bytes(tls_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.certificate, tls_key_path)

        class Quiet(SimpleHTTPRequestHandler):
            def log_message(self, *_args):
                return None

        self._server = ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(Quiet, directory=str(self.files)))
        self._server.socket = context.wrap_socket(self._server.socket, server_side=True)
        self.url = f"https://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def environment(self) -> dict[str, str]:
        return {"VERTEP_UPDATE_SERVER": self.url, "SSL_CERT_FILE": str(self.certificate),
                "UPDATE_PUBLIC_KEY": str(self.public_key), "UPDATE_CHANNEL": "stable",
                "UPDATE_HTTP_RETRIES": "1"}

    def publish(self, version: str, package: Path, *, tamper: bool = False, **fields) -> dict:
        """Serve ``package`` as the signed stable release ``version``; ``fields`` are signed too."""
        import base64
        import hashlib
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        from core.update_protocol import canonical_manifest

        self.sequence += 1
        relative = f"v1/packages/vertep-{version}.tar.gz"
        target = self.files / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(package, target)
        manifest = {"version": version, "channel": "stable", "required": False,
                    "package": relative, "release_sequence": self.sequence,
                    "sha256": hashlib.sha256(target.read_bytes()).hexdigest(), **fields}
        if "package_url" in manifest:  # a signed package URL on another origin
            manifest["package"] = manifest.pop("package_url")
        manifest["signature"] = base64.b64encode(self._signing_key.sign(
            canonical_manifest(manifest), padding.PKCS1v15(), hashes.SHA256())).decode()
        if tamper:
            manifest["sha256"] = "0" * 64
        latest = self.files / "v1" / "releases" / "stable" / "latest.json"
        latest.parent.mkdir(parents=True, exist_ok=True)
        latest.write_text(json.dumps(manifest), encoding="utf-8")
        return manifest

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def signed_update_server(tmp_path, monkeypatch):
    """Real HTTPS update origin; the update agent verifies its signature itself."""
    server = SignedUpdateServer(tmp_path / "update-origin")
    for key, value in server.environment().items():
        monkeypatch.setenv(key, value)
    yield server
    server.close()


# One loadgroup lane for real browsers and tests that modify Docker networking.
# Creating or deleting a bridge can cancel unrelated Chromium requests even
# on loopback. Keep the existing process-state group in the same lane and
# include hybrid tests that need a browser and Docker within one scenario.
_XDIST_TOGETHER = frozenset({
    "test_application_modules_host",
    "test_backup_process_acceptance",
    "test_character_engine_worker_gate",
    "test_demo_module_e2e",
    "test_gpu_built_inventory",
    "test_issue_553_ac6_ac7_ac11",
    "test_issue_633_monitoring",
    "test_lab_eval_546",
    "test_lab_web_e2e",
    "test_module_trust_isolation",
    "test_monitoring_module_ui_offline",
    "test_monitoring_scrape",
    "test_node_process_acceptance",
    "test_provider_process_acceptance",
    "test_prune_images",
    "test_publisher_module_container",
    "test_queue_redis_contract",  # Flushes the shared Redis test database.
    "test_redis_compose_hardening",
    "test_smb_integration",
    "test_telegram_durable_acceptance",
    "test_update_operation_lifecycle",
    "test_web_ui_container",
    "test_worker_roles",
})


def pytest_addoption(parser):
    parser.addoption("--lane", choices=("together", "rest"),
                     help="run only the sequential browser/container lane, or everything except it")


@pytest.hookimpl(tryfirst=True)  # xdist reads the closest group in its own hook.
def pytest_collection_modifyitems(config, items):
    together = set()
    for item in items:
        stem = item.path.stem
        if (stem in _XDIST_TOGETHER or "_browser" in stem or stem.endswith("_docker")
                or "module_postgres" in item.fixturenames):
            # Some modules already have a different module-level group.
            # The item-level group must win so they cannot run on another worker.
            item.add_marker(pytest.mark.xdist_group("together"), append=False)
            together.add(item)
    lane = config.getoption("--lane")
    if lane:
        items[:] = [item for item in items if (item in together) == (lane == "together")]



@pytest.fixture(autouse=True)
def module_pages_active(request, monkeypatch):
    """The suite exercises the CORE API of module pages (characters, brands, publishing) without
    running their module containers: by default those modules count as active. Tests of the rule
    itself opt out with ``@pytest.mark.strict_module_pages``. Production has no such allowance."""
    if not request.node.get_closest_marker("strict_module_pages"):
        from core.module import navigation
        from tests.module_menu import with_official_pages
        from tests.profile_modules import install
        install(monkeypatch.setattr)
        real = navigation.navigation
        monkeypatch.setattr(navigation, "module_ready", lambda module_id: True)
        monkeypatch.setattr(navigation, "navigation", lambda: with_official_pages(real()))


@pytest.fixture(autouse=True)
def legacy_channel_allowance(request, monkeypatch):
    """#502: for the pre-#502 suite a brand publishing without a configured channel
    record gets a test-only ``legacy-<type>`` channel that counts as configured and
    whose own secrets are the platform names stored by those tests. Tests of the strict rule opt out with
    ``@pytest.mark.strict_channel_credentials``. Production never synthesises this
    channel (core.publishing_targets) and has no installation-wide credentials."""
    if request.node.get_closest_marker("strict_channel_credentials"):
        yield
        return
    from core import channel_secrets, publishing_targets
    from core.models import Channel
    original = publishing_targets.brand_channel
    original_key, original_mode = channel_secrets.key, channel_secrets.mode

    def with_allowance(brand_id, channel_type, target=None, channel_id=None):
        found = original(brand_id, channel_type, target, channel_id)
        if found is not None or not brand_id:
            return found
        return Channel(channel_id=f"legacy-{channel_type}", brand_id=brand_id, channel_type=channel_type,
                       target=target or "legacy")

    monkeypatch.setattr(publishing_targets, "brand_channel", with_allowance)
    monkeypatch.setattr(channel_secrets, "key", lambda channel_id, name: name
                        if channel_id.startswith("legacy-") else original_key(channel_id, name))
    monkeypatch.setattr(channel_secrets, "mode", lambda channel, stored=None: "own"
                        if channel is not None and channel.channel_id.startswith("legacy-")
                        else original_mode(channel, stored))
    yield


@pytest.fixture
def video_revision_profile(tmp_path, monkeypatch):
    """Provide the profile requested by the video revision suites through their test module."""
    from core.configuration import CharacterConfig, save_character
    root = tmp_path / "characters"
    monkeypatch.setenv("CHARACTERS_ROOT", str(root))
    save_character(root, CharacterConfig(id="test_char", name="Revision fixture"))
