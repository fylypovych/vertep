"""#633 D2/D9: real PostgreSQL dump/restore and atomic failure, on disposable data."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import concurrent.futures
import os
import re
import shutil
import subprocess
import time
import uuid
from urllib.parse import urlparse

import psycopg
import pytest

from core.health_checks import check_docker as _docker_health, check_postgres as real_postgres_health
from tests.module_postgres import _wait
from tests.test_backup_restore_heartbeat_555 import (  # noqa: F401
    restore_heartbeat_env, _begin_restore, _send_heartbeat, _wait_for, _write_worker_record,
)
from tests.test_issue_618_database_reconnect import restartable_postgres  # noqa: F401


@pytest.fixture(params=["process", "container"])
def database(request):
    if request.param == "process":
        yield request.getfixturevalue("restartable_postgres")[0], False
        return
    if not (shutil.which("docker") and os.getenv("VERTEP_633_DOCKER") == "1"):
        if os.getenv("VERTEP_REQUIRE_633_DOCKER") == "1":
            pytest.fail("Docker plus VERTEP_633_DOCKER=1 is required for #633 D2/D9 acceptance")
        pytest.skip("set VERTEP_633_DOCKER=1 to run containerized PostgreSQL restore")
    pg_bin = Path(os.getenv("VERTEP_TEST_POSTGRES_BIN", "/usr/lib/postgresql/16/bin"))
    version = subprocess.check_output([str(pg_bin / "pg_restore"), "--version"], text=True, timeout=10)
    major = int(re.search(r"\d+", version).group())
    password = uuid.uuid4().hex

    def docker(*args):
        return subprocess.check_output(["docker", *args], text=True, timeout=300).strip()

    container = docker("run", "-d", "--rm", "-p", "127.0.0.1::5432", "-e", f"POSTGRES_PASSWORD={password}",
                       "-e", "POSTGRES_USER=vertep", "-e", "POSTGRES_DB=postgres", f"postgres:{major}-alpine")
    try:
        port = docker("port", container, "5432/tcp").rsplit(":", 1)[1]
        dsn = f"postgresql://vertep:{password}@127.0.0.1:{port}/postgres"
        _wait(dsn, timeout=60)
        yield dsn, True
    finally:
        docker("rm", "-f", container)


@pytest.mark.parametrize("fail_restore", [False, True])
def test_pg_restore_keeps_database_and_config_consistent(
        database, restore_heartbeat_env, tmp_path, monkeypatch, fail_restore):
    """The actual pg_restore uses a transaction; an error must retain both live versions."""
    env = restore_heartbeat_env
    from core import health_checks

    dsn, containerized = database
    monkeypatch.setattr(health_checks, "check_postgres", real_postgres_health)
    monkeypatch.setenv("DATABASE_URL", dsn)
    if containerized:
        monkeypatch.setattr(health_checks, "check_docker", _docker_health)
    conn = urlparse(dsn)
    binaries = Path(os.getenv("VERTEP_TEST_POSTGRES_BIN", "/usr/lib/postgresql/16/bin"))
    for name in ("pg_dump", "pg_restore", "psql"):
        assert (binaries / name).is_file()
    monkeypatch.setenv("PATH", str(binaries) + os.pathsep + os.environ["PATH"])
    if conn.password:
        monkeypatch.setenv("PGPASSWORD", conn.password)
    else:
        monkeypatch.delenv("PGPASSWORD", raising=False)
    for key, value in {"POSTGRES_HOST": conn.hostname, "POSTGRES_PORT": str(conn.port),
                       "POSTGRES_USER": conn.username, "POSTGRES_DB": conn.path.lstrip("/")}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("BACKUP_PG_DUMP_PATH", str(tmp_path / "postgres.dump"))
    monkeypatch.delenv("BACKUP_PG_DUMP_CMD", raising=False)
    monkeypatch.delenv("BACKUP_PG_RESTORE_CMD", raising=False)
    monkeypatch.setenv("BACKUP_SOURCES", f"storage:{env['storage']},config:{env['config']}")

    def sql(statement):
        with psycopg.connect(dsn, autocommit=True) as db:
            cursor = db.execute(statement)
            return cursor.fetchall() if cursor.description else None

    secret_marker = env["config"] / "synthetic-module-key"
    secret_marker.write_text("snapshot-version", encoding="utf-8")
    secret_marker.chmod(0o600)
    sql("CREATE ROLE module_fixture NOLOGIN")
    sql("CREATE SCHEMA module_fixture AUTHORIZATION module_fixture")
    sql("CREATE TABLE module_fixture.payload (value text)")
    sql("ALTER TABLE module_fixture.payload OWNER TO module_fixture")
    sql("INSERT INTO module_fixture.payload VALUES ('snapshot-version')")
    _write_worker_record(env["storage"], env["node_name"],
                         datetime.now(timezone.utc) - timedelta(seconds=120))

    backup = env["backup_client"]
    core = env["core_http"]
    stale_worker = [False, "health_worker_not_ready"]
    assert core.get("/api/health").json()["checks"]["local_worker"] == stale_worker
    created = backup.post("/snapshots", json={"job_id": "cpu-module-data"})
    assert created.status_code == 200, created.text
    snapshot = created.json()["snapshot_id"]
    snapshot_age_from = time.monotonic()
    if containerized and not fail_restore:
        # Keep the signed receipt and its wall clock intact; age the real snapshot.
        time.sleep(max(0, 91 - (time.monotonic() - snapshot_age_from)))

    sql("UPDATE module_fixture.payload SET value = 'live-version'")
    secret_marker.write_text("live-version", encoding="utf-8")
    assert _send_heartbeat(env).status_code == 200
    assert core.get("/api/health").json()["checks"]["local_worker"][0] is True
    if fail_restore:
        # A live-only dependency blocks DROP in pg_restore --clean without a fake command.
        sql("CREATE VIEW public.live_dependency AS SELECT value FROM module_fixture.payload")

    token = _begin_restore(env, snapshot)

    def restore():
        return backup.post(f"/snapshots/{snapshot}/restore/confirm", params={"token": token})

    if fail_restore:
        response = restore()
        assert response.status_code == 500 and "pg_restore failed" in response.text, response.text
        assert sql("SELECT * FROM public.live_dependency") == [("live-version",)]
        assert core.get("/api/system/state").json()["state"] == "EMERGENCY"
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(restore)
            def waiting_for_fresh_worker():
                # One health response must show both RECOVERING and the restored stale
                # heartbeat. Do not send a new heartbeat if restore already returned.
                assert not future.done(), "Restore returned before a fresh Worker heartbeat"
                health = core.get("/api/health").json()
                return (
                    health.get("system_state") == "RECOVERING"
                    and health["status"] == "UNHEALTHY"
                    and health["checks"]["local_worker"] == stale_worker
                    and health["checks"]["postgres"][0] is True
                )

            _wait_for(waiting_for_fresh_worker)
            assert not future.done(), "Restore returned before a fresh Worker heartbeat"
            fresh = _send_heartbeat(env)
            assert fresh.status_code == 200 and fresh.json()["accepted"], fresh.text
            response = future.result(timeout=15)
        assert response.status_code == 200 and response.json()["status"] == "done", response.text
        assert core.get("/api/system/state").json()["state"] == "NORMAL"
        health = core.get("/api/health").json()
        assert health["checks"]["local_worker"][0] is True and health["checks"]["postgres"][0] is True

    expected = "live-version" if fail_restore else "snapshot-version"
    assert sql("SELECT value FROM module_fixture.payload") == [(expected,)]
    assert sql("SELECT tableowner FROM pg_tables WHERE schemaname = 'module_fixture' AND tablename = 'payload'") == [
        ("module_fixture",)]
    with psycopg.connect(dsn) as db:
        db.execute("SET ROLE module_fixture")
        assert db.execute("SELECT value FROM module_fixture.payload").fetchall() == [(expected,)]
    assert secret_marker.read_text(encoding="utf-8") == expected
    assert secret_marker.stat().st_mode & 0o777 == 0o600
