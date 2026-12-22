"""Unit tests for SMB view generation logic (share_settings.py).

These tests verify the _view_lines function and related logic without
requiring a Samba container.
"""

import json
import tempfile
import os
from pathlib import Path

import pytest


@pytest.fixture
def temp_samba_root(tmp_path, monkeypatch):
    """Create a temporary samba root with config files (pre-populated for view tests)."""
    samba_root = tmp_path / "samba"
    samba_root.mkdir(parents=True)

    # Mock the samba_root function
    import core.share_settings as share_settings
    monkeypatch.setattr(share_settings, "samba_root", lambda: samba_root)

    # Create brand-folders.json with pre-populated data for view tests
    brand_folders = {
        "brand-a": ["brand-a", "brand-a-alias"],
        "brand-b": ["brand-b"],
        "brand-c": ["brand-c-folder"],
    }
    (samba_root / "brand-folders.json").write_text(json.dumps(brand_folders))

    return samba_root


@pytest.fixture
def temp_samba_root_empty(tmp_path, monkeypatch):
    """Create a temporary samba root with empty brand-folders.json for claim tests."""
    samba_root = tmp_path / "samba"
    samba_root.mkdir(parents=True)

    # Mock the samba_root function
    import core.share_settings as share_settings
    monkeypatch.setattr(share_settings, "samba_root", lambda: samba_root)

    # Create empty brand-folders.json
    (samba_root / "brand-folders.json").write_text(json.dumps({}))

    return samba_root


def test_admin_view_shows_entire_tree(temp_samba_root):
    """Admin user gets '. .' view (entire tree)."""
    from core.share_settings import _view_lines

    item = {
        "unix": "vts20000",
        "uid": 20000,
        "nt": "HASH",
        "role": "admin",
        "brands": [],
    }

    lines = _view_lines("admin@vertep", item).strip().split("\n")
    assert lines == ["vts20000 . ."]


def test_moderator_view_shows_only_own_brands(temp_samba_root, monkeypatch):
    """Moderator gets library/ and brands/ for their brands only."""
    from core.share_settings import _view_lines

    item = {
        "unix": "vts20001",
        "uid": 20001,
        "nt": "HASH",
        "role": "moderator",
        "brands": ["brand-a"],
    }

    monkeypatch.setattr("core.security.user_brands", lambda user, role: set(item["brands"]))
    lines = _view_lines("mod@vertep", item).strip().split("\n")
    lines.sort()

    expected = [
        "vts20001 library -",
        "vts20001 library/brand-a library/brand-a",
        "vts20001 library/brand-a-alias library/brand-a-alias",
        "vts20001 brands/brand-a assets/brands/brand-a",
    ]
    expected.sort()

    assert lines == expected


def test_moderator_with_multiple_brands(temp_samba_root, monkeypatch):
    """Moderator with multiple brands sees all their folders."""
    from core.share_settings import _view_lines

    item = {
        "unix": "vts20002",
        "uid": 20002,
        "nt": "HASH",
        "role": "moderator",
        "brands": ["brand-a", "brand-b"],
    }

    monkeypatch.setattr("core.security.user_brands", lambda user, role: set(item["brands"]))
    lines = _view_lines("mod@vertep", item).strip().split("\n")
    lines.sort()

    expected = [
        "vts20002 library -",
        "vts20002 library/brand-a library/brand-a",
        "vts20002 library/brand-a-alias library/brand-a-alias",
        "vts20002 library/brand-b library/brand-b",
        "vts20002 brands/brand-a assets/brands/brand-a",
        "vts20002 brands/brand-b assets/brands/brand-b",
    ]
    expected.sort()

    assert lines == expected


def test_moderator_with_no_brands_gets_empty_view(temp_samba_root):
    """Moderator without assigned brands sees an empty, private library root."""
    from core.share_settings import _view_lines

    item = {
        "unix": "vts20003",
        "uid": 20003,
        "nt": "HASH",
        "role": "moderator",
        "brands": [],
    }

    lines = _view_lines("mod@vertep", item).strip()
    assert lines == "vts20003 library -"


def test_moderator_cannot_see_foreign_brand_folders(temp_samba_root, monkeypatch):
    """Moderator for brand-a cannot see brand-b folders."""
    from core.share_settings import _view_lines

    item = {
        "unix": "vts20001",
        "uid": 20001,
        "nt": "HASH",
        "role": "moderator",
        "brands": ["brand-a"],
    }

    monkeypatch.setattr("core.security.user_brands", lambda user, role: {"brand-a"})
    lines = _view_lines("mod@vertep", item)
    assert "brand-a" in lines
    assert "brand-b" not in lines
    assert "brand-c" not in lines


def test_claim_brand_folder_creates_unique_names(temp_samba_root_empty):
    """claim_brand_folder ensures unique folder names across brands."""
    from core.share_settings import claim_brand_folder, _brand_folders

    # First claim for brand-a
    folder = claim_brand_folder("brand-a", "my-brand")
    assert folder == "my-brand"
    assert _brand_folders()["brand-a"] == ["my-brand"]

    # Second claim for brand-b with same name gets suffix
    folder = claim_brand_folder("brand-b", "my-brand")
    assert folder == "my-brand-brand-b"
    assert _brand_folders()["brand-b"] == ["my-brand-brand-b"]

    # Claiming same name again for same brand returns existing
    folder = claim_brand_folder("brand-a", "my-brand")
    assert folder == "my-brand"


def test_claim_brand_folder_renamed_brand_keeps_folder(temp_samba_root_empty):
    """A renamed brand keeps its earlier folder visible."""
    from core.share_settings import claim_brand_folder, _brand_folders

    # Brand initially named "old-name"
    folder = claim_brand_folder("brand-a", "old-name")
    assert folder == "old-name"

    # Brand renamed to "new-name" - gets new folder
    folder = claim_brand_folder("brand-a", "new-name")
    assert folder == "new-name"

    # Both folders should be visible to brand-a moderator
    folders = _brand_folders()["brand-a"]
    assert "old-name" in folders
    assert "new-name" in folders


def test_claim_brand_folder_look_alike_names_dont_collide(temp_samba_root_empty):
    """Look-alike names of different brands never share a folder."""
    from core.share_settings import claim_brand_folder, _brand_folders

    # brand-a claims "shared-name"
    claim_brand_folder("brand-a", "shared-name")

    # brand-b tries to claim "shared-name" - gets suffix
    folder = claim_brand_folder("brand-b", "shared-name")
    assert folder == "shared-name-brand-b"

    # brand-c tries to claim "shared-name" - gets suffix
    folder = claim_brand_folder("brand-c", "shared-name")
    assert folder == "shared-name-brand-c"

    # Each brand has its own folder
    folders = _brand_folders()
    assert folders["brand-a"] == ["shared-name"]
    assert folders["brand-b"] == ["shared-name-brand-b"]
    assert folders["brand-c"] == ["shared-name-brand-c"]


def test_nt_hash_matches_reference():
    """NT hash matches known reference vectors."""
    from core.share_settings import nt_hash

    # Empty string
    assert nt_hash("") == "31D6CFE0D16AE931B73C59D7E0C089C0"

    # "password" - common test vector
    assert nt_hash("password") == "8846F7EAEE8FB117AD06BDD830B7586C"


def test_md4_matches_rfc1320():
    """MD4 implementation matches RFC 1320 test vectors."""
    from core.share_settings import _md4

    # Empty string
    assert _md4(b"").hex() == "31d6cfe0d16ae931b73c59d7e0c089c0"

    # "abc"
    assert _md4(b"abc").hex() == "a448017aaf21d8525fc10ae87aa6729d"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])