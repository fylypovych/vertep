"""Production Redis starts and restarts healthy under the compose hardening (0.0.4.78 regression).

With ``cap_drop: ALL`` the command ran ``redis-server`` as root without DAC rights, so it
could not create ``/data/appendonlydir`` and the service stayed unhealthy (and with it
CORE, whose control health checks Redis).
"""

import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
REDIS = yaml.safe_load((ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8"))["services"]["redis"]


def test_redis_runs_through_the_image_entrypoint_as_the_redis_user():
    command = REDIS["command"][-1]
    assert "chown redis:redis /tmp/redis.conf" in command
    assert command.rstrip().endswith("exec docker-entrypoint.sh redis-server /tmp/redis.conf")
    assert REDIS["cap_drop"] == ["ALL"]
    assert set(REDIS["cap_add"]) == {"CHOWN", "DAC_READ_SEARCH", "SETGID", "SETUID"}


def _local_image() -> str | None:
    if shutil.which("docker") is None:
        return None
    image = "redis:7-alpine"
    found = subprocess.run(["docker", "image", "inspect", image], capture_output=True)
    return image if found.returncode == 0 else None


def test_hardened_redis_is_healthy_after_start_and_restart(tmp_path):
    image = _local_image()
    if image is None:
        pytest.skip("docker or a cached redis:7-alpine image is not available")
    name = f"vertep-redis-hardening-{uuid.uuid4().hex[:8]}"
    secret = tmp_path / "redis.password"
    secret.write_text("hardening-test-password")
    secret.chmod(0o644)
    caps = [arg for cap in REDIS["cap_add"] for arg in ("--cap-add", cap)]
    command = REDIS["command"][-1].replace("$$", "$")
    run = ["docker", "run", "-d", "--name", name, "--security-opt", "no-new-privileges:true",
           "--cap-drop", "ALL", *caps, "--tmpfs", "/tmp:rw,noexec,nosuid,size=1m",
           "-v", f"{name}:/data", "-v", f"{secret}:/run/secrets/redis_password:ro",
           image, "/bin/sh", "-c", command]

    def ping() -> bool:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            probe = subprocess.run(["docker", "exec", name, "sh", "-c",
                                    'redis-cli -a "$(cat /run/secrets/redis_password)" --no-auth-warning ping'],
                                   capture_output=True, text=True)
            if "PONG" in probe.stdout:
                return True
            time.sleep(1)
        return False

    try:
        subprocess.run(run, check=True, capture_output=True)
        assert ping(), subprocess.run(["docker", "logs", name], capture_output=True, text=True).stdout
        subprocess.run(["docker", "restart", name], check=True, capture_output=True)
        assert ping(), subprocess.run(["docker", "logs", name], capture_output=True, text=True).stdout
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        subprocess.run(["docker", "volume", "rm", "-f", name], capture_output=True)
