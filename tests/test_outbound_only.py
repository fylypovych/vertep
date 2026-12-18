"""Issue #80: the outbound-only connectivity model must be verified mechanically.

Workers reach the fleet exclusively by dialing out to Core.  A published
host port on a worker service silently breaks that model behind NAT/VPN, so
the published Compose surface is checked instead of merely documented.
"""
import json
from pathlib import Path

from core import outbound_only


INVENTORY = {
    "core": ["proxy", "core", "postgres"],
    "worker": ["worker", "update-agent"],
    "modules": {"image": ["comfyui"], "text": ["ollama"], "audio": ["tts"],
                "publisher": ["publisher-worker"], "backup": ["backup-service"],
                "monitoring": ["monitoring", "grafana"], "example": ["catalog-only-service"]},
}


def _write_catalog(root: Path) -> None:
    (root / "config").mkdir(exist_ok=True)
    (root / "config/deployment-services.json").write_text(json.dumps(INVENTORY), encoding="utf-8")


def _compose(tmp_path: Path, body: str) -> Path:
    (tmp_path / "docker-compose.yml").write_text(body, encoding="utf-8")
    _write_catalog(tmp_path)
    return tmp_path


def test_worker_module_services_come_from_the_catalog(tmp_path):
    _write_catalog(tmp_path)
    services = outbound_only.worker_module_services(tmp_path)
    for expected in ("comfyui", "ollama", "tts", "publisher-worker", "backup-service", "grafana"):
        assert expected in services
    assert "catalog-only-service" in services
    assert "proxy" not in services
    assert "postgres" not in services


def test_repository_compose_files_publish_no_inbound_worker_ports():
    """The shipped Compose files must keep workers outbound-only."""
    root = Path(__file__).parents[1]
    report = outbound_only.check_outbound_only(root)
    assert report["checked_files"], "no Compose files were checked"
    assert report["violations"] == [], report["violations"]
    assert report["outbound_only"] is True


def test_worker_port_publication_is_detected(tmp_path):
    path = _compose(tmp_path, "services:\n  worker:\n    ports: [\"8188:8188\"]\n")
    violations = outbound_only.inbound_port_violations(path / "docker-compose.yml")
    assert len(violations) == 1
    assert violations[0]["service"] == "worker"
    assert violations[0]["port"] == "8188:8188"


def test_loopback_publication_is_allowed(tmp_path):
    """PostgreSQL bound to loopback is host-local, not fleet-reachable."""
    path = _compose(tmp_path,
                    "services:\n  postgres:\n    ports: [\"127.0.0.1:5432:5432\"]\n"
                    "  core:\n    ports: [\"8443:8443\"]\n")
    assert outbound_only.inbound_port_violations(path / "docker-compose.yml") == []


def test_core_publication_is_allowed(tmp_path):
    path = _compose(tmp_path,
                    "services:\n  proxy:\n    ports: [\"8443:8443\"]\n"
                    "  core:\n    ports: [\"8080:8080\"]\n")
    assert outbound_only.inbound_port_violations(path / "docker-compose.yml") == []


def test_check_reports_every_violation(tmp_path):
    path = _compose(tmp_path,
                    "services:\n  worker:\n    ports: [\"8188:8188\"]\n"
                    "  comfyui:\n    ports: [\"8189:8189\"]\n"
                    "  catalog-only-service:\n    ports: [\"8187:8187\"]\n"
                    "  core:\n    ports: [\"8080:8080\"]\n")
    report = outbound_only.check_outbound_only(path)
    assert report["outbound_only"] is False
    assert {item["service"] for item in report["violations"]} == {"worker", "comfyui", "catalog-only-service"}


def test_check_tolerates_a_missing_compose_file(tmp_path):
    _write_catalog(tmp_path)
    report = outbound_only.check_outbound_only(tmp_path)
    assert report["outbound_only"] is True
    assert report["violations"] == []


def test_block_and_long_syntax_port_publication_is_detected(tmp_path):
    """#538 AC6: the standard multi-line ``ports:`` block and ``published:`` long syntax."""
    path = _compose(tmp_path,
                    "services:\n  comfyui:\n    ports:\n      - \"8188:8188\"\n"
                    "      - \"127.0.0.1:9000:9000\"\n"
                    "  tts:\n    ports:\n      - target: 5000\n        published: 5000\n"
                    "      - target: 5001\n        published: 5001\n        host_ip: 127.0.0.1\n"
                    "  core:\n    ports:\n      - \"8080:8080\"\n")
    violations = outbound_only.inbound_port_violations(path / "docker-compose.yml")
    assert [(item["service"], item["port"]) for item in violations] == [
        ("comfyui", "8188:8188"), ("tts", "5000:5000")]
