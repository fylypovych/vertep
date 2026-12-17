"""#633 D1: the Monitoring credential endpoint survives PostgreSQL restart.

The optional Docker variant starts Loki, Prometheus and the actual file collector
together, using isolated ports and a temporary log tree.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
import json
import os
import shutil
import socket
import subprocess
from urllib.parse import urlparse

import httpx
import pytest
import uvicorn
import yaml

from tests.test_backup_process_acceptance import ROOT, wait_for
from tests.test_issue_618_database_reconnect import module_postgres, restartable_postgres  # noqa: F401
from tests.test_monitoring_ingest_e2e import api, monitoring, _place  # noqa: F401


@contextmanager
def _core_http():
    # Keep the actual CORE application and its fixture-provisioned module registry.
    # Hold the bound socket until uvicorn has inherited it.
    from core.app import app

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning"))
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(server.run, sockets=[listener])
            try:
                wait_for(lambda: server.started or future.done())
                assert server.started and not future.done()
                yield url
            finally:
                server.should_exit = True
                future.result(timeout=15)


@contextmanager
def _container(image, *args, flags=()):
    result = subprocess.run(["docker", "run", "-d", "--rm", "--network", "host", *flags, image, *args],
                            check=True, capture_output=True, text=True, timeout=300)
    name = result.stdout.strip()
    try:
        yield
    finally:
        subprocess.run(["docker", "rm", "-f", name], check=False, capture_output=True, timeout=30)


def _port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def _endpoint(client, path, **params):
    try:
        response = client.get(path, params=params)
    except httpx.HTTPError:
        return None
    if response.status_code == 200:
        return response


@contextmanager
def _observability(root, core_url):
    config = ROOT / "monitoring"
    loki_port, prom_port = _port(), _port()
    loki_url = f"http://127.0.0.1:{loki_port}"
    prom_url = f"http://127.0.0.1:{prom_port}"

    def write_config(name, value):
        path = root / name
        path.write_text(yaml.safe_dump(value), encoding="utf-8")
        path.chmod(0o644)
        return path

    loki = yaml.safe_load((config / "loki.yml").read_text())
    loki["server"].update(http_listen_address="127.0.0.1", http_listen_port=loki_port, grpc_listen_port=0)
    loki_path = write_config("loki.yml", loki)

    prom = yaml.safe_load((config / "prometheus.yml").read_text())
    jobs = {job["job_name"]: job for job in prom["scrape_configs"]}
    jobs["vertep-core"]["static_configs"][0]["targets"] = [urlparse(core_url).netloc]
    jobs["loki"]["static_configs"][0]["targets"] = [urlparse(loki_url).netloc]
    prom["scrape_configs"] = [jobs["vertep-core"], jobs["loki"]]
    prom["global"]["scrape_interval"] = "1s"
    prom["global"]["scrape_timeout"] = "1s"
    prom["rule_files"] = []
    prom_path = write_config("prometheus.yml", prom)

    promtail = yaml.safe_load((config / "promtail.yml").read_text())
    promtail["server"]["disable"] = True
    promtail["clients"][0]["url"] = loki_url + "/loki/api/v1/push"
    promtail_path = write_config("promtail.yml", promtail)
    logs = root / "logs"
    (logs / "core").mkdir(parents=True)
    file = logs / "core" / "api.log"
    file.touch(mode=0o644)

    with ExitStack() as deps:
        deps.enter_context(_container("grafana/loki:3.5.2", "-config.file=/etc/loki/config.yml",
                                      flags=("-v", f"{loki_path}:/etc/loki/config.yml:ro",
                                             "--tmpfs", "/loki:uid=10001,gid=10001")))
        loki_http = deps.enter_context(httpx.Client(base_url=loki_url, trust_env=False, timeout=2))
        wait_for(lambda: _endpoint(loki_http, "/ready"), timeout=60)
        deps.enter_context(_container(
            "prom/prometheus:v3.5.0", "--config.file=/etc/prometheus/prometheus.yml",
            f"--web.listen-address=127.0.0.1:{prom_port}", "--storage.tsdb.path=/prometheus",
            flags=("-v", f"{prom_path}:/etc/prometheus/prometheus.yml:ro")))
        prom_http = deps.enter_context(httpx.Client(base_url=prom_url, trust_env=False, timeout=2))
        deps.enter_context(_container(
            "grafana/promtail:3.5.2", "-config.file=/etc/promtail/config.yml", "-config.expand-env=true",
            flags=("-v", f"{promtail_path}:/etc/promtail/config.yml:ro",
                   "-v", f"{logs}:/var/log/vertep:ro", "--tmpfs", "/run/promtail")))
        yield loki_http, prom_http, file


@pytest.fixture(params=["postgres", "observability"])
def check_stack(request):
    if request.param == "observability":
        if not (shutil.which("docker") and os.getenv("VERTEP_633_DOCKER") == "1"):
            if os.getenv("VERTEP_REQUIRE_633_DOCKER") == "1":
                pytest.fail("Docker plus VERTEP_633_DOCKER=1 is required for #633 D1 acceptance")
            pytest.skip("set VERTEP_633_DOCKER=1 to run disposable Loki, Prometheus and Promtail")
        return True
    return False


def test_monitoring_uses_its_database_grant_across_real_restart(
        check_stack, monitoring, restartable_postgres, tmp_path, monkeypatch):
    from core import first_run
    from core.module.gateway import TOKEN_KEY_NAME, secret_key
    from core.module.service import DATABASE_SECRET

    dsn, stop, start = restartable_postgres
    _place(monitoring)
    issued = monitoring["issued"]["monitoring"]
    # Preserve the fixture's legitimate CORE-minted token and published schema grant.
    records = {TOKEN_KEY_NAME: first_run.ensure_secret_store()[TOKEN_KEY_NAME],
               secret_key("monitoring", DATABASE_SECRET): json.dumps(issued)}
    monkeypatch.setattr(first_run, "ensure_secret_store", lambda: records)
    monkeypatch.setenv("VERTEP_MODULE_DATABASE_URL", dsn)
    monkeypatch.delenv("VERTEP_MODULE_DATABASE_HOST", raising=False)
    monkeypatch.delenv("VERTEP_MODULE_DATABASE_PORT", raising=False)

    def verify():
        grant = monitoring["module"]._core_database()  # actual HTTP request; any 401 fails immediately
        assert grant["role"] == issued["role"] and grant["schema"] == issued["schema"]
        assert grant["port"] == urlparse(dsn).port

    with ExitStack() as stack:
        core_url = stack.enter_context(_core_http())
        monkeypatch.setattr(monitoring["module"], "CORE", core_url)
        if check_stack:
            loki, prometheus, file = stack.enter_context(_observability(tmp_path, core_url))
        verify()
        stop()
        verify()  # Credential authorization is independent from DB service liveness.
        start()
        for _ in range(3):
            verify()
        assert monitoring["lifecycle"].record("monitoring")["state"] == "ACTIVE"
        assert monitoring["core"].ready_instances("monitoring")
        monitoring["module"].collect_once()  # prove a real Monitoring DB write after restart

        if check_stack:
            marker = "issue-633-postgres-restart-proof"
            with file.open("a", encoding="utf-8") as log:
                log.write(marker + "\n")

            def targets_ready():
                response = _endpoint(prometheus, "/api/v1/targets", state="active")
                if response is None:
                    return False
                active = response.json()["data"]["activeTargets"]
                return {item["labels"]["job"] for item in active if item["health"] == "up"} == {"vertep-core", "loki"}

            def ingested():
                response = _endpoint(loki, "/loki/api/v1/query_range",
                                     query='{job="vertep"} |= "' + marker + '"')
                if response is None:
                    return False
                return any(line == marker for s in response.json()["data"]["result"] for _, line in s["values"])

            wait_for(lambda: _endpoint(loki, "/ready"), timeout=30)
            wait_for(targets_ready, timeout=30)
            wait_for(ingested, timeout=60)
