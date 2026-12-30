"""#354: actual Backup Service processes, encrypted restore and consumer read-back."""
import base64
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import random
import socket
import subprocess
import sys
import time

import httpx
import pytest

from tests.acceptance_provenance import acceptance_provenance
from tests.telegram_patching import patch_telegram

ROOT = Path(__file__).resolve().parents[1]


def reserved_port() -> int:
    """A port for a process started later: below the ephemeral range, so nobody else is handed it meanwhile."""
    while True:
        port = random.randint(20000, 32000)
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port


def wait_for(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.1)
    pytest.fail("Timed out waiting for disposable process boundary")


def stop_process(process, timeout=30):
    """Stop a disposable service; a graceful shutdown that hangs is killed.

    The crash acceptance kills CORE while a restore mutation is still running, so
    uvicorn can hold the graceful shutdown longer than any fixed short wait.  The
    test needs the process gone (that is the simulated crash), not a specific
    signal transition.
    """
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=timeout)


@pytest.fixture
def backup_process(tmp_path):
    processes, handles, clients = [], [], []
    config, storage = tmp_path / "config", tmp_path / "storage"
    config.mkdir()
    storage.mkdir()
    env = dict(os.environ, BACKUP_ROOT=str(tmp_path / "backups"),
        BACKUP_CONFIG_ROOT=str(config), BACKUP_STORAGE_ROOT=str(storage), BACKUP_SOURCES="",
        BACKUP_RESTORE_STATE_DIR=str(tmp_path / "restore-state"),
        BACKUP_ENCRYPTION_KEY=base64.b64encode(b"synthetic-backup-key-32-bytes!!!!!"[:32]).decode(),
        BACKUP_PG_DUMP_CMD="", BACKUP_REDIS_DUMP_CMD="", BACKUP_CORE_URL="", CORE_ADDRESS="")

    def launch(overrides=None, port=None, app_name="services.backup_service:app", ready_path="/health", headers=None):
        if port is None:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
        log = (tmp_path / f"backup-process-{len(processes)}.log").open("w", encoding="utf-8")
        handles.append(log)
        process = subprocess.Popen([sys.executable, "-m", "uvicorn", app_name,
            "--host", "127.0.0.1", "--port", str(port)], cwd=ROOT,
            env={**env, **(overrides or {})}, stdout=log, stderr=subprocess.STDOUT)
        processes.append(process)
        # The disposable service is loopback-only, regardless of ambient proxies.
        api = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=30, headers=headers, trust_env=False)
        clients.append(api)
        def ready():
            assert process.poll() is None, "Backup process exited; see process log"
            try:
                return api.get(ready_path).status_code == 200
            except httpx.HTTPError:
                return False
        wait_for(ready)
        return process, api
    yield {"launch": launch, "root": tmp_path, "storage": storage, "config": config}
    for process in processes:
        stop_process(process)
    for client in clients:
        client.close()
    for handle in handles:
        handle.close()


def challenge(api, sid):
    response = api.post(f"/snapshots/{sid}/restore")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "confirmation_required"
    return response.json()["confirmation_token"]


def _assert_confirmation_tokens_not_logged(root, tokens):
    """#677: use actual Uvicorn access logs and persisted diagnostics/audit."""
    assert tokens
    logs = list(root.glob("backup-process-*.log"))
    assert logs
    access = "\n".join(p.read_text(encoding="utf-8") for p in logs)
    assert "/restore/confirm HTTP/1.1" in access
    assert "/restore/confirm?token=" not in access
    # confirmations.json is the private, durable challenge store, not a journal.
    diagnostics = [
        root / "restore-state/operations.json",
        *list((root / "telegram-operations").rglob("*.json")),
        *list((root / "telegram-operations").rglob("*.jsonl")),
        *list(root.glob("*-update/system-state.json")),
    ]
    text = access + "\n".join(p.read_text(encoding="utf-8") for p in diagnostics if p.is_file())
    for token in tokens:
        assert token not in text, "restore confirmation appeared in logs/diagnostic/audit"


def _docker(command, *, timeout=120):
    return subprocess.run(["docker", *command], text=True, capture_output=True,
                          timeout=timeout, check=False)


def _published_port(container: str, port: str) -> int:
    result = _docker(["port", container, port])
    assert result.returncode == 0, result.stderr
    return int(result.stdout.strip().rsplit(":", 1)[1])


@pytest.fixture
def connected_restore_dependencies():
    """Disposable real dependencies for the healthy CORE restore boundary.

    A successful transition to NORMAL is deliberately run only when the CI job
    supplies a PostgreSQL service and a Linux Docker daemon.  A stub HTTP
    endpoint must not stand in for either Redis, Docker or Ollama health.
    """
    required = os.getenv("VERTEP_REQUIRE_CONNECTED_RESTORE") == "1"
    database_url = os.getenv("VERTEP_CONNECTED_RESTORE_DATABASE_URL", "")
    if not required:
        pytest.skip("connected healthy restore environment is not required locally")
    if _docker(["info"]).returncode != 0:
        pytest.fail("Linux Docker daemon is required for connected restore acceptance")
    containers = []
    try:
        if not database_url:
            # A job without a PostgreSQL service (the Browser job) gets a disposable one.
            started = _docker(["run", "-d", "--rm", "-e", "POSTGRES_PASSWORD=ci-only",
                               "-e", "POSTGRES_USER=vertep", "-e", "POSTGRES_DB=vertep",
                               "-p", "127.0.0.1::5432", "postgres:16-alpine"], timeout=300)
            assert started.returncode == 0, started.stderr
            containers.append(started.stdout.strip())
            database_url = (f"postgresql://vertep:ci-only@127.0.0.1:"
                            f"{_published_port(containers[-1], '5432/tcp')}/vertep")
            wait_for(lambda: _docker(["exec", containers[-1], "pg_isready", "-U", "vertep"])
                     .returncode == 0, timeout=90)
        for image, port in (("redis:7.4-alpine", "6379"), ("ollama/ollama:0.5.7", "11434")):
            started = _docker(["run", "-d", "--rm", "-p", f"127.0.0.1::{port}", image], timeout=300)
            assert started.returncode == 0, started.stderr
            containers.append(started.stdout.strip())
        redis_port = _published_port(containers[-2], "6379/tcp")
        ollama_port = _published_port(containers[-1], "11434/tcp")
        ollama_url = f"http://127.0.0.1:{ollama_port}"
        wait_for(lambda: httpx.get(f"{ollama_url}/api/tags", timeout=1).status_code == 200,
                 timeout=90)
        yield {"database_url": database_url, "redis_url": f"redis://127.0.0.1:{redis_port}/15",
               "ollama_url": ollama_url}
    finally:
        for container in containers:
            _docker(["rm", "-f", container])


def test_real_restore_confirmation_restart_and_tamper(backup_process):
    data = backup_process["storage"] / "record.json"
    original = b'{"version":1,"artifact":"approved-output"}'
    data.write_bytes(original)
    process, api = backup_process["launch"]()
    snapshot = api.post("/snapshots", json={"job_id": "process-proof"}).json()
    sid = snapshot["snapshot_id"]
    token = challenge(api, sid)
    tokens = [token]
    other = api.post("/snapshots", json={"job_id": "other"}).json()["snapshot_id"]
    assert api.post(f"/snapshots/{other}/restore/confirm", json={"token": token}).status_code == 401
    process.terminate()
    process.wait(timeout=15)
    process, api = backup_process["launch"]()
    data.write_bytes(b"mutated after snapshot")
    response = api.post(f"/snapshots/{sid}/restore/confirm", json={"token": token})
    assert response.status_code == 200, response.text
    assert data.read_bytes() == original
    process.terminate()
    process.wait(timeout=15)
    _, api = backup_process["launch"]()
    assert api.get(f"/snapshots/{sid}/restore/progress").json()["status"] == "done"
    assert api.post(f"/snapshots/{sid}/restore/confirm", json={"token": token}).status_code == 401
    token = challenge(api, other)
    tokens.append(token)
    archive = backup_process["root"] / "backups" / f"{other}.vtbackup"
    archive.write_bytes(archive.read_bytes() + b"synthetic tampering")
    before = data.read_bytes()
    response = api.post(f"/snapshots/{other}/restore/confirm", json={"token": token})
    assert response.status_code == 409 and data.read_bytes() == before
    assert token not in response.text

    # Expire another real challenge in the durable store; no five-minute sleep.
    expired = challenge(api, sid)
    tokens.append(expired)
    confirmations = backup_process["root"] / "restore-state/confirmations.json"
    durable = json.loads(confirmations.read_text())
    durable[expired]["expires_at"] = time.time() - 1
    confirmations.write_text(json.dumps(durable))
    response = api.post(f"/snapshots/{sid}/restore/confirm", json={"token": expired})
    assert response.status_code == 401 and data.read_bytes() == before
    assert expired not in response.text
    malformed = api.post(f"/snapshots/{sid}/restore/confirm", json={"token": {"unexpected": expired}})
    assert malformed.status_code == 422 and expired not in malformed.text
    legacy = api.post(f"/snapshots/{sid}/restore/confirm", params={"token": expired})
    assert legacy.status_code == 422 and expired not in legacy.text
    _assert_confirmation_tokens_not_logged(backup_process["root"], tokens)


def test_core_caller_fences_writers_and_unhealthy_restore_cannot_enter_normal(backup_process):
    root = backup_process["root"]
    config = root / "core-config"
    config.mkdir()
    (config / "users.json").write_text("{}", encoding="utf-8")
    (config / "installation.json").write_text('{"completed_at":"2026-01-01"}', encoding="utf-8")
    core_port = reserved_port()
    internal_key = "synthetic-backup-internal-key"
    _, service = backup_process["launch"]({"BACKUP_CORE_URL": f"http://127.0.0.1:{core_port}",
                                          "BACKUP_ADMISSION_CONFIG_ROOT": str(config),
                                          "INTERNAL_API_KEY": internal_key})
    core_env = {"CONFIG_ROOT": str(config), "UPDATE_STATE_DIR": str(root / "core-update"),
        "STORAGE_ROOT": str(root / "core-storage"), "JOB_ROOT": str(root / "core-jobs"),
        "SYSTEM_STATE_BACKEND": "file", "BACKUP_URL": str(service.base_url).rstrip("/"),
        "INTERNAL_API_KEY": internal_key, "ADMIN_USER": "admin", "ADMIN_PASSWORD": "backup-process-admin",
        "USERS_JSON": "", "DATABASE_URL": "", "REDIS_URL": "", "CORE_ADDRESS": "",
        "OLLAMA_URL": "http://127.0.0.1:1", "PROMETHEUS_URL": ""}
    auth = "Basic " + base64.b64encode(b"admin:backup-process-admin").decode()
    process, api = backup_process["launch"](core_env, core_port, "core.app:app", "/api/session",
                                          {"Authorization": auth})
    data = backup_process["storage"] / "record.json"
    data.write_bytes(b"approved original record")
    response = api.post("/api/system/backups")
    assert response.status_code == 200, response.text
    sid = response.json()["snapshot_id"]
    state_headers = {"x-vertep-internal-key": internal_key}
    assert api.post("/api/system/state", json={"state": "MAINTENANCE"}).status_code == 403
    response = api.post(f"/api/system/backups/{sid}/restore")
    assert response.status_code == 200, response.text
    token = response.json()["confirmation_token"]
    assert api.get("/api/system/state").json()["state"] == "MAINTENANCE"
    assert api.post("/api/jobs", json={"topic": "must not be written"}).status_code == 423
    assert api.post("/api/workers/heartbeat", json={"node_name": "blocked"}).status_code == 423
    data.write_bytes(b"mutated disposable record")
    response = api.post(f"/api/system/backups/{sid}/restore/confirm", json={"token": token})
    # The deliberately unavailable Ollama endpoint makes actual CORE unhealthy.
    # The executor must persist failure/EMERGENCY rather than claim NORMAL.
    assert response.status_code == 502, response.text
    assert data.read_bytes() == b"approved original record"
    assert api.get("/api/system/state").json()["state"] == "EMERGENCY"
    assert api.get(f"/api/system/backups/{sid}/restore/progress").json()["status"] == "error"
    operations = json.loads((root / "restore-state/operations.json").read_text(encoding="utf-8"))
    assert operations[sid]["emergency_confirmed"] is True
    assert token not in response.text
    legacy = api.post(f"/api/system/backups/{sid}/restore/confirm", params={"token": token})
    assert legacy.status_code in {422, 423} and token not in legacy.text
    _assert_confirmation_tokens_not_logged(root, [token])
    stop_process(process)
    _, restarted = backup_process["launch"](core_env, core_port, "core.app:app", "/api/session",
                                           {"Authorization": auth})
    assert restarted.get("/api/system/state").json()["state"] == "EMERGENCY"


def test_connected_healthy_restore_returns_normal_after_core_restart(
        backup_process, connected_restore_dependencies):
    """#379 P2/P3: real CORE and Backup Service restore data, report progress
    and enter NORMAL only after their configured Docker/PostgreSQL/Redis/Ollama
    health checks pass.  The restarted CORE reads the durable NORMAL result.
    """
    root = backup_process["root"]
    config = root / "healthy-core-config"
    config.mkdir()
    (config / "users.json").write_text("{}", encoding="utf-8")
    (config / "installation.json").write_text('{"completed_at":"2026-01-01"}', encoding="utf-8")
    core_port = reserved_port()
    internal_key = "synthetic-healthy-restore-key"
    dependencies = connected_restore_dependencies
    _, service = backup_process["launch"]({"BACKUP_CORE_URL": f"http://127.0.0.1:{core_port}",
                                           "BACKUP_ADMISSION_CONFIG_ROOT": str(config),
                                           "INTERNAL_API_KEY": internal_key})
    core_env = {
        "CONFIG_ROOT": str(config), "UPDATE_STATE_DIR": str(root / "healthy-core-update"),
        "STORAGE_ROOT": str(root / "healthy-core-storage"), "JOB_ROOT": str(root / "healthy-core-jobs"),
        "SYSTEM_STATE_BACKEND": "file", "BACKUP_URL": str(service.base_url).rstrip("/"),
        "INTERNAL_API_KEY": internal_key, "ADMIN_USER": "admin", "ADMIN_PASSWORD": "healthy-restore-admin",
        "USERS_JSON": "", "DATABASE_URL": dependencies["database_url"],
        "REDIS_URL": dependencies["redis_url"], "OLLAMA_URL": dependencies["ollama_url"],
        "CORE_ADDRESS": "", "PROMETHEUS_URL": "",
    }
    auth = "Basic " + base64.b64encode(b"admin:healthy-restore-admin").decode()
    process, api = backup_process["launch"](core_env, core_port, "core.app:app", "/api/session",
                                           {"Authorization": auth})
    data = backup_process["storage"] / "connected-record.json"
    original = b"approved connected restore record"
    data.write_bytes(original)
    created = api.post("/api/system/backups")
    assert created.status_code == 200, created.text
    sid = created.json()["snapshot_id"]
    token = api.post(f"/api/system/backups/{sid}/restore").json()["confirmation_token"]
    assert api.get("/api/system/state").json()["state"] == "MAINTENANCE"
    assert api.post("/api/jobs", json={"topic": "blocked during restore"}).status_code == 423
    data.write_bytes(b"mutated connected record")
    confirmed = api.post(f"/api/system/backups/{sid}/restore/confirm", json={"token": token})
    assert confirmed.status_code == 200, confirmed.text
    assert data.read_bytes() == original
    assert api.get(f"/api/system/backups/{sid}/restore/progress").json()["status"] == "done"
    assert api.get("/api/system/state").json()["state"] == "NORMAL"
    stop_process(process)
    _, restarted = backup_process["launch"](core_env, core_port, "core.app:app", "/api/session",
                                             {"Authorization": auth})
    assert restarted.get("/api/system/state").json()["state"] == "NORMAL"


def test_core_caller_surfaces_restore_refusals_without_mutation(backup_process):
    """#379 P3: restore refusals (RBAC, version, integrity, missing snapshot)
    reach the real CORE caller with their own status and never mutate data.
    """
    root = backup_process["root"]
    config = root / "refusal-core-config"
    config.mkdir()
    (config / "users.json").write_text("{}", encoding="utf-8")
    (config / "installation.json").write_text('{"completed_at":"2026-01-01"}', encoding="utf-8")
    from core.security import _hash_secret
    moderator_password = "refusal-moderator-password"
    core_port = reserved_port()
    internal_key = "synthetic-refusal-internal-key"
    _, service = backup_process["launch"]({
        "BACKUP_CORE_URL": f"http://127.0.0.1:{core_port}",
        "BACKUP_ADMISSION_CONFIG_ROOT": str(config),
        "INTERNAL_API_KEY": internal_key,
    })
    core_env = {
        "CONFIG_ROOT": str(config), "UPDATE_STATE_DIR": str(root / "refusal-core-update"),
        "STORAGE_ROOT": str(root / "refusal-core-storage"), "JOB_ROOT": str(root / "refusal-core-jobs"),
        "SYSTEM_STATE_BACKEND": "file", "BACKUP_URL": str(service.base_url).rstrip("/"),
        "INTERNAL_API_KEY": internal_key, "ADMIN_USER": "admin",
        "ADMIN_PASSWORD": "refusal-process-admin", "DATABASE_URL": "", "REDIS_URL": "",
        "CORE_ADDRESS": "", "OLLAMA_URL": "http://127.0.0.1:1", "PROMETHEUS_URL": "",
        "USERS_JSON": json.dumps({
            "reader": {"password_hash": _hash_secret(moderator_password), "role": "moderator"}}),
    }
    admin_auth = "Basic " + base64.b64encode(b"admin:refusal-process-admin").decode()
    moderator_auth = "Basic " + base64.b64encode(
        f"reader:{moderator_password}".encode("utf-8")).decode()
    _, api = backup_process["launch"](core_env, core_port, "core.app:app", "/api/session",
                                      {"Authorization": admin_auth})
    data = backup_process["storage"] / "refusal-record.json"
    original = b"approved refusal record"
    data.write_bytes(original)
    missing = "missing-snapshot"

    # RBAC rejects before the Backup Service is asked and before any fence.
    with httpx.Client(base_url=api.base_url, timeout=30) as anonymous:
        assert anonymous.post(f"/api/system/backups/{missing}/restore").status_code == 401
    with httpx.Client(base_url=api.base_url, timeout=30, headers={"Authorization": moderator_auth}) as moderator:
        assert moderator.post(f"/api/system/backups/{missing}/restore").status_code == 403
    state = api.get("/api/system/state").json()
    assert state["state"] == "NORMAL" and state["operation_id"] is None

    # A refused challenge keeps its own 4xx and releases the restore fence.
    refused = api.post(f"/api/system/backups/{missing}/restore")
    assert refused.status_code == 404, refused.text
    assert "HTTP 404" in refused.json()["detail"]
    assert "не знайдено" not in refused.json()["detail"]
    state = api.get("/api/system/state").json()
    assert state["state"] == "NORMAL" and state["operation_id"] is None

    created = api.post("/api/system/backups")
    assert created.status_code == 200, created.text
    sid = created.json()["snapshot_id"]
    challenged = api.post(f"/api/system/backups/{sid}/restore")
    assert challenged.status_code == 200, challenged.text
    token = challenged.json()["confirmation_token"]
    assert api.get("/api/system/state").json()["state"] == "MAINTENANCE"
    snapshots_before = sorted(path.name for path in (root / "backups").glob("*.vtbackup"))
    receipt_path = root / "backups" / f"{sid}.json"
    archive = root / "backups" / f"{sid}.vtbackup"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))

    def refusal(label, status_check=409):
        response = api.post(f"/api/system/backups/{sid}/restore/confirm", json={"token": token})
        assert response.status_code == status_check, f"{label}: {response.text}"
        assert f"HTTP {status_check}" in response.json()["detail"], label
        assert data.read_bytes() == original, label
        assert api.get(f"/api/system/backups/{sid}/restore/progress").json()["status"] != "done", label
        assert sorted(path.name for path in (root / "backups").glob("*.vtbackup")) == snapshots_before, label
        assert api.get("/api/system/state").json()["state"] == "MAINTENANCE", label
        return response

    for label, changed in (
        ("format", {**receipt, "format": "VERTEP-BACKUP-v0"}),
        ("encryption", {**receipt, "encryption": "ROT13"}),
        ("size", {**receipt, "size_bytes": int(receipt.get("size_bytes", 0)) + 1}),
    ):
        receipt_path.write_text(json.dumps(changed), encoding="utf-8")
        refusal(label)
    receipt_path.unlink()
    refusal("missing-receipt")
    for label, changed in (
        ("identity", {**receipt, "snapshot_id": "another-snapshot"}),
        ("type", {**receipt, "file": "another-snapshot.vtbackup"}),
    ):
        receipt_path.write_text(json.dumps(changed), encoding="utf-8")
        refusal(label)
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    pristine = archive.read_bytes()
    archive.write_bytes(pristine[: len(pristine) // 2])
    refusal("partial")
    archive.write_bytes(pristine + b"synthetic tampering")
    response = refusal("tampered")
    assert "Checksum" not in response.json()["detail"]

    # Retry: once the snapshot is intact again the same confirmation token passes
    # every integrity gate and the restore really runs.  This caller has no
    # PostgreSQL/Redis, so the post-restore health gate must refuse NORMAL; the
    # healthy completion is proven by the connected CI test.
    archive.write_bytes(pristine)
    data.write_bytes(b"changed after snapshot")
    retried = api.post(f"/api/system/backups/{sid}/restore/confirm", json={"token": token})
    assert retried.status_code == 502, retried.text
    assert data.read_bytes() == original, "the retried restore did not run"
    progress = api.get(f"/api/system/backups/{sid}/restore/progress").json()
    assert progress["status"] == "error" and "health check" in progress["message"]
    assert api.get("/api/system/state").json()["state"] == "EMERGENCY"
    # The restore that really ran first saved exactly one copy of the changed data.
    added = sorted({path.name for path in (root / "backups").glob("*.vtbackup")} - set(snapshots_before))
    assert len(added) == 1
    pre_restore = json.loads((root / "backups" / added[0]).with_suffix(".json").read_text(encoding="utf-8"))
    assert pre_restore["job_id"] == f"pre-restore:{sid}"

def _core_caller(backup_process, label: str, backup_overrides: dict | None = None):
    """A real Backup Service process and a real CORE process wired as in production."""
    root = backup_process["root"]
    config = root / f"{label}-core-config"
    config.mkdir()
    (config / "users.json").write_text("{}", encoding="utf-8")
    (config / "installation.json").write_text('{"completed_at":"2026-01-01"}', encoding="utf-8")
    core_port = reserved_port()
    internal_key = f"synthetic-{label}-internal-key"
    _, service = backup_process["launch"]({
        "BACKUP_CORE_URL": f"http://127.0.0.1:{core_port}",
        "BACKUP_ADMISSION_CONFIG_ROOT": str(config), "INTERNAL_API_KEY": internal_key,
        **(backup_overrides or {})})
    password = f"{label}-process-admin"
    _, api = backup_process["launch"]({
        "CONFIG_ROOT": str(config), "UPDATE_STATE_DIR": str(root / f"{label}-core-update"),
        "STORAGE_ROOT": str(root / f"{label}-core-storage"), "JOB_ROOT": str(root / f"{label}-core-jobs"),
        "SYSTEM_STATE_BACKEND": "file", "BACKUP_URL": str(service.base_url).rstrip("/"),
        "INTERNAL_API_KEY": internal_key, "ADMIN_USER": "admin", "ADMIN_PASSWORD": password,
        "DATABASE_URL": "", "REDIS_URL": "", "CORE_ADDRESS": "", "OLLAMA_URL": "http://127.0.0.1:1",
        "PROMETHEUS_URL": "",
    }, core_port, "core.app:app", "/api/session",
        {"Authorization": "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()})
    return api, internal_key


class _TelegramAnswers:
    """Captures what the Telegram handler answers; no live Telegram is involved."""

    answers: list[str] = []

    def answer_callback(self, callback_id, text, *args, **kwargs):
        self.answers.append(text)
        return {"ok": True}

    def send_message(self, chat_id, text, *args, **kwargs):
        self.answers.append(text)
        return {"ok": True}


def test_telegram_restore_caller_reports_refusals_and_retry_through_core(
        backup_process, monkeypatch, tmp_path):
    """#390 P3: the Telegram restore caller drives the real CORE and Backup Service
    processes: a tampered or missing snapshot is refused back to the chat without
    mutation, and a retry with an intact snapshot runs the restore."""
    import core.telegram.handlers as handlers
    from core.operations import list_operations

    root = backup_process["root"]
    api, internal_key = _core_caller(backup_process, "telegram")
    monkeypatch.setenv("CORE_API_URL", str(api.base_url).rstrip("/"))
    monkeypatch.setenv("INTERNAL_API_KEY", internal_key)
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path / "telegram-operations"))
    _TelegramAnswers.answers = []
    patch_telegram(monkeypatch, "TelegramAdapter", _TelegramAnswers)

    data = backup_process["storage"] / "telegram-record.json"
    original = b"approved telegram record"
    data.write_bytes(original)
    created = api.post("/api/system/backups")
    assert created.status_code == 200, created.text
    sid = created.json()["snapshot_id"]
    archive = root / "backups" / f"{sid}.vtbackup"
    pristine = archive.read_bytes()

    tokens = set()

    def execute(snapshot_id: str) -> str:
        handlers._sys_restore_execute({"id": f"cb-{len(_TelegramAnswers.answers)}"}, "42",
                                      "sys_restore_execute", snapshot_id)
        confirmation_store = root / "restore-state/confirmations.json"
        if confirmation_store.exists():
            tokens.update(json.loads(confirmation_store.read_text()))
        return _TelegramAnswers.answers[-1]

    def operation_for(snapshot_id: str) -> dict:
        return next(item for item in list_operations(200)
                    if item.get("type") == "restore" and item.get("target") == snapshot_id)

    # A missing snapshot is refused at the challenge.
    answer = execute("missing-snapshot")
    assert answer.startswith("❌") and "404" in answer, answer
    assert operation_for("missing-snapshot")["status"] == "FAILED"

    # A tampered archive is refused at the confirmation, without touching data.
    data.write_bytes(b"changed after snapshot")
    archive.write_bytes(pristine + b"synthetic tampering")
    answer = execute(sid)
    assert answer.startswith("❌") and "409" in answer, answer
    assert operation_for(sid)["status"] == "FAILED"
    assert data.read_bytes() == b"changed after snapshot"
    assert archive.read_bytes() == pristine + b"synthetic tampering"

    # Retry with the intact snapshot: the restore really runs.  This CORE has no
    # PostgreSQL/Redis, so its post-restore health gate refuses NORMAL and the chat
    # is told so instead of being told the restore succeeded.
    archive.write_bytes(pristine)
    answer = execute(sid)
    assert data.read_bytes() == original, "the retried Telegram restore did not run"
    assert answer.startswith("❌"), answer
    assert api.get(f"/api/system/backups/{sid}/restore/progress").json()["status"] == "error"
    assert api.get("/api/system/state").json()["state"] == "EMERGENCY"
    statuses = [item["status"] for item in list_operations(200)
                if item.get("type") == "restore" and item.get("target") == sid]
    assert statuses.count("FAILED") == 2 and "COMPLETED" not in statuses
    assert list((root / "telegram-operations").rglob("*.audit.jsonl"))
    _assert_confirmation_tokens_not_logged(root, tokens)
    assert all(token not in answer for token in tokens for answer in _TelegramAnswers.answers)


def test_core_caller_reports_a_failed_remote_copy_without_a_successful_receipt(backup_process):
    """#386.6: a configured remote copy that fails reaches the CORE caller as an
    error, and no snapshot is reported as created."""
    root = backup_process["root"]
    api, _ = _core_caller(backup_process, "remote", {"BACKUP_REMOTE_CMD": "exit 3"})
    before = sorted(path.name for path in (root / "backups").glob("*.json"))

    response = api.post("/api/system/backups")
    assert response.status_code >= 400, response.text
    assert "BACKUP_REMOTE_CMD" not in response.text, "the caller must not leak the command"
    assert sorted(path.name for path in (root / "backups").glob("*.json")) == before
    listed = api.get("/api/system/backups")
    if listed.status_code == 200:
        assert all(item.get("remote_copy") is not True for item in listed.json().get("backups", listed.json())
                   if isinstance(item, dict))


def test_crash_and_competing_process_keep_restore_fence(backup_process):
    root = backup_process["root"]
    data = backup_process["storage"] / "record.json"
    data.write_text("approved before backup", encoding="utf-8")
    dump = root / "database.dump"
    dump_script, restore_script = root / "dump.py", root / "restore-tool.py"
    dump_script.write_text("from pathlib import Path\nimport sys\nPath(sys.argv[1]).write_bytes(b'synthetic external DB transport')", encoding="utf-8")
    restore_script.write_text("from pathlib import Path\nimport sys,time\nroot=Path(sys.argv[1])\n(root/'tool-started').write_text('started')\nwhile not (root/'tool-release').exists(): time.sleep(.1)\n", encoding="utf-8")
    def command(script, arg):
        if os.name == "nt":
            return subprocess.list2cmdline([sys.executable, str(script), str(arg)])
        import shlex
        return shlex.join([sys.executable, str(script), str(arg)])
    overrides = {"BACKUP_PG_DUMP_CMD": command(dump_script, dump), "BACKUP_PG_DUMP_PATH": str(dump),
                 "BACKUP_PG_RESTORE_CMD": command(restore_script, root)}
    process, api = backup_process["launch"](overrides)
    sid = api.post("/snapshots", json={"job_id": "crash-proof"}).json()["snapshot_id"]
    token = challenge(api, sid)
    _, competitor = backup_process["launch"](overrides)
    competitor_token = challenge(competitor, sid)
    data.write_text("mutation", encoding="utf-8")
    with concurrent.futures.ThreadPoolExecutor() as pool:
        running = pool.submit(api.post, f"/snapshots/{sid}/restore/confirm", json={"token": token})
        try:
            wait_for(lambda: (root / "tool-started").exists())
            guard_path = root / "restore-state/restore.guard"
            guard = json.loads(guard_path.read_text(encoding="utf-8"))
            guard["started_at"] = 0  # TTL expiry must not steal this live mutation.
            guard_path.write_text(json.dumps(guard), encoding="utf-8")
            # Files are untouched until the PostgreSQL restore succeeds.
            assert data.read_text(encoding="utf-8") == "mutation"
            response = competitor.post(f"/snapshots/{sid}/restore/confirm", json={"token": competitor_token})
            assert response.status_code == 409, response.text
            assert competitor.get(f"/snapshots/{sid}/restore/progress").json()["status"] == "running"
            # Crash immediately; graceful shutdown can wait for the blocked restore.
            process.kill()
            process.wait(timeout=15)
        finally:
            (root / "tool-release").write_text("release own test transport", encoding="utf-8")
        with pytest.raises(httpx.HTTPError):
            running.result(timeout=15)
    _, restarted = backup_process["launch"](overrides)
    progress = restarted.get(f"/snapshots/{sid}/restore/progress").json()
    assert progress["status"] == "error"
    assert data.read_text(encoding="utf-8") == "mutation"
    operation = json.loads((root / "restore-state" / "operations.json").read_text())[sid]
    assert operation["emergency_confirmed"] is False
    assert "CORE" in operation["emergency_error"]
    token = challenge(restarted, sid)
    assert restarted.post(f"/snapshots/{sid}/restore/confirm", json={"token": token}).status_code == 409


def test_approved_media_consumer_readback_after_actual_restore_and_restart(backup_process, fleet, monkeypatch):
    from tests import media_harness as harness
    from tests.test_full_media_harness import _run_to_video
    from core.state import store
    job_id = harness.create_job(fleet)
    _run_to_video(fleet, monkeypatch, job_id)
    harness.approve_video(fleet, job_id)
    harness.register_publisher(fleet)
    assert fleet.post(f"/api/jobs/{job_id}/publish", json=["youtube"]).status_code == 200
    task = harness.claim_publish(fleet, job_id, channel="youtube")
    harness.submit_publish_receipt(fleet, job_id, task, harness.sandbox_receipt("youtube", task))
    job = harness.wait_for_status(fleet, job_id, "PUBLISHED")
    boards = fleet.get(f"/api/jobs/{job_id}/storyboards").json()
    video = harness.video_evidence(job_id, job)
    files = {Path(path): Path(path).read_bytes() for path in video["files"]}
    process, api = backup_process["launch"]({"BACKUP_SOURCES": f"storage:{store.root}"})
    sid = api.post("/snapshots", json={"job_id": job_id}).json()["snapshot_id"]
    token = challenge(api, sid)
    for path in files:
        path.write_bytes(b"mutated own disposable render")
    response = api.post(f"/snapshots/{sid}/restore/confirm", json={"token": token})
    assert response.status_code == 200, response.text
    process.terminate()
    process.wait(timeout=15)
    backup_process["launch"]({"BACKUP_SOURCES": f"storage:{store.root}"})
    restored = harness.restart_store().jobs[job_id]
    assert restored.status.value == "PUBLISHED"
    assert restored.active_video_version == job["active_video_version"]
    assert restored.publication_results == job["publication_results"]
    assert restored.published_to == job["published_to"]
    consumer_config = backup_process["root"] / "consumer-config"
    consumer_config.mkdir()
    (consumer_config / "users.json").write_text("{}", encoding="utf-8")
    (consumer_config / "installation.json").write_text('{"completed_at":"2026-01-01"}', encoding="utf-8")
    auth = "Basic " + base64.b64encode(b"admin:backup-consumer-admin").decode()
    _, consumer = backup_process["launch"]({"CONFIG_ROOT": str(consumer_config),
        "JOB_ROOT": str(store.root), "STORAGE_ROOT": str(store.root.parent),
        "UPDATE_STATE_DIR": str(backup_process["root"] / "consumer-update"),
        "ADMIN_USER": "admin", "ADMIN_PASSWORD": "backup-consumer-admin", "USERS_JSON": "",
        "DATABASE_URL": "", "REDIS_URL": "", "SYSTEM_STATE_BACKEND": "file"},
        app_name="core.app:app", ready_path="/api/session", headers={"Authorization": auth})
    response = consumer.get(f"/api/jobs/{job_id}")
    assert response.status_code == 200, response.text
    consumer_job = response.json()
    for field in ("active_video_version", "publication_results", "published_to", "video_versions"):
        assert consumer_job[field] == job[field]
    assert consumer.get(f"/api/jobs/{job_id}/storyboards").json() == boards
    for path, original in files.items():
        assert path.read_bytes() == original
        assert hashlib.sha256(path.read_bytes()).hexdigest() == video["files"][str(path)]


from tests.test_full_media_harness import client, fleet


def connected_core(backup_process, dependencies, name: str) -> dict:
    """A real CORE wired to a real Backup Service and healthy real dependencies, so the
    Backup Service's post-restore health gate can pass. Returns launch helpers."""
    root = backup_process["root"]
    config = root / f"{name}-core-config"
    config.mkdir()
    (config / "users.json").write_text("{}", encoding="utf-8")
    (config / "installation.json").write_text('{"completed_at":"2026-01-01"}', encoding="utf-8")
    core_port = reserved_port()
    internal_key = f"synthetic-{name}-internal-key"
    _, service = backup_process["launch"]({"BACKUP_CORE_URL": f"http://127.0.0.1:{core_port}",
                                           "BACKUP_ADMISSION_CONFIG_ROOT": str(config),
                                           "INTERNAL_API_KEY": internal_key})
    password = f"{name}-restore-admin"
    env = {
        "CONFIG_ROOT": str(config), "UPDATE_STATE_DIR": str(root / f"{name}-core-update"),
        "STORAGE_ROOT": str(backup_process["storage"]),
        "WORKFLOWS_ROOT": str(backup_process["storage"] / "workflows"),
        "JOB_ROOT": str(root / f"{name}-core-jobs"), "SYSTEM_STATE_BACKEND": "file",
        "BACKUP_URL": str(service.base_url).rstrip("/"), "INTERNAL_API_KEY": internal_key,
        "ADMIN_USER": "admin", "ADMIN_PASSWORD": password, "USERS_JSON": "",
        "COOKIE_SECURE": "false", "DATABASE_URL": dependencies["database_url"],
        "REDIS_URL": dependencies["redis_url"], "OLLAMA_URL": dependencies["ollama_url"],
        "CORE_ADDRESS": "", "PROMETHEUS_URL": "",
    }
    auth = {"Authorization": "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()}

    def launch():
        return backup_process["launch"](env, core_port, "core.app:app", "/api/session", auth)

    return {"launch": launch, "url": f"http://127.0.0.1:{core_port}", "auth": auth,
            "internal_key": internal_key}


#: A workflow is application data CORE keeps in the backed-up storage and serves itself.
RESTORED_WORKFLOW = {"node1": {"class_type": "RestoreProbe", "inputs": {"seed": 401}}}


def test_core_reads_back_a_restored_workflow_after_a_backup_service_restore(
        backup_process, connected_restore_dependencies):
    """#401 P1: the application is the reader of a Backup Service restore. A workflow
    saved through the real CORE lives in the backed-up storage; after it is deleted
    through the API, the Backup Service restores the snapshot (passing its healthy-CORE
    gate) and the restarted CORE serves the same workflow from its own API."""
    core = connected_core(backup_process, connected_restore_dependencies, "readback")
    process, api = core["launch"]()
    path = "/api/workflows/image/restore-probe.json"
    saved = api.put(path, json=RESTORED_WORKFLOW)
    assert saved.status_code == 200, saved.text
    original = api.get(path).json()
    snapshot = api.post("/api/system/backups")
    assert snapshot.status_code == 200, snapshot.text
    sid = snapshot.json()["snapshot_id"]
    assert api.delete(path).status_code == 200
    assert api.get(path).status_code == 404

    token = api.post(f"/api/system/backups/{sid}/restore").json()["confirmation_token"]
    confirmed = api.post(f"/api/system/backups/{sid}/restore/confirm", json={"token": token})
    assert confirmed.status_code == 200, confirmed.text
    assert api.get(f"/api/system/backups/{sid}/restore/progress").json()["status"] == "done"
    stop_process(process)
    _, restarted = core["launch"]()
    assert restarted.get(path).json() == original
    assert restarted.get("/api/system/state").json()["state"] == "NORMAL"


def test_telegram_restore_completes_with_a_terminal_success_on_healthy_dependencies(
        backup_process, connected_restore_dependencies, monkeypatch, tmp_path):
    """#403 R1: confirm -> execute -> progress -> terminal success through the Telegram
    caller, real CORE and Backup Service with healthy dependencies. The chat is told the
    restore completed, the operation is COMPLETED, the system is NORMAL and CORE serves
    the restored data from its own API."""
    import core.telegram.handlers as handlers
    from core.operations import list_operations

    core = connected_core(backup_process, connected_restore_dependencies, "telegram-ok")
    _, api = core["launch"]()
    monkeypatch.setenv("CORE_API_URL", core["url"])
    monkeypatch.setenv("INTERNAL_API_KEY", core["internal_key"])
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path / "telegram-operations"))
    _TelegramAnswers.answers = []
    patch_telegram(monkeypatch, "TelegramAdapter", _TelegramAnswers)

    path = "/api/workflows/image/restore-probe.json"
    assert api.put(path, json=RESTORED_WORKFLOW).status_code == 200
    original = api.get(path).json()
    created = api.post("/api/system/backups")
    assert created.status_code == 200, created.text
    sid = created.json()["snapshot_id"]
    assert api.delete(path).status_code == 200

    handlers._sys_restore_execute({"id": "cb-success"}, "42", "sys_restore_execute", sid)
    answer = _TelegramAnswers.answers[-1]
    assert not answer.startswith("❌"), answer
    assert api.get(f"/api/system/backups/{sid}/restore/progress").json()["status"] == "done"
    assert api.get("/api/system/state").json()["state"] == "NORMAL"
    operation = next(item for item in list_operations(200)
                     if item.get("type") == "restore" and item.get("target") == sid)
    assert operation["status"] == "COMPLETED", operation
    assert api.get(path).json() == original
