"""#573: approved results in /vertep_share/library and work/ retention (owner 04.12.2026)."""
import importlib
import json
from datetime import datetime, timedelta, timezone

import pytest

import core.shared_storage as shared_storage


@pytest.fixture
def share(tmp_path, monkeypatch):
    monkeypatch.setenv("VERTEP_SHARE_ROOT", str(tmp_path / "share"))
    monkeypatch.setenv("CHARACTERS_ROOT", str(tmp_path / "no-characters"))
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path / "config"))  # brand-folder registry
    importlib.reload(shared_storage)
    shared_storage.ensure_layout()
    yield tmp_path / "share"
    monkeypatch.undo()
    importlib.reload(shared_storage)


@pytest.fixture
def store(tmp_path, share, monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "file")
    from core.pipeline import JobStore
    return JobStore(str(share / "work" / "jobs"))


def _ready_job(store, topic="Привіт, світ!"):
    from core.models import JobStatus
    job = store.create(topic, "hero", 1, brand_id="brand01")
    video = store.root / job.job_id / "final" / "video.mp4"
    video.write_bytes(b"final-video")
    job.output_path = str(video)
    job.script = {"title": "Як працює Vertep", "scenes": [{"narration": "Перша сцена"}]}
    job.status = JobStatus.READY
    return job


def test_slug_transliterates_ukrainian_to_ascii():
    from core.library import slug
    assert slug("Щасливий Їжак ґанок", "x") == "shchaslyvyi-izhak-ganok"
    assert slug("!!!", "fallback") == "fallback"


def test_export_writes_library_folder_with_checksums(store, share):
    from core.library import export_job
    job = _ready_job(store)
    relative = export_job(job)
    folder = share / "library" / relative
    parts = relative.split("/")
    now = datetime.now(timezone.utc)
    from core.library import _brand_name, slug
    assert parts[:3] == ["brand01", "hero", f"{now:%y.%m.%d}"]
    assert parts[3].startswith(f"{job.job_id}_iak-pratsiuie-vertep")
    assert (folder / "video.mp4").read_bytes() == b"final-video"
    assert "Перша сцена" in (folder / "script.md").read_text(encoding="utf-8")
    metadata = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["job_id"] == job.job_id
    assert metadata["sha256"]["video.mp4"] == shared_storage.sha256_file(folder / "video.mp4")
    assert not list((share / "tmp_work" / "tmp").iterdir())  # atomic writes leave nothing behind
    # A second export never overwrites the first folder.
    assert export_job(job) != relative


def test_export_refuses_without_space(store, monkeypatch):
    from core.library import export_job
    monkeypatch.setattr(shared_storage, "has_space", lambda *_: False)
    with pytest.raises(OSError):
        export_job(_ready_job(store))


def test_ready_transition_exports_and_publication_is_refreshed(store, share):
    from core.models import JobStatus
    job = _ready_job(store)
    job.status = JobStatus.ASSEMBLY
    store._export_library(job)  # the body the READY transition runs on its thread
    assert job.library_path and "LIBRARY EXPORTED" in job.events[-1]
    job.published_to = ["youtube"]
    store._refresh_library(job)
    publication = json.loads((share / "library" / job.library_path / "publication.json").read_text())
    assert publication["published_to"] == ["youtube"]


def test_work_files_removed_seven_days_after_approval_or_cancel(store, share):
    from core.library import export_job
    from core.maintenance import cleanup_work_files
    from core.models import JobStatus
    old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    approved = _ready_job(store)
    approved.created_at = old
    approved.library_path = export_job(approved)
    cancelled = store.create("Скасовано", "hero", 1)
    cancelled.created_at = old
    cancelled.status = JobStatus.CANCELLED
    fresh = _ready_job(store)
    fresh.library_path = export_job(fresh)
    running = store.create("Ще йде", "hero", 1)
    for job in (approved, cancelled, running):
        job.event_log[-1].timestamp = old

    result = cleanup_work_files(store, dry_run=False)

    assert sorted(result["jobs"]) == sorted([approved.job_id, cancelled.job_id])
    for job in (approved, cancelled):
        directory = store.root / job.job_id
        assert sorted(p.name for p in directory.iterdir()) == ["events.jsonl", "job.json", "topic.txt"]
        assert job.work_cleaned_at
    assert approved.output_path == str(share / "library" / approved.library_path / "video.mp4")
    assert (store.root / fresh.job_id / "final" / "video.mp4").is_file()
    assert (store.root / running.job_id / "final").is_dir()
    assert cleanup_work_files(store, dry_run=False)["count"] == 0  # done once


def test_library_path_outside_library_is_never_used(store, share):
    from core.library import update_publication
    from core.maintenance import cleanup_work_files
    old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    outside = share / "assets" / "brands"
    outside.mkdir(parents=True, exist_ok=True)
    (outside / "video.mp4").write_bytes(b"x")
    job = _ready_job(store)
    job.library_path = "../assets/brands"
    job.created_at = old
    job.event_log[-1].timestamp = old

    update_publication(job)
    result = cleanup_work_files(store, dry_run=False)

    assert not (outside / "publication.json").exists()
    assert result["count"] == 0 and not job.work_cleaned_at
    assert (store.root / job.job_id / "final" / "video.mp4").is_file()


def test_backup_holds_library_and_assets_even_when_library_is_empty(tmp_path, monkeypatch):
    """#573 owner decision 5: copies hold library/ + assets/ (not work/, not models/)."""
    import tarfile
    from services import backup_service
    share = tmp_path / "vshare"
    (share / "library").mkdir(parents=True)
    (share / "assets" / "brands").mkdir(parents=True)
    (share / "assets" / "brands" / "logo.png").write_bytes(b"png")
    (share / "work" / "jobs").mkdir(parents=True)
    (share / "models" / "ollama").mkdir(parents=True)
    monkeypatch.setenv("BACKUP_SOURCES", f"library:{share / 'library'},assets:{share / 'assets'}")
    monkeypatch.setenv("BACKUP_PG_DUMP_CMD", "")
    monkeypatch.setenv("BACKUP_REDIS_DUMP_CMD", "")
    monkeypatch.delenv("BACKUP_REDIS_LOGICAL", raising=False)
    monkeypatch.setattr(backup_service.subprocess, "run", lambda *a, **k: None)
    backup_service._archive(tmp_path / "snapshot.tar.gz")
    with tarfile.open(tmp_path / "snapshot.tar.gz") as archive:
        names = set(archive.getnames())
    assert {"library", "assets", "assets/brands/logo.png"} <= names
    assert not any(name.startswith(("work", "models")) for name in names)


def test_compose_mounts_the_share_for_backup_and_samba():
    from pathlib import Path
    compose = (Path(__file__).parents[1] / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    import re

    def service(name):
        return re.split(r"\n  [a-z-]+:\n", compose.split(f"\n  {name}:\n", 1)[1], maxsplit=1)[0]
    assert "library:/vertep_share/library,assets:/vertep_share/assets" in service("backup-service")
    samba = service("samba")
    assert '"/vertep_share:/share"' not in samba and '"./config/samba:/data/config/samba:ro"' in samba
    assert '"/vertep_share/library:/share/library"' in samba
    assert "/vertep_share/system" not in samba
    assert '"445:445"' in samba and "privileged" not in samba


def test_bootstrap_lists_every_share_parent_explicitly():
    """uutils install -d (Ubuntu 25.10+) gives the parents it creates 0700 under umask 077,
    and SMB views read through shared roots: every parent must be listed with 0755."""
    import re
    import subprocess
    from pathlib import PurePosixPath
    from pathlib import Path
    bootstrap = (Path(__file__).parents[1] / "bootstrap.sh").read_text(encoding="utf-8")
    # The bootstrap now chooses between a legacy and a migrated layout.
    # Check all public roots explicitly listed by its legacy/import branches.
    blocks = re.findall(r"(?m)^[ \t]*install -d -m 0755 (/vertep_share[^\n]*)",
                        bootstrap.replace("\\\n", " "))
    listed = set()
    for args in blocks:
        listed.update(subprocess.run(["bash", "-c", f"printf '%s\\n' {args}"], check=True,
                                     capture_output=True, text=True).stdout.split())
    assert "/vertep_share/assets/workflows" in listed
    share = PurePosixPath("/vertep_share")
    for path in map(PurePosixPath, listed):
        for parent in path.parents:
            if parent in (share, PurePosixPath("/")):
                break
            assert str(parent) in listed, f"{parent} is created implicitly (0700 under uutils)"

def test_samba_entrypoint_repairs_share_parents_left_0700():
    from pathlib import Path
    entry = (Path(__file__).parents[1] / "docker" / "samba" / "entrypoint.sh").read_text(encoding="utf-8")
    assert 'for dir in library knowledge ai ai/models tmp_work inbox; do if [ -d "$SHARE/$dir" ] && [ ! -L "$SHARE/$dir" ]; then chmod 0755' in entry



def test_samba_entrypoint_gives_admins_full_write_and_keeps_others_read_only(tmp_path):
    """Owner decision 12.12.2026: administrators write and delete everywhere, moderators stay read-only."""
    import re
    import subprocess
    from pathlib import Path
    entry = (Path(__file__).parents[1] / "docker" / "samba" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "   read only = yes\n" in entry and "include = /etc/samba/admins.conf" in entry
    snippet = re.search(r"^  admins=.*?\n  fi > /etc/samba/admins.conf$", entry, re.M | re.S).group(0)
    views = tmp_path / "views"
    views.write_text("vts1 . .\nvts2 library/b1 library/b1\nvts3 . .\n", encoding="utf-8")
    out = tmp_path / "admins.conf"
    script = snippet.replace('"$CONF/views"', str(views)).replace("/etc/samba/admins.conf", str(out))
    subprocess.run(["sh", "-c", script], check=True)
    assert out.read_text(encoding="utf-8") == "   admin users = vts1 vts3 \n   write list = vts1 vts3 \n"
