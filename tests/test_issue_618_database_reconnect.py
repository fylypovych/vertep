"""D1: real disposable PostgreSQL restart under live module HTTP handlers."""
import io
import json
import os
import subprocess
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest

from tests.module_postgres import _port, _wait
from tests.test_brands_module_e2e import api, brands  # noqa: F401
from tests.test_characters_lifecycle_e2e import _call, installed, complete_profile  # noqa: F401
from tests.test_monitoring_ingest_e2e import monitoring, _place  # noqa: F401


@pytest.fixture
def restartable_postgres(tmp_path):
    pg_bin = Path(os.getenv("VERTEP_TEST_POSTGRES_BIN", "/usr/lib/postgresql/16/bin"))
    if not (pg_bin / "pg_ctl").is_file() or not (pg_bin / "initdb").is_file():
        pytest.skip("restart test requires disposable local PostgreSQL binaries")
    data = tmp_path / "postgres-restart"
    log = tmp_path / "postgres.log"
    subprocess.run([str(pg_bin / "initdb"), "-D", str(data), "-U", "vertep",
                    "-A", "trust", "--encoding=UTF8", "--no-locale"],
                   check=True, capture_output=True, timeout=60)
    port = _port()
    dsn = f"postgresql://vertep@127.0.0.1:{port}/postgres"
    ctl = [str(pg_bin / "pg_ctl"), "-D", str(data), "-w"]
    def start():
        subprocess.run(ctl + ["-l", str(log), "-o",
                       f"-h 127.0.0.1 -p {port} -c unix_socket_directories=''", "start"],
                       check=True, capture_output=True, timeout=45)
        _wait(dsn, timeout=10)
    def stop():
        subprocess.run(ctl + ["-m", "fast", "stop"], check=True,
                       capture_output=True, timeout=45)
    try:
        start()
        yield dsn, stop, start
    finally:
        subprocess.run(ctl + ["-m", "immediate", "stop"], check=False,
                       capture_output=True, timeout=45)


@pytest.fixture
def module_postgres(restartable_postgres):
    return restartable_postgres[0]


def _credentials(dsn, values):
    parsed = urlparse(dsn)
    return {**values, "host": parsed.hostname, "port": parsed.port, "database": parsed.path[1:]}


def _liveness(server):
    response = httpx.get(f"http://127.0.0.1:{server.server_address[1]}/health",
                         timeout=5, trust_env=False)
    assert response.status_code == 200 and response.json()["ready"] is True


def test_brands_api_recovers_after_real_postgres_restart(brands, restartable_postgres, monkeypatch):
    import brands_module
    dsn, stop, start = restartable_postgres
    prefetched = _credentials(dsn, brands["credentials"]["brands"])
    monkeypatch.setattr(brands_module, "_core_database", lambda: prefetched)
    api = brands["api"]
    record = {"id": "restart-proof", "name": "Restart proof"}
    created = api.post("/api/brands", json=record)
    assert created.status_code == 200, created.text
    connection = brands_module._state["connection"]
    stop()
    _liveness(brands["server"])  # Liveness is not a database availability claim.
    assert brands["lifecycle"].record("brands")["state"] == "ACTIVE"
    assert api.runtime.modules.ready_instances("brands")
    unavailable = api.get("/api/brands")
    assert unavailable.status_code == 503
    assert unavailable.json()["detail"] == "Brands database is temporarily unavailable"
    start()
    read = api.get("/api/brands")
    assert read.status_code == 200 and read.json()[0]["id"] == record["id"], read.text
    assert brands_module._state["connection"] is not connection


def test_characters_api_recovers_after_real_postgres_restart(installed, restartable_postgres,
                                                               character_database_pool, monkeypatch):
    from modules.characters import characters_logic

    dsn, stop, start = restartable_postgres
    prefetched = _credentials(dsn, installed["credentials"]["characters"])
    monkeypatch.setattr(characters_logic, "_get_credentials", lambda: prefetched)
    monkeypatch.setenv("DB_MAX_RETRIES", "2")
    path = "/characters/restart-proof?brand_id=brand-b"
    expected = complete_profile("restart-proof")
    assert _call(installed, "POST", "/characters?brand_id=brand-b", body=expected)[0] == 201
    stop()
    _liveness(installed["server"])
    assert installed["lifecycle"].record("characters")["state"] == "ACTIVE"
    assert installed["api"].runtime.modules.ready_instances("characters")
    assert _call(installed, "GET", path)[0] == 503
    start()
    status, read = _call(installed, "GET", path)
    assert status == 200 and read["id"] == "restart-proof", (status, read)
    assert character_database_pool["connections"][0] is not installed["connection"]


def test_monitoring_credential_route_remains_available_across_postgres_restart(
        monitoring, restartable_postgres, monkeypatch):
    from core import first_run
    from core.module.gateway import TOKEN_KEY_NAME, secret_key
    from core.module.service import DATABASE_SECRET

    dsn, stop, start = restartable_postgres
    _place(monitoring)
    parsed = urlparse(dsn)
    monkeypatch.setenv("VERTEP_MODULE_DATABASE_URL", dsn)
    monkeypatch.delenv("VERTEP_MODULE_DATABASE_HOST", raising=False)
    monkeypatch.delenv("VERTEP_MODULE_DATABASE_PORT", raising=False)
    issued = monitoring["issued"]["monitoring"]
    secret_path = secret_key("monitoring", DATABASE_SECRET)
    records = {TOKEN_KEY_NAME: first_run.ensure_secret_store()[TOKEN_KEY_NAME],
               secret_path: json.dumps(issued)}
    monkeypatch.setattr(first_run, "ensure_secret_store", lambda: records)
    calls = []

    def loopback_core(request, timeout):
        # Bridge the actual Monitoring request to CORE's ASGI app. Do not stub
        # credential scope/authorization, or copy a browser session into it.
        assert request.selector == "/api/modules/self/database"
        assert timeout == 10
        headers = dict(request.header_items())
        response = monitoring["api"].get(request.selector, headers={**headers, "Authorization": ""})
        calls.append(response.status_code)
        assert response.status_code == 200
        return io.BytesIO(response.content)

    module = monitoring["module"]
    monkeypatch.setattr(module, "CORE", "http://127.0.0.1")
    monkeypatch.setattr(module.urllib.request, "urlopen", loopback_core)

    def verify():
        result = module._core_database()
        assert result["role"] == issued["role"]
        assert result["schema"] == issued["schema"]
        assert result["host"] == parsed.hostname and result["port"] == parsed.port

    verify()
    stop()
    verify()
    start()
    verify()
    assert calls == [200, 200, 200]
