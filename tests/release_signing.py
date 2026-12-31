"""Signed release payloads for update tests: the host installs only files its trust key covers (#681)."""

import base64
import hashlib
import json
import shutil
from functools import cache
from pathlib import Path

HOST_SCRIPTS = ("vertep", "release-layout.py", "safe-extract.py", "update-runtime-env.py", "host-launcher.py",
                "update-agent.py", "startup-recovery.py", "apply-deployment.py")


@cache
def signing_key():
    from cryptography.hazmat.primitives.asymmetric import rsa

    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def copy_host_files(root: Path, payload: Path) -> None:
    """The host scripts and the whole core package, as build-runtime-bundle.py ships them."""
    (payload / "scripts").mkdir(parents=True)
    for name in HOST_SCRIPTS:
        shutil.copyfile(root / "scripts" / name, payload / "scripts" / name)
    # The real one records the installation for `vertep remove` and needs root; removal has its own tests.
    (payload / "scripts/remove-vertep.py").write_text("print('recorded')\n", encoding="utf-8")
    # apply-deployment.py imports these on the host.
    for name in ("adapters/__init__.py", "adapters/comfyui_runtime.py",
                 "worker/__init__.py", "worker/application_container.py"):
        (payload / name).parent.mkdir(exist_ok=True)
        shutil.copyfile(root / name, payload / name)
    shutil.copytree(root / "core", payload / "core", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def sign_payload(payload: Path, images: dict | None = None) -> None:
    """Write (or refresh after a change) the signed manifest with the full file inventory."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    target = payload / "manifest.json"
    if images is None:
        images = json.loads(target.read_text(encoding="utf-8"))["images"]
    target.unlink(missing_ok=True)
    manifest = {
        "schema": 2, "product": "vertep", "images": images,
        "version": (payload / "VERSION").read_text(encoding="utf-8").strip(),
        "deployment": json.loads((payload / "config/deployment-services.json").read_text(encoding="utf-8")),
        "files": {path.relative_to(payload).as_posix(): {
            "size": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            for path in payload.rglob("*") if path.is_file()}}
    signed = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    manifest["signature"] = base64.b64encode(
        signing_key().sign(signed, padding.PKCS1v15(), hashes.SHA256())).decode()
    target.write_text(json.dumps(manifest), encoding="utf-8")
