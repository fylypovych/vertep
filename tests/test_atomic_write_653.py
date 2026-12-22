"""Regression coverage for unique atomic writes and local JSON RMW (#653 F)."""

from concurrent.futures import ThreadPoolExecutor
import errno
import os
import stat
import threading
import time

import pytest

from core import atomic_write, operations, provider_switch, update_manager


def test_same_process_writers_have_private_files(tmp_path, monkeypatch):
    destination = tmp_path / "state.json"
    values = [b"a" * 10000, b"b" * 10000]
    temps = []
    barrier = threading.Barrier(2)
    replace = atomic_write._replace

    def synchronized_replace(temp, target):
        temps.append(temp)
        barrier.wait(timeout=5)
        # Each operation's private file still contains one full input.
        assert temp.read_bytes() in values
        replace(temp, target)

    monkeypatch.setattr(atomic_write, "_replace", synchronized_replace)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda value: atomic_write.atomic_write_bytes(destination, value), values))
    assert len(set(temps)) == 2
    assert all(temp.parent == destination.parent for temp in temps)
    assert destination.read_bytes() in values
    assert list(tmp_path.iterdir()) == [destination]


def test_readers_only_see_complete_input_during_replacements(tmp_path):
    destination = tmp_path / "state.json"
    values = [b"a" * 100000, b"b" * 200000]
    destination.write_bytes(values[0])
    started = threading.Event()
    finished = threading.Event()
    observations = []

    def reader():
        while not finished.is_set():
            observations.append(destination.read_bytes() in values)
            started.set()

    def writer():
        assert started.wait(timeout=5)
        for i in range(10):
            atomic_write.atomic_write_bytes(destination, values[i % 2])

    with ThreadPoolExecutor(2) as pool:
        future = pool.submit(reader)
        try:
            pool.submit(writer).result(timeout=10)
        finally:
            finished.set()
        future.result(timeout=5)
    assert observations and all(observations)


@pytest.mark.skipif(os.name != "posix", reason="POSIX durability/permission contract")
def test_data_mode_and_directory_fsynced_in_order(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    real_fsync, real_replace = os.fsync, atomic_write._replace
    calls = []

    def fsync(fd):
        st = os.fstat(fd)
        calls.append("directory" if stat.S_ISDIR(st.st_mode) else "file")
        if calls[-1] == "file":
            assert stat.S_IMODE(st.st_mode) == 0o600
        real_fsync(fd)

    def replace(src, dst):
        calls.append("replace")
        real_replace(src, dst)

    monkeypatch.setattr(atomic_write.os, "fsync", fsync)
    monkeypatch.setattr(atomic_write, "_replace", replace)
    atomic_write.atomic_write_bytes(path, b"test", mode=0o600)
    assert calls == ["file", "replace", "directory"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("stage", ["fsync", "replace"])
def test_failed_write_leaves_target_and_other_temp_untouched(tmp_path, monkeypatch, stage):
    path = tmp_path / "state.json"
    path.write_bytes(b"old")
    other = tmp_path / ".state.json.some-other-writer.tmp"
    other.write_bytes(b"other")

    def fail(*args):
        raise OSError(errno.ENOSPC, "simulated storage error")

    if stage == "fsync":
        monkeypatch.setattr(atomic_write.os, "fsync", fail)
    else:
        monkeypatch.setattr(atomic_write, "_replace", fail)
    with pytest.raises(OSError):
        atomic_write.atomic_write_bytes(path, b"new")
    assert path.read_bytes() == b"old"
    assert other.read_bytes() == b"other"
    assert set(tmp_path.iterdir()) == {path, other}


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory fsync")
def test_directory_fsync_failure_reports_failure_after_replace(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_bytes(b"old")
    fsync = os.fsync

    def fail_directory(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EIO, "simulated directory fsync failure")
        fsync(fd)

    monkeypatch.setattr(atomic_write.os, "fsync", fail_directory)
    with pytest.raises(OSError):
        atomic_write.atomic_write_bytes(path, b"new")
    assert path.read_bytes() == b"new"
    assert list(tmp_path.iterdir()) == [path]


def test_notifications_preserve_simultaneous_updates(tmp_path, monkeypatch):
    monkeypatch.setattr(operations, "_state_dir", lambda: tmp_path)
    write = operations.atomic_write_json

    def delayed_write(*args, **kwargs):
        time.sleep(0.01)
        return write(*args, **kwargs)

    monkeypatch.setattr(operations, "atomic_write_json", delayed_write)
    with ThreadPoolExecutor(8) as pool:
        ids = list(pool.map(lambda n: operations.add_pending_notification("chat", str(n)), range(16)))
    assert set(ids) == {x["notification_id"] for x in operations.pending_notifications()}
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(operations.acknowledge_notification, ids[:8]))
    assert set(ids[8:]) == {x["notification_id"] for x in operations.pop_pending_notifications()}
    assert operations.pending_notifications() == []


def test_provider_overrides_preserve_independent_model_choices(tmp_path, monkeypatch):
    monkeypatch.setattr(provider_switch, "config_root", lambda: tmp_path)
    for name in ("OLLAMA_MODEL", "COMFYUI_CHECKPOINT"):
        monkeypatch.delenv(name, raising=False)
    write = provider_switch._write_overrides

    def delayed_write(*args, **kwargs):
        time.sleep(0.02)
        return write(*args, **kwargs)

    monkeypatch.setattr(provider_switch, "_write_overrides", delayed_write)
    choices = {"OLLAMA_MODEL": "model-a", "COMFYUI_CHECKPOINT": "model-b.safetensors"}
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda pair: provider_switch.set_executor_override(*pair), choices.items()))
    assert provider_switch.load_provider_overrides() == choices


def test_stale_failure_does_not_replace_newer_update(tmp_path, monkeypatch):
    monkeypatch.setattr(update_manager, "state_root", lambda: tmp_path)
    status = {"state": "PENDING", "request_id": "new"}
    atomic_write.atomic_write_json(tmp_path / "status.json", status)
    assert update_manager.mark_request_failed("old", "stale") == status
    assert update_manager._read_json(tmp_path / "status.json", {}) == status
