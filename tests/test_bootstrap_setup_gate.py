"""Exercise bootstrap's actual shell gate with a failed optional GPU container."""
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


def test_update_check_waits_for_control_plane_readiness(tmp_path):
    import os
    import shlex
    import subprocess
    from pathlib import Path

    unit = Path("installer/vertep-update-check.service").read_text()
    command = next(line.removeprefix("ExecStartPre=") for line in unit.splitlines()
                   if line.startswith("ExecStartPre="))
    retries = tmp_path / "attempts"
    environment = tmp_path / "shell-env"
    environment.write_text(
        'sleep() { :; }\n'
        'curl() {\n'
        '  [[ ${!#} == */api/health/control ]] || return 2\n'
        '  echo attempt >> "$ATTEMPTS"\n'
        '  [[ $(wc -l < "$ATTEMPTS") -ge $READY_AFTER ]]\n'
        '}\n'
    )
    env = dict(os.environ, BASH_ENV=str(environment), ATTEMPTS=str(retries))
    delayed = subprocess.run(shlex.split(command), env=dict(env, READY_AFTER="4"),
                             capture_output=True, text=True, timeout=10)
    assert delayed.returncode == 0, delayed.stderr
    assert retries.read_text().splitlines() == ["attempt"] * 4

    retries.write_text("")
    unavailable = subprocess.run(shlex.split(command), env=dict(env, READY_AFTER="61"),
                                 capture_output=True, text=True, timeout=10)
    assert unavailable.returncode == 1
    assert "CORE not ready" in unavailable.stderr
    assert retries.read_text().splitlines() == ["attempt"] * 60


def test_update_check_unit_posts_once_only_after_delayed_readiness(tmp_path):
    """Run the unit's real argument order with a local recorder, not a host service."""
    import os
    import shlex

    entries = dict(line.split("=", 1) for line in
                   (ROOT / "installer/vertep-update-check.service").read_text().splitlines()
                   if "=" in line and not line.startswith("#"))
    assert entries["Type"] == "oneshot"
    assert entries["TimeoutStartSec"] == "8min"
    assert entries["EnvironmentFile"] == "-@VERTEP_ROOT@/.env"
    calls = tmp_path / "calls"
    curl = tmp_path / "curl"
    curl.write_text("""#!/bin/bash
set -eu
case "${!#}" in
  https://127.0.0.1:8443/api/health/control)
    [[ " $* " == *' --connect-timeout 1 --max-time 2 '* ]] || exit 3
    echo health >> "$CALLS"
    [[ $(grep -c '^health$' "$CALLS") -ge $READY_AFTER ]]
    ;;
  https://127.0.0.1:8443/api/system/update/check)
    [[ " $* " == *' --retry-max-time 30 '* ]] || exit 4
    [[ " $* " == *' -H X-Vertep-Internal-Key: local-fixture-only -X POST '* ]] || exit 5
    echo update >> "$CALLS"
    ;;
  *) exit 6;;
esac
""")
    curl.chmod(0o700)
    shell = tmp_path / "fast-bash"
    shell.write_text("sleep() { :; }\n")
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", BASH_ENV=str(shell), CALLS=str(calls))
    pre = shlex.split(entries["ExecStartPre"])
    start = shlex.split(entries["ExecStart"].replace("${INTERNAL_API_KEY}", "local-fixture-only"))
    assert start[0] == "/usr/bin/curl"
    start[0] = str(curl)

    def simulate_oneshot(ready_after):
        if calls.exists():
            calls.write_text("")
        e = dict(env, READY_AFTER=str(ready_after))
        ready = subprocess.run(pre, env=e, capture_output=True, text=True, timeout=10)
        # systemd skips ExecStart when ExecStartPre fails.
        return (subprocess.run(start, env=e, capture_output=True, text=True, timeout=10)
                if ready.returncode == 0 else ready)

    completed = simulate_oneshot(4)
    assert completed.returncode == 0, completed.stderr
    assert calls.read_text().splitlines() == ["health"] * 4 + ["update"]
    unavailable = simulate_oneshot(61)
    assert unavailable.returncode == 1
    assert "CORE not ready" in unavailable.stderr
    assert calls.read_text().splitlines() == ["health"] * 60
