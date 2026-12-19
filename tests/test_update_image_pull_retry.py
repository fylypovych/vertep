"""A registry timeout during an update is retried and reported in plain words (19.12.2026)."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PULL = (ROOT / "scripts/vertep").read_text(encoding="utf-8").split(
    "    # A registry timeout is usually transient", 1)[1].split("    ;;\n", 1)[0].split("\n", 1)[1]


@pytest.mark.parametrize("failures, code, calls", [(0, 0, 1), (2, 0, 3), (3, 1, 3)])
def test_update_pull_survives_two_registry_failures(tmp_path, failures, code, calls):
    log = tmp_path / "calls"
    log.write_text("")
    script = f"""set -euo pipefail
sleep() {{ :; }}
services=(core web-ui)
compose_with_progress() {{ echo "$*" >> {log}; [[ $(wc -l < {log}) -gt {failures} ]]; }}
{PULL}"""
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    assert result.returncode == code, result.stderr
    assert log.read_text().splitlines() == ["pull --policy missing core web-ui"] * calls


def test_a_token_request_timeout_is_reported_as_a_network_problem():
    spec = importlib.util.spec_from_file_location("update_agent_pull", ROOT / "scripts/update-agent.py")
    agent = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent)
    message = agent.readable_failure(
        'failed to authorize: failed to fetch anonymous token: Get "https://ghcr.io/token": '
        "read tcp 10.0.0.1:44428->10.0.0.2:443: read: connection timed out")
    assert message.startswith("Не вдалося завантажити образи оновлення") and "запустіть оновлення ще раз" in message
