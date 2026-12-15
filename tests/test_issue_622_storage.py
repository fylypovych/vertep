"""Redis startup and single-artifact verification contracts (#622)."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import redis
from fastapi import HTTPException

from core import artifacts
from core.api import jobs
from core.models import Job, JobStatus, utc_now
from core.queue import TaskQueue


def test_production_queue_requires_redis_and_can_restart_when_it_returns(monkeypatch):
    client = Mock()
    client.ping.side_effect = [redis.ConnectionError("fixture"), True]
    open_client = Mock(return_value=client)
    monkeypatch.setattr(redis.Redis, "from_url", open_client)
    monkeypatch.setenv("VERTEP_REQUIRE_REDIS_QUEUE", "true")
    with pytest.raises(RuntimeError, match="required but unavailable at startup"):
        TaskQueue()
    assert TaskQueue().backend == "redis"
    assert open_client.call_count == 2


def test_development_can_keep_the_local_queue(monkeypatch):
    monkeypatch.delenv("VERTEP_REQUIRE_REDIS_QUEUE", raising=False)
    monkeypatch.setattr(redis.Redis, "from_url", Mock(side_effect=redis.ConnectionError("fixture")))
    assert TaskQueue().backend == "local"


def test_artifact_download_hashes_only_requested_artifact(monkeypatch, tmp_path):
    job = Job(job_id="job-artifact", topic="fixture", character_id="hero",
              priority=1, status=JobStatus.NEW, created_at=utc_now())
    folder = tmp_path / job.job_id
    folder.mkdir()
    wanted_path = folder / "wanted.txt"
    wanted_path.write_text("wanted")
    other_path = folder / "other.txt"
    other_path.write_text("unrelated")
    wanted = artifacts.register_artifact(job, tmp_path, wanted_path, "document")
    artifacts.register_artifact(job, tmp_path, other_path, "document")
    real_digest = artifacts._digest
    examined = Mock(side_effect=real_digest)
    monkeypatch.setattr(artifacts, "_digest", examined)
    monkeypatch.setattr(jobs, "_require_job_brand", Mock())
    monkeypatch.setattr(jobs, "store", SimpleNamespace(root=tmp_path, jobs={job.job_id: job}))

    response = jobs.download_artifact(job.job_id, wanted.artifact_id)
    assert response.path == wanted_path
    examined.assert_called_once_with(wanted_path)
    wanted_path.write_text("damaged")
    with pytest.raises(HTTPException, match="integrity check") as damaged:
        jobs.download_artifact(job.job_id, wanted.artifact_id)
    assert damaged.value.status_code == 409
