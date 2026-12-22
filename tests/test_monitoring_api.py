"""i.0.0.0.52 (#19) — runtime contracts for CORE monitoring APIs.

Covers the defects raised in Issue #53's Monitoring block: the async
``/api/watchdog/report`` handler (valid/invalid body + persistence),
``/api/health`` error semantics and ``/api/alerts`` lifecycle behaviour.
"""
import base64
import json
import os
from pathlib import Path

from fastapi.testclient import TestClient

from core.app import app


# Worker endpoints require an authenticated worker token (deny-by-default since
# 0.0.2.51).  Tests use a fixed token and send it as x-vertep-token, matching
# tests/test_api.py.
_WORKER_TOKEN = "monitoring-worker-token"


def _client(monkeypatch, tmp_path, **env):
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("NODE_API_TOKEN", env.pop("NODE_API_TOKEN", None) or _WORKER_TOKEN)
    for key, value in env.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    return TestClient(app, raise_server_exceptions=False), Path(str(tmp_path))


def _worker_headers(node_name: str = "test-node") -> dict:
    return {"x-vertep-node-name": node_name, "x-vertep-token": _WORKER_TOKEN}


# ── /api/watchdog/report ────────────────────────────────────────────────

def test_watchdog_accepts_valid_body_and_persists(monkeypatch, tmp_path):
    client, update_dir = _client(monkeypatch, tmp_path, NODE_API_TOKEN=None)
    payload = {"system_components": ["worker"], "restarted": True, "checks": {"gpu": ["True", "Tesla T4"]}}
    resp = client.post("/api/watchdog/report", json=payload, headers=_worker_headers())
    assert resp.status_code == 200
    assert resp.json() == {"accepted": True}
    lines = (update_dir / "watchdog-reports.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["payload"] == payload
    assert record["received_at"]


def test_watchdog_rejects_invalid_worker_token(monkeypatch, tmp_path):
    client, update_dir = _client(monkeypatch, tmp_path, NODE_API_TOKEN="some-expected-token")
    resp = client.post("/api/watchdog/report", json={"system_components": ["worker"]},
                       headers={"x-vertep-node-name": "text-1",
                                "x-vertep-token": "wrong-token"})
    assert resp.status_code == 401
    assert not (update_dir / "watchdog-reports.jsonl").exists()


def test_watchdog_accepts_invalid_body_as_empty_payload(monkeypatch, tmp_path):
    client, update_dir = _client(monkeypatch, tmp_path, NODE_API_TOKEN=None)
    resp = client.post("/api/watchdog/report",
                       content="{not valid json", headers=_worker_headers())
    assert resp.status_code == 200
    record = json.loads((update_dir / "watchdog-reports.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert record["payload"] == {}


def test_watchdog_reports_accumulate_history(monkeypatch, tmp_path):
    client, update_dir = _client(monkeypatch, tmp_path, NODE_API_TOKEN=None)
    for i in range(3):
        resp = client.post("/api/watchdog/report", json={"seq": i}, headers=_worker_headers())
        assert resp.status_code == 200
    history = [json.loads(line) for line in
               (update_dir / "watchdog-reports.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [item["payload"]["seq"] for item in history] == [0, 1, 2]


# ── /api/health/ready (readiness gate) ──────────────────────────────────

def _patch_checks(monkeypatch, checks):
    # Falsy lists/tuples are not required for testenv; force a fully controlled result.
    status = "UNHEALTHY" if any(isinstance(v, tuple) and v[0] is False for v in checks.values()) else "HEALTHY"
    monkeypatch.setattr("core.api.observability._run_health_checks", lambda _component=None: checks)
    monkeypatch.setattr("core.api.observability._health_status", lambda c: status)
    return status


def test_readiness_healthy_returns_200(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, NODE_API_TOKEN=None)
    _patch_checks(monkeypatch, {"docker": (True, "ok")})
    resp = client.get("/api/health/ready")
    assert resp.status_code == 200
    assert resp.json()["status"] == "HEALTHY"


def test_readiness_unhealthy_returns_503(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, NODE_API_TOKEN=None)
    _patch_checks(monkeypatch, {"docker": (False, "docker daemon down")})
    resp = client.get("/api/health/ready")
    assert resp.status_code == 503
    assert resp.json()["status"] == "UNHEALTHY"


def test_not_applicable_checks_do_not_fail_readiness(monkeypatch, tmp_path):
    from core.health_checks import health_status
    checks = {"postgres": (None, "not-applicable: DATABASE_URL is not configured"),
              "redis": (None, "not-applicable: REDIS_URL is not configured"),
              "docker": (True, "ok")}
    assert health_status(checks) == "HEALTHY"


def test_required_but_unavailable_fails_readiness(monkeypatch, tmp_path):
    from core.health_checks import health_status
    checks = {"docker": (False, "docker daemon down")}
    assert health_status(checks) == "UNHEALTHY"


def test_check_postgres_redis_mark_not_applicable_when_unconfigured(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)
    from core.health_checks import check_postgres, check_redis
    assert check_postgres()[0] is None
    assert check_redis()[0] is None


def test_check_monitoring_not_applicable_when_unconfigured(monkeypatch):
    """A CORE node without the monitoring role must not fail readiness.

    CORE serves HTTP:8080 and the monitoring stack is a separate role, so an
    unset PROMETHEUS_URL means "not installed", not "down".
    """
    monkeypatch.delenv("PROMETHEUS_URL", raising=False)
    from core.health_checks import check_monitoring, health_status
    status, detail = check_monitoring()
    assert status is None
    assert "not-applicable" in detail
    assert health_status({"monitoring": (status, detail), "docker": (True, "ok")}) == "HEALTHY"


def test_check_monitoring_uses_configured_url(monkeypatch):
    monkeypatch.setenv("PROMETHEUS_URL", "http://monitoring:9090/-/healthy")
    from core.health_checks import check_monitoring
    monkeypatch.setattr("core.health_checks._http_get", lambda url, timeout=5: (True, url))
    status, detail = check_monitoring()
    assert status is True
    assert detail == "http://monitoring:9090/-/healthy"


# ── Persistent alert store ─────────────────────────────────────────────

def test_alert_dedup_by_entity_key(tmp_path):
    from core.alert_store import AlertStore
    store = AlertStore(path=tmp_path / "alerts.json")
    first = store.record({"type": "WORKER_OFFLINE", "node_name": "gpu-1", "severity": "error"})
    second = store.record({"type": "WORKER_OFFLINE", "node_name": "gpu-1", "severity": "error"})
    assert first["id"] == second["id"]
    assert len(store.list()) == 1


def test_alert_lifecycle_acknowledge_and_resolve(tmp_path):
    from core.alert_store import AlertStore
    store = AlertStore(path=tmp_path / "alerts.json")
    alert = store.record({"type": "SYSTEM_STATE", "message": "down"})
    assert alert["state"] == "firing"
    acked = store.acknowledge(alert["id"], "admin")
    assert acked["state"] == "acknowledged"
    assert acked["acknowledged_by"] == "admin"
    resolved = store.resolve({"type": "SYSTEM_STATE"}, "recovered")
    assert resolved[0]["state"] == "resolved"
    # Resolved history is retained, not erased.
    assert len(store.list()) == 1
    assert store.list()[0]["state"] == "resolved"
    # Resolve is idempotent.
    assert store.resolve({"type": "SYSTEM_STATE"}, "again") == []


def test_alert_cannot_acknowledge_resolved(tmp_path):
    from core.alert_store import AlertStore
    store = AlertStore(path=tmp_path / "alerts.json")
    alert = store.record({"type": "JOB_FAILED", "job_id": "j-1"})
    store.resolve({"type": "JOB_FAILED", "job_id": "j-1"}, "recovered")
    try:
        store.acknowledge(alert["id"], "admin")
        raise AssertionError("expected ValueError for resolved alert")
    except ValueError as error:
        assert "resolved" in str(error)


def test_alert_persisted_and_reloaded(tmp_path):
    from core.alert_store import AlertStore
    path = tmp_path / "alerts.json"
    store = AlertStore(path=path)
    store.record({"type": "UPDATE_FAILED", "message": "boom", "details": ["x"]})
    reloaded = AlertStore(path=path)
    assert len(reloaded.list()) == 1
    assert reloaded.list()[0]["type"] == "UPDATE_FAILED"
    assert reloaded.list()[0]["details"] == ["x"]


def test_alert_retention_prunes_old_resolved(tmp_path):
    from core.alert_store import AlertStore
    store = AlertStore(path=tmp_path / "alerts.json", retention_days=0, max_active=100)
    alert = store.record({"type": "JOB_FAILED", "job_id": "j-old"})
    store.resolve({"type": "JOB_FAILED", "job_id": "j-old"}, "done")
    # Age the resolved record far beyond the retention window, then force a prune.
    alert["resolved_at"] = "2020-01-01T00:00:00Z"
    alert["updated_at"] = "2020-01-01T00:00:00Z"
    store.save()
    store.record({"type": "SYSTEM_STATE"})
    assert all(item.get("type") != "JOB_FAILED" for item in store.list())


def test_acknowledge_alert_endpoint(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, NODE_API_TOKEN=None)
    from core.alert_store import get_alert_store
    alert = get_alert_store().record({"type": "SYSTEM_STATE", "message": "drift"})
    resp = client.post(f"/api/alerts/{alert['id']}/acknowledge", json={"actor": "operator"})
    assert resp.status_code == 200
    assert resp.json()["state"] == "acknowledged"
    assert resp.json()["acknowledged_by"] == "admin"
    assert client.post("/api/alerts/does-not-exist/acknowledge", json={"actor": "operator"}).status_code == 404


# ── Disposable service failure → alert → ack → recovery/resolved ────────
#
# Issue #85 (item 3): a disposable node fails, the readiness/listing probe
# marks it OFFLINE, the reconcile pass records a deduplicated alert tied to the
# node entity, an operator acknowledges it, and the node's return resolves the
# same durable alert (history kept).  The real Monitoring Node stays in ir #54.

def _heartbeat_worker(client, node_name):
    from datetime import datetime, timezone
    from core.version import WORKER_API

    return client.post("/api/workers/heartbeat", json={
        "node_name": node_name, "worker_api": WORKER_API, "status": "FREE",
        "vram_mb": 8192, "capabilities": [],
        "self_test": {"status": "PASSED", "checked_at": datetime.now(timezone.utc).isoformat(),
                      "module_results": {}},
    }, headers=_worker_headers(node_name))


def test_disposable_worker_failure_alert_ack_and_resolution(monkeypatch, tmp_path):
    from core.version import WORKER_API
    from core.alert_store import reset_alert_store
    reset_alert_store()
    client, _ = _client(monkeypatch, tmp_path, NODE_API_TOKEN=None)
    node = "gpu-disposable"

    assert _heartbeat_worker(client, node).status_code == 200

    # Heartbeat goes stale -> probe/listing reports OFFLINE and reconcile raises
    # a firing WORKER_OFFLINE alert bound to the node entity.
    monkeypatch.setenv("HEARTBEAT_TIMEOUT", "0")
    alerts = client.get("/api/alerts").json()
    firing = [a for a in alerts if a["type"] == "WORKER_OFFLINE" and a.get("node_name") == node]
    assert len(firing) == 1
    assert firing[0]["state"] == "firing"
    alert_id = firing[0]["id"]

    # Reconcile is deduplicated: another pass does not spawn a duplicate.
    assert len([a for a in client.get("/api/alerts").json()
                if a["type"] == "WORKER_OFFLINE" and a.get("node_name") == node]) == 1

    acked = client.post(f"/api/alerts/{alert_id}/acknowledge").json()
    assert acked["state"] == "acknowledged"
    assert acked["acknowledged_by"] == "admin"

    # The node returns with an in-progress cold probe. It is alive, despite
    # not yet being ready for dispatch, and resolves the *same* offline alert.
    monkeypatch.setenv("HEARTBEAT_TIMEOUT", "3600")
    assert client.post("/api/workers/heartbeat", json={
        "node_name": node, "worker_api": WORKER_API, "status": "SELF_TESTING",
        "self_test": {"status": "PENDING", "module_results": {}},
    }, headers=_worker_headers(node)).status_code == 200
    resolved = [a for a in client.get("/api/alerts").json() if a["id"] == alert_id]
    assert resolved and resolved[0]["state"] == "resolved"


# ── Log retrieval (rotated files + filter-before-tail + paging) ─────────

def _write_logs(tmp_path, base_lines, rotated_lines=None):
    root = tmp_path / "logs"
    root.mkdir(exist_ok=True)
    (root / "app.jsonl").write_text("\n".join(base_lines) + "\n", encoding="utf-8")
    if rotated_lines:
        (root / "app.jsonl.1").write_text("\n".join(rotated_lines) + "\n", encoding="utf-8")
    return root


def test_read_logs_includes_rotated_backups(monkeypatch, tmp_path):
    base = ['{"timestamp":"2026-01-01T00:00:03Z","level":"INFO","job_id":"j2","node_name":"n1","message":"b3"}',
            '{"timestamp":"2026-01-01T00:00:02Z","level":"ERROR","job_id":"j1","node_name":"n2","message":"b2"}']
    rotated = ['{"timestamp":"2026-01-01T00:00:01Z","level":"INFO","job_id":"j1","node_name":"n1","message":"a1"}',
               '{"timestamp":"2026-01-01T00:00:00Z","level":"INFO","job_id":"jx","node_name":"n9","message":"a0"}']
    root = _write_logs(tmp_path, base, rotated)
    monkeypatch.setenv("LOG_ROOT", str(root))
    from core.logging_config import read_logs
    job1 = read_logs(job_id="j1")
    assert {item["job_id"] for item in job1} == {"j1"}  # records with job_id only
    assert sorted(item["message"] for item in job1) == ["a1", "b2"]
    assert len(read_logs()) == 4


def test_read_logs_filters_before_tail_across_rotations(monkeypatch, tmp_path):
    base = ['{"timestamp":"2026-01-01T00:00:%02dZ","level":"INFO","job_id":"j1","node_name":"n1","message":"x"}' % i
            for i in range(5, 10)]
    rotated = ['{"timestamp":"2026-01-01T00:00:01Z","level":"ERROR","job_id":"j1","node_name":"n1","message":"err-rotated"}']
    root = _write_logs(tmp_path, base, rotated)
    monkeypatch.setenv("LOG_ROOT", str(root))
    from core.logging_config import read_logs
    errors = read_logs(limit=1, level="ERROR")
    assert len(errors) == 1
    assert errors[0]["message"] == "err-rotated"
    assert errors[0]["job_id"] == "j1"


def test_read_logs_pages_with_before_cursor(monkeypatch, tmp_path):
    lines = ['{"timestamp":"2026-01-01T00:00:%02dZ","level":"INFO","job_id":"j1","node_name":"n1","message":"m%02d"}' % (i, i)
             for i in range(0, 5)]
    root = _write_logs(tmp_path, lines)
    monkeypatch.setenv("LOG_ROOT", str(root))
    from core.logging_config import read_logs
    page = read_logs(limit=1, before="2026-01-01T00:00:03Z")
    assert len(page) == 1
    assert page[0]["message"] == "m02"  # strictly older than cursor, newest first
    all_entries = read_logs()
    assert [item["message"] for item in all_entries] == [f"m{i:02d}" for i in range(4, -1, -1)]


def test_logs_merge_alerts_before_filtering_and_pagination(monkeypatch, tmp_path):
    from core.alert_store import AlertStore
    from core.api import auth, observability

    client, _ = _client(monkeypatch, tmp_path)
    alerts = AlertStore(tmp_path / "alerts.json")
    monkeypatch.setattr(observability, "get_alert_store", lambda: alerts)
    monkeypatch.setattr(observability, "_reconcile_alerts", lambda: None)
    alert = alerts.record({"type": "WORKER_OFFLINE", "severity": "error", "node_name": "node-1",
                           "message": "Node offline"})
    alerts.record({"type": "SYSTEM_STATE", "severity": "critical", "message": "System alert"})
    ordinary = {"timestamp": alert["created_at"], "level": "ERROR", "node_name": "node-1",
                "message": "Ordinary log"}
    monkeypatch.setenv("LOG_ROOT", str(_write_logs(tmp_path, [json.dumps(ordinary)])))
    assert [entry["message"] for entry in client.get("/api/logs").json()] == ["Ordinary log"]

    params = {"include_alerts": True, "level": "ERROR", "node_name": "node-1", "limit": 1}
    response = client.get("/api/logs", params=params)
    assert response.status_code == 200
    first, = response.json()
    second, = client.get("/api/logs", params={**params, "before": first["cursor"]}).json()
    assert {first["message"], second["message"]} == {"Ordinary log", "Node offline"}
    row = next(entry for entry in (first, second) if entry.get("alert_id") == alert["id"])
    assert row["alert_state"] == "firing"
    alerts.acknowledge(alert["id"], "tester")
    confirmed, = client.get("/api/logs", params={**params, "category": "ALERT"}).json()
    assert confirmed["cursor"] == row["cursor"] and confirmed["alert_state"] == "acknowledged"
    critical, = client.get("/api/logs", params={"include_alerts": True, "level": "CRITICAL"}).json()
    assert critical["message"] == "System alert"

    monkeypatch.setattr(auth, "_authenticate_user", lambda user, _: "moderator" if user == "mod" else None)
    headers = {"Authorization": "Basic " + base64.b64encode(b"mod:test-password").decode()}
    assert client.get("/api/logs", headers=headers).status_code == 403
    response = client.get("/api/logs", params={"include_alerts": True}, headers=headers)
    assert response.status_code == 200
    assert {entry["message"] for entry in response.json()} == {"Node offline", "System alert"}


def test_log_cursor_preserves_timestamp_ties_and_identical_records(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path)
    line = json.dumps({"timestamp": "2026-01-01T00:00:00Z", "level": "INFO",
                       "message": "same timestamp and message", "node_name": "tie-node"})
    root = _write_logs(tmp_path, [line] * 5, [line] * 3)
    monkeypatch.setenv("LOG_ROOT", str(root))
    seen = []
    before = None
    while True:
        params = {"limit": 3, "node_name": "tie-node"}
        if before:
            params["before"] = before
        response = client.get("/api/logs", params=params)
        assert response.status_code == 200
        page = response.json()
        if not page:
            break
        seen.extend(item["cursor"] for item in page)
        assert len(seen) <= 8
        before = page[-1]["cursor"]
    assert len(seen) == len(set(seen)) == 8


# ── Log redaction (Issue #53, #18 block) ───────────────────────────────

def test_secret_redact_masks_key_value_and_bearer():
    from core.logging_config import secret_redact
    out = secret_redact("auth failed access_token=synthetic-audit-secret and token:abc123 plus Bearer xyz.1-23")
    assert "synthetic-audit-secret" not in out
    assert "abc123" not in out
    assert "xyz.1-23" not in out
    assert "[REDACTED]" in out


def test_json_formatter_does_not_leak_synthetic_secret():
    import logging
    from core.logging_config import JsonFormatter
    record = logging.LogRecord("core", logging.ERROR, "f", 1,
                               "failed ingestion access_token=synthetic-audit-secret", None, None)
    output = JsonFormatter().format(record)
    assert "synthetic-audit-secret" not in output
    assert "[REDACTED]" in output


def test_ingest_logs_redacts_worker_text(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, NODE_API_TOKEN=None)
    recorded = []
    fake_logger = type("FakeLogger", (), {"log": staticmethod(lambda level, msg, extra=None: recorded.append(msg))})()
    monkeypatch.setattr("core.api.observability.logger", fake_logger)
    resp = client.post("/api/logs/ingest", json={
        "node_name": "text-1",
        "entries": [{"level": "ERROR", "message": "worker blew up refresh_token=synthetic-audit-secret",
                     "job_id": "j-9"}],
    }, headers=_worker_headers("text-1"))
    assert resp.status_code == 200
    assert len(recorded) == 1
    assert "synthetic-audit-secret" not in recorded[0]
    assert "[REDACTED]" in recorded[0]


# ── Ingest redaction persists to log file (Issue #53, #18) ─────────────

def test_ingest_logs_redaction_persists_to_file(monkeypatch, tmp_path):
    """Secrets ingested via /api/logs/ingest must not appear in read_logs output."""
    log_root = tmp_path / "logs"
    log_root.mkdir()
    monkeypatch.setenv("LOG_ROOT", str(log_root))
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("NODE_API_TOKEN", _WORKER_TOKEN)
    client = TestClient(app, raise_server_exceptions=False)
    from core.logging_config import configure_logging
    import core.api.observability as obs
    real_logger = configure_logging("worker-ingest-test")
    monkeypatch.setattr(obs, "logger", real_logger)
    secret_payload = "access_token=super-secret-12345"
    resp = client.post("/api/logs/ingest", json={
        "node_name": "text-1",
        "entries": [{"level": "INFO", "message": f"task done {secret_payload}", "job_id": "j-1"}],
    }, headers=_worker_headers("text-1"))
    assert resp.status_code == 200
    for handler in real_logger.handlers:
        handler.flush()
    from core.logging_config import read_logs
    records = read_logs(level="INFO", job_id="j-1")
    assert len(records) >= 1
    for record in records:
        assert "super-secret-12345" not in record["message"]
        assert "[REDACTED]" in record["message"]


# ── Full alert lifecycle E2E via API (Issue #53, #19) ──────────────────

def test_full_alert_lifecycle_e2e(monkeypatch, tmp_path):
    """failure → list → acknowledge → recovery (reconcile) → resolved → persistence."""
    client, _ = _client(monkeypatch, tmp_path, NODE_API_TOKEN=None)
    from core.alert_store import get_alert_store
    alert_store = get_alert_store()

    # 1) Fire a worker-offline alert.
    alert = alert_store.record({
        "severity": "error", "type": "WORKER_OFFLINE", "node_name": "gpu-1",
        "message": "gpu-1 is unreachable",
    })
    assert alert["state"] == "firing"

    # 2) Verify it appears in /api/alerts.
    resp = client.get("/api/alerts", params={"state": "firing"})
    assert resp.status_code == 200
    assert any(a["id"] == alert["id"] and a["state"] == "firing" for a in resp.json())

    # 3) Acknowledge via API.
    resp = client.post(f"/api/alerts/{alert['id']}/acknowledge", json={"actor": "ops-lead"})
    assert resp.status_code == 200
    assert resp.json()["state"] == "acknowledged"
    assert resp.json()["acknowledged_by"] == "admin"

    # 4) Simulate recovery: worker returns online so reconcile resolves the alert.
    monkeypatch.setattr("core.api.observability.workers", lambda *a, **k: [{
        "node_name": "gpu-1", "status": "ONLINE", "capabilities": [],
        "hardware": {}, "version": "1.0.0",
    }])
    # Trigger reconciliation via GET /api/alerts.
    resp = client.get("/api/alerts")
    assert resp.status_code == 200
    resolved = [a for a in resp.json() if a["id"] == alert["id"]]
    assert len(resolved) == 1
    assert resolved[0]["state"] == "resolved"
    assert resolved[0].get("resolved_reason") == "node is back online"

    # 5) Persistence: re-init AlertStore from the same store path → history intact.
    from core.alert_store import AlertStore, alerts_path
    reloaded = AlertStore(path=alerts_path())
    found = [a for a in reloaded.list() if a["id"] == alert["id"]]
    assert len(found) == 1
    assert found[0]["state"] == "resolved"
    assert found[0]["acknowledged_by"] == "admin"


# ── Alert store restart persistence (Issue #53, #19) ──────────────────

def test_alert_store_restart_persistence(tmp_path):
    """Alert states (firing, acknowledged, resolved) survive process restart."""
    from core.alert_store import AlertStore
    path = tmp_path / "alerts.json"

    store = AlertStore(path=path)
    a1 = store.record({"type": "SYSTEM_STATE", "message": "EMERGENCY mode"})
    assert a1["state"] == "firing"
    a2 = store.record({"type": "UPDATE_FAILED", "message": "update crashed"})
    store.acknowledge(a2["id"], "admin")
    a3 = store.record({"type": "JOB_FAILED", "job_id": "j-10"})
    store.resolve({"type": "JOB_FAILED", "job_id": "j-10"}, "job retried OK")
    store.save()

    # Simulate process restart (new AlertStore from the same file).
    reloaded = AlertStore(path=path)
    items = {a["id"]: a for a in reloaded.list()}
    assert len(items) == 3

    assert items[a1["id"]]["state"] == "firing"
    assert items[a2["id"]]["state"] == "acknowledged"
    assert items[a2["id"]]["acknowledged_by"] == "admin"
    assert items[a3["id"]]["state"] == "resolved"
    assert items[a3["id"]]["resolved_reason"] == "job retried OK"

    # New alert after restart does not break state.
    a4 = reloaded.record({"type": "WORKER_OFFLINE", "node_name": "text-2"})
    assert a4["state"] == "firing"
    assert len(reloaded.list()) == 4


# ── /api/alerts contract: always structured JSON (Issue #53, #19) ──────

def test_alerts_endpoint_empty_store_returns_list(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, NODE_API_TOKEN=None)
    resp = client.get("/api/alerts")
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)
    assert resp.json() == []


def test_alerts_endpoint_always_returns_json_not_html(monkeypatch, tmp_path):
    """Even unusual queries return a structured JSON list, not raw HTML/skeleton."""
    client, _ = _client(monkeypatch, tmp_path, NODE_API_TOKEN=None)
    # An unknown state value or a small limit still answers with a JSON list.
    for params in [{"state": "???ziM"}, {"limit": 1, "state": "firing"}]:
        resp = client.get("/api/alerts", params=params)
        assert resp.status_code == 200
        assert "application/json" in resp.headers.get("content-type", "")
        assert isinstance(resp.json(), list)
    # A non-integer limit is a validation error, reported as JSON with its field.
    resp = client.get("/api/alerts", params={"limit": "abc"})
    assert resp.status_code == 422
    assert "application/json" in resp.headers.get("content-type", "")
    assert "limit" in str(resp.json())


# ── /metrics Prometheus text format (Issue #53, #19) ──────────────────

def test_prometheus_metrics_returns_valid_text(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, NODE_API_TOKEN=None)
    resp = client.get("/metrics")
    assert resp.status_code == 200
    text = resp.text
    assert "vertep_jobs_total" in text
    assert "vertep_queue_ready" in text
    assert "vertep_workers_online" in text
    assert "vertep_workers_expected" in text
    for line in text.strip().splitlines():
        parts = line.split(" ")
        assert len(parts) == 2, f"bad Prometheus line: {line!r}"


def test_prometheus_metrics_re_exports_worker_availability(monkeypatch, tmp_path):
    """CORE aggregates outbound-only workers so Prometheus can alert on them."""
    from core.telegram.handlers import store
    client, _ = _client(monkeypatch, tmp_path, NODE_API_TOKEN=None)
    for node in ("gpu-1", "text-1"):
        resp = _heartbeat_worker(client, node)
        assert resp.status_code == 200, resp.text
    text = client.get("/metrics").text
    assert f"vertep_workers_expected {len(store.workers)}" in text
    assert 'vertep_worker_up{node="gpu-1"} 1' in text
    assert 'vertep_worker_up{node="text-1"} 1' in text


def test_archive_receipts_match_resolution_and_preserve_ids_after_restart(tmp_path):
    from core.alert_store import AlertStore
    path = tmp_path / "alerts.json"
    alerts = AlertStore(path)
    first = alerts.record({"type": "TEST"})
    assert alerts.confirm_archived({first["id"]: "stale"}) == 0
    alerts.resolve({"type": "TEST"}, "recovered")
    assert alerts.confirm_archived({first["id"]: "stale"}) == 0
    receipts = {first["id"]: first["resolved_at"]}
    assert alerts.confirm_archived(receipts) == 1
    assert alerts.confirm_archived(receipts) == 0
    reopened = AlertStore(path)
    assert not reopened.list()
    assert reopened.record({"type": "TEST"})["id"] != first["id"]
