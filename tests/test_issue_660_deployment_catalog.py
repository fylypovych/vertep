"""Regression for A55: the current/config symlink must not select stale service metadata."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.name != "posix", reason="host layout requires POSIX symlinks")
CATALOG = "config/deployment-services.json"
IMMUTABLE = "runtime/deployment-services.json"


def _metadata(data):
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _layout(*args):
    return subprocess.run([sys.executable, str(ROOT / "scripts/release-layout.py"), *map(str, args)],
                          check=True, capture_output=True, text=True)


def _payload(tmp_path, version, inventory, *, immutable):
    payload = tmp_path / version
    (payload / "config").mkdir(parents=True)
    (payload / "scripts").mkdir()
    shutil.copyfile(ROOT / "scripts/update-runtime-env.py", payload / "scripts/update-runtime-env.py")
    (payload / "VERSION").write_text(version + "\n")
    (payload / CATALOG).write_bytes(inventory)
    if immutable:
        (payload / "runtime").mkdir()
        (payload / IMMUTABLE).write_bytes(inventory)
    files = {path.relative_to(payload).as_posix(): _metadata(path.read_bytes())
             for path in payload.rglob("*") if path.is_file()}
    manifest = {
        "schema": 2, "version": version, "files": files, "deployment": json.loads(inventory),
        "images": {"comfyui": {"reference": "ghcr.io/fylypovych/vertep-comfyui:" + version,
                              "digest": "sha256:" + "1" * 64}},
    }
    # The helper's normal caller already verifies the package signature. Use
    # a real signed manifest here too, with a disposable signing key.
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from core.release_contract import sign_release_contract
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_path = tmp_path / f"{version}.pem"
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    (payload / "manifest.json").write_text(json.dumps(sign_release_contract(manifest, key_path), indent=2))
    (payload / "SHA256SUMS").write_text("".join(
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(payload).as_posix()}\n"
        for path in sorted(payload.rglob("*")) if path.is_file() and path.name != "SHA256SUMS"))
    return payload


def _prepare(base, payload, version):
    _layout("prepare", base, f"{payload}::{version}")
    _layout("activate", base, version)


def _check(base):
    return subprocess.run(["sha256sum", "--quiet", "-c", "SHA256SUMS"], cwd=base / "current",
                          capture_output=True, text=True)


@pytest.fixture
def appliance(tmp_path):
    base = tmp_path / "host"
    (base / "config").mkdir(parents=True)
    (base / ".env").write_text("VERTEP_VERSION=0.0.6.39\nGPU_VENDOR=none\nLOCAL_OPERATOR=keep\n")
    (base / "config" / "operator-settings.json").write_bytes(b'{"keep": true}\n')
    (base / "config" / "secret").write_bytes(b"keep")
    signed = (ROOT / CATALOG).read_bytes()
    stale_dict = json.loads(signed)
    stale_dict["core"].extend(["dispatcher", "scheduler"])
    stale = (json.dumps(stale_dict) + "\n").encode()
    (base / CATALOG).write_bytes(stale)
    return base, signed, stale


def test_old_updater_inode_test_reproduces_failure_then_incoming_bridge_repairs_and_rolls_back(
    tmp_path, appliance,
):
    base, signed, stale = appliance
    # Native 0.0.6.39 signed artifact, but its shared file was left stale by
    # a 0.0.6.36 launcher. Exactly the A55 report's legacy layout.
    old = _payload(tmp_path, "0.0.6.39", signed, immutable=False)
    _prepare(base, old, "0.0.6.39")
    assert _check(base).returncode == 1
    assert (base / "current" / CATALOG).samefile(base / CATALOG)
    # This is why the installed launcher's ! -ef / install branch never ran.
    old_condition = subprocess.run(
        ["bash", "-c", '[[ ! "$1" -ef "$2" ]]', "_", str(base / "current" / CATALOG),
         str(base / CATALOG)])
    assert old_condition.returncode == 1
    assert (base / CATALOG).read_bytes() == stale

    # An incoming release with a genuinely different byte-level catalog
    # must replace the exact shared file, without replacing the shared dir.
    current_inventory = json.loads(signed)
    current_inventory["execution"]["core"]["label"] = "Core 6.40"
    new_bytes = (json.dumps(current_inventory, indent=2) + "\n").encode()
    new = _payload(tmp_path, "0.0.6.40", new_bytes, immutable=True)
    _prepare(base, new, "0.0.6.40")
    # Actual old launcher entry point, at scripts/vertep after activate and
    # before sync_release_metadata or any container restart.
    subprocess.run([sys.executable, str(base / "current/scripts/update-runtime-env.py"),
                    str(base / ".env"), str(base / "current/manifest.json"), "0.0.6.40"], check=True)
    assert (base / CATALOG).read_bytes() == new_bytes
    assert (base / "current" / CATALOG).samefile(base / CATALOG)
    assert _check(base).returncode == 0
    assert (base / "config/operator-settings.json").read_bytes() == b'{"keep": true}\n'
    assert (base / "config/secret").read_bytes() == b"keep"
    assert "LOCAL_OPERATOR=keep" in (base / ".env").read_text()
    assert not (base / "current" / IMMUTABLE).is_symlink()
    cached = base / "config/update/deployment-catalogs/0.0.6.39.json"
    assert cached.read_bytes() == signed

    # scripts/vertep rollback calls this installed host updater before copying
    # the previous release's executors. The legacy signed bytes are restored,
    # not the stale copy from the old mutable config backup.
    _layout("rollback", base)
    installed_updater = base / "scripts/update-runtime-env.py"
    assert installed_updater.is_file()
    subprocess.run([sys.executable, str(installed_updater), "--sync-host-worker",
                    str(base), str(base / "current")], check=True)
    assert (base / CATALOG).read_bytes() == signed
    assert _check(base).returncode == 0
    assert (base / "config/operator-settings.json").read_bytes() == b'{"keep": true}\n'


def test_legacy_recovery_uses_cached_package_for_nonstandard_json_format(tmp_path, appliance):
    base, _, stale = appliance
    # A previous signed file with a different layout cannot be reconstructed
    # by the historical pretty-printer; recover exact bytes from the archive.
    old_bytes = (json.dumps(json.loads(stale), sort_keys=True, indent=4) + "\n").encode()
    old = _payload(tmp_path, "0.0.6.38", old_bytes, immutable=False)
    _prepare(base, old, "0.0.6.38")
    package = base / "config/update/packages/vertep-0.0.6.38.tar.gz"
    package.parent.mkdir(parents=True)
    with tarfile.open(package, "w:gz") as archive:
        archive.add(old, arcname=".")
    subprocess.run([sys.executable, str(ROOT / "scripts/update-runtime-env.py"), "--sync-host-worker",
                    str(base), str(base / "current")], check=True)
    assert _check(base).returncode == 0
    assert (base / CATALOG).read_bytes() == old_bytes


def test_rejects_tampered_signed_duplicate_before_mutating_host(tmp_path, appliance):
    base, signed, stale = appliance
    new = _payload(tmp_path, "0.0.6.40", signed, immutable=True)
    _prepare(base, new, "0.0.6.40")
    (base / "current" / IMMUTABLE).write_bytes(b'{}')
    result = subprocess.run([sys.executable, str(base / "current/scripts/update-runtime-env.py"),
                             str(base / ".env"), str(base / "current/manifest.json"), "0.0.6.40"],
                            capture_output=True, text=True)
    assert result.returncode != 0 and "checksum mismatch" in result.stderr
    assert (base / CATALOG).read_bytes() == stale
    assert not (base / "scripts/update-runtime-env.py").exists()
    assert "VERTEP_VERSION=0.0.6.39" in (base / ".env").read_text()


def test_prefetch_does_not_change_live_catalog(tmp_path, appliance):
    base, signed, stale = appliance
    staged = _payload(tmp_path, "0.0.6.40", signed, immutable=True)
    copy = tmp_path / ".prefetch.env"
    shutil.copyfile(base / ".env", copy)
    subprocess.run([sys.executable, str(staged / "scripts/update-runtime-env.py"),
                    str(copy), str(staged / "manifest.json"), "0.0.6.40"], check=True)
    assert (base / CATALOG).read_bytes() == stale
    assert "VERTEP_VERSION=0.0.6.40" in copy.read_text()


def test_legacy_recovery_refuses_unmatched_old_bytes(tmp_path, appliance):
    base, signed, stale = appliance
    old_bytes = (json.dumps(json.loads(signed), sort_keys=True, indent=4) + "\n").encode()
    old = _payload(tmp_path, "0.0.6.38", old_bytes, immutable=False)
    _prepare(base, old, "0.0.6.38")
    result = subprocess.run([sys.executable, str(ROOT / "scripts/update-runtime-env.py"),
                             "--sync-host-worker", str(base), str(base / "current")],
                            capture_output=True, text=True)
    assert result.returncode != 0 and "cannot recover the signed deployment catalog" in result.stderr
    assert (base / CATALOG).read_bytes() == stale


def test_new_releases_rollback_from_independent_signed_copy(tmp_path, appliance):
    base, signed, _ = appliance
    for version, data in (("0.0.6.40", signed), ("0.0.6.41", signed + b"\n")):
        payload = _payload(tmp_path, version, data, immutable=True)
        _prepare(base, payload, version)
        subprocess.run([sys.executable, str(base / "current/scripts/update-runtime-env.py"),
                        str(base / ".env"), str(base / "current/manifest.json"), version], check=True)
        assert _check(base).returncode == 0
    assert (base / CATALOG).read_bytes() == signed + b"\n"
    _layout("rollback", base)
    subprocess.run([sys.executable, str(base / "scripts/update-runtime-env.py"), "--sync-host-worker",
                    str(base), str(base / "current")], check=True)
    assert (base / CATALOG).read_bytes() == signed
    assert _check(base).returncode == 0


def test_release_adopted_without_its_runtime_copy_updates_and_rolls_back(tmp_path, appliance):
    """A flat bootstrap install of 0.0.6.41-0.0.6.44 enters releases/ without runtime/."""
    base, signed, _ = appliance
    flat = _payload(tmp_path, "0.0.6.44", signed, immutable=True)
    (flat / IMMUTABLE).unlink()
    _prepare(base, flat, "0.0.6.44")
    (base / CATALOG).write_bytes(signed)
    # bootstrap rerun: scripts/update-runtime-env.py of the incoming release
    subprocess.run([sys.executable, str(ROOT / "scripts/update-runtime-env.py"), "--preserve-deployment-catalog",
                    str(base), str(base / "current")], check=True)
    assert (base / "config/update/deployment-catalogs/0.0.6.44.json").read_bytes() == signed

    _prepare(base, _payload(tmp_path, "0.0.6.46", signed + b"\n", immutable=True), "0.0.6.46")
    subprocess.run([sys.executable, str(base / "current/scripts/update-runtime-env.py"),
                    str(base / ".env"), str(base / "current/manifest.json"), "0.0.6.46"], check=True)
    assert (base / CATALOG).read_bytes() == signed + b"\n"
    _layout("rollback", base)
    subprocess.run([sys.executable, str(base / "scripts/update-runtime-env.py"), "--sync-host-worker",
                    str(base), str(base / "current")], check=True)
    assert (base / CATALOG).read_bytes() == signed


def test_builder_carries_identical_signed_immutable_catalog(tmp_path):
    spec = importlib.util.spec_from_file_location("runtime_builder_660", ROOT / "scripts/build-runtime-bundle.py")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from core.deployment_plan import deployment_services
    inventory = deployment_services(ROOT / CATALOG)
    services = set(inventory["core"]) | set(inventory["worker"]) | {
        service for group in inventory["modules"].values() for service in group
    }
    images = tmp_path / "image-lock.json"
    images.write_text(json.dumps({name: {"reference": f"ghcr.io/fylypovych/vertep/{name}",
                                         "digest": "sha256:" + "1" * 64, "platforms": ["linux/amd64"]}
                                for name in services}))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = tmp_path / "signing.pem"
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    bundle = builder.build(ROOT, tmp_path / "bundle", (ROOT / "VERSION").read_text().strip(),
                           640, images, private, "a" * 40)
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest["files"][CATALOG] == manifest["files"][IMMUTABLE]
    assert (bundle / CATALOG).read_bytes() == (bundle / IMMUTABLE).read_bytes()
    assert subprocess.run(["sha256sum", "--quiet", "-c", "SHA256SUMS"], cwd=bundle,
                          capture_output=True).returncode == 0

    # Even if the file is independently signed, the release contract must not
    # permit a different immutable inventory than the shared config inventory.
    from core.release_contract import validate_release_contract
    manifest["files"][IMMUTABLE] = _metadata(b"different")
    with pytest.raises(ValueError, match="Immutable deployment inventory"):
        validate_release_contract(manifest)
