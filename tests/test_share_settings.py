"""#573 AC5: SMB access to /vertep_share with Web UI credentials (owner 04.12.2026)."""
import base64
import os
import stat

import pytest
from fastapi.testclient import TestClient

from core.share_settings import (_md4, forget_user, nt_hash, remember_password, samba_root,
                                 save_share_settings, share_settings)


@pytest.fixture
def config_root(monkeypatch, tmp_path):
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    return tmp_path


def test_md4_and_nt_hash_match_reference_vectors():
    assert _md4(b"").hex() == "31d6cfe0d16ae931b73c59d7e0c089c0"  # RFC 1320
    assert _md4(b"abc").hex() == "a448017aaf21d8525fc10ae87aa6729d"
    assert nt_hash("password") == "8846F7EAEE8FB117AD06BDD830B7586C"


def test_settings_default_off_and_toggle(config_root):
    assert share_settings() == {"enabled": False, "share": "vertep_share", "users": []}
    assert save_share_settings({"enabled": True})["enabled"] is True
    assert share_settings()["enabled"] is True
    with pytest.raises(ValueError):
        save_share_settings({"enabled": "yes"})


def test_credentials_follow_web_ui_accounts_and_stay_private(config_root):
    remember_password("Olena@studio", "secret-1")
    remember_password("admin", "secret-2")
    root = samba_root()
    smbpasswd = (root / "smbpasswd").read_text()
    assert f":{nt_hash('secret-1')}:" in smbpasswd and "secret-1" not in smbpasswd
    usermap = (root / "usermap").read_text()
    assert 'vts20000 = "Olena@studio"' in usermap and 'vts20001 = "admin"' in usermap
    for name in ("smbpasswd", "usermap", "accounts.json", ):
        assert stat.S_IMODE(os.stat(root / name).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(root).st_mode) == 0o700
    # A new password replaces the hash, the unix account stays the same.
    remember_password("Olena@studio", "secret-3")
    assert nt_hash("secret-3") in (root / "smbpasswd").read_text()
    assert 'vts20000 = "Olena@studio"' in (root / "usermap").read_text()
    forget_user("Olena@studio")
    assert "Olena" not in (root / "usermap").read_text()
    assert share_settings()["users"] == ["admin"]


def test_secrets_never_land_in_the_share(config_root, tmp_path, monkeypatch):
    share = tmp_path / "share"
    monkeypatch.setenv("VERTEP_SHARE_ROOT", str(share))
    remember_password("admin", "secret")
    assert samba_root().is_relative_to(config_root)
    assert not share.exists() or not any("smbpasswd" in p.name for p in share.rglob("*"))


def test_sign_in_password_change_and_delete_sync_smb(config_root, monkeypatch):
    from core.first_run import password_hash, save_user
    from core.app import app
    from core.security import set_account_password
    monkeypatch.setenv("ADMIN_PASSWORD", "Admin-pass-9")  # an installation with an administrator
    (config_root / "installation.json").write_text('{"completed_at":"2026-01-01"}', encoding="utf-8")
    save_user("chief", {"role": "admin", "password_hash": password_hash("Initial-pass-1")})
    save_user("editor", {"role": "moderator", "password_hash": password_hash("Editor-pass-1"), "brands": []})
    client = TestClient(app)
    for login in (b"chief:Initial-pass-1", b"editor:Editor-pass-1"):
        basic = base64.b64encode(login).decode()
        assert client.post("/api/session", headers={"Authorization": f"Basic {basic}"}).status_code == 200
    smbpasswd = (samba_root() / "smbpasswd").read_text()
    assert nt_hash("Initial-pass-1") in smbpasswd and nt_hash("Editor-pass-1") in smbpasswd
    # A brand-scoped moderator with no brands sees an empty view, the administrator everything.
    views = (samba_root() / "views").read_text().splitlines()
    assert "vts20000 . ." in views and [line for line in views if line.startswith("vts20001 ")] == ["vts20001 library -"]
    assert set_account_password("chief", "Changed-pass-2")
    assert nt_hash("Changed-pass-2") in (samba_root() / "smbpasswd").read_text()
    forget_user("chief")
    assert "chief" not in (samba_root() / "usermap").read_text()


def test_moderator_view_holds_only_its_brands(config_root):
    from core.first_run import password_hash, save_user
    from core.share_settings import claim_brand_folder, update_role
    save_user("mod", {"role": "moderator", "password_hash": password_hash("x"), "brands": ["brand-a"]})
    remember_password("boss", "Boss-pass-1", "admin")
    remember_password("mod", "Mod-pass-1", "moderator")
    claim_brand_folder("brand-a", "old-name")  # a renamed brand keeps its earlier folder visible
    claim_brand_folder("brand-b", "brand-b")
    # A look-alike name of another brand gets its own folder, never brand-b's.
    assert claim_brand_folder("brand-a", "brand-b") == "brand-b-brand-a"
    views = (samba_root() / "views").read_text().splitlines()
    mod = sorted(line for line in views if line.startswith("vts20001 "))
    assert "vts20001 library/old-name library/old-name" in mod
    assert "vts20001 brands/brand-a assets/brands/brand-a" in mod
    assert "vts20001 library/brand-b-brand-a library/brand-b-brand-a" in mod
    assert "vts20001 library/brand-b library/brand-b" not in mod
    assert not any(" . " in line or "work" in line or "assets/brands/brand-b" in line for line in mod)
    assert "vts20000 . ." in views
    # Brands change without a password: the view follows; a lost role drops the account.
    save_user("mod", {"role": "moderator", "password_hash": password_hash("x"), "brands": ["brand-b"]})
    update_role("mod", "moderator")
    mod = [line for line in (samba_root() / "views").read_text().splitlines() if line.startswith("vts20001 ")]
    assert "vts20001 library/brand-b library/brand-b" in mod
    assert not any("old-name" in line or "assets/brands/brand-a" in line for line in mod)
    update_role("mod", "viewer")
    assert "mod" not in share_settings()["users"]


def test_unknown_role_gets_no_smb_account(config_root):
    remember_password("guest", "Guest-pass-1", "viewer")
    assert share_settings()["users"] == []

def test_update_scope_is_rendered_without_library_claim(config_root):
    from core.share_settings import update_role
    remember_password("mod", "example", "admin")
    update_role("mod", "moderator", brands=["new-brand"])
    assert (samba_root() / "views").read_text().splitlines() == [
        "vts20000 library -", "vts20000 brands/new-brand assets/brands/new-brand"
    ]
    update_role("mod", "moderator", brands=[])
    assert (samba_root() / "views").read_text().splitlines() == ["vts20000 library -"]


def test_samba_removes_legacy_ollama_keys_before_serving(tmp_path):
    import subprocess
    from pathlib import Path

    share = tmp_path / "share"
    ollama = share / "models" / "ollama"
    nested = ollama / "models"
    nested.mkdir(parents=True)
    (ollama / "id_ed25519").touch()
    (nested / "id_ed25519.pub").touch()
    blob = nested / "keep-model"
    blob.touch()
    outside = tmp_path / "outside"
    outside.touch()
    (ollama / "id_ed25519.old").symlink_to(outside)

    entrypoint = (Path(__file__).resolve().parents[1] / "docker/samba/entrypoint.sh").read_text()
    cleanup = entrypoint.split("# Only model data", 1)[1].split("cat > /etc/samba/smb.conf", 1)[0]
    cleanup = cleanup.split("\n", 1)[1]
    subprocess.run(["sh", "-ec", 'SHARE="$1"\n' + cleanup, "clean-ollama", str(share)], check=True)
    assert not list(ollama.rglob("id_ed25519*"))
    assert blob.is_file() and outside.is_file()
    assert "veto files = /.vertep/id_ed25519*/" in entrypoint
