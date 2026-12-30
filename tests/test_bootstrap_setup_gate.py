"""Exercise bootstrap's actual shell gate with a failed optional GPU container."""
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which('bash'), 'requires POSIX bash')
class BootstrapSetupGateTests(unittest.TestCase):
    def run_gate(self, configured=False, modern=True, core_failed=False):
        source = (ROOT / 'bootstrap.sh').read_text(encoding='utf-8')
        select = re.search(r'^select_bootstrap_health_contract\(\)\{\n.*?^\}', source, re.M | re.S).group()
        required = re.search(r'^required_services_healthy\(\)\{\n.*?^\}', source, re.M | re.S).group()
        with tempfile.TemporaryDirectory(prefix='vertep-bootstrap-control-') as directory:
            root = Path(directory)
            (root / 'docker-compose.yml').write_text('/api/health/control' if modern else '/api/health/ready')
            # Docker is a controlled process boundary: the selected GPU service
            # is restarting. Only a first-run control gate may ignore it.
            script = '''set -eu
INSTALL_ROOT=$1
installation_complete=$2
core_failed=$3
runtime_health_path=/api/health/ready
selected_services=(proxy core migrate comfyui)
BOOTSTRAP_SERVICES=(proxy core migrate)
compose=(fake_compose)
fake_compose(){ printf '%s\\n' "${@: -1}"; }
docker(){
  local name=${@: -1}
  if [[ $name == comfyui ]]; then printf 'restarting unhealthy\\n'
  elif [[ $name == core && $core_failed == true ]]; then printf 'running unhealthy\\n'
  else printf 'running healthy\\n'; fi
}
''' + select + '\n' + required + '''
select_bootstrap_health_contract
printf 'probe=%s\\n' "$bootstrap_health_path"
required_services_healthy
'''
            return subprocess.run(['bash', '-c', script, 'setup-gate', str(root),
                                   str(configured).lower(), str(core_failed).lower()],
                                  text=True, capture_output=True, timeout=10)

    def test_bootstrap_leaves_smb_to_the_compose_service(self):
        source = (ROOT / 'bootstrap.sh').read_text(encoding='utf-8')
        compose = (ROOT / 'deploy/docker-compose.yml').read_text(encoding='utf-8')
        samba = re.search(r'^  samba:\n.*?(?=^  \w[\w-]*:|\Z)', compose, re.M | re.S)
        self.assertIsNotNone(samba)
        self.assertIn('"445:445"', samba.group())
        self.assertNotIn('/etc/samba/smb.conf', source)
        self.assertNotRegex(source, r'(?m)^\s*systemctl [^\n]*(?:smbd|nmbd)')

    def test_initial_wizard_accepts_restarting_optional_gpu(self):
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('probe=/api/health/control', result.stdout)

    def test_initial_wizard_still_rejects_failed_core(self):
        result = self.run_gate(core_failed=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('service core', result.stderr)

    def test_configured_installation_keeps_full_gpu_gate(self):
        result = self.run_gate(configured=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('probe=/api/health/ready', result.stdout)
        self.assertIn('service comfyui', result.stderr)

    def test_legacy_runtime_cannot_silently_skip_full_readiness(self):
        result = self.run_gate(modern=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('probe=/api/health/ready', result.stdout)


if __name__ == '__main__':
    unittest.main()


# Run the production commands against real local HTTP and the same CORE middleware/routes.
# The port/scheme and systemd expansions are the only command substitutions.
def update_check_commands(endpoint, key):
    import shlex

    entries = [line.split("=", 1) for line in
               (ROOT / "installer/vertep-update-check.service").read_text().splitlines()
               if "=" in line and not line.startswith("#")]
    settings = dict(entries)
    assert settings["Type"] == "oneshot"
    assert settings["PartOf"] == "vertep-update.timer"
    assert settings["TimeoutStartSec"] == "30s"
    assert settings["Restart"] == "on-failure"
    assert settings["RestartSec"] == "30s"
    assert settings["StartLimitIntervalSec"] == "0"
    assert settings["EnvironmentFile"] == "-@VERTEP_ROOT@/.env"
    commands = []
    for name, value in entries:
        if name in {"ExecStartPre", "ExecStart"}:
            # systemd substitutes a single variable; $$ is a literal $ for bash,
            # %% is a literal % for curl. Expand before running the actual argv.
            expanded = value.replace("$$", "\x01").replace("%%", "%")
            expanded = expanded.replace("${INTERNAL_API_KEY}", key).replace("\x01", "$")
            args = shlex.split(expanded.replace("https://127.0.0.1:8443", endpoint))
            commands.append(args)
    assert len(commands) == 3
    return commands


def run_update_check(commands, key):
    import os

    env = dict(os.environ, INTERNAL_API_KEY=key, NO_PROXY="127.0.0.1")
    # systemd runs the preflight commands in order and skips POST on a failure.
    for command in commands:
        result = subprocess.run(command, env=env, text=True, capture_output=True, timeout=12)
        if result.returncode:
            return result
    return result


import pytest


@pytest.fixture
def update_check_core(monkeypatch, tmp_path):
    import socket
    import threading
    import time

    import uvicorn
    from fastapi import FastAPI, Request
    from core import health_checks
    from core.api.auth import AdminAuthMiddleware
    from core.api.observability import health_control
    from core.api.system import web_update_check, web_update_status

    if not Path("/usr/bin/curl").exists() or not Path("/bin/bash").exists():
        pytest.skip("requires the Linux service's curl and bash")

    config = tmp_path / "config"
    config.mkdir()
    state = tmp_path / "update"
    monkeypatch.setenv("CONFIG_ROOT", str(config))
    monkeypatch.setenv("UPDATE_STATE_DIR", str(state))
    monkeypatch.setenv("SYSTEM_STATE_BACKEND", "file")
    monkeypatch.setenv("WEB_UPDATE_ENABLED", "true")
    monkeypatch.setenv("INTERNAL_API_KEY", "local-fixture-only")
    monkeypatch.setenv("NODE_ROLE", "core")
    monkeypatch.setattr(health_checks, "check_docker", lambda: (True, "ok"))
    monkeypatch.setattr(health_checks, "check_postgres", lambda: (True, "ok"))
    monkeypatch.setattr(health_checks, "check_redis", lambda: (True, "ok"))
    app = FastAPI()
    app.add_middleware(AdminAuthMiddleware)
    app.add_api_route("/api/health/control", health_control)
    app.add_api_route("/api/system/update", web_update_status)
    app.add_api_route("/api/system/update/check", web_update_check, methods=["POST"])
    calls = []

    @app.middleware("http")
    async def record(request: Request, call_next):
        response = await call_next(request)
        calls.append((request.method, request.url.path, response.status_code))
        return response

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    endpoint = f"http://127.0.0.1:{sock.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        until = time.monotonic() + 10
        while not server.started and thread.is_alive() and time.monotonic() < until:
            time.sleep(0.01)
        assert server.started
        yield endpoint, config, state, calls
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


def test_update_check_retries_until_wizard_finishes(update_check_core):
    from core.atomic_write import atomic_write_json

    endpoint, config, state, calls = update_check_core
    key = "local-fixture-only"
    commands = update_check_commands(endpoint, key)
    # Retry cycles correspond to Restart=on-failure; an arbitrary number can
    # occur while setup is unfinished, with no request written to the queue.
    for _ in range(6):
        result = run_update_check(commands, key)
        assert result.returncode != 0
        assert "503" in result.stderr
        assert not list(state.glob("requests/*.json"))
    assert calls == [("GET", "/api/health/control", 200), ("GET", "/api/system/update", 503)] * 6
    atomic_write_json(config / "installation.json", {"completed_at": "now"})
    result = run_update_check(commands, key)
    assert result.returncode == 0, result.stderr
    assert "request accepted (HTTP 200)" in result.stdout
    assert calls[-3:] == [("GET", "/api/health/control", 200),
                          ("GET", "/api/system/update", 200),
                          ("POST", "/api/system/update/check", 200)]
    import json
    requests = list(state.glob("requests/*.json"))
    assert len(requests) == 1
    assert json.loads(requests[0].read_text())["action"] == "check"
    assert json.loads((state / "status.json").read_text())["state"] == "PENDING"


@pytest.mark.parametrize("plan,runs", [
    (None, True),
    ({"schema": 2, "setup_pending": True, "system_components": ["core"]}, True),
    ({"schema": 2, "system_components": ["core", "worker"]}, True),
    ({"schema": 2, "system_components": ["worker"]}, False),
])
def test_update_check_is_skipped_on_a_node_without_core(tmp_path, plan, runs):
    """Restart=on-failure must not retry forever where no CORE can ever answer."""
    import shlex

    if plan is not None:
        (tmp_path / "config").mkdir()
        (tmp_path / "config/deployment-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    unit = (ROOT / "installer/vertep-update-check.service").read_text(encoding="utf-8")
    command = next(line.removeprefix("ExecCondition=") for line in unit.splitlines()
                   if line.startswith("ExecCondition="))
    result = subprocess.run(shlex.split(command.replace("@VERTEP_ROOT@", str(tmp_path))),
                            capture_output=True, text=True, timeout=10)
    # systemd: 0 runs the unit, 1-254 skips it without a failure or a restart.
    assert result.returncode == (0 if runs else 1), result.stderr


def test_update_check_post_503_is_failure_and_retried(update_check_core, monkeypatch):
    from core import update_manager
    from core.api import system
    from core.atomic_write import atomic_write_json

    endpoint, config, state, calls = update_check_core
    key = "local-fixture-only"
    commands = update_check_commands(endpoint, key)
    atomic_write_json(config / "installation.json", {"completed_at": "now"})

    def unavailable(*args):
        raise OSError("fixture: unavailable update state")

    monkeypatch.setattr(system, "request_update", unavailable)
    result = run_update_check(commands, key)
    assert result.returncode != 0
    assert "Update check not accepted (HTTP 503)" in result.stderr
    assert not list(state.glob("requests/*.json"))
    assert calls[-1] == ("POST", "/api/system/update/check", 503)
    monkeypatch.setattr(system, "request_update", update_manager.request_update)
    result = run_update_check(commands, key)
    assert result.returncode == 0, result.stderr
    assert len(list(state.glob("requests/*.json"))) == 1


def test_update_check_does_not_bypass_setup_or_key(update_check_core):
    from core.atomic_write import atomic_write_json

    endpoint, config, state, calls = update_check_core
    key = "local-fixture-only"
    commands = update_check_commands(endpoint, key)
    # A direct POST (e.g. configuration changed between preflight and POST)
    # still cannot pass setup or turn HTTP 503 into process success.
    result = run_update_check(commands[-1:], key)
    assert result.returncode != 0
    assert "Update check not accepted (HTTP 503)" in result.stderr
    assert not list(state.glob("requests/*.json"))
    atomic_write_json(config / "installation.json", {"completed_at": "now"})
    wrong = update_check_commands(endpoint, "wrong")
    result = run_update_check(wrong, "wrong")
    assert result.returncode != 0
    assert calls[-1] == ("GET", "/api/system/update", 401)
    result = run_update_check(wrong[-1:], "wrong")
    assert result.returncode != 0
    assert "Update check not accepted (HTTP 401)" in result.stderr
    assert not list(state.glob("requests/*.json"))


def test_update_check_real_systemd_timer_after_delayed_setup(update_check_core, tmp_path):
    """Opt-in: use only an isolated transient user-manager timer in a real systemd environment."""
    import os
    import time
    import uuid
    from core.atomic_write import atomic_write_json

    if os.getenv("VERTEP_TEST_SYSTEMD") != "1":
        pytest.skip("set VERTEP_TEST_SYSTEMD=1 on a Linux systemd test host")
    endpoint, config, state, calls = update_check_core
    name = "vertep-684-test-" + uuid.uuid4().hex[:12]
    unit = name + ".service"
    timer = name + ".timer"
    env_file = tmp_path / "test.env"
    env_file.write_text("INTERNAL_API_KEY=local-fixture-only\nNO_PROXY=127.0.0.1\n")
    # Run the actual rendered unit. Only the local API address, retry delay and
    # environment-file location change; the random-name timer starts it once.
    service = (ROOT / "installer/vertep-update-check.service").read_text()
    service = (service.replace("https://127.0.0.1:8443", endpoint)
                      .replace("PartOf=vertep-update.timer", f"PartOf={timer}")
                      .replace("@VERTEP_ROOT@/.env", str(env_file))
                      .replace("RestartSec=30s", "RestartSec=1s"))
    (tmp_path / unit).write_text(service)
    (tmp_path / timer).write_text(f"[Timer]\nUnit={unit}\nOnActiveSec=1s\nAccuracySec=1ms\n")
    def ctl(*args, check=True):
        return subprocess.run(["systemctl", "--user", *args], text=True, capture_output=True,
                              timeout=15, check=check)

    def wait_for(predicate):
        deadline = time.monotonic() + 30
        while not predicate() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert predicate(), (calls, ctl("show", unit, check=False).stdout)

    try:
        ctl("link", str(tmp_path / unit), str(tmp_path / timer))
        ctl("start", timer)
        wait_for(lambda: calls.count(("GET", "/api/system/update", 503)) >= 3)
        assert not list(state.glob("requests/*.json"))
        before = ctl("show", unit, "-p", "NRestarts", "-p", "Result").stdout
        assert "Result=exit-code" in before or "Result=success" in before  # timing may observe active attempt
        assert int(next(line.split("=")[1] for line in before.splitlines() if line.startswith("NRestarts="))) >= 2
        atomic_write_json(config / "installation.json", {"completed_at": "now"})
        wait_for(lambda: ("POST", "/api/system/update/check", 200) in calls)
        wait_for(lambda: "ActiveState=inactive" in ctl("show", unit, "-p", "ActiveState").stdout)
        assert "Result=success" in ctl("show", unit, "-p", "Result").stdout
        assert len(list(state.glob("requests/*.json"))) == 1
        assert calls.count(("POST", "/api/system/update/check", 200)) == 1
        print("Real systemd:", before.strip().replace("\n", " "), "=>", ctl("show", unit, "-p", "Result", "-p", "ExecMainStatus").stdout.strip().replace("\n", " "), "calls:", calls)
    finally:
        ctl("stop", timer, unit, check=False)
        ctl("disable", timer, unit, check=False)
        ctl("daemon-reload", check=False)
