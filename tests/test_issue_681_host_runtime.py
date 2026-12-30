"""Regression: durable flat host mirror and independent signed CLI guard (#681)."""
import base64
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

REPO = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.name == "nt", reason="Linux host runtime")


def module(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / name)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


@pytest.fixture
def appliance(tmp_path):
    guard = module("host-launcher.py")
    layout = module("release-layout.py")
    root = tmp_path / "host"
    root.mkdir()
    (root / "scripts").mkdir()
    shutil.copyfile(REPO / "scripts/host-launcher.py", root / "scripts/host-launcher.py")
    (root / "scripts/host-launcher.py").chmod(0o750)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    trust = root / "installer/update-public.pem"
    trust.parent.mkdir()
    trust.write_bytes(key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    payload = tmp_path / "payload"
    (payload / "scripts").mkdir(parents=True)
    (payload / "core").mkdir()
    (payload / "VERSION").write_text("0.0.6.68\n")
    for name in ("update-agent.py", "startup-recovery.py", "release-layout.py", "host-health.py"):
        (payload / "scripts" / name).write_text("#!/usr/bin/env python3\nprint('healthy')\n")
    # The actual shell CLI delegates remove to a test consumer. Its output
    # models the dry-run plan, rather than touching any real Docker resources.
    shutil.copyfile(REPO / "scripts/vertep", payload / "scripts/vertep")
    (payload / "scripts/remove-vertep.py").write_text(
        "import sys\nassert '--dry-run' in sys.argv\nprint('valid dry-run plan')\n")
    shutil.copyfile(REPO / "scripts/host-launcher.py", payload / "scripts/host-launcher.py")
    (payload / "core/critical.py").write_text("VALUE = 1\n")
    records = {p.relative_to(payload).as_posix(): {
        "size": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
        for p in payload.rglob("*") if p.is_file()}
    manifest = {"schema": 2, "product": "vertep", "version": "0.0.6.68", "files": records}
    signed = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    manifest["signature"] = base64.b64encode(key.sign(signed, padding.PKCS1v15(), hashes.SHA256())).decode()
    (payload / "manifest.json").write_text(json.dumps(manifest))
    release = layout.prepare(root, payload, "0.0.6.68")
    layout.activate(root, release.name)
    guard.publish_host(root, release)
    cli = tmp_path / "bin/vertep"
    guard.install_cli_link(root, cli, bootstrap=True)
    return guard, root, release, cli


def test_atomic_write_interrupted_before_rename_keeps_old_bytes(tmp_path, monkeypatch):
    guard = module("host-launcher.py")
    target = tmp_path / "script"
    target.write_bytes(b"old")
    original_replace = guard.os.replace

    def powerloss(src, dst):
        if dst == target:
            raise OSError("simulated power loss")
        return original_replace(src, dst)

    monkeypatch.setattr(guard.os, "replace", powerloss)
    with pytest.raises(OSError, match="power loss"):
        guard.atomic_write(target, b"new", 0o750)
    assert target.read_bytes() == b"old"
    assert not list(tmp_path.glob(".host-sync-*"))


def test_cli_blocks_zero_and_truncated_files_then_startup_repairs(appliance):
    guard, root, release, cli = appliance
    command = [str(cli), "remove", "--dry-run", "--scope", "keep-backups", "--backup", "none"]
    # Model the #664 power loss during VERIFYING, without accessing Docker.
    (root / "VERSION").write_bytes(b"")
    (root / "scripts/vertep").write_bytes(b"")
    (root / "scripts/update-agent.py").write_bytes(b"# truncated")
    (root / "scripts/startup-recovery.py").write_bytes(b"")
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode != 0
    assert "host runtime blocked" in result.stderr and "scripts/vertep" in result.stderr
    assert result.stdout == ""
    repair = subprocess.run([str(root / "scripts/host-launcher.py"), "--repair", str(root)],
                            capture_output=True, text=True)
    assert repair.returncode == 0, repair.stderr
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "valid dry-run plan" in result.stdout
    for name in ("VERSION", "scripts/vertep", "scripts/update-agent.py", "scripts/startup-recovery.py"):
        assert hashlib.sha256((root / name).read_bytes()).digest() == hashlib.sha256((release / name).read_bytes()).digest()


def test_repair_refuses_corrupt_or_untrusted_release(appliance):
    guard, root, release, cli = appliance
    flat = root / "scripts/vertep"
    flat.write_bytes(b"")
    (release / "scripts/vertep").write_bytes(b"malicious replacement")
    result = subprocess.run([str(root / "scripts/host-launcher.py"), "--repair", str(root)],
                            capture_output=True, text=True)
    assert result.returncode != 0 and "verified release host artifact is damaged" in result.stderr
    assert flat.read_bytes() == b""


def test_boot_guard_refuses_tampered_signature(appliance):
    guard, root, release, cli = appliance
    document = json.loads((release / "manifest.json").read_text())
    document["files"]["scripts/vertep"]["sha256"] = "0" * 64
    (release / "manifest.json").write_text(json.dumps(document))
    result = subprocess.run([str(cli), "remove", "--dry-run"], capture_output=True, text=True)
    assert result.returncode != 0 and "InvalidSignature" in result.stderr


def test_interrupted_host_publication_rejects_mixed_set_and_can_be_repaired(appliance, monkeypatch):
    guard, root, release, cli = appliance
    first = root / "core/critical.py"
    second = root / "scripts/host-health.py"
    first.write_bytes(b"old first")
    second.write_bytes(b"old second")
    write = guard.atomic_write

    def stop_after_first(target, data, mode):
        if target == second:
            raise OSError("injected interruption")
        return write(target, data, mode)

    monkeypatch.setattr(guard, "atomic_write", stop_after_first)
    with pytest.raises(OSError, match="injected interruption"):
        guard.publish_host(root, release)
    assert first.read_bytes() == (release / "core/critical.py").read_bytes()
    assert second.read_bytes() == b"old second"
    with pytest.raises(ValueError, match="host runtime does not match signed release"):
        guard.check_host(root)
    monkeypatch.setattr(guard, "atomic_write", write)
    guard.check_host(root, repair=True)
    guard.check_host(root)
