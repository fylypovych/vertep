"""An installation of 0.0.6.19 must be able to update itself.

Its own updater runs the update: it pulls and starts by name every service of the plan saved at
installation. 0.0.6.20-0.0.6.29 dropped two of them, so every such update stopped with
"no such service: dispatcher". The services below are that plan (a stand, all modules).
"""
import importlib.util
import json
from pathlib import Path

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
