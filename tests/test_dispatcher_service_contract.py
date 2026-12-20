"""CORE ignores retired service URLs during upgrades."""

from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
import httpx

from core.api import job_helpers
from core.models import Job

from tests.media_harness import ready_worker


_MODULE = {"text_generation": "text", "video_assembly": "text", "image_generation": "image",
           "speech_synthesis": "audio", "publishing": "publisher"}


def _worker(name: str, capabilities: list[str], vram: int = 0) -> dict:
    return ready_worker(*{_MODULE[cap] for cap in capabilities}, node_name=name, status="READY",
                        capabilities=capabilities, vram_mb=vram, free_vram_mb=vram)


def _job() -> Job:
    return Job.model_validate({
        "job_id": "job", "topic": "topic", "character_id": "character", "priority": 1,
        "status": "NEW", "task_type": "image", "min_vram_mb": 6000,
        "created_at": datetime.now(timezone.utc).isoformat()})


@pytest.mark.parametrize("worker,task_type,min_vram_mb,expected", [
    (_worker("text", ["text_generation"]), "text", 0, "text"),
    (_worker("voice", ["speech_synthesis"]), "voice", 0, "voice"),
    (_worker("publisher", ["publishing"]), "publish", 0, "publisher"),
    (_worker("assembly", ["video_assembly"]), "assembly", 0, "assembly"),
    (_worker("small-gpu", ["image_generation"], 2048), "image", 2000, "small-gpu"),
    (_worker("gpu", ["image_generation"], 8192), "text", 0, None),
    (_worker("gpu", ["image_generation"], 8192), "image", 20000, None),
])
def test_service_selection_matches_in_process_selection(monkeypatch, worker, task_type, min_vram_mb, expected):
    monkeypatch.delenv("REQUIRE_WORKER_SELF_TEST", raising=False)
    # Parametrized at collection: refresh the heartbeat or a long run makes the worker stale.
    worker = {**worker, "last_seen": datetime.now(timezone.utc).isoformat()}
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("unexpected HTTP selection"))
    monkeypatch.delenv("DISPATCHER_URL", raising=False)
    local = job_helpers._select_worker([dict(worker)], _job(), task_type, min_vram_mb)
    monkeypatch.setenv("DISPATCHER_URL", "http://dispatcher")
    remote = job_helpers._select_worker([dict(worker)], _job(), task_type, min_vram_mb)

    assert (local or {}).get("node_name") == expected
    assert (remote or {}).get("node_name") == expected


def test_local_selection_applies_voice_requirements():
    worker = {**_worker("voice", ["speech_synthesis"]), "voice_catalog": {"voices": ["known"]}}
    assert job_helpers._select_worker([worker], _job(), "voice", 0, {"voice": "missing"}) is None


def test_production_core_starts_independently():
    services = yaml.safe_load(Path("deploy/docker-compose.yml").read_text())["services"]
    for name in ("dispatcher", "scheduler"):  # no-op entries for the updater of older releases
        assert services[name]["command"] == ["true"] and services[name]["profiles"] == ["retired"]
        assert "restart" not in services[name] and "ports" not in services[name]
        assert all(name not in service.get("depends_on", {}) for service in services.values())
    assert "license-manager" in services
    assert "license-manager" not in services["core"]["depends_on"]
    assert services["core"]["environment"]["REQUIRE_WORKER_SELF_TEST"] == "true"


def test_license_outage_is_visible(monkeypatch):
    from core.api.status import _license_manager_status
    monkeypatch.setenv("LICENSE_MANAGER_URL", "http://license-manager:8093")

    def offline(*args, **kwargs):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx, "get", offline)
    assert _license_manager_status() == "unavailable"


def test_configure_logging_falls_back_to_stream_on_readonly_fs(monkeypatch):
    import logging
    from pathlib import Path
    from core.logging_config import configure_logging

    service = "test_readonly_dispatcher_service"
    logger = logging.getLogger(service)
    logger.handlers.clear()
    monkeypatch.setenv("LOG_ROOT", "/readonly-logs-test")
    monkeypatch.setattr(Path, "mkdir", lambda *a, **kw: (_ for _ in ()).throw(OSError(30, "Read-only file system")))

    configured = configure_logging(service)
    assert any(isinstance(h, logging.StreamHandler) for h in configured.handlers)
    configured.handlers.clear()
