import json

from core import share_settings as ss


def test_suffix_collision_is_checked_again(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    assert ss.claim_brand_folder("brand-b", "shared") == "shared"
    assert ss.claim_brand_folder("brand-c", "shared-brand-a") == "shared-brand-a"
    assert ss.claim_brand_folder("brand-d", "shared-brand-a-2") == "shared-brand-a-2"
    assert ss.claim_brand_folder("brand-a", "shared") == "shared-brand-a-3"
    assert ss.claim_brand_folder("brand-a", "shared") == "shared-brand-a-3"
    owners = ss._folder_owners(ss._brand_folders())
    assert all(len(value) == 1 for value in owners.values())


def test_legacy_ambiguous_folder_is_reserved_but_not_visible(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    root = ss.samba_root()
    root.mkdir()
    raw = {"brand-a": ["shared-brand-a", "a-only"], "brand-c": ["shared-brand-a", "c-only"]}
    (root / "brand-folders.json").write_text(json.dumps(raw))
    accounts = {
        "alice": {"unix": "vts1", "role": "moderator", "brands": ["brand-a"], "uid": 1, "nt": "X"},
        "carl": {"unix": "vts2", "role": "moderator", "brands": ["brand-c"], "uid": 2, "nt": "X"}
    }
    (root / "accounts.json").write_text(json.dumps(accounts))
    ss.refresh_views()
    assert ss._brand_folders() == {"brand-a": ["a-only"], "brand-c": ["c-only"]}
    views = (root / "views").read_text()
    assert "shared-brand-a" not in views
    assert "vts1 library/a-only library/a-only" in views
    assert "vts2 library/c-only library/c-only" in views
    # Keep raw facts, not silently choose an owner or move existing files.
    assert ss._load_brand_folders() == raw
    assert ss.claim_brand_folder("brand-a", "shared-brand-a") != "shared-brand-a"
    assert "shared-brand-a" not in ss._brand_folders()["brand-c"]
