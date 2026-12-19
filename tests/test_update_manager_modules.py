"""#512: Update Manager — approved plans, dependency order, parallel independent modules,
sequential nodes with health checks before READY, deferred nodes, CORE + module plans
and recovery to a compatible set."""

import threading
import time

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.module.lifecycle import ModuleLifecycle
from core.module.packages import verify_package
from core.module.trust import Publisher, TrustStore
from core.module.update_manager import PlanError, RolloutGates, UpdateManager
from tests.test_module_trust_isolation import CONTAINER, pem, sign

OK = {"container": True, "api": True, "database": True, "dependencies": True}


def package(key, name, version, dependencies=(), core_min="0.0.4.0", permissions=()):
    manifest = {"schema_version": "2.0", "name": name, "version": version, "capabilities": [], "kind": "application",
                "publisher": "acme", "provenance": {"repository": "github.com/acme/mods"}, "container": CONTAINER,
                "core_compatibility": {"min": core_min, "max": "0.0.9.99"}, "permissions": list(permissions),
                "dependencies": [{"name": d} for d in dependencies], "migrations": []}
    return sign(key, manifest, {})


@pytest.fixture
def world(tmp_path):
    key = Ed25519PrivateKey.generate()
    trust = TrustStore({"acme": Publisher("acme", {"acme-k1": pem(key)}, ["github.com/acme/mods"])})
    core = {"version": "0.0.4.20"}
    lifecycle = ModuleLifecycle(tmp_path / "lc", lambda p: verify_package(p, trust), drain_timeout=0.1,
                                system_versions={"core_runtime": core["version"]})
    packages = {}

    def publish(name, version, **kw):
        packages[(name, version)] = package(key, name, version, **kw)
        return packages[(name, version)]

    for name, deps in (("b", ()), ("c", ()), ("a", ("b",))):
        lifecycle.install(publish(name, "0.0.0.1", dependencies=deps))
        lifecycle.activate(name)
    state = {"online": {"n1", "n2"}, "health": {}, "calls": [], "maintenance": [], "core_requests": []}
    lock = threading.Lock()

    def health(module_id, node, version):
        with lock:
            state["calls"].append((module_id, node, version))
        return state["health"].get((module_id, node), OK)

    manager = UpdateManager(tmp_path / "lc", lifecycle,
                            placement=lambda module_id: ["n1", "n2"],
                            package_for=lambda m, v: packages[(m, v)],
                            core_version=lambda: core["version"],
                            request_core_update=lambda v: state["core_requests"].append(v),
                            health=lambda m, n, v: health(m, n, v),
                            node_online=lambda n: n in state["online"],
                            maintenance=lambda m, on: state["maintenance"].append((m, on)),
                            wait_seconds=0.5, poll=0.01)
    return {"lifecycle": lifecycle, "manager": manager, "publish": publish, "state": state, "core": core}


def test_a_plan_names_versions_stages_and_nodes_and_runs_only_after_approval(world):
    for name, deps in (("a", ("b",)), ("b", ()), ("c", ())):
        world["publish"](name, "0.0.0.2", dependencies=deps)
    plan = world["manager"].plan({"a": "0.0.0.2", "b": "0.0.0.2", "c": "0.0.0.2"})
    assert plan["status"] == "PENDING_APPROVAL" and plan["stages"] == [["b", "c"], ["a"]]
    step = next(s for s in plan["steps"] if s["component"] == "a")
    assert step["from"] == "0.0.0.1" and step["to"] == "0.0.0.2" and step["depends_on"] == ["b"]
    assert [n["node"] for n in step["nodes"]] == ["n1", "n2"]
    with pytest.raises(PlanError, match="approved"):
        world["manager"].execute(plan["id"])
    world["manager"].approve(plan["id"], "admin")
    done = world["manager"].execute(plan["id"])
    assert done["status"] == "DONE"
    assert {m: world["lifecycle"].record(m)["version"] for m in "abc"} == {"a": "0.0.0.2", "b": "0.0.0.2", "c": "0.0.0.2"}
    ready = [e["module"] for e in done["events"] if e["message"] == "module ready"]
    assert ready.index("a") > max(ready.index("b"), ready.index("c"))  # dependency order
    # Maintenance: each module's new tasks stay queued while it updates, then dispatch resumes.
    assert sorted(set(world["state"]["maintenance"])) == sorted({(m, on) for m in "abc" for on in (True, False)})


def test_independent_modules_update_in_parallel_and_nodes_one_by_one(world):
    for name in ("b", "c"):
        world["publish"](name, "0.0.0.2")
    barrier = threading.Barrier(2, timeout=5)
    seen = []
    original = world["manager"].health

    def health(module_id, node, version):
        if node == "n1":
            barrier.wait()  # b and c are both in flight at the same time
        seen.append((module_id, node, world["manager"].gates.allowed(module_id, "n2")))
        return original(module_id, node, version)
    world["manager"].health = health
    plan = world["manager"].plan({"b": "0.0.0.2", "c": "0.0.0.2"})
    world["manager"].approve(plan["id"], "admin")
    assert world["manager"].execute(plan["id"])["status"] == "DONE"
    for module in ("b", "c"):
        order = [(node, n2_released) for m, node, n2_released in seen if m == module]
        assert order[0] == ("n1", False)  # n2 still on the previous package while n1 is checked
        assert order[-1][0] == "n2"


@pytest.mark.parametrize("failed_check", ["container", "api", "database", "dependencies"])
def test_every_check_must_pass_before_ready_and_a_failure_recovers(world, failed_check):
    world["publish"]("c", "0.0.0.2")
    world["publish"]("a", "0.0.0.2", dependencies=("c",))
    world["state"]["health"][("c", "n2")] = {**OK, failed_check: False}
    plan = world["manager"].plan({"a": "0.0.0.2", "c": "0.0.0.2"})
    world["manager"].approve(plan["id"], "admin")
    result = world["manager"].execute(plan["id"])
    assert result["status"] == "FAILED" and result["rolled_back"] == ["c"]
    assert result["rollback_set"] == ["a", "c"]  # a depends on the failed version: never started
    assert world["lifecycle"].record("c")["version"] == "0.0.0.1"
    assert world["lifecycle"].record("a")["version"] == "0.0.0.1"
    node = next(n for s in result["steps"] if s["component"] == "c" for n in s["nodes"] if n["node"] == "n2")
    assert node["status"] == "FAILED" and node["checks"][failed_check] is False
    failed = next(e for e in result["events"] if e["message"] == "module failed")
    assert failed["checks"] == node["checks"]



def test_rollback_does_not_claim_recovery_of_unhealthy_restored_version(world):
    world["publish"]("c", "0.0.0.2")
    world["state"]["health"][("c", "n1")] = {**OK, "api": False}
    world["lifecycle"].self_test = lambda manifest: manifest.version == "0.0.0.2"
    manager = world["manager"]
    plan = manager.plan({"c": "0.0.0.2"})
    manager.approve(plan["id"], "admin")
    result = manager.execute(plan["id"])
    assert result["status"] == "FAILED"
    assert result["steps"][0]["status"] == "ROLLBACK_FAILED"
    assert result["rolled_back"] == [] and result["rollback_failed"] == ["c"]
    record = world["lifecycle"].record("c")
    assert (record["version"], record["state"]) == ("0.0.0.1", "FAILED")


def test_an_offline_node_is_deferred_and_rechecked_after_reconnect(world):
    world["publish"]("b", "0.0.0.2")
    world["state"]["online"] = {"n1"}
    plan = world["manager"].plan({"b": "0.0.0.2"})
    world["manager"].approve(plan["id"], "admin")
    result = world["manager"].execute(plan["id"])
    assert result["status"] == "DEFERRED_NODES"
    assert not world["manager"].gates.allowed("b", "n2")
    world["state"]["online"] = {"n1", "n2"}
    assert world["manager"].resume_node("n2") == [{"plan": plan["id"], "module": "b", "ok": True}]
    assert world["manager"].get(plan["id"])["status"] == "DONE" and world["manager"].gates.allowed("b", "n2")


def test_a_reconnect_after_the_module_changed_marks_the_node_stale(world):
    world["publish"]("b", "0.0.0.2")
    world["state"]["online"] = {"n1"}
    plan = world["manager"].plan({"b": "0.0.0.2"})
    world["manager"].approve(plan["id"], "admin")
    world["manager"].execute(plan["id"])
    world["lifecycle"].rollback("b")  # the administrator went back meanwhile
    assert world["manager"].resume_node("n2") == []
    node = next(n for s in world["manager"].get(plan["id"])["steps"] for n in s.get("nodes", []) if n["node"] == "n2")
    assert node["status"] == "STALE"


def test_a_module_needing_a_newer_core_gets_a_joint_core_plus_module_plan(world):
    world["publish"]("c", "0.0.0.2", core_min="0.0.4.25")
    with pytest.raises(PlanError, match="newer CORE"):
        world["manager"].plan({"c": "0.0.0.2"})
    plan = world["manager"].plan({"c": "0.0.0.2"}, core_target="0.0.4.25")
    assert [s["component"] for s in plan["steps"]] == ["core", "c"]
    world["manager"].approve(plan["id"], "admin")
    waiting = world["manager"].execute(plan["id"])
    assert waiting["status"] == "WAITING_CORE" and world["state"]["core_requests"] == ["0.0.4.25"]
    assert world["lifecycle"].record("c")["version"] == "0.0.0.1"  # nothing before CORE
    # The independent Agent updated CORE (and this Manager); the plan continues.
    world["core"]["version"] = "0.0.4.25"
    world["lifecycle"].system_versions["core_runtime"] = "0.0.4.25"
    assert world["manager"].execute(plan["id"])["status"] == "DONE"
    assert world["lifecycle"].record("c")["version"] == "0.0.0.2"
    assert world["state"]["core_requests"] == ["0.0.4.25"]  # requested once


def test_a_core_target_incompatible_with_an_installed_module_is_refused(world):
    world["publish"]("c", "0.0.0.2", core_min="0.0.4.25")
    with pytest.raises(PlanError, match="Not compatible with CORE 0.0.10.0"):
        world["manager"].plan({"c": "0.0.0.2"}, core_target="0.0.10.0")


def test_rollout_gates_release_nodes_one_by_one(tmp_path):
    gates = RolloutGates(tmp_path / "gates.json")
    assert gates.allowed("b", "n1")  # no rollout in progress
    gates.open("b", "0.0.0.2")
    assert not gates.allowed("b", "n1") and not gates.allowed("b", "n2")
    gates.allow("b", "n1")
    assert gates.allowed("b", "n1") and not gates.allowed("b", "n2")
    gates.close("b")
    assert gates.allowed("b", "n2")


def test_a_different_core_than_approved_stops_the_plan_before_modules(world):
    """Audit #512: `current >= target` let modules run on a CORE the plan never approved."""
    world["publish"]("c", "0.0.0.2", core_min="0.0.4.25")
    plan = world["manager"].plan({"c": "0.0.0.2"}, core_target="0.0.4.25")
    world["manager"].approve(plan["id"], "admin")
    assert world["manager"].execute(plan["id"])["status"] == "WAITING_CORE"
    world["core"]["version"] = "0.0.4.26"  # another (newer) release got installed meanwhile
    world["lifecycle"].system_versions["core_runtime"] = "0.0.4.26"
    stopped = world["manager"].execute(plan["id"])
    core = next(s for s in stopped["steps"] if s["kind"] == "core")
    assert stopped["status"] == "FAILED" and core["status"] == "FAILED" and "0.0.4.26" in core["error"]
    assert world["lifecycle"].record("c")["version"] == "0.0.0.1"  # no module step ran


@pytest.mark.parametrize("agent_state", ["FAILED", "ROLLED_BACK"])
def test_an_update_agent_failure_ends_the_waiting_core_step(world, agent_state):
    """Audit #512: after an Agent failure the REQUESTED step stayed in WAITING_CORE forever."""
    world["publish"]("c", "0.0.0.2", core_min="0.0.4.25")
    status = {"request_id": "req-1", "state": "RUNNING"}
    manager = world["manager"]
    manager.request_core_update = lambda version: {"request_id": "req-1"}
    manager.core_request_status = lambda request_id: dict(status) if request_id == status["request_id"] else None
    plan = manager.plan({"c": "0.0.0.2"}, core_target="0.0.4.25")
    manager.approve(plan["id"], "admin")
    assert manager.execute(plan["id"])["status"] == "WAITING_CORE"
    assert manager.execute(plan["id"])["status"] == "WAITING_CORE"  # agent still running
    status.update(state=agent_state, message="Health check failed; rolling back")
    stopped = manager.execute(plan["id"])
    core = next(s for s in stopped["steps"] if s["kind"] == "core")
    assert stopped["status"] == "FAILED" and core["error"] == "Health check failed; rolling back"
    assert world["lifecycle"].record("c")["version"] == "0.0.0.1"
    events = manager.get(plan["id"])["events"]
    assert events[-1]["message"] == "core update failed; module steps not started"
    assert events[-1]["error"] == "Health check failed; rolling back"



def test_permissions_a_new_version_adds_are_shown_in_the_plan_and_granted_by_approving_it(world, tmp_path):
    """Publisher moving into its container gains publishing.publish (21.11.2026)."""
    from core.module.instances import ModuleInstanceRegistry, PlacementStore
    registry = ModuleInstanceRegistry({"core_runtime": "0.0.4.20"}, PlacementStore(tmp_path / "placement.json"))
    world["lifecycle"].registry = registry
    world["publish"]("c", "0.0.0.2", permissions=["c.publish"])
    plan = world["manager"].plan({"c": "0.0.0.2"})
    step = next(s for s in plan["steps"] if s["component"] == "c")
    assert step["new_permissions"] == ["c.publish"]
    assert registry.placement.approvals.get("c") is None  # nothing granted before approval
    world["manager"].approve(plan["id"], "admin")
    assert registry.placement.approvals["c"] == ["c.publish"]
    events = [event["message"] for event in world["manager"].get(plan["id"])["events"]]
    assert "permissions approved with the plan" in events


def test_a_container_module_placed_on_no_node_is_refused_before_anything_runs(world):
    """Stand 21.11.2026: Publisher 0.0.3.92 had no node to run on, the plan was approved and
    failed its self-test. Without a node the plan is refused with the reason instead."""
    world["manager"].placement = lambda module_id: []
    world["publish"]("c", "0.0.0.2")
    with pytest.raises(PlanError, match="not placed on any node"):
        world["manager"].plan({"c": "0.0.0.2"})
    assert world["lifecycle"].record("c")["version"] == "0.0.0.1"


def test_the_bundled_publisher_role_moves_into_its_container_of_the_same_version_through_a_plan(tmp_path):
    """Audit #511 (22.11.2026): the role and the released package share one version; the plan
    finished DONE while the record stayed the role. The package must be applied before DONE."""
    import json
    from cryptography.hazmat.primitives import serialization
    from core import components as c
    from core.module.instances import ModuleInstanceRegistry, PlacementStore
    signing = Ed25519PrivateKey.generate()
    private = signing.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
    trust = TrustStore({"vertep": Publisher("vertep", {"vertep-modules-1": pem(signing)},
                                            ["github.com/fylypovych/vertep"])})
    registry = ModuleInstanceRegistry({"core_runtime": "0.0.6.9"}, PlacementStore(tmp_path / "placement.json"))
    lifecycle = ModuleLifecycle(tmp_path / "lc", lambda p: verify_package(p, trust), drain_timeout=0.1,
                                registry=registry, system_versions={"core_runtime": "0.0.6.9"})
    lifecycle.install_bundled("publisher")
    version = lifecycle.record("publisher")["version"]
    unsigned = c.build_package("publisher", image="ghcr.io/fylypovych/vertep-module-publisher@sha256:" + "d" * 64)
    assert unsigned["manifest"]["version"] == version  # the actual release: one version for both
    released = json.loads(json.dumps(c.sign_package(unsigned, private, "vertep-modules-1")))
    manager = UpdateManager(tmp_path / "lc", lifecycle, placement=lambda module_id: ["n1"],
                            package_for=lambda m, v: released, core_version=lambda: "0.0.6.9",
                            request_core_update=lambda v: None, health=lambda m, n, v: OK,
                            node_online=lambda n: True, maintenance=lambda m, on: None,
                            wait_seconds=0.5, poll=0.01)
    plan = manager.plan({"publisher": version})
    assert plan["steps"][0]["moves_into_container"] is True
    manager.approve(plan["id"], "admin")
    assert manager.execute(plan["id"])["status"] == "DONE"
    manifest = lifecycle._manifest(lifecycle.record("publisher"))
    assert manifest.kind == "application" and manifest.version == version


def test_snapshot_failure_restores_activation_and_releases_write_fence(world, monkeypatch):
    lifecycle = world["lifecycle"]
    manager = world["manager"]
    world["publish"]("c", "0.0.0.2")
    fences = set()
    monkeypatch.setattr(lifecycle, "_lock_writes", fences.add)
    monkeypatch.setattr(lifecycle, "_unlock_writes", fences.discard)

    def fail_snapshot(name, operation):
        assert lifecycle.record(name)["state"] == "INACTIVE"
        assert name in fences
        raise OSError("snapshot unavailable")

    monkeypatch.setattr(lifecycle, "_snapshot", fail_snapshot)
    plan = manager.plan({"c": "0.0.0.2"})
    manager.approve(plan["id"], "admin")
    assert manager.execute(plan["id"])["status"] == "FAILED"
    assert lifecycle.record("c")["version"] == "0.0.0.1"
    assert lifecycle.record("c")["state"] == "ACTIVE"
    assert not fences
    assert not lifecycle._journal_path("c").exists()


@pytest.mark.parametrize("initial_state", ["ACTIVE", "INACTIVE"])
def test_restart_during_update_preparation_restores_previous_activation(world, monkeypatch, initial_state):
    lifecycle = world["lifecycle"]
    if initial_state == "INACTIVE":
        lifecycle.deactivate("c")

    class SimulatedProcessExit(BaseException):
        pass

    def stop_after_drain(name):
        assert lifecycle.record(name)["state"] == "INACTIVE"
        raise SimulatedProcessExit()

    monkeypatch.setattr(lifecycle, "_lock_writes", stop_after_drain)
    with pytest.raises(SimulatedProcessExit):
        lifecycle.update(world["publish"]("c", "0.0.0.2"), confirmed=True)
    restarted = ModuleLifecycle(lifecycle.root, lifecycle.verify)
    assert restarted.recover() == [{"module_id": "c", "op": "update", "outcome": "preparation_aborted"}]
    assert restarted.record("c")["state"] == initial_state
    assert restarted.record("c")["version"] == "0.0.0.1"
    assert restarted.recover() == []


def test_successful_plan_keeps_a_manually_inactive_module_inactive(world):
    lifecycle = world["lifecycle"]
    manager = world["manager"]
    lifecycle.deactivate("c")
    world["publish"]("c", "0.0.0.2")
    plan = manager.plan({"c": "0.0.0.2"})
    manager.approve(plan["id"], "admin")
    assert manager.execute(plan["id"])["status"] == "DONE"
    assert lifecycle.record("c")["state"] == "INACTIVE"
    assert lifecycle.record("c")["version"] == "0.0.0.2"


def test_update_plan_list_orders_by_creation_time_not_uuid(world, monkeypatch):
    from core.api import nodes

    manager = world["manager"]
    for plan_id, created, status in (
        ("a0f2a228", 200, "FAILED"),
        ("b0000000", 200, "DONE"),
        ("f8615af5", 100, "DONE"),
    ):
        manager._save({"id": plan_id, "created_at": created, "status": status})
    monkeypatch.setattr(nodes, "_update_manager", lambda: manager)
    monkeypatch.setattr(nodes, "_require_admin", lambda request: None)
    plans = nodes.module_update_plans(object())["plans"]
    assert [plan["id"] for plan in plans] == ["f8615af5", "a0f2a228", "b0000000"]


def test_a_forgotten_plan_is_hidden_and_never_downgrades_the_module(world, monkeypatch):
    """19.12.2026: plans left from 16.12 offered Publisher 0.0.3.99 over the installed 0.0.4.1."""
    from fastapi import HTTPException
    from types import SimpleNamespace
    from core.api import nodes
    manager = world["manager"]
    for version in ("0.0.0.2", "0.0.0.3"):
        world["publish"]("c", version)
    pending, approved = manager.plan({"c": "0.0.0.2"}), manager.plan({"c": "0.0.0.2"})
    manager.approve(approved["id"], "admin")
    monkeypatch.setattr(nodes, "_update_manager", lambda: manager)
    monkeypatch.setattr(nodes, "_require_admin", lambda request: "admin")

    def shown():
        return {plan["id"] for plan in nodes.module_update_plans(SimpleNamespace())["plans"]}
    assert shown() == {pending["id"], approved["id"]}
    newest = manager.plan({"c": "0.0.0.3"})
    manager.approve(newest["id"], "admin")
    assert manager.execute(newest["id"])["status"] == "DONE"
    assert shown() == {newest["id"]}
    for plan, action in ((pending, "approve"), (approved, "execute")):
        with pytest.raises(HTTPException) as refused:
            nodes.module_update_action(plan["id"], action, SimpleNamespace())
        assert refused.value.status_code == 409
    with pytest.raises(PlanError, match="plan the update again"):
        manager.execute(approved["id"])
    assert world["lifecycle"].record("c")["version"] == "0.0.0.3"
