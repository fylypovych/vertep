import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("override", [False, True])
def test_host_watchdog_reads_status_without_core_package(tmp_path, override):
    script = tmp_path / "scripts" / "watchdog.py"
    script.parent.mkdir()
    script.write_bytes((Path(__file__).parents[1] / "scripts/watchdog.py").read_bytes())
    state = tmp_path / ("custom-update" if override else "config/update")
    state.mkdir(parents=True)
    status = state / "status.json"
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("UPDATE_STATE_DIR", None)
    env["VERTEP_ROOT"] = str(tmp_path)
    if override:
        env["UPDATE_STATE_DIR"] = str(state)
    code = ("import runpy; "
            "assert runpy.run_path('scripts/watchdog.py')['check_update_agent']() "
            "== {'update_agent': %s}")
    for value, expected in [("SUCCEEDED", True), ("FAILED", False)]:
        status.write_text(json.dumps({"state": value}))
        result = subprocess.run([sys.executable, "-I", "-c", code % expected],
                                cwd=tmp_path, env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


def test_system_component_comes_from_the_deployment_plan_without_node_conf(tmp_path, monkeypatch):
    """#442 D3: as "unknown" the CORE host polled localhost:8080 and restarted its Worker."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("watchdog_442", Path(__file__).parents[1] / "scripts" / "watchdog.py")
    watchdog = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(watchdog)
    monkeypatch.setenv("NODE_ROLE_FILE", str(tmp_path / "missing-node.conf"))
    monkeypatch.setenv("VERTEP_ROOT", str(tmp_path))
    assert watchdog.check_node_kind() == "unknown"
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "deployment-plan.json").write_text(json.dumps({"schema": 2, "system_components": ["core", "worker"], "services": ["core"]}))
    assert watchdog.check_node_kind() == "core"
    (tmp_path / "node.conf").write_text("ROLE=text\n")
    monkeypatch.setenv("NODE_ROLE_FILE", str(tmp_path / "node.conf"))
    assert watchdog.check_node_kind() == "core"  # node.conf cannot override the deployment


def test_modular_plan_takes_precedence_over_a_legacy_watchdog_profile(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("watchdog_modular", Path(__file__).parents[1] / "scripts/watchdog.py")
    watchdog = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(watchdog)
    config = tmp_path / "config"
    config.mkdir()
    (config / "deployment-plan.json").write_text(json.dumps({
        "schema": 2, "system_components": ["worker"], "services": ["worker"], "selected_modules": [],
    }))
    old_profile = tmp_path / "node.conf"
    old_profile.write_text("ROLE=stale-profile\n")
    monkeypatch.setenv("NODE_ROLE_FILE", str(old_profile))
    monkeypatch.setenv("VERTEP_ROOT", str(tmp_path))
    assert watchdog.check_node_kind() == "worker"


def test_an_unreadable_gpu_is_reported_and_never_restarts_the_services(tmp_path, monkeypatch):
    """19.12.2026: PrivateDevices hid the GPU, so the stand restarted every service each 5 minutes."""
    import importlib.util
    root = Path(__file__).parents[1]
    spec = importlib.util.spec_from_file_location("watchdog_gpu", root / "scripts/watchdog.py")
    watchdog = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(watchdog)
    (tmp_path / "config").mkdir()
    (tmp_path / ".env").write_text("GPU_VENDOR=nvidia\n")
    (tmp_path / "config/deployment-plan.json").write_text(json.dumps(
        {"schema": 2, "system_components": ["core"], "services": ["core", "comfyui"]}))
    monkeypatch.setenv("VERTEP_ROOT", str(tmp_path))
    running = {"core": True, "comfyui": True}
    restarts = []
    monkeypatch.setattr(watchdog, "check_containers", lambda *_: dict(running))
    monkeypatch.setattr(watchdog, "check_gpu", lambda: {"nvidia_smi": False})
    monkeypatch.setattr(watchdog, "restart_containers", lambda root, services: restarts.append(services) or "")
    watchdog.main()
    state = json.loads((tmp_path / "config/watchdog-state.json").read_text())
    assert restarts == [] and state["restarted"] is False and state["checks"]["nvidia_smi"] is False
    running["core"] = False
    watchdog.main()
    assert len(restarts) == 1, "a stopped container is still healed"

    # 28.12.2026: an Ubuntu upgrade re-executed systemd and the containers lost /dev/dxg.
    running["core"] = True
    monkeypatch.setattr(watchdog, "check_gpu", lambda: {"nvidia_smi": True})
    codes = {"comfyui": 42}
    monkeypatch.setattr(watchdog.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(
        command, codes[command[command.index("-T") + 1]]))
    watchdog.main()
    assert restarts[1:] == [["comfyui"]], "only the services without the GPU are restarted"
    codes["comfyui"] = 1  # any other failure of the probe is not proof
    watchdog.main()
    assert len(restarts) == 2
    unit = (root / "installer/vertep-watchdog.service").read_text()
    assert "\nPrivateDevices=" not in unit, "the GPU check needs the host devices"
