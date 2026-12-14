"""A failed image pull reaches the Update Center as a readable message, not docker's JSON stream."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("update_agent_readable", ROOT / "scripts" / "update-agent.py")
agent = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(agent)

# Shape of the stand 10.10.10.10 failure, 14.12.2026 (0.0.5.51 -> 0.0.5.59).
PULL_OUTPUT = "\n".join([
    '{"id":"6871ce6b962c","parent_id":"certificate-manager","text":"Download complete","percent":100}',
    '{"id":"44136fa355b3","parent_id":"web-ui","text":"Already exists","percent":100}',
    '{"id":"0189ddc7f565","parent_id":"proxy","text":"Pull complete","percent":100}',
    '{"error":true,"message":"failed to do request: Get \\"https://ghcr.io/v2/fylypovych/vertep-proxy/'
    'manifests/sha256-82\\": net/http: TLS handshake timeout"}',
])


def test_pull_progress_is_dropped_and_a_network_error_is_explained():
    message = agent.readable_failure(PULL_OUTPUT)
    assert "Download complete" not in message and "parent_id" not in message
    assert "TLS handshake timeout" in message
    assert message.startswith("Не вдалося завантажити образи оновлення")


def test_plain_command_output_is_kept():
    assert agent.readable_failure("error: disk full\n") == "error: disk full"


def test_a_non_network_docker_error_is_kept_without_the_network_hint():
    message = agent.readable_failure('{"id":"a","parent_id":"core","error":true,"message":"manifest unknown"}')
    assert message == "core: manifest unknown"
