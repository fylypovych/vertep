"""Tests for core/shared_storage.py (issue #573, Part B AC4)."""
import hashlib
import importlib
import os
from pathlib import Path

import pytest

import core.shared_storage as ss


@pytest.fixture
def tmp_share_root(tmp_path, monkeypatch):
    root = tmp_path / "share"
    root.mkdir()
    monkeypatch.setenv("VERTEP_SHARE_ROOT", str(root))
    importlib.reload(ss)
    yield root
    monkeypatch.undo()
    importlib.reload(ss)


def test_shared_storage_paths(monkeypatch):
    monkeypatch.delenv("VERTEP_SHARE_ROOT", raising=False)
    importlib.reload(ss)
    assert str(ss.SHARE_ROOT) == "/vertep_share"
    assert ss.MODELS_OLLAMA == ss.SHARE_ROOT / "ai" / "models" / "ollama"
    assert ss.LIBRARY == ss.SHARE_ROOT / "library"
    assert ss.WORK == ss.SHARE_ROOT / "tmp_work"
    assert ss.ASSETS == ss.SHARE_ROOT / "assets"
    assert ss.INBOX == ss.SHARE_ROOT / "inbox"
    assert ss.VERT_EP_TMP == ss.SHARE_ROOT / "tmp_work" / "tmp"


def test_ensure_layout_creates_directories(tmp_share_root):
    ss.ensure_layout()
    for p in (ss.MODELS_OLLAMA, ss.MODELS_COMFYUI, ss.LIBRARY, ss.WORK_JOBS,
              ss.ASSETS_CHARACTERS, ss.ASSETS_BRANDS, ss.ASSETS_WORKFLOWS,
              ss.INBOX, ss.VERT_EP_TMP):
        assert p.is_dir(), f"{p} should exist"


def test_atomic_write_and_sha256(tmp_share_root):
    target = tmp_share_root / "sub" / "file.txt"
    data = b"vertep atomic write test"
    ss.atomic_write(target, data)
    assert target.is_file()
    assert target.read_bytes() == data
    expected = hashlib.sha256(data).hexdigest()
    assert ss.sha256_file(target) == expected


def test_atomic_write_uses_tmp_on_same_filesystem(tmp_share_root):
    target = tmp_share_root / "file.txt"
    ss.atomic_write(target, b"data")
    tmp_content = list(tmp_share_root.rglob("tmp_work/tmp/*"))
    assert len(tmp_content) == 0


def test_free_space_and_has_space(tmp_share_root):
    free = ss.free_space_bytes(tmp_share_root)
    assert free > 0
    assert ss.has_space(1, tmp_share_root) is True
    assert ss.has_space(free + 1, tmp_share_root) is False


def test_shared_storage_no_stray_imports():
    """Ensure the module imports cleanly (it previously lacked os/tempfile/Path imports)."""
    assert hasattr(ss, 'os')
    assert hasattr(ss, 'tempfile')
    assert hasattr(ss, 'Path')
    assert hasattr(ss, 'shutil')
