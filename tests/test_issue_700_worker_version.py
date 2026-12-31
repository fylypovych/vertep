"""Durable Worker version follows authenticated heartbeats, not enrollment alone."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core import node_registry
from core.app import app
from core.version import WORKER_API
from tests.media_harness import worker_probe
from tests.module_postgres import module_postgres  # noqa: F401


@pytest.fixture(params=["file", "postgres"])
def enrolled_nodes(request, monkeypatch, tmp_path):
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "installation.json").write_text(json.dumps({"completed_at": "2026-01-01"}))
    (cfg / "users.json").write_text("{}")
    monkeypatch.setenv("CONFIG_ROOT", str(cfg))
    monkeypatch.setenv("NODE_REGISTRY_BACKEND", request.param)
    monkeypatch.delenv("NODE_MTLS_REQUIRED", raising=False)
    monkeypatch.delenv("NODE_API_TOKEN", raising=False)
    monkeypatch.delenv("WORKER_TOKENS", raising=False)
    monkeypatch.delenv("WORKER_TOKEN_HASHES", raising=False)
    if request.param == "postgres":
        import psycopg

        url = request.getfixturevalue("module_postgres")
        monkeypatch.setenv("DATABASE_URL", url)
        db = Path(__file__).resolve().parents[1] / "db"
        with psycopg.connect(url, autocommit=True) as connection:
            for name in ("006_node_registry.sql", "007_node_certificate_revocation.sql",
                         "009_node_registration_push_token.sql", "012_node_runtime_status.sql",
                         "014_retire_node_roles.sql"):
                connection.execute((db / name).read_text(encoding="utf-8"))

    credentials = {}
    for node in ("version-worker-a", "version-worker-b"):
        credentials[node] = node_registry.enroll_node(
            node_registry.create_registration_token()["token"], node, [], {}, "0.0.6.70",
            node_registry.create_node_csr(node, tmp_path / node))
    return credentials


def test_authenticated_worker_upgrade_without_reenrollment(enrolled_nodes):
    node, other = "version-worker-a", "version-worker-b"
    credentials = enrolled_nodes[node]
    client = TestClient(app)

    def registry():
        return {row["node_id"]: row for row in node_registry.registered_nodes()}

    def beat(version, token=credentials["jwt"], self_test=None, worker=node):
        body = {"node_name": worker, "worker_api": WORKER_API,
                "status": "SELF_TESTING", "self_test": {"status": "PENDING"}}
        if version is not None:
            body["version"] = version
        if self_test is not None:
            body.update(status="READY", self_test=self_test)
        return client.post("/api/workers/heartbeat", json=body,
                           headers={"x-vertep-token": token})

    before = registry()[node]
    assert before["version"] == "0.0.6.70"
    assert beat("0.0.6.71", "wrong-token").status_code == 401
    assert beat("0.0.6.71", enrolled_nodes[other]["jwt"]).status_code == 401
    assert registry()[node]["version"] == "0.0.6.70"

    # A cold (PENDING) heartbeat reports version without attesting readiness.
    assert beat("0.0.6.71").status_code == 200
    updated = registry()[node]
    assert updated["version"] == "0.0.6.71"
    assert updated["last_self_test_at"] is None
    assert updated["runtime_status"] == "PENDING_SELF_TEST"
    assert updated["credential_generation"] == before["credential_generation"]
    assert updated["certificate_serial"] == before["certificate_serial"]
    assert updated["registered_at"] == before["registered_at"]
    assert registry()[other]["version"] == "0.0.6.70"

    # Successful probe uses the existing version field; no enrollment needed.
    probe = worker_probe()
    assert beat("0.0.6.72", self_test=probe).status_code == 200
    ready = registry()[node]
    assert ready["version"] == "0.0.6.72"
    assert ready["runtime_status"] == "ONLINE"
    checked_at = ready["last_self_test_at"]
    assert checked_at is not None
    for value in (None, "unknown", "bad-version", "", "0.0.0.0"):
        assert beat(value, self_test=probe).status_code == 200
        assert registry()[node]["version"] == "0.0.6.72"
        assert registry()[node]["last_self_test_at"] == checked_at

    # Rollback is valid too; heartbeat must be allowed to report a lower version.
    assert beat("0.0.6.71", self_test=probe).status_code == 200
    assert registry()[node]["version"] == "0.0.6.71"
    assert registry()[node]["last_self_test_at"] == checked_at
    node_registry.revoke_node(node)
    assert beat("0.0.6.73", self_test=probe).status_code == 401
    # Guard the registry itself in the event revocation wins the request race.
    node_registry.record_worker_version(node, "0.0.6.73")
    node_registry.record_worker_version("not-enrolled", "0.0.6.73")
    assert registry()[node]["version"] == "0.0.6.71"
    assert registry()[node]["status"] == "REVOKED"
    assert "not-enrolled" not in registry()
