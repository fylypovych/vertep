"""Issue #644 AC2: do not confuse a running Worker probe with lost liveness."""
from datetime import datetime, timezone
from types import SimpleNamespace

from core.api import workers as worker_routes
from core.dispatcher import current_tested_capabilities, worker_self_test_fresh
from core.version import WORKER_API


def test_pending_self_test_is_live_but_not_dispatchable(monkeypatch):
    now = datetime.now(timezone.utc)
    worker = {
        "worker_api": WORKER_API, "node_name": "worker-1", "status": "SELF_TESTING",
        "last_seen": now.isoformat(), "self_test": {"status": "PENDING", "module_results": {}},
        "capabilities": ["image_generation"], "allowed_capabilities": ["image_generation"],
    }
    # The durable registry still remembers the previous *completed* receipt.
    # That must never replace a currently pending live receipt in the listing.
    record = {"node_id": "worker-1", "runtime_status": "ONLINE",
              "self_test_capabilities": ["image_generation"]}
    monkeypatch.setattr(worker_routes, "store", SimpleNamespace(
        workers={"worker-1": worker}, load_workers=lambda **_: [worker]))
    monkeypatch.setattr(worker_routes, "registered_nodes", lambda: [record])
    monkeypatch.setattr(worker_routes, "_recover_stale_workers", lambda: None)
    monkeypatch.setattr(worker_routes, "_is_core_local", lambda _: False)
    row = worker_routes.workers()[0]
    assert row["status"] == "SELF_TESTING"
    assert row["runtime_status"] == "PENDING_SELF_TEST"
    assert not worker_self_test_fresh(row, now)
    assert not current_tested_capabilities(row, now)
    assert worker_routes.workers_health()["workers"][0]["checks"]["status"] == "SELF_TESTING"


def test_pending_probe_does_not_authorize_protected_state_transition():
    pending = {"status": "SELF_TESTING", "self_test": {"status": "PENDING"}}
    assert worker_routes._pending_self_test_transition("READY", pending)
    assert not worker_routes._pending_self_test_transition("QUARANTINED", pending)
    assert not worker_routes._pending_self_test_transition("REVOKED", pending)
    assert not worker_routes._pending_self_test_transition("READY", {**pending, "current_task": "t1"})
    assert not worker_routes._pending_self_test_transition("READY", {**pending, "self_test": {"status": "PASSED"}})


def test_cold_pending_receipt_does_not_fail_rollout(monkeypatch, tmp_path):
    from core.rolling_update import reconcile_rollout, start_rollout

    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    worker = {"node_name": "worker-1", "status": "READY", "version": "1.0.0",
              "current_task": None, "self_test": {"status": "PASSED"}}
    workers = {"worker-1": worker}
    start_rollout("1.1.0", ["worker-1"])
    assert reconcile_rollout(workers)["nodes"][0]["phase"] == "UPDATING"
    worker.update(status="SELF_TESTING", version="1.1.0", self_test={"status": "PENDING"})
    assert reconcile_rollout(workers)["nodes"][0]["phase"] == "SELF_TESTING"
    for _ in range(3):
        rollout = reconcile_rollout(workers)
        assert rollout["state"] == "RUNNING"
        assert rollout["nodes"][0]["phase"] == "SELF_TESTING"
    request = rollout["nodes"][0]["self_test_request"]
    worker.update(status="READY", self_test={"status": "PASSED", "module_results": {},
                  "checked_at": datetime.now(timezone.utc).isoformat(), **request})
    assert reconcile_rollout(workers)["nodes"][0]["phase"] == "READY"
