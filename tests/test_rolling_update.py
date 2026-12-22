import pytest

from core.rolling_update import cancel_rollout, promote_rollout, reconcile_rollout, rollout_status, start_rollout


def _inject_self_test(workers, node_id, *, checked_at, status="PASSED"):
    node = next(item for item in rollout_status()["nodes"] if item["node_id"] == node_id)
    request = node.get("self_test_request") or {}
    test = {"status": status, "module_results": {}, "checked_at": checked_at}
    if request:
        test.update({"nonce": request.get("nonce"),
                     "operation_id": request.get("operation_id"),
                     "target_version": request.get("target_version")})
    workers[node_id]["self_test"] = test
    return test


def test_rollout_updates_one_node_at_a_time_and_rolls_back_on_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    workers = {
        "gpu-1": {"node_name": "gpu-1", "status": "READY", "version": "1.0.0",
                  "current_task": None, "self_test": {"status": "PASSED"}},
        "gpu-2": {"node_name": "gpu-2", "status": "READY", "version": "1.0.0",
                  "current_task": None, "self_test": {"status": "PASSED"}},
    }
    # workers-first order sorts to ["gpu-1", "gpu-2"]
    start_rollout("1.1.0", ["gpu-2", "gpu-1"])
    state = reconcile_rollout(workers)
    assert state["max_unavailable"] == 1
    assert workers["gpu-1"]["desired_state"] == "UPDATING"
    assert "desired_state" not in workers["gpu-2"]

    # Use future timestamp so checked_at > phase_started_at when SELF_TESTING starts
    future_checked_at = "2099-12-31T23:59:59+00:00"
    workers["gpu-1"].update({"version": "1.1.0", "status": "READY"})
    reconcile_rollout(workers)  # UPDATING → SELF_TESTING (phase_started set)
    _inject_self_test(workers, "gpu-1", checked_at=future_checked_at)
    reconcile_rollout(workers)  # SELF_TESTING → READY (bound fresh test)
    # Now advance to next node (gpu-2)
    reconcile_rollout(workers)  # PENDING → DRAINING
    reconcile_rollout(workers)  # DRAINING → UPDATING (desired_state set)
    state = reconcile_rollout(workers)  # UPDATING (one more to be sure)
    assert workers["gpu-2"]["desired_state"] == "UPDATING"
    workers["gpu-2"]["status"] = "ERROR"
    state = reconcile_rollout(workers)
    assert state["state"] == "ROLLING_BACK"
    assert state["nodes"][1]["phase"] == "FAILED"
    assert workers["gpu-1"]["desired_state"] == "ROLLBACK"
    workers["gpu-1"].update({"version": "1.0.0", "status": "READY"})
    _inject_self_test(workers, "gpu-1", checked_at=future_checked_at)
    assert reconcile_rollout(workers)["state"] == "ROLLED_BACK"


def test_canary_waits_for_explicit_promotion(monkeypatch, tmp_path):
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    workers = {
        "gpu-2": {"node_name": "gpu-2", "status": "READY", "version": "1.0.0",
                  "current_task": None, "self_test": {"status": "PASSED"}},
        "gpu-1": {"node_name": "gpu-1", "status": "READY", "version": "1.0.0",
                  "current_task": None, "self_test": {"status": "PASSED"}},
    }
    state = start_rollout("1.1.0", ["gpu-2", "gpu-1"], order="custom", canary=True)
    assert state["nodes"][0]["node_id"] == "gpu-2"
    reconcile_rollout(workers)  # PENDING -> DRAINING
    reconcile_rollout(workers)  # DRAINING -> UPDATING
    workers["gpu-2"]["version"] = "1.1.0"
    reconcile_rollout(workers)  # UPDATING -> SELF_TESTING (phase_started set)
    status = rollout_status()
    gpu2_node = next(n for n in status["nodes"] if n["node_id"] == "gpu-2")
    assert gpu2_node["phase"] == "SELF_TESTING"
    phase_started = gpu2_node["phase_started_at"]
    
    # Use future timestamp so checked_at > phase_started_at
    future_checked_at = "2099-12-31T23:59:59+00:00"
    workers["gpu-2"].update({"version": "1.1.0", "status": "READY"})
    _inject_self_test(workers, "gpu-2", checked_at=future_checked_at)
    reconcile_rollout(workers)  # SELF_TESTING -> READY
    assert reconcile_rollout(workers)["state"] == "AWAITING_PROMOTION"
    assert "desired_state" not in workers["gpu-1"]
    assert promote_rollout()["state"] == "RUNNING"
    reconcile_rollout(workers)
    assert workers["gpu-1"]["desired_state"] == "UPDATING"


def test_rollout_rejects_parallel_operation(monkeypatch, tmp_path):
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    start_rollout("2.0.0", ["node-1"])
    try:
        start_rollout("2.1.0", ["node-2"])
    except RuntimeError as error:
        assert "already running" in str(error)
    else:
        raise AssertionError("parallel rolling update was accepted")

# ── self-test binding to target version/time (Issue #53, #15) ───────────────


@pytest.mark.parametrize("failed", ["FAILED", "DEGRADED"])
def test_outdated_worker_failure_does_not_preempt_current_self_test(monkeypatch, tmp_path, failed):
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    start_rollout("2.0.0", ["gpu-1"])
    workers = {"gpu-1": {"node_name": "gpu-1", "status": "FREE", "version": "1.0.0",
                         "current_task": None}}
    reconcile_rollout(workers)
    workers["gpu-1"]["version"] = "2.0.0"
    reconcile_rollout(workers)
    _inject_self_test(workers, "gpu-1", checked_at="2000-01-01T00:00:00+00:00", status=failed)
    reconcile_rollout(workers)
    assert rollout_status()["nodes"][0]["phase"] == "SELF_TESTING"
    _inject_self_test(workers, "gpu-1", checked_at="2099-12-31T23:59:59+00:00", status=failed)
    reconcile_rollout(workers)
    assert rollout_status()["nodes"][0]["phase"] != "SELF_TESTING"


def test_stale_self_test_does_not_approve_node(monkeypatch, tmp_path):
    """A PASSED self-test with checked_at BEFORE phase_started_at must not promote to READY."""
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    start_rollout("2.0.0", ["gpu-1"])
    workers = {
        "gpu-1": {"node_name": "gpu-1", "status": "FREE", "version": "1.0.0",
                  "current_task": None},
    }
    reconcile_rollout(workers)  # DRAINING → UPDATING
    # Simulate worker reached target version
    workers["gpu-1"]["version"] = "2.0.0"
    reconcile_rollout(workers)  # UPDATING → SELF_TESTING
    status = rollout_status()
    gpu1_node = next(n for n in status["nodes"] if n["node_id"] == "gpu-1")
    assert gpu1_node["phase"] == "SELF_TESTING"
    phase_started = gpu1_node["phase_started_at"]
    # Inject a PASSED test with checked_at BEFORE phase_started (stale)
    _inject_self_test(workers, "gpu-1", checked_at="2000-01-01T00:00:00+00:00")
    reconcile_rollout(workers)
    status = rollout_status()
    gpu1_node = next(n for n in status["nodes"] if n["node_id"] == "gpu-1")
    # Must NOT have promoted to READY because the test is stale
    assert gpu1_node["phase"] == "SELF_TESTING"


def test_fresh_self_test_approves_node(monkeypatch, tmp_path):
    """A PASSED self-test with checked_at AFTER phase_started_at promotes to READY."""
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    start_rollout("2.0.0", ["gpu-1"])
    workers = {
        "gpu-1": {"node_name": "gpu-1", "status": "FREE", "version": "1.0.0",
                  "current_task": None},
    }
    reconcile_rollout(workers)  # DRAINING → UPDATING
    workers["gpu-1"]["version"] = "2.0.0"
    reconcile_rollout(workers)  # UPDATING → SELF_TESTING
    status = rollout_status()
    gpu1_node = next(n for n in status["nodes"] if n["node_id"] == "gpu-1")
    # Inject a PASSED test with checked_at AFTER phase_started (fresh)
    _inject_self_test(workers, "gpu-1", checked_at="2099-12-31T23:59:59+00:00")
    reconcile_rollout(workers)
    status = rollout_status()
    gpu1_node = next(n for n in status["nodes"] if n["node_id"] == "gpu-1")
    assert gpu1_node["phase"] == "READY"


def test_wrong_version_self_test_does_not_approve(monkeypatch, tmp_path):
    """PASSED test + fresh time but wrong version must not promote (stays in UPDATING)."""
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    start_rollout("2.0.0", ["gpu-1"])
    workers = {
        "gpu-1": {"node_name": "gpu-1", "status": "FREE", "version": "1.0.0",
                  "current_task": None},
    }
    reconcile_rollout(workers)  # PENDING -> DRAINING
    reconcile_rollout(workers)  # DRAINING -> UPDATING
    # Worker is still at 1.0.0 (never updated to target 2.0.0)
    workers["gpu-1"]["self_test"] = {
        "status": "PASSED", "module_results": {},
        "checked_at": "2099-12-31T23:59:59+00:00",
    }
    reconcile_rollout(workers)  # Should stay in UPDATING, not advance to SELF_TESTING
    status = rollout_status()
    gpu1_node = next(n for n in status["nodes"] if n["node_id"] == "gpu-1")
    assert gpu1_node["phase"] == "UPDATING"  # stuck in UPDATING because version mismatch


# ── cancel_rollout cleanup (Issue #53, #15) ────────────────────────────────


def test_cancel_rollout_clears_worker_update_commands(monkeypatch, tmp_path):
    """cancel_rollout + reconcile must clean desired_state/update_target_version."""
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    start_rollout("2.0.0", ["gpu-1", "gpu-2"])
    workers = {
        "gpu-1": {"node_name": "gpu-1", "status": "BUSY", "version": "1.0.0",
                  "desired_state": "UPDATING", "update_target_version": "2.0.0",
                  "update_operation_id": "op-1"},
        "gpu-2": {"node_name": "gpu-2", "status": "READY", "version": "1.0.0"},
    }
    # Simulate a node in UPDATING phase
    from core.rolling_update import reconcile_rollout
    reconcile_rollout(workers)  # advance to DRAINING/UPDATING
    # Now cancel
    cancel_rollout()
    # Reconcile should clean up residual commands on affected workers
    reconcile_rollout(workers)
    gpu1 = workers["gpu-1"]
    assert "desired_state" not in gpu1
    assert "update_target_version" not in gpu1
    assert "update_operation_id" not in gpu1


def test_cancel_rollout_preserves_ready_nodes(monkeypatch, tmp_path):
    """Nodes already in READY/FAILED/ROLLED_BACK should not be touched."""
    from core import rolling_update
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    start_rollout("2.0.0", ["node-1", "node-2", "node-3", "node-4"])
    rollout = rollout_status()
    finished = {"node-1": "READY", "node-2": "FAILED", "node-3": "ROLLED_BACK"}
    for node in rollout["nodes"]:
        node["phase"] = finished.get(node["node_id"], node["phase"])
    rolling_update._write(rollout)  # the persisted state a running rollout has reached
    cancel_rollout()
    status = rollout_status()
    assert status["state"] == "CANCELLED"
    phases = {node["node_id"]: node["phase"] for node in status["nodes"]}
    assert phases == {**finished, "node-4": "CANCELLED"}


def test_cancel_idempotent(monkeypatch, tmp_path):
    """Calling cancel_rollout on already-cancelled rollout is safe."""
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    start_rollout("2.0.0", ["node-1"])
    cancel_rollout()
    result = cancel_rollout()
    assert result["state"] == "CANCELLED"


def test_cleanup_cancelled_workers_no_op_when_not_cancelled():
    """_cleanup_cancelled_workers is a no-op for non-CANCELLED rollouts."""
    from core.rolling_update import _cleanup_cancelled_workers
    workers = {"gpu-1": {"desired_state": "UPDATING", "update_target_version": "2.0.0"}}
    _cleanup_cancelled_workers(workers, {"state": "RUNNING", "nodes": []})
    assert workers["gpu-1"]["desired_state"] == "UPDATING"



def test_the_watchdog_fails_a_rollout_whose_node_went_silent(monkeypatch, tmp_path):
    """#401 F1: a node that stops sending heartbeats never reconciles its rollout; the
    watchdog's ``advance_rollout`` enforces the phase timeout instead of a hang."""
    import json

    from core import runtime

    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    workers = {"gpu-1": {"node_name": "gpu-1", "status": "READY", "version": "1.0.0",
                         "current_task": None, "self_test": {"status": "PASSED"}}}
    monkeypatch.setattr(runtime.store, "workers", workers)
    start_rollout("1.1.0", ["gpu-1"], update_timeout_seconds=60)
    reconcile_rollout(workers)
    assert rollout_status()["nodes"][0]["phase"] == "UPDATING"

    runtime.advance_rollout()  # inside the timeout nothing changes
    assert rollout_status()["state"] == "RUNNING"

    from core.rolling_update import _path
    state_path = _path()
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["nodes"][0]["phase_started_at"] = "2000-01-01T00:00:00+00:00"  # the node went silent
    state_path.write_text(json.dumps(state), encoding="utf-8")
    runtime.advance_rollout()
    ended = rollout_status()
    assert ended["state"] != "RUNNING", ended
    assert ended["nodes"][0]["phase"] in {"FAILED", "ROLLING_BACK"}, ended
