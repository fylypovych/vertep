"""Tests for core/share_settings.py (issue #573, Part B AC5)."""
import json
import os
from pathlib import Path

import pytest

from core.share_settings import share_settings, save_share_settings


@pytest.fixture
def config_root(monkeypatch, tmp_path):
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    return tmp_path


def test_share_settings_defaults(config_root, monkeypatch):
    monkeypatch.delenv("VERTEP_SHARE_SMB", raising=False)
    # Clear any cached integration secret
    s = share_settings()
    assert s == {"enabled": False, "address": "", "read_only": True, "configured": False}


def test_save_and_load_share_settings(config_root, monkeypatch):
    result = save_share_settings({
        "enabled": True,
        "address": "\\\\server\\vertep_share",
        "read_only": True,
    })
    assert result["enabled"] is True
    assert result["address"] == "\\\\server\\vertep_share"
    assert result["read_only"] is True
    assert result["configured"] is True

    loaded = share_settings()
    assert loaded == result


def test_save_share_settings_requires_address_when_enabled(config_root, monkeypatch):
    with pytest.raises(ValueError, match="адресу"):
        save_share_settings({"enabled": True, "address": "", "read_only": True})


def test_save_share_settings_disabled_without_address(config_root, monkeypatch):
    result = save_share_settings({"enabled": False, "address": "", "read_only": True})
    assert result["enabled"] is False
    assert result["configured"] is True
