"""#390 F1/F2: the standard bash consumer updates a CORE node with its database.

A disposable CORE installation runs published Vertep CORE images with a real
PostgreSQL and Redis.  The update agent fetches a signed release and runs the shipped
``scripts/vertep``: it snapshots storage/config from the running core container,
dumps PostgreSQL, saves Redis, applies the release's SQL migrations, runs the
release's ``migrate`` backfills, recreates CORE and waits for its health.  A failing
migration must end in a correlated ROLLED_BACK result with the database restored
from the pre-update dump.

Boundary: on a real CORE host the consumer also installs systemd units.  A disposable
CI runner cannot do that without becoming root on the runner itself, so the consumer
runs on a host without ``systemctl`` (every other binary is the runner's own).
"""

import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from tests.release_signing import copy_host_files, sign_payload
from tests.test_standard_host_consumer_docker import (
    REQUIRED, ROOT, Installation, _agent, _archive, _explain, _pinned,
    _request, _run, _status, _usable)

from tests.test_mpt_process_lifecycle import (  # noqa: E402,F401
    PINNED_URL, lifecycle, runtime_endpoint)

RELEASE_IMAGES = {"0.0.0.1": "ghcr.io/fylypovych/vertep-core:0.0.2.94",
                  "0.0.0.2": "ghcr.io/fylypovych/vertep-core:0.0.2.96"}
POSTGRES_IMAGE = "postgres:16-alpine"
REDIS_IMAGE = "redis:7-alpine"
CORE_COMPOSE = """name: ${VERTEP_CONSUMER_PROJECT}
services:
  core:
    image: ${VERTEP_CORE_IMAGE}
    command: ["uvicorn", "core.app:app", "--host", "0.0.0.0", "--port", "8080"]
    env_file: .env
    environment:
      DATABASE_URL: "host=postgres port=5432 dbname=vertep user=vertep password=${POSTGRES_PASSWORD}"
      REDIS_URL: redis://:${REDIS_PASSWORD}@redis:6379/0
      CONFIG_ROOT: /data/config
      STORAGE_ROOT: /data/storage
      JOB_ROOT: /data/storage/jobs
      UPDATE_STATE_DIR: /tmp/core-update
      SYSTEM_STATE_BACKEND: file
      OLLAMA_URL: http://127.0.0.1:1
    # Readiness (/api/health/ready, #553 C15) needs the host Docker check; production
    # feeds it from vertep-host-health, these pinned images only run `docker info`.
    volumes: ["./config:/data/config", "./storage:/data/storage",
              "./config/ci-docker-info:/usr/local/bin/docker:ro"]
    ports: ["127.0.0.1:${VERTEP_FLEET_CORE_PORT}:8080"]
    depends_on:
      postgres: {condition: service_healthy}
      redis: {condition: service_healthy}
  postgres:
    image: ${VERTEP_POSTGRES_IMAGE}
    environment: {POSTGRES_DB: vertep, POSTGRES_USER: vertep, POSTGRES_PASSWORD: "${POSTGRES_PASSWORD}"}
    healthcheck:
      test: ["CMD", "pg_isready", "-h", "127.0.0.1", "-U", "vertep", "-d", "vertep"]
      interval: 2s
      retries: 60
  redis:
    image: ${VERTEP_REDIS_IMAGE}
    command: ["redis-server", "--requirepass", "${REDIS_PASSWORD}", "--appendonly", "yes"]
    environment: {REDISCLI_AUTH: "${REDIS_PASSWORD}"}
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 2s
      retries: 60
  migrate:
    image: ${VERTEP_CORE_IMAGE}
    command: ["python", "/app/scripts/migrate.py"]
    environment:
      DATABASE_URL: "host=postgres port=5432 dbname=vertep user=vertep password=${POSTGRES_PASSWORD}"
    volumes: ["./storage:/data/storage", "./config:/data/config"]
"""

pytestmark = pytest.mark.skipif(
    not _usable() and not REQUIRED, reason="standard host consumer needs bash and Docker")


@pytest.fixture(autouse=True)
def _require_docker():
    if REQUIRED and not _usable():
        pytest.fail("VERTEP_REQUIRE_STANDARD_HOST_CONSUMER=1 but bash/Docker is unavailable")


def _free_port() -> int:
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _host_without_systemctl(directory: Path) -> str:
    """A PATH with every executable of this host except ``systemctl``."""
    directory.mkdir(parents=True, exist_ok=True)
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not os.path.isdir(folder):
            continue
        for name in os.listdir(folder):
            source, link = os.path.join(folder, name), directory / name
            if name == "systemctl" or link.exists() or not os.access(source, os.X_OK):
                continue
            if os.path.isfile(source):
                link.symlink_to(source)
    return str(directory)


def _core_payload(base: Path, version: str, images: dict, extra_sql: dict | None = None) -> Path:
    payload = base / f"vertep-{version}"
    copy_host_files(ROOT, payload)
    (payload / "config").mkdir()
    from core.deployment_plan import create_modular_plan, deployment_services
    inventory = deployment_services(ROOT / "config" / "deployment-services.json")
    shutil.copyfile(ROOT / "config" / "deployment-services.json", payload / "config" / "deployment-services.json")
    from core.deployment_plan import _plan_digest
    plan = create_modular_plan(inventory, "core", version, [])
    # The consumer fixture runs only the services of CORE_COMPOSE; sign the plan for exactly those.
    plan["services"] = ["core", "postgres", "redis", "migrate"]
    plan["sha256"] = _plan_digest({key: value for key, value in plan.items() if key != "sha256"})
    (payload / "config" / "deployment-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    shutil.copytree(ROOT / "db", payload / "db", ignore=shutil.ignore_patterns("*.md", "__pycache__"))
    for name, sql in (extra_sql or {}).items():
        (payload / "db" / name).write_text(sql, encoding="utf-8")
    (payload / "VERSION").write_text(version + "\n", encoding="utf-8")
    (payload / "docker-compose.yml").write_text(CORE_COMPOSE, encoding="utf-8")
    sign_payload(payload, images)
    return payload


class CoreInstallation(Installation):
    def psql(self, query: str) -> str:
        return self.compose("exec", "-T", "postgres", "psql", "-U", "vertep", "-d", "vertep",
                            "-Atc", query)

    def core_container(self) -> str:
        return _run("docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={self.project}",
                    "--filter", "label=com.docker.compose.service=core", "--filter", "status=running")

    def healthy(self, timeout: float = 240) -> int:
        import time

        import httpx

        deadline, last = time.monotonic() + timeout, None
        while time.monotonic() < deadline:
            try:
                last = httpx.get(f"http://127.0.0.1:{self.port}/api/health", timeout=5).status_code
                if last == 200:
                    return last
            except httpx.HTTPError as error:
                last = str(error)
            time.sleep(2)
        raise AssertionError(f"CORE never became healthy: {last}")


@pytest.fixture
def core_installation(tmp_path, monkeypatch):
    """A legacy flat CORE installation with a migrated PostgreSQL and Redis."""
    project = f"vertep-core-{uuid.uuid4().hex[:10]}"
    root = tmp_path / "opt-vertep"
    images = {"core": _pinned(RELEASE_IMAGES["0.0.0.1"]), "postgres": _pinned(POSTGRES_IMAGE),
              "redis": _pinned(REDIS_IMAGE)}
    images["comfyui"] = images["core"]
    shutil.copytree(_core_payload(tmp_path / "seed", "0.0.0.1", images), root)
    (root / "storage").mkdir()
    (root / "storage" / "records.json").write_text('{"approved": ["job-1"]}\n', encoding="utf-8")
    (root / "config" / "users.json").write_text("{}", encoding="utf-8")
    (root / "config" / "installation.json").write_text('{"completed_at": "2026-01-01"}', encoding="utf-8")
    docker_info = root / "config" / "ci-docker-info"  # the runner's Docker is up: `docker info` succeeds
    docker_info.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    docker_info.chmod(0o755)
    port = _free_port()
    (root / ".env").write_text("\n".join([
        "ROLE=core", f"VERTEP_CONSUMER_PROJECT={project}", "VERTEP_VERSION=0.0.0.1",
        f"VERTEP_CORE_IMAGE={images['core']['reference']}@{images['core']['digest']}",
        f"VERTEP_POSTGRES_IMAGE={images['postgres']['reference']}@{images['postgres']['digest']}",
        f"VERTEP_REDIS_IMAGE={images['redis']['reference']}@{images['redis']['digest']}",
        "POSTGRES_PASSWORD=ci-consumer-postgres", "REDIS_PASSWORD=ci-consumer-redis",
        "ADMIN_USER=admin", "ADMIN_PASSWORD=ci-consumer-admin",
        f"VERTEP_CORE_URL=http://127.0.0.1:{port}", f"VERTEP_FLEET_CORE_PORT={port}", ""]),
        encoding="utf-8")
    installation = CoreInstallation(root, project)
    installation.port = port
    installation.compose("up", "-d", "--wait", "postgres", "redis")
    installation.compose("run", "--rm", "-T", "migrate")
    installation.compose("up", "-d", "core")
    installation.healthy()
    # CORE (root in its container) writes 0600 secrets into ./config; the host consumer
    # snapshots ./config as the unprivileged CI user, while production runs both as root.
    installation.compose("exec", "-T", "core", "chmod", "-R", "a+rX", "/data/config")
    installation.psql("CREATE TABLE ci_data(value text); INSERT INTO ci_data VALUES ('before-update');")
    monkeypatch.setenv("PATH", _host_without_systemctl(tmp_path / "host-bin"))
    yield installation
    subprocess.run(["docker", "compose", "-p", project, "down", "-v", "--remove-orphans"],
                   capture_output=True)


def _environment(monkeypatch, root: Path, state_dir: Path) -> None:
    state_dir.mkdir()
    monkeypatch.setenv("VERTEP_ROOT", str(root))
    monkeypatch.setenv("UPDATE_STATE_DIR", str(state_dir))
    monkeypatch.setenv("SYSTEM_STATE_BACKEND", "file")


def _release_images() -> dict:
    images = {"core": _pinned(RELEASE_IMAGES["0.0.0.2"]), "postgres": _pinned(POSTGRES_IMAGE),
              "redis": _pinned(REDIS_IMAGE)}
    images["comfyui"] = images["core"]
    return images


@pytest.mark.parametrize("rolled_back_by", ["hand", "update-center"])
def test_standard_consumer_updates_core_with_migrations_and_backfills(
        rolled_back_by, core_installation, signed_update_server, tmp_path, monkeypatch):
    root, state_dir = core_installation.root, tmp_path / "update-state"
    _environment(monkeypatch, root, state_dir)
    agent = _agent()
    before = core_installation.core_container()

    signed_update_server.publish("0.0.0.2", _archive(_core_payload(
        tmp_path / "release", "0.0.0.2", _release_images(),
        {"900_ci_release_marker.sql": "CREATE TABLE ci_release_marker(version text);\n"
                                      "INSERT INTO ci_release_marker VALUES ('0.0.0.2');\n"})))
    request_id = "f" * 32
    # Production keeps this state in PostgreSQL, so the pre-update copy carries it.
    core_installation.psql("INSERT INTO system_operating_state(singleton,state,reason,operation_id,updated_at) "
                           f"VALUES (TRUE,'UPDATING','ci','{request_id}',now()) "
                           "ON CONFLICT(singleton) DO UPDATE SET state='UPDATING'")
    assert agent.process_request(root, state_dir, _request(state_dir, request_id, "update", "0.0.0.2"),
                                 skip_drain=True) is True, _explain(state_dir, core_installation)
    status = _status(state_dir)
    assert status["state"] == "SUCCEEDED" and status["request_id"] == request_id

    updated = core_installation.core_container()
    assert updated and updated != before, "CORE was not recreated"
    assert RELEASE_IMAGES["0.0.0.2"] in _run("docker", "inspect", "--format", "{{.Config.Image}}", updated)
    assert core_installation.healthy() == 200
    assert core_installation.psql("SELECT version FROM ci_release_marker") == "0.0.0.2"
    assert "900_ci_release_marker.sql" in core_installation.psql("SELECT version FROM schema_migrations")
    assert core_installation.psql("SELECT value FROM ci_data") == "before-update"
    backups = sorted((root / "backups").glob("update-*"))
    assert backups and (backups[-1] / "backup.tar.enc").stat().st_size > 0
    assert not (backups[-1] / "postgres.sql").exists(), "the pre-update copy must be sealed"

    # Neither rollback continues the update that the restored UPDATING state belongs to (#703).
    if rolled_back_by == "hand":
        manual = subprocess.run(["bash", str(root / "scripts" / "vertep"), "rollback"], capture_output=True, text=True)
        assert manual.returncode == 0, manual.stdout[-3000:] + manual.stderr[-3000:]
    else:
        assert agent.process_request(root, state_dir, _request(state_dir, "e" * 32, "rollback")) is True, \
            _explain(state_dir, core_installation)
        assert _status(state_dir)["state"] == "ROLLED_BACK"
    assert (root / "VERSION").read_text(encoding="utf-8").strip() == "0.0.0.1"
    assert core_installation.psql("SELECT state FROM system_operating_state") == "NORMAL"
    assert core_installation.psql("SELECT to_regclass('ci_release_marker')") == ""


def test_a_failing_migration_rolls_core_back_with_the_database_restored(
        core_installation, signed_update_server, tmp_path, monkeypatch):
    root, state_dir = core_installation.root, tmp_path / "update-state"
    _environment(monkeypatch, root, state_dir)
    agent = _agent()

    signed_update_server.publish("0.0.0.2", _archive(_core_payload(
        tmp_path / "release", "0.0.0.2", _release_images(),
        {"900_ci_release_marker.sql": "CREATE TABLE ci_release_marker(version text);\n",
         "901_ci_broken.sql": "THIS IS NOT SQL;\n"})))
    request_id = "0" * 32
    core_installation.psql("INSERT INTO system_operating_state(singleton,state,reason,operation_id,updated_at) "
                           f"VALUES (TRUE,'UPDATING','ci','{request_id}',now()) "
                           "ON CONFLICT(singleton) DO UPDATE SET state='UPDATING',operation_id=excluded.operation_id")
    assert agent.process_request(root, state_dir, _request(state_dir, request_id, "update", "0.0.0.2"),
                                 skip_drain=True) is False
    status = _status(state_dir)
    assert status["state"] == "ROLLED_BACK" and status["request_id"] == request_id, \
        _explain(state_dir, core_installation)

    restored = core_installation.core_container()
    assert restored, "CORE is not running after the rollback"
    assert RELEASE_IMAGES["0.0.0.1"] in _run("docker", "inspect", "--format", "{{.Config.Image}}", restored)

    # Health check after rollback
    assert core_installation.healthy() == 200, "CORE not healthy after rollback"

    # Database rollback: half-applied migration must be rolled back
    assert core_installation.psql("SELECT to_regclass('public.ci_release_marker')") == "", \
        "the half-applied migration survived the rollback"
    # The same operation is still running: only the agent may end it, after its health check.
    assert core_installation.psql("SELECT state FROM system_operating_state") == "UPDATING"

    # Data must be restored
    assert core_installation.psql("SELECT value FROM ci_data") == "before-update", \
        "data not restored after rollback"

    # Storage must be preserved
    assert (root / "storage" / "records.json").read_text(encoding="utf-8") == '{"approved": ["job-1"]}\n', \
        "storage not preserved after rollback"


@pytest.mark.parametrize("broken", [False, True], ids=["healthy", "broken-migration"])
def test_storage_cutover_moves_data_with_the_update_and_back_with_the_rollback(
        core_installation, signed_update_server, tmp_path, monkeypatch, broken):
    """#651: CORE of the new release reads the shared layout; a rollback returns the models."""
    root, state_dir, share = core_installation.root, tmp_path / "update-state", tmp_path / "share"
    _environment(monkeypatch, root, state_dir)
    monkeypatch.setenv("VERTEP_SHARE_ROOT", str(share))
    model = share / "models" / "ollama" / "model.bin"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"model")
    inode = model.stat().st_ino
    records = (root / "storage" / "records.json").read_bytes()
    # The container runs as root and this host user does not; production runs both as root.
    core_installation.compose("exec", "-T", "core", "chmod", "-R", "a+rX", "/data/storage")
    payload = _core_payload(tmp_path / "release", "0.0.0.2", _release_images(),
                            {"900_ci_broken.sql": "THIS IS NOT SQL;\n"} if broken else None)
    (payload / "docker-compose.yml").write_text("# vertep-storage-layout: 651\n" + CORE_COMPOSE.replace(
        "./storage:/data/storage", "${VERTEP_SHARE_ROOT}/system/storage:/data/storage"), encoding="utf-8")
    sign_payload(payload)
    signed_update_server.publish("0.0.0.2", _archive(payload))
    assert _agent().process_request(root, state_dir, _request(state_dir, "c" * 32, "update", "0.0.0.2"),
                                    skip_drain=True) is not broken, _explain(state_dir, core_installation)
    assert _status(state_dir)["state"] == ("ROLLED_BACK" if broken else "SUCCEEDED"), \
        _explain(state_dir, core_installation)
    assert core_installation.healthy() == 200
    layout = json.loads((root / "config" / "storage-layout-651.json").read_text(encoding="utf-8"))
    assert layout["phase"] == ("rolled_back" if broken else "verified")
    moved = share / "ai" / "models" / "ollama" / "model.bin"
    present, absent = (model, moved) if broken else (moved, model)
    assert present.stat().st_ino == inode and not absent.exists()
    assert (root / "storage" / "records.json").read_bytes() == records, "the old copy must stay"
    mounts = json.loads(_run("docker", "inspect", "--format", "{{json .Mounts}}", core_installation.core_container()))
    source, = [item["Source"] for item in mounts if item["Destination"] == "/data/storage"]
    assert Path(source).joinpath("records.json").read_bytes() == records
    assert Path(source).is_relative_to(root if broken else share)


@pytest.mark.parametrize("release", ["healthy", "broken-migration", "broken-postgres"])
def test_replacing_the_fence_database_keeps_the_update_lease(
        core_installation, signed_update_server, tmp_path, monkeypatch, release):
    """The distributed fence lives in the PostgreSQL container that this release recreates."""
    import sys

    root, state_dir = core_installation.root, tmp_path / "update-state"
    _environment(monkeypatch, root, state_dir)
    monkeypatch.setenv("UPDATE_REQUIRE_DISTRIBUTED_FENCE", "true")
    monkeypatch.setenv("UPDATE_DATABASE_URL",
                       "postgresql://vertep:ci-consumer-postgres@127.0.0.1:5432/vertep")
    monkeypatch.setenv("UPDATE_FENCE_CHECK_SECONDS", "0.2")
    changed = "    command: [\"false\"]\n" if release == "broken-postgres" else "    labels: {ci.changed: \"1\"}\n"
    monkeypatch.setattr(sys.modules[__name__], "CORE_COMPOSE", CORE_COMPOSE.replace(
        "    image: ${VERTEP_POSTGRES_IMAGE}\n", "    image: ${VERTEP_POSTGRES_IMAGE}\n" + changed))
    database = core_installation.compose("ps", "-q", "postgres")
    migrations = {"900_ci_release_marker.sql": "CREATE TABLE ci_release_marker(version text);\n"}
    if release == "broken-migration":
        migrations["901_ci_broken.sql"] = "THIS IS NOT SQL;\n"
    signed_update_server.publish("0.0.0.2", _archive(_core_payload(
        tmp_path / "release", "0.0.0.2", _release_images(), migrations)))
    done = _agent().process_request(
        root, state_dir, _request(state_dir, "2" * 32, "update", "0.0.0.2"), skip_drain=True)
    status = _status(state_dir)
    assert done is (release == "healthy"), _explain(state_dir, core_installation)
    assert status["state"] == ("SUCCEEDED" if done else "ROLLED_BACK"), _explain(state_dir, core_installation)
    assert core_installation.compose("ps", "-q", "postgres") != database, "PostgreSQL was not replaced"
    assert core_installation.healthy() == 200
    assert core_installation.psql("SELECT value FROM ci_data") == "before-update"
    assert core_installation.psql("SELECT operation_id FROM update_fences") == "2" * 32
    assert not (state_dir / "database-handover").exists()


def test_a_rollback_safe_release_keeps_the_database_on_rollback(
        core_installation, signed_update_server, tmp_path, monkeypatch):
    """i.0.0.4.27: the same failure as above, but the signed manifest promises rollback safety."""
    root, state_dir = core_installation.root, tmp_path / "update-state"
    _environment(monkeypatch, root, state_dir)
    agent = _agent()
    signed_update_server.publish("0.0.0.2", _archive(_core_payload(
        tmp_path / "release", "0.0.0.2", _release_images(),
        {"900_ci_release_marker.sql": "CREATE TABLE ci_release_marker(version text);\n",
         "901_ci_broken.sql": "THIS IS NOT SQL;\n"})), database={"strategy": "expand", "schema": 900, "rollback_safe": True})
    request_id = "1" * 32
    assert agent.process_request(root, state_dir, _request(state_dir, request_id, "update", "0.0.0.2"),
                                 skip_drain=True) is False
    status = _status(state_dir)
    assert status["state"] == "ROLLED_BACK", _explain(state_dir, core_installation)
    assert core_installation.healthy() == 200
    assert core_installation.psql("SELECT to_regclass('public.ci_release_marker')") == "ci_release_marker",         "a rollback-safe release must not restore the database"
    assert core_installation.psql("SELECT value FROM ci_data") == "before-update"


def test_core_reads_back_its_jobs_and_approvals_across_update_rollback_and_recreate(
        core_installation, signed_update_server, tmp_path, monkeypatch):
    """#401 P1/P4: the application itself is the reader. A Job is created and approved
    through the CORE API; after a standard update with migrations, a failed update rolled
    back with the database restored, a retry with a fixed release, and a recreate of the CORE container, the running
    CORE reads the same Job back through its own API — identity, approval and the
    approval event — instead of a file or psql comparison made by the test."""
    import httpx

    root, state_dir = core_installation.root, tmp_path / "update-state"
    _environment(monkeypatch, root, state_dir)
    agent = _agent()
    api = httpx.Client(base_url=f"http://127.0.0.1:{core_installation.port}",
                       auth=("admin", "ci-consumer-admin"), timeout=30)

    created = api.post("/api/jobs", json={"topic": "Readback after update", "priority": 3})
    assert created.status_code == 200, created.text
    job_id = created.json()["job_id"]
    approved = api.post(f"/api/jobs/{job_id}/approve")
    assert approved.status_code == 200, approved.text

    def read_back(stage: str) -> dict:
        core_installation.healthy()
        response = api.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200, f"{stage}: {response.text}"
        job = response.json()
        events = api.get(f"/api/jobs/{job_id}/events")
        assert events.status_code == 200, f"{stage}: {events.text}"
        messages = json.dumps(events.json(), ensure_ascii=False)
        assert job["approved"] is True, f"{stage}: approval lost"
        assert "JOB APPROVED" in messages, f"{stage}: approval event lost"
        return {key: job[key] for key in ("job_id", "topic", "character_id", "created_at", "approved")}

    original = read_back("before")

    signed_update_server.publish("0.0.0.2", _archive(_core_payload(
        tmp_path / "release", "0.0.0.2", _release_images(),
        {"900_ci_release_marker.sql": "CREATE TABLE ci_release_marker(version text);\n"})))
    assert agent.process_request(root, state_dir, _request(state_dir, "d1" * 16, "update", "0.0.0.2"),
                                 skip_drain=True) is True, _explain(state_dir, core_installation)
    assert read_back("after update") == original

    signed_update_server.publish("0.0.0.3", _archive(_core_payload(
        tmp_path / "release-broken", "0.0.0.3", _release_images(),
        {"901_ci_broken.sql": "THIS IS NOT SQL;\n"})))
    assert agent.process_request(root, state_dir, _request(state_dir, "d2" * 16, "update", "0.0.0.3"),
                                 skip_drain=True) is False
    assert _status(state_dir)["state"] == "ROLLED_BACK", _explain(state_dir, core_installation)
    assert read_back("after rollback") == original

    signed_update_server.publish("0.0.0.4", _archive(_core_payload(
        tmp_path / "release-fixed", "0.0.0.4", _release_images(),
        {"902_ci_retry_marker.sql": "CREATE TABLE ci_retry_marker(version text);\n"})))
    assert agent.process_request(root, state_dir, _request(state_dir, "d3" * 16, "update", "0.0.0.4"),
                                 skip_drain=True) is True, _explain(state_dir, core_installation)
    assert read_back("after retry") == original

    core_installation.compose("up", "-d", "--force-recreate", "core")
    assert read_back("after recreate") == original


def _seed_render_ready_job(installation: CoreInstallation) -> str:
    """Place a Job with approved scene/narration (as the pipeline leaves it before the video
    render) in CORE's storage and its PostgreSQL row, then restart CORE to load it."""
    from tests.test_mpt_process_lifecycle import _seed_job

    seed = installation.root.parent / "seeded-jobs"
    seed.mkdir()
    job_id = _seed_job(seed)
    payload = (seed / job_id / "job.json").read_text(encoding="utf-8")
    job = json.loads(payload)
    # CORE (root in its container) owns ./storage/jobs; place the Job through the container.
    installation.compose("exec", "-T", "core", "mkdir", "-p", "/data/storage/jobs")
    _run("docker", "cp", str(seed / job_id), f"{installation.core_container()}:/data/storage/jobs/")
    installation.psql(
        "INSERT INTO jobs(job_id,topic,character_id,status,priority,source,created_at,payload) "
        f"VALUES ('{job_id}', 'MPT lifecycle', 'test_char', '{job['status']}', 5, 'web', "
        f"'{job['created_at']}', $vt${payload}$vt$::jsonb);")
    installation.compose("restart", "core")
    installation.healthy()
    return job_id


def test_core_reads_back_a_native_render_across_update_rollback_and_recreate(
        core_installation, signed_update_server, tmp_path, monkeypatch):
    """#401 P4: CORE renders an approved Job with the Native engine inside the released
    container and is then the reader of that render — versions, approval and the hashes it
    verifies over its own artifacts — after a standard update with migrations, a failed
    update rolled back with the database restored, and a recreate of the container."""
    import time

    import httpx

    from tests.test_mpt_process_lifecycle import _application_reading

    root, state_dir = core_installation.root, tmp_path / "update-state"
    _environment(monkeypatch, root, state_dir)
    agent = _agent()
    api = httpx.Client(base_url=f"http://127.0.0.1:{core_installation.port}",
                       auth=("admin", "ci-consumer-admin"), timeout=60)
    job_id = _seed_render_ready_job(core_installation)
    regenerate = api.post(f"/api/jobs/{job_id}/video/regenerate", json={"actor": "p4"})
    assert regenerate.status_code == 200, regenerate.text
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        job = api.get(f"/api/jobs/{job_id}").json()
        if job.get("active_video_version") == 1 and job["status"] == "VIDEO_PENDING_APPROVAL":
            break
        time.sleep(2)
    else:
        raise AssertionError(f"the Native render never finished: {job.get('status')} "
                             f"{job.get('events', [])[-5:]}")
    v1 = job["video_versions"][0]
    approved = api.post(f"/api/jobs/{job_id}/video/approve", json={
        "actor": "p4", "expected_video_version": 1, "expected_sha256": v1["sha256"]})
    assert approved.status_code == 200, approved.text

    def read_back(stage: str) -> dict:
        core_installation.healthy()
        reading = _application_reading(api, job_id)
        assert reading["versions"] == [(1, v1["sha256"], True)], stage
        return reading

    original = read_back("before")
    # As for ./config in the fixture: CORE wrote the render as root, the host consumer
    # snapshots ./storage as the unprivileged CI user (production runs both as root).
    core_installation.compose("exec", "-T", "core", "chmod", "-R", "a+rwX", "/data/storage")
    signed_update_server.publish("0.0.0.2", _archive(_core_payload(
        tmp_path / "release", "0.0.0.2", _release_images(),
        {"900_ci_release_marker.sql": "CREATE TABLE ci_release_marker(version text);\n"})))
    assert agent.process_request(root, state_dir, _request(state_dir, "e1" * 16, "update", "0.0.0.2"),
                                 skip_drain=True) is True, _explain(state_dir, core_installation)
    assert read_back("after update") == original

    signed_update_server.publish("0.0.0.3", _archive(_core_payload(
        tmp_path / "release-broken", "0.0.0.3", _release_images(),
        {"901_ci_broken.sql": "THIS IS NOT SQL;\n"})))
    assert agent.process_request(root, state_dir, _request(state_dir, "e2" * 16, "update", "0.0.0.3"),
                                 skip_drain=True) is False
    assert _status(state_dir)["state"] == "ROLLED_BACK", _explain(state_dir, core_installation)
    assert read_back("after rollback") == original

    core_installation.compose("up", "-d", "--force-recreate", "core")
    assert read_back("after recreate") == original


def _import_job(installation: CoreInstallation, job_dir: Path) -> str:
    """Hand a finished Job (files and row) to the installed CORE, which loads it on restart."""
    job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    installation.compose("exec", "-T", "core", "mkdir", "-p", "/data/storage/jobs")
    _run("docker", "cp", str(job_dir), f"{installation.core_container()}:/data/storage/jobs/")
    installation.psql(
        "INSERT INTO jobs(job_id,topic,character_id,status,priority,source,created_at,payload) "
        f"VALUES ('{job['job_id']}', 'MPT lifecycle', 'test_char', '{job['status']}', 5, 'web', "
        f"'{job['created_at']}', $vt${json.dumps(job)}$vt$::jsonb);")
    installation.compose("restart", "core")
    installation.healthy()
    return job["job_id"]


@pytest.mark.skipif(not PINNED_URL and not os.getenv("VERTEP_MPT_PROCESS_LIFECYCLE"),
                    reason="the proof belongs to the pinned runtime job")
def test_core_reads_back_a_pinned_mpt_output_across_update_and_rollback(
        lifecycle, core_installation, signed_update_server, tmp_path, monkeypatch):
    """#403 R2: an approved and published MoneyPrinterTurbo render, produced by the process
    harness on the pinned runtime, is handed to an installed CORE. Its own API then reports
    the same versions, approval, receipt, submit-key mapping and self-verified hashes after a
    standard update with migrations, a failed update rolled back, and a recreate."""
    import httpx

    from tests.test_mpt_process_lifecycle import (_application_reading, _publish_with_a_receipt,
                                                  _render)

    harness, job_id = lifecycle["api"], lifecycle["job_id"]
    lifecycle["start_node"]()
    v1 = _render(harness, job_id, 1)["video_versions"][0]
    approved = harness.post(f"/api/jobs/{job_id}/video/approve", json={
        "actor": "r2", "expected_video_version": 1, "expected_sha256": v1["sha256"]})
    assert approved.status_code == 200, approved.text
    _publish_with_a_receipt(harness, job_id)
    produced = _application_reading(harness, job_id)
    assert produced["engine"] == "money-printer" and produced["submit_key"]
    assert produced["receipts"]["youtube"]

    root, state_dir = core_installation.root, tmp_path / "update-state"
    _environment(monkeypatch, root, state_dir)
    agent = _agent()
    api = httpx.Client(base_url=f"http://127.0.0.1:{core_installation.port}",
                       auth=("admin", "ci-consumer-admin"), timeout=60)
    _import_job(core_installation, lifecycle["core_jobs"] / job_id)

    def read_back() -> dict:
        core_installation.healthy()
        return _application_reading(api, job_id)

    assert read_back() == produced
    core_installation.compose("exec", "-T", "core", "chmod", "-R", "a+rwX", "/data/storage")
    signed_update_server.publish("0.0.0.2", _archive(_core_payload(
        tmp_path / "release", "0.0.0.2", _release_images(),
        {"900_ci_release_marker.sql": "CREATE TABLE ci_release_marker(version text);\n"})))
    assert agent.process_request(root, state_dir, _request(state_dir, "f1" * 16, "update", "0.0.0.2"),
                                 skip_drain=True) is True, _explain(state_dir, core_installation)
    assert read_back() == produced, "changed after the update"

    signed_update_server.publish("0.0.0.3", _archive(_core_payload(
        tmp_path / "release-broken", "0.0.0.3", _release_images(),
        {"901_ci_broken.sql": "THIS IS NOT SQL;\n"})))
    assert agent.process_request(root, state_dir, _request(state_dir, "f2" * 16, "update", "0.0.0.3"),
                                 skip_drain=True) is False
    assert _status(state_dir)["state"] == "ROLLED_BACK", _explain(state_dir, core_installation)
    assert read_back() == produced, "changed after the rollback"

    core_installation.compose("up", "-d", "--force-recreate", "core")
    assert read_back() == produced, "changed after the recreate"
