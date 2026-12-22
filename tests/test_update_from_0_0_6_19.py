"""An installation of 0.0.6.19 must be able to update itself.

Its own updater runs the update: it pulls and starts by name every service of the plan saved at
installation. 0.0.6.20-0.0.6.29 dropped two of them, so every such update stopped with
"no such service: dispatcher". The services below are that plan (a stand, all modules).
"""
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]
SAVED_PLAN = ["backup-service", "certificate-manager", "comfyui", "core", "dispatcher", "grafana", "license-manager",
              "log-collector", "log-store", "migrate", "monitoring", "node-exporter", "ollama", "postgres", "proxy",
              "publisher-worker", "redis", "samba", "scheduler", "tts", "update-agent", "web-ui", "worker"]


def _script(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_") + "_0619", ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_release_still_defines_every_service_the_old_updater_names():
    services = yaml.safe_load((ROOT / "deploy/docker-compose.yml").read_text(encoding="utf-8"))["services"]
    assert set(SAVED_PLAN) <= set(services)


def test_after_the_update_nothing_waits_for_the_retired_services(tmp_path):
    """The saved plan keeps them for a rollback; the watchdog and the boot recovery must not."""
    (tmp_path / "config").mkdir()
    plan = {"schema": 2, "services": SAVED_PLAN}
    (tmp_path / "config/deployment-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    expected = set(SAVED_PLAN) - {"dispatcher", "scheduler", "migrate"}
    (tmp_path / ".env").write_text("GPU_VENDOR=nvidia\n", encoding="utf-8")
    assert set(_script("watchdog")._services(tmp_path, plan)) == expected
    assert set(_script("startup-recovery").selected_services(tmp_path)) == expected


def test_release_cannot_publish_or_tag_before_both_upgrade_baselines():
    jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))["jobs"]
    gate = jobs["upgrade-qualification"]
    assert gate["strategy"]["matrix"]["baseline"] == ["0.0.6.19", "latest"]
    assert gate["permissions"]["contents"] == "read"
    assert "upgrade-qualification" in jobs["publish-release"]["needs"]
    assert any(step.get("name") == "Tag the prepared commit" for step in jobs["publish-release"]["steps"])
    assert "RUNTIME_SIGNING_PRIVATE_KEY" not in repr(gate)


def test_upgrade_health_requires_every_active_service_and_ignores_only_expected_retired():
    qualifier = _script("qualify_ubuntu_bootstrap")
    rows = [
        {"service": "core", "state": "running", "health": "healthy"},
        {"service": "migrate", "state": "exited", "health": ""},
        {"service": "dispatcher", "state": "exited", "health": ""},
        {"service": "scheduler", "state": "exited", "health": ""},
    ]
    assert qualifier.containers_ready(rows, expected={"core", "migrate"})
    assert not qualifier.containers_ready(rows, expected={"core", "postgres", "migrate"})
    assert not qualifier.containers_ready(rows, expected={"core", "migrate", "dispatcher", "scheduler"})


def test_negative_compose_probe_never_mutates_signed_candidate(tmp_path, monkeypatch):
    from subprocess import CompletedProcess

    qualifier = _script("qualify_ubuntu_bootstrap")
    installation = tmp_path / "install"
    installation.mkdir()
    (installation / ".env").write_text("VERTEP_VERSION=0.0.6.19\n", encoding="utf-8")
    bundle = tmp_path / "candidate"
    bundle.mkdir()
    (bundle / "VERSION").write_text("0.0.6.30\n", encoding="utf-8")
    compose = bundle / "docker-compose.yml"
    original = "services: {core: {}, dispatcher: {}, scheduler: {}}\n"
    compose.write_text(original, encoding="utf-8")
    seen = []

    def stub(*command, check=True):
        if command[0] == "python3":
            return CompletedProcess(command, 0)
        config = Path(command[command.index("-f") + 1])
        service = command[-1]
        exists = service in yaml.safe_load(config.read_text(encoding="utf-8"))["services"]
        seen.append((config == compose, service, check))
        return CompletedProcess(command, 0 if exists else 1, stderr="" if exists else f"no such service: {service}")

    monkeypatch.setattr(qualifier, "INSTALL_ROOT", installation)
    monkeypatch.setattr(qualifier, "run", stub)
    qualifier.legacy_compose_regression(bundle, {"core", "dispatcher", "scheduler"}, tmp_path)
    assert compose.read_text(encoding="utf-8") == original
    assert (bundle / ".env").read_text(encoding="utf-8") == "VERTEP_VERSION=0.0.6.19\n"
    assert seen == [
        (True, "dispatcher", True), (True, "scheduler", True),
        (False, "dispatcher", False), (False, "scheduler", False),
    ]


def test_b1_reads_installed_runtime_planner_without_importing_checkout_core(tmp_path, monkeypatch):
    qualifier = _script("qualify_ubuntu_bootstrap")
    config = tmp_path / "config"
    config.mkdir()
    (config / "deployment-services.json").write_text('{"core": ["dispatcher", "scheduler"]}', encoding="utf-8")
    (config / "deployment-plan.json").write_text('{"setup_pending": true}', encoding="utf-8")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "deployment-plan.py").write_text(
        "def create_modular_plan(inventory, kind, version, modules):\n"
        "    assert kind == 'core' and not modules\n"
        "    return {'version': version, 'services': inventory['core']}\n", encoding="utf-8")
    monkeypatch.setattr(qualifier, "INSTALL_ROOT", tmp_path)
    assert qualifier.prepare_upgrade_plan("0.0.6.19") == {"dispatcher", "scheduler"}
    assert json.loads((config / "deployment-plan.json").read_text())["version"] == "0.0.6.19"
    # CORE refuses to enroll a recreated Worker until the Wizard is complete.
    assert json.loads((config / "installation.json").read_text())["completed_at"]


def test_upgrade_health_timeout_names_the_unhealthy_service(monkeypatch):
    qualifier = _script("qualify_ubuntu_bootstrap")
    monkeypatch.setattr(qualifier, "containers", lambda: [
        {"service": "worker", "state": "restarting", "health": "starting"}])

    def timed_out(predicate, _timeout, what):
        assert not predicate()
        raise RuntimeError(f"timed out waiting for {what}: False")

    monkeypatch.setattr(qualifier, "wait", timed_out)
    with pytest.raises(RuntimeError, match="worker.*restarting"):
        qualifier.check_upgrade_health({"core", "worker"})


def test_rollback_never_restores_into_read_only_host_health_mount():
    script = (Path(__file__).resolve().parents[1] / "scripts" / "vertep").read_text(encoding="utf-8")
    assert "tar -czf - --exclude=data/config/host-health /data/config" in script
    assert 'tar -xzf - -C / --exclude=data/config/host-health' in script
    assert '--exclude=data/config/deployment-services.json < "$backup/core-config.tar.gz"' in script
