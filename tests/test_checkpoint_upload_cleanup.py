import os
import time

from core import comfyui_checkpoint as checkpoint


def _artifacts(directory, model, *, stale=True):
    paths = [directory / f".{model}.safetensors.{suffix}" for suffix in ("part", "upload", "lock")]
    for path in paths:
        path.touch()
        if stale:
            timestamp = time.time() - checkpoint.UPLOAD_IDLE_SECONDS - 60
            os.utime(path, (timestamp, timestamp))
    return paths


def test_cleanup_removes_only_expired_checkpoint_artifacts(tmp_path):
    stale = _artifacts(tmp_path, "stale")
    active = _artifacts(tmp_path, "active")
    active[0].touch()  # progress on one member protects the whole group
    model = tmp_path / "stale.safetensors"
    unrelated = tmp_path / ".unrelated.part"
    for path in (model, unrelated):
        path.touch()
    symlink = tmp_path / ".linked.safetensors.part"
    symlink.symlink_to(model)
    assert checkpoint.cleanup_stale_uploads(tmp_path) == 3
    assert not any(path.exists() for path in stale)
    assert all(path.exists() for path in [*active, model, unrelated, symlink])


def test_cleanup_skips_directory_while_uploader_holds_shared_lock(tmp_path):
    import fcntl

    target = tmp_path / "stale.safetensors"
    stale = _artifacts(tmp_path, "stale")
    with checkpoint._directory_lock(tmp_path, fcntl.LOCK_SH):
        assert checkpoint.cleanup_stale_uploads(tmp_path) == 0
    assert all(path.exists() for path in stale)
    assert checkpoint.cleanup_stale_uploads(target.parent) == 3
