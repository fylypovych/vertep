"""#653: destructive housekeeping must not break retained Job contracts."""
import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core import maintenance, shared_storage, state
from core.library import export_job
from core.models import JobStatus, VideoVersion
from core.pipeline import JobStore
from core.repository import FileRepository
from core.shared_content import create_owner_publication, decide, publication_allowed
from core.artifacts import register_artifact, verify_artifact

OLD = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()


@pytest.fixture
def store(tmp_path, monkeypatch):
    share = tmp_path / "share"
    monkeypatch.setattr(shared_storage, "LIBRARY", share / "library")
    monkeypatch.setattr(shared_storage, "VERT_EP_TMP", share / "tmp_work" / "tmp")
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path / "config"))
    shared_storage.LIBRARY.mkdir(parents=True)
    jobs = JobStore(str(share / "work" / "jobs"), repository=FileRepository(share / "work" / "jobs"))
    monkeypatch.setattr(state, "store", jobs)
    return jobs


def _old(job):
    job.created_at = OLD
    for event in job.event_log:
        event.timestamp = OLD


def _material(store, topic="source", brand="brand-a", export=True):
    job = store.create(topic, "hero", 1, brand_id=brand)
    _old(job)
    video = store.root / job.job_id / "final/video-v1.mp4"
    video.write_bytes(b"synthetic agreed video")
    digest = hashlib.sha256(video.read_bytes()).hexdigest()
    job.status = JobStatus.READY
    job.output_path = str(video)
    job.character_owner_brand = "brand-b"
    job.video_versions = [VideoVersion(version=1, path="final/video-v1.mp4",
                                       sha256=digest, approved=True, approved_at=OLD)]
    job.active_video_version = 1
    decide(job, "brand-b", "approve", "mod-b", version=1, sha256=digest)
    if export:
        job.library_path = export_job(job)
    store._save(job)
    return job


def test_source_retention_does_not_break_derived_publication(store):
    job = _material(store)
    with store.lock:
        child = create_owner_publication(store, job, "brand-b", "mod-b", {"title": "B"})
    assert publication_allowed(child, store.root) == (True, None)
    # Age both source completion and subsequent shared-publication audit event.
    _old(job)
    store._save(job)
    preview = maintenance.cleanup_jobs(store, retention_days=30, dry_run=True)
    assert preview["retained"][job.job_id] == "source for another job"
    after = maintenance.cleanup_jobs(store, retention_days=30, dry_run=False)
    assert after["count"] == 0
    assert job.job_id in store.jobs
    assert publication_allowed(child, store.root) == (True, None)


def test_archive_is_used_for_approved_version_derived_copy_and_download_after_restart(store, monkeypatch):
    from core.api import jobs as jobs_api
    job = _material(store)
    old_video = store.root / job.job_id / "final/video-v0.mp4"
    old_video.write_bytes(b"old retained video")
    job.video_versions.insert(0, VideoVersion(version=0, path="final/video-v0.mp4",
                                             sha256=hashlib.sha256(old_video.read_bytes()).hexdigest()))
    record = register_artifact(job, store.root, Path(job.output_path), "video")
    asset = store.root / job.job_id / "images/retained.png"
    asset.write_bytes(b"registered material")
    register_artifact(job, store.root, asset, "image")
    garbage = store.root / job.job_id / "final/scratch.tmp"
    garbage.write_bytes(b"scratch")
    import os
    os.utime(garbage, (1, 1))
    unknown = store.root / job.job_id / "manual-source.doc"
    unknown.write_bytes(b"preserve unclassified source")
    original = Path(job.output_path)
    assert publication_allowed(job, store.root) == (True, None)
    preview = maintenance.cleanup_work_files(store, dry_run=True)
    assert preview["jobs"] == [job.job_id] and original.is_file()
    result = maintenance.cleanup_work_files(store, dry_run=False)
    assert result["jobs"] == [job.job_id] and not result["errors"]
    assert not original.exists() and not garbage.exists()
    assert old_video.is_file() and asset.is_file() and unknown.is_file()
    archive = Path(job.output_path)
    assert archive.is_file() and job.library_video_sha256 == record.sha256
    assert publication_allowed(job, store.root) == (True, None)
    assert verify_artifact(job, store.root, record)["valid"]
    reloaded = JobStore(str(store.root), repository=store.repository)
    monkeypatch.setattr(state, "store", reloaded)
    monkeypatch.setattr(jobs_api, "store", reloaded)
    recovered = reloaded.jobs[job.job_id]
    assert recovered.output_path == str(archive)
    assert jobs_api.video_version(job.job_id, 1, record.sha256).path == archive
    assert jobs_api.download_artifact(job.job_id, record.artifact_id).path == archive
    import io, zipfile
    with zipfile.ZipFile(io.BytesIO(jobs_api.export_job(job.job_id).body)) as zip_file:
        assert zip_file.read("final/video-v1.mp4") == archive.read_bytes()
        assert "job.json" in zip_file.namelist()
    assert jobs_api.video_version(job.job_id, 0).path == old_video
    assert maintenance.cleanup_work_files(reloaded, dry_run=False)["count"] == 0
    with reloaded.lock:
        child = create_owner_publication(reloaded, recovered, "brand-b", "mod-b", {"title": "B"})
    assert publication_allowed(child, reloaded.root) == (True, None)
    archive.write_bytes(b"tampered")
    assert publication_allowed(recovered, reloaded.root)[0] is False
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        jobs_api.video_version(job.job_id, 1)
    assert exc.value.status_code == 409


@pytest.mark.parametrize("damage", ["archive", "original", "metadata"])
def test_mismatching_hash_or_identity_keeps_original(store, damage):
    job = _material(store)
    folder = shared_storage.LIBRARY / job.library_path
    if damage == "archive":
        (folder / "video.mp4").write_bytes(b"bad")
    elif damage == "original":
        Path(job.output_path).write_bytes(b"bad")
    else:
        import json
        meta = folder / "metadata.json"
        value = json.loads(meta.read_text())
        value["job_id"] = "other"
        meta.write_text(json.dumps(value))
    result = maintenance.cleanup_work_files(store, dry_run=False)
    assert result["count"] == 0 and result["retained"][job.job_id]
    assert Path(job.output_path).is_file() and job.work_cleaned_at is None


def test_queue_receipts_recent_activity_and_unknown_state_protect_jobs(store):
    job = _material(store)
    job.publish_intent["youtube"] = {"video_version": 1}
    dry = maintenance.cleanup_work_files(store, dry_run=True)
    assert "publication" in dry["retained"][job.job_id]
    job.publish_intent.clear()

    class Queue:
        def ready_tasks(self):
            return [{"job_id": job.job_id}]
        def inflight_tasks(self):
            return []
        def dead_letters(self):
            return []

    assert maintenance.cleanup_work_files(store, queue=Queue(), dry_run=False)["count"] == 0
    store.event(job, "RECENT PUBLICATION ACTIVITY")
    result = maintenance.cleanup_work_files(store, dry_run=False)
    assert result["retained"][job.job_id] == "retention not reached"
    assert Path(job.output_path).is_file()


def test_retry_after_unlink_failure_persists_archive_but_not_false_completion(store, monkeypatch):
    job = _material(store)
    original = maintenance._remove_work
    def fail(*args):
        raise PermissionError("test")
    monkeypatch.setattr(maintenance, "_remove_work", fail)
    result = maintenance.cleanup_work_files(store, dry_run=False)
    assert result["errors"][job.job_id] == "PermissionError"
    assert not result["jobs"] and job.work_cleaned_at is None
    assert Path(job.output_path).is_file()
    assert publication_allowed(job, store.root) == (True, None)
    recovered = JobStore(str(store.root), repository=store.repository)
    monkeypatch.setattr(maintenance, "_remove_work", original)
    result = maintenance.cleanup_work_files(recovered, dry_run=False)
    assert result["jobs"] == [job.job_id]
    assert recovered.jobs[job.job_id].work_cleaned_at


def test_empty_cancelled_can_retire_but_unknown_data_and_recent_failure_cannot(store):
    empty = store.create("empty", "hero", 1)
    old_data = store.create("unknown", "hero", 1)
    recent = store.create("retry recently", "hero", 1)
    for job in (empty, old_data, recent):
        job.status = JobStatus.CANCELLED if job is not recent else JobStatus.FAILED
        _old(job)
        store._save(job)
    (store.root / old_data.job_id / "unclassified.bin").write_bytes(b"preserve")
    store.event(recent, "RETRY FAILED")
    result = maintenance.cleanup_jobs(store, dry_run=False)
    assert result["jobs"] == [empty.job_id]
    assert old_data.job_id in store.jobs and recent.job_id in store.jobs
    assert (store.root / old_data.job_id / "unclassified.bin").is_file()
    assert not (store.root / empty.job_id).exists()


def test_external_work_reference_and_temp_active_job_preserved(store):
    import os
    job = _material(store)
    other = store.create("another", "hero", 1)
    other.output_path = job.output_path
    assert maintenance.cleanup_work_files(store, dry_run=False)["retained"][job.job_id] == "another job refers to work files"
    stale = store.root / other.job_id / "final/.old.tmp"
    stale.write_bytes(b"scratch")
    os.utime(stale, (1, 1))
    assert maintenance.cleanup_temporary_files(store.root, dry_run=False, store=store) == []
    assert stale.exists()


def test_postgres_persisted_history_and_archive_handoff(tmp_path, monkeypatch):
    """Real isolated schema: DB-only receipts/attempts survive retention."""
    import os
    import uuid
    dsn = os.getenv("VERTEP_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("VERTEP_TEST_DATABASE_URL not set")
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    from core.repository import PostgresRepository

    schema = "retention653_" + uuid.uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            scoped = make_conninfo(dsn, options=f"-c search_path={schema}")
            with psycopg.connect(scoped) as local:
                for name in ("001_initial.sql", "002_tasks_publications.sql",
                             "004_job_sequences.sql", "005_orchestration_artifacts.sql"):
                    local.execute((Path(__file__).resolve().parents[1] / "db" / name).read_text())
            share = tmp_path / "share"
            monkeypatch.setattr(shared_storage, "LIBRARY", share / "library")
            monkeypatch.setattr(shared_storage, "VERT_EP_TMP", share / "tmp_work" / "tmp")
            monkeypatch.setenv("CONFIG_ROOT", str(tmp_path / "config"))
            shared_storage.LIBRARY.mkdir(parents=True)
            repo = PostgresRepository(scoped)
            jobs = JobStore(str(share / "work" / "jobs"), repository=repo)
            monkeypatch.setattr(state, "store", jobs)
            old = jobs.create("legacy receipt", "hero", 1)
            disposable = jobs.create("truly empty", "hero", 1)
            for item in (old, disposable):
                _old(item)
                item.status = JobStatus.CANCELLED
                jobs._save(item)
            with psycopg.connect(scoped) as local:
                local.execute("INSERT INTO publications(job_id,channel,status) VALUES(%s,'youtube','PUBLISHED')",
                              (old.job_id,))
                local.execute("INSERT INTO job_events(job_id,message) VALUES(%s,'cancelled')",
                              (disposable.job_id,))
            deleted = maintenance.cleanup_jobs(jobs, dry_run=False)
            assert deleted["jobs"] == [disposable.job_id]
            assert deleted["retained"][old.job_id] == "persisted publication, task or artifact history"
            with psycopg.connect(scoped) as local:
                assert local.execute("SELECT COUNT(*) FROM publications WHERE job_id=%s", (old.job_id,)).fetchone()[0] == 1
                assert not local.execute("SELECT 1 FROM job_events WHERE job_id=%s", (disposable.job_id,)).fetchone()

            job = _material(jobs)
            repo.record_task({"job_id": job.job_id, "task_id": "pending", "task": "publish"}, "QUEUED")
            blocked = maintenance.cleanup_work_files(jobs, dry_run=False)
            assert blocked["retained"][job.job_id] == "persisted task or publication is not terminal"
            repo.record_task({"job_id": job.job_id, "task_id": "pending", "task": "publish"}, "COMPLETED")
            cleaned = maintenance.cleanup_work_files(jobs, dry_run=False)
            assert job.job_id in cleaned["jobs"]
            restarted = JobStore(str(jobs.root), repository=repo)
            assert restarted.jobs[job.job_id].work_cleaned_at
            assert publication_allowed(restarted.jobs[job.job_id], restarted.root) == (True, None)
            abandoned = _material(jobs, topic="abandoned attempt")
            repo.record_task({"job_id": abandoned.job_id, "task_id": "lost", "task": "image"}, "RELEASED")
            assert abandoned.job_id not in maintenance.cleanup_work_files(jobs, dry_run=False)["jobs"]
            assert maintenance.cleanup_work_files(jobs, queue=_IdleQueue(), dry_run=False)["jobs"] == [abandoned.job_id]
        finally:
            # Only the random private schema created above.
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_repository_delete_error_preserves_job_and_files(store, monkeypatch):
    empty = store.create("must survive database failure", "hero", 1)
    empty.status = JobStatus.CANCELLED
    _old(empty)
    store._save(empty)
    def failed_delete(_):
        raise RuntimeError("simulated DB failure")
    monkeypatch.setattr(store.repository, "delete_job", failed_delete)
    result = maintenance.cleanup_jobs(store, dry_run=False)
    assert result["errors"][empty.job_id] == "RuntimeError"
    assert empty.job_id in store.jobs
    assert (store.root / empty.job_id / "job.json").is_file()
    assert (store.root / empty.job_id / "topic.txt").is_file()


def test_stale_temp_in_reference_directory_not_deleted(store):
    import os
    job = store.create("legacy user reference", "hero", 1)
    job.status = JobStatus.CANCELLED
    _old(job)
    stale = store.root / job.job_id / "references/review.tmp"
    stale.write_bytes(b"a user's actual reference")
    os.utime(stale, (1, 1))
    scratch = store.root / job.job_id / "final/.old.tmp"
    scratch.write_bytes(b"scratch")
    os.utime(scratch, (1, 1))
    removed = maintenance.cleanup_temporary_files(store.root, dry_run=False, store=store)
    assert removed == [str(scratch)]
    assert stale.exists()


def test_own_brand_archive_cannot_reauthorize_modified_bytes(store):
    from core.api.job_helpers.publish import _publish_delivery_contract
    from fastapi import HTTPException
    job = _material(store)
    job.character_owner_brand = None
    job.shared_approvals = []
    assert maintenance.cleanup_work_files(store, dry_run=False)["jobs"] == [job.job_id]
    assert publication_allowed(job, store.root) == (True, None)
    delivery = _publish_delivery_contract(job)
    assert delivery["sha256"] == job.library_video_sha256
    archive = Path(job.output_path)
    archive.write_bytes(b"other bytes")
    assert publication_allowed(job, store.root)[0] is False
    with pytest.raises(HTTPException) as exc:
        _publish_delivery_contract(job)
    assert exc.value.status_code == 409
    archive.unlink()
    assert publication_allowed(job, store.root)[0] is False


def test_archive_sync_failure_keeps_work_without_switching_pointer(store, monkeypatch):
    from core import library
    job = _material(store)
    old_path = job.output_path
    def fail(_):
        raise OSError("fsync test failure")
    monkeypatch.setattr(library, "sync_exported_video", fail)
    result = maintenance.cleanup_work_files(store, dry_run=False)
    assert result["errors"][job.job_id] == "OSError"
    assert job.output_path == old_path and not job.library_video_sha256
    assert Path(old_path).is_file() and job.work_cleaned_at is None


class _IdleQueue:
    def __init__(self, dead=()):
        self.dead = list(dead)

    def ready_tasks(self):
        return []

    def inflight_tasks(self):
        return []

    def dead_letters(self):
        return self.dead


@pytest.mark.parametrize("status", ["RELEASED", "CLAIMED", "QUEUED"])
def test_abandoned_attempt_does_not_keep_finished_work_forever(store, status):
    """A lost lease, CORE restart or rerun leaves the old attempt unclosed for good."""
    job = _material(store)
    store.repository.record_task({"job_id": job.job_id, "task_id": "lost", "task": "image"}, status)
    assert maintenance.cleanup_work_files(store, dry_run=False)["count"] == 0  # queue not consulted
    result = maintenance.cleanup_work_files(store, queue=_IdleQueue(), dry_run=False)
    assert result["jobs"] == [job.job_id]


def test_only_retryable_dead_letter_keeps_finished_work(store):
    job = _material(store)
    scene = _IdleQueue([{"job_id": job.job_id, "task": "image", "scene_id": "s1"}])
    assert maintenance.cleanup_work_files(store, queue=scene, dry_run=False)["count"] == 0
    publish = _IdleQueue([{"job_id": job.job_id, "task": "publish", "channel": "youtube"}])
    assert maintenance.cleanup_work_files(store, queue=publish, dry_run=False)["jobs"] == [job.job_id]


def test_dynamic_mode_mirror_does_not_disable_cleanup(store):
    """observe_legacy_job stamps every Job in dynamic mode; the mirror owns no files."""
    job = _material(store)
    job.workflow_execution_id = "wf-1"
    assert maintenance.cleanup_work_files(store, dry_run=False)["jobs"] == [job.job_id]
