"""#656: final Job approval cannot bypass an unfinished stage or edit revision."""

import pytest
from fastapi.testclient import TestClient

from core.app import app
from core.models import JobStatus
from core.state import store


@pytest.fixture
def client():
    # Exercise the actual authenticated HTTP app without starting its lifespan
    # recovery loop on deliberately seeded Jobs in transitional statuses.
    api = TestClient(app)
    yield api
    api.close()


@pytest.fixture
def job():
    item = store.create("Final approval gate", "demo", 1)
    yield item
    store.delete(item.job_id)


def _persisted(job_id):
    return next(item.model_dump(mode="json") for item in store.repository.load_jobs() if item.job_id == job_id)


@pytest.mark.parametrize("status", [status for status in JobStatus
                                   if status not in {JobStatus.READY, JobStatus.PENDING_APPROVAL}])
def test_approval_rejects_nonfinal_states_without_any_mutation(job, status, client):
    store.update(job, status, "TEST STATUS")
    before = job.model_dump(mode="json")
    persisted = _persisted(job.job_id)
    response = client.post(f"/api/jobs/{job.job_id}/approve")
    assert response.status_code == 409, response.text
    response = client.post(f"/api/jobs/{job.job_id}/approve", json={"expected_version": job.version})
    assert response.status_code == 409, response.text
    assert job.model_dump(mode="json") == before
    assert _persisted(job.job_id) == persisted
    assert not any(event.message == "JOB APPROVED" for event in job.event_log)


@pytest.mark.parametrize("status", [JobStatus.READY, JobStatus.PENDING_APPROVAL])
def test_final_approval_is_bound_to_the_reviewed_version(job, status, client):
    store.update(job, status, "Awaiting final approval")
    url = f"/api/jobs/{job.job_id}"
    reviewed = client.get(url).json()["version"]
    edited = client.patch(url, json={"expected_version": reviewed, "topic": "Edited after review"})
    assert edited.status_code == 200, edited.text
    current = edited.json()["version"]
    assert current == reviewed + 1
    before = client.get(url).json()
    persisted = _persisted(job.job_id)
    for options in ({"json": {"expected_version": reviewed}}, {}, {"json": {}}):
        stale = client.post(url + "/approve", **options)
        assert stale.status_code == 409, stale.text
        assert client.get(url).json() == before
        assert _persisted(job.job_id) == persisted
    response = client.post(url + "/approve", json={"expected_version": current})
    assert response.status_code == 200, response.text
    approved = response.json()
    assert approved["approved"] is True
    assert approved["approval_status"] == "approved"
    assert approved["status"] == "READY"
    assert _persisted(job.job_id)["approval_status"] == "approved"
    assert [event["message"] for event in approved["event_log"]].count("JOB APPROVED") == 1
    duplicate = client.post(url + "/approve", json={"expected_version": current})
    assert duplicate.status_code == 200, duplicate.text
    assert duplicate.json() == approved


@pytest.mark.parametrize("status", [JobStatus.READY, JobStatus.PENDING_APPROVAL])
def test_first_version_keeps_bodyless_approval_contract(job, status, client):
    store.update(job, status, "Awaiting final approval")
    assert job.version == 1
    response = client.post(f"/api/jobs/{job.job_id}/approve")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "READY"
    assert response.json()["approved"] is True
    assert response.json()["approval_status"] == "approved"
    assert [event.message for event in job.event_log].count("JOB APPROVED") == 1


def test_script_review_rejects_stale_version_after_edit(job, client, monkeypatch):
    from core.api import jobs as jobs_api
    from unittest.mock import Mock

    submit = Mock()
    monkeypatch.setattr(jobs_api, "executor", Mock(submit=submit))
    job.script = {"title": "Ready script", "scenes": [{"prompt": "Initial scene"}]}
    store.update(job, JobStatus.SCRIPT_PENDING_APPROVAL, "SCRIPT PENDING APPROVAL")
    url = f"/api/jobs/{job.job_id}"
    reviewed = client.get(url).json()["version"]
    edited = client.patch(url, json={"expected_version": reviewed, "prompt": "Edited scene"})
    assert edited.status_code == 200, edited.text
    current_version = edited.json()["version"]
    before = edited.json()
    persisted = _persisted(job.job_id)
    stale = client.post(url + "/script/approve", json={"expected_version": reviewed, "actor": "reviewer"})
    assert stale.status_code == 409, stale.text
    assert client.get(url).json() == before
    assert _persisted(job.job_id) == persisted
    submit.assert_not_called()
    assert client.post(url + "/approve", json={"expected_version": current_version}).status_code == 409
    approved = client.post(url + "/script/approve", json={"expected_version": current_version, "actor": "reviewer"})
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "SCRIPT_APPROVED"
    assert approved.json()["approved"] is True
    submit.assert_called_once()
