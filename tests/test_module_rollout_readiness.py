"""Application rollout must outlive the host request/heartbeat round trip."""
from types import SimpleNamespace

import pytest

from core.module import service


class FakeClock:
    def __init__(self):
        self.now = 0

    def monotonic(self):
        return self.now

    def sleep(self, duration):
        self.now += duration


def manifest(version, kind="application"):
    return SimpleNamespace(module_id="brands", kind=kind, version=version,
                           health={"timeout_seconds": 15})


def observation(version, ready, reasons=(), *, kind="application", endpoint="http://module:8080"):
    return SimpleNamespace(node_id="vertep", manifest=manifest(version, kind), endpoint=endpoint,
                           reported_ready=ready, reasons=reasons,
                           health_error=None if ready else "host still starting")


@pytest.fixture
def clock(monkeypatch):
    stamp = FakeClock()
    monkeypatch.setattr(service, "time", stamp)
    return stamp


@pytest.mark.parametrize("target,old", [("0.0.4.19", "0.0.4.18"), ("0.0.4.18", "0.0.4.19")])
def test_waits_for_exact_version_through_cold_pull_and_following_heartbeat(clock, target, old):
    def instances(_module_id):
        if clock.now < 15:
            return [observation(old, True)]
        if clock.now < 330:
            return [observation(target, False, ["self_test_not_passed"])]
        return [observation(target, True, ["lifecycle_inactive"])]

    check = service.ModuleReadiness(SimpleNamespace(instances=instances))
    assert check(manifest(target))
    assert clock.now == 330
    assert check.reason == ""


@pytest.mark.parametrize("new_ready,reasons", [
    (False, ["self_test_not_passed"]),
    (True, ["permission_approval_required"]),
    (True, ["dependencies_missing"]),
])
def test_bounded_wait_never_turns_readiness_or_policy_failure_into_success(clock, new_ready, reasons):
    def instances(_module_id):
        return [observation("0.0.4.18", True), observation("0.0.4.19", new_ready, reasons)]

    check = service.ModuleReadiness(SimpleNamespace(instances=instances))
    assert not check(manifest("0.0.4.19"))
    assert clock.now == service.APPLICATION_ROLLOUT_WAIT_SECONDS
    assert str(reasons[0]) in check.reason
    assert "waited 360s for version 0.0.4.19" in check.reason


@pytest.mark.parametrize("kind,rollout", [("capability", True), ("application", False)])
def test_other_checks_and_synchronous_startup_keep_manifest_timeout(clock, kind, rollout):
    check = service.ModuleReadiness(SimpleNamespace(instances=lambda _: []), lambda: rollout)
    assert not check(manifest("0.0.4.19", kind))
    assert clock.now == 15
    assert "no online node" in check.reason



def test_same_version_execution_role_cannot_attest_application_rollout(clock):
    def instances(_):
        if clock.now < 15:
            return [observation("0.0.3.99", True, kind="execution", endpoint=None)]
        if clock.now < 30:
            return [observation("0.0.3.99", True, endpoint=None)]
        return [observation("0.0.3.99", True)]

    check = service.ModuleReadiness(SimpleNamespace(instances=instances))
    assert check(manifest("0.0.3.99"))
    assert clock.now == 30


def test_real_lifecycle_restores_previous_version_after_delayed_worker_report(clock, tmp_path):
    """The previous signed package is not marked FAILED merely for a slow heartbeat."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from core.module.lifecycle import LifecycleError, ModuleLifecycle
    from core.module.packages import verify_package
    from core.module.trust import Publisher, TrustStore
    from tests.test_module_lifecycle import package, pem

    key = Ed25519PrivateKey.generate()
    trust = TrustStore({"acme": Publisher("acme", {"acme-k1": pem(key)}, ["github.com/acme/notes"])})
    old, new = "0.0.4.18", "0.0.4.19"
    phases = []

    def instances(module_id):
        current = lifecycle.record(module_id)["version"]
        if not phases or phases[-1][0] != current:
            phases.append((current, clock.now))
        ready = current == old and (len(phases) == 1 or clock.now - phases[-1][1] >= 45)
        return [observation(current, ready, [] if ready else ["self_test_not_passed"])]

    lifecycle = ModuleLifecycle(tmp_path, lambda bundle: verify_package(bundle, trust),
                                self_test=service.ModuleReadiness(SimpleNamespace(instances=instances)))
    def build(version):
        return package(key, name="brands", version=version, migrations={}, health={"timeout_seconds": 15})
    lifecycle.install(build(old))
    lifecycle.activate("brands")
    with pytest.raises(LifecycleError, match="Updated module self-test failed"):
        lifecycle.update(build(new), confirmed=True)
    assert phases == [(old, 0), (new, 0), (old, service.APPLICATION_ROLLOUT_WAIT_SECONDS)]
    assert clock.now == service.APPLICATION_ROLLOUT_WAIT_SECONDS + 45
    assert (lifecycle.record("brands")["version"], lifecycle.record("brands")["state"]) == (old, "ACTIVE")
