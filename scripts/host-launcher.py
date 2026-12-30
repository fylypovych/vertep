#!/usr/bin/env python3
"""Independent host entry point and durable runtime publication.

The flat host mirrors the signed, immutable release. Never open a destination
for writing: a power loss must leave either its old bytes or its new bytes.
The independent CLI and boot guard refuse mixed or damaged runtime files.
"""
from __future__ import annotations

import argparse
import base64
import errno
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path, PurePosixPath

VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){2,3}")
HASH = re.compile(r"[a-f0-9]{64}")


def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def make_directory(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"host directory is a symlink: {path}")
    if path.is_dir():
        return
    make_directory(path.parent)
    path.mkdir(mode=0o750)
    fsync_dir(path.parent)


def regular(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def matches(path: Path, entry: dict) -> bool:
    return (regular(path) and path.stat().st_size == entry["size"]
            and hashlib.sha256(path.read_bytes()).hexdigest() == entry["sha256"])


def atomic_write(target: Path, data: bytes, mode: int) -> None:
    make_directory(target.parent)
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise ValueError(f"unsafe host file destination: {target}")
    old = target.stat() if target.exists() else None
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".host-sync-", delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(data)
            output.flush()
            if old and (old.st_uid, old.st_gid) != (os.geteuid(), os.getegid()):
                os.fchown(output.fileno(), old.st_uid, old.st_gid)
            os.fchmod(output.fileno(), mode)
            os.fsync(output.fileno())
            os.replace(temporary, target)
            fsync_dir(target.parent)
        finally:
            temporary.unlink(missing_ok=True)


def atomic_link(target: Path, destination: Path) -> None:
    make_directory(destination.parent)
    with tempfile.TemporaryDirectory(prefix=".host-link-", dir=destination.parent) as folder:
        temporary = Path(folder) / "link"
        temporary.symlink_to(target)
        os.replace(temporary, destination)
        fsync_dir(destination.parent)


def _manifest(root: Path, release: Path) -> dict:
    """Check authenticity against the existing installation's pinned trust key.

    Installed releases may be older than a manifest's download validity window;
    the signature and artifact hashes must still match. No key from the release
    being repaired is accepted as its own authority.
    """
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    if not regular(release / "manifest.json"):
        raise ValueError("signed release manifest is missing")
    document = json.loads((release / "manifest.json").read_text(encoding="utf-8"))
    signature = base64.b64decode(document.pop("signature"), validate=True)
    configured_key = os.getenv("UPDATE_PUBLIC_KEY")
    if not configured_key and regular(root / ".env"):
        # Match the configured update trust anchor without sourcing shell
        # expressions or executing anything from the environment file.
        for line in (root / ".env").read_text(encoding="utf-8").splitlines():
            if line.startswith("UPDATE_PUBLIC_KEY="):
                configured_key = line.split("=", 1)[1].strip().strip(chr(34) + chr(39))
    key = Path(configured_key or root / "installer/update-public.pem")
    if key.is_dir():
        key_id = document.get("key_id")
        if not isinstance(key_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", key_id):
            raise ValueError("invalid installed release signing key identifier")
        key = key / (key_id + ".pem")
    if not regular(key):
        raise ValueError("installed release trust key is missing")
    public_key = serialization.load_pem_public_key(key.read_bytes())
    public_key.verify(signature, json.dumps(document, sort_keys=True, separators=(",", ":"),
                                           ensure_ascii=False).encode(), padding.PKCS1v15(), hashes.SHA256())
    version = document.get("version")
    if (document.get("schema") != 2 or document.get("product") != "vertep"
            or not isinstance(version, str) or not VERSION.fullmatch(version)
            or not regular(release / "VERSION")
            or (release / "VERSION").read_text().strip() != version
            or (release != root and release.name != version)):
        raise ValueError("signed host release version is invalid")
    return document


def _host_path(relative: str) -> bool:
    return (relative == "VERSION" or relative.startswith(("scripts/", "core/"))
            or relative in ("worker/__init__.py", "worker/application_container.py",
                            "adapters/__init__.py", "adapters/comfyui_runtime.py"))


def _safe_path(base: Path, name: str) -> Path:
    relative = PurePosixPath(name)
    if (relative.is_absolute() or not relative.parts or ".." in relative.parts
            or "." in relative.parts or "\\" in name):
        raise ValueError("unsafe signed host artifact name")
    path = base
    for part in relative.parts:
        path = path / part
        if path.is_symlink():
            raise ValueError(f"unexpected symlink in host runtime: {name}")
    return path


def host_inventory(root: Path, release: Path) -> dict:
    document = _manifest(root, release)
    files = document.get("files")
    if not isinstance(files, dict):
        raise ValueError("signed release file inventory is missing")
    selected = {name: entry for name, entry in files.items() if _host_path(name)}
    for required in ("VERSION", "scripts/vertep", "scripts/update-agent.py",
                     "scripts/startup-recovery.py", "scripts/release-layout.py",
                     "scripts/remove-vertep.py"):
        if required not in selected or selected[required].get("size", 0) <= 0:
            raise ValueError(f"missing required signed host artifact: {required}")
    for name, entry in selected.items():
        if (not isinstance(entry, dict) or type(entry.get("size")) is not int
                or entry["size"] < 0 or not HASH.fullmatch(str(entry.get("sha256", "")))
                or not matches(_safe_path(release, name), entry)):
            raise ValueError(f"verified release host artifact is damaged: {name}")
    return selected


def active_release(root: Path) -> Path:
    current = root / "current"
    if not current.is_symlink():
        if current.exists():
            raise ValueError("current is not a release link")
        return root
    release = current.resolve(strict=True)
    if (release.parent != root / "releases" or not VERSION.fullmatch(release.name)
            or not regular(release / ".release.json")):
        raise ValueError("invalid active release directory")
    metadata = json.loads((release / ".release.json").read_text(encoding="utf-8"))
    if metadata.get("version") != release.name:
        raise ValueError("active release metadata differs from release directory")
    return release


def check_host(root: Path, repair: bool = False) -> None:
    release = active_release(root)
    inventory = host_inventory(root, release)
    mismatches = [name for name, entry in inventory.items()
                  if not matches(_safe_path(root, name), entry)]
    if not mismatches:
        return
    if not repair or release == root:
        raise ValueError("host runtime does not match signed release: "
                         + ", ".join(mismatches[:12])
                         + "; re-run verified bootstrap or startup recovery")
    publish_host(root, release, inventory)


def publish_host(root: Path, release: Path, inventory: dict | None = None) -> None:
    # Validate every input before publishing even one file. This can only copy
    # bytes authenticated by the existing installation's signed manifest.
    inventory = host_inventory(root, release) if inventory is None else inventory
    if release != active_release(root):
        raise ValueError("host publication source is not the active release")
    for name in sorted(inventory, key=lambda item: (item == "VERSION", item)):
        source = _safe_path(release, name)
        target = _safe_path(root, name)
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != inventory[name]["sha256"]:
            raise ValueError(f"verified source changed during host publication: {name}")
        mode = 0o750 if name.startswith("scripts/") else 0o640
        if matches(target, inventory[name]) and stat.S_IMODE(target.stat().st_mode) == mode:
            continue
        atomic_write(target, data, mode)
    if release != active_release(root):
        raise ValueError("active release changed during host publication")
    for name, entry in inventory.items():
        if not matches(_safe_path(root, name), entry):
            raise ValueError(f"host publication verification failed: {name}")


def install_cli_link(root: Path, destination: Path = Path("/usr/local/bin/vertep"),
                     *, bootstrap: bool = False) -> None:
    target = root / "scripts/host-launcher.py"
    if not regular(target):
        raise ValueError("independent host launcher is missing")
    # During ordinary update only replace the exact old owned symlink; never
    # touch a foreign installation, arbitrary PATH executable or test host.
    if not bootstrap and not (destination.is_symlink()
                               and os.readlink(destination) in (str(root / "scripts/vertep"), str(target))):
        return
    if destination.is_symlink() and os.readlink(destination) == str(target):
        return
    try:
        atomic_link(target, destination)
    except OSError as error:
        # Older systemd updates cannot write /usr/local. Keep their existing
        # owned link and install boot preflights before legacy flat copies;
        # bootstrap can switch to the independent link without widening sandbox.
        if bootstrap or error.errno not in (errno.EROFS, errno.EACCES, errno.EPERM):
            raise
        print("Vertep: existing CLI link retained by systemd sandbox; boot preflight will verify host runtime",
              file=sys.stderr)


def install_boot_preflights(root: Path, release: Path, system: Path = Path("/etc/systemd/system")) -> None:
    document = _manifest(root, release)
    for name in ("vertep-update.service", "vertep-startup-recovery.service"):
        target = system / name
        # Don't install new system units from a pure runtime/data fixture or
        # overwrite units belonging to any other installation.
        if not regular(target) or f"WorkingDirectory={root}" not in target.read_text(encoding="utf-8").splitlines():
            continue
        entry = document["files"].get(name)
        source = release / name
        if entry is None or not matches(source, entry):
            raise ValueError(f"boot preflight unit is not signed: {name}")
        atomic_write(target, source.read_bytes().replace(b"@VERTEP_ROOT@", os.fsencode(root)), 0o644)


def main(argv: list[str]) -> int:
    # Executed via symlink from /usr/local/bin: root is the installed launcher.
    root = Path(__file__).resolve().parents[1]
    command = argv[0] if argv else ""
    if command in {"-h", "--help"}:
        print("Vertep host runtime guard: verify installed runtime before running vertep; "
              "--check ROOT, --repair ROOT, --sync ROOT RELEASE")
        return 0
    if command in {"--check", "--repair", "--sync", "--install-cli", "--unit"}:
        parser = argparse.ArgumentParser()
        parser.add_argument("command", choices=["check", "repair", "sync", "install-cli", "unit"])
        parser.add_argument("root", type=Path)
        parser.add_argument("paths", nargs="*", type=Path)
        args = parser.parse_args([command[2:], *argv[1:]])
        root = args.root.resolve()
        if args.command == "sync":
            publish_host(root, args.paths[0].resolve())
        elif args.command == "install-cli":
            install_cli_link(root, args.paths[0] if args.paths else Path("/usr/local/bin/vertep"), bootstrap=True)
        elif args.command == "unit":
            source, destination = args.paths
            atomic_write(destination, source.read_bytes().replace(b"@VERTEP_ROOT@", os.fsencode(root)), 0o644)
        else:
            check_host(root, repair=args.command == "repair")
        return 0
    check_host(root)
    script = root / "scripts/vertep"
    os.execv("/bin/bash", ["/bin/bash", str(script), *argv])
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except Exception as error:
        # Never mistake an empty or corrupt host executable for a successful command.
        print(f"Vertep host runtime blocked: {type(error).__name__}: {error}", file=sys.stderr)
        raise SystemExit(1)
