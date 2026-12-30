#!/usr/bin/env python3
"""Atomically switch managed image references while preserving appliance secrets."""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


IMAGE_KEYS = {
    "proxy": "VERTEP_PROXY_IMAGE",
    "web-ui": "VERTEP_WEB_UI_IMAGE",
    "core": "VERTEP_CORE_IMAGE",
    "license-manager": "VERTEP_LICENSE_MANAGER_IMAGE",
    "certificate-manager": "VERTEP_CERTIFICATE_MANAGER_IMAGE",
    "worker": "VERTEP_WORKER_IMAGE",
    "tts": "VERTEP_TTS_IMAGE",
    "publisher-worker": "VERTEP_PUBLISHER_WORKER_IMAGE",
    "backup-service": "VERTEP_BACKUP_SERVICE_IMAGE",
    "postgres": "VERTEP_POSTGRES_IMAGE",
    "redis": "VERTEP_REDIS_IMAGE",
    "ollama": "VERTEP_OLLAMA_IMAGE",
    "monitoring": "VERTEP_MONITORING_IMAGE",
    "node-exporter": "VERTEP_NODE_EXPORTER_IMAGE",
    "grafana": "VERTEP_GRAFANA_IMAGE",
    "log-store": "VERTEP_LOG_STORE_IMAGE",
    "log-collector": "VERTEP_LOG_COLLECTOR_IMAGE",
    "samba": "VERTEP_SAMBA_IMAGE",
    "update-agent": "VERTEP_UPDATE_AGENT_IMAGE",
    "moneyprinter": "VERTEP_MONEYPRINTER_IMAGE",
    "stt": "VERTEP_STT_IMAGE",
    "lora-trainer": "VERTEP_LORA_TRAINER_IMAGE",
    "musetalk": "VERTEP_MUSETALK_IMAGE",
}


def read_env(path: Path) -> tuple[list[str], dict[str, str]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    values = {}
    for line in lines:
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key] = value
    return lines, values


def sync_host_worker(root: Path, release: Path) -> None:
    """Install only the Worker files imported by the host deployment executor."""
    source = release / "worker"
    files = [source / name for name in ("__init__.py", "application_container.py")]
    if source.is_symlink() or any(path.is_symlink() for path in files):
        raise ValueError("invalid symlink in host Worker runtime")
    if all(not path.exists() for path in files):
        return  # rollback to a legacy bundle without a host Worker runtime
    if not all(path.is_file() for path in files):
        raise ValueError("incomplete host Worker runtime")
    target = root / "worker"
    if target.is_symlink():
        raise ValueError("host Worker directory must not be a symlink")
    target.mkdir(mode=0o750, exist_ok=True)
    for path in files:
        destination = target / path.name
        if not destination.is_symlink() and destination.exists() and destination.samefile(path):
            continue
        _write_host_file(destination, path.read_bytes())



# Older release-layout.py discarded all packaged config/ files in favor of a
# shared symlink. The immutable duplicate shipped by new bundles survives it.
CATALOG = "config/deployment-services.json"
IMMUTABLE_CATALOG = "runtime/deployment-services.json"


def _catalog_manifest(release: Path) -> tuple[dict, dict | None]:
    manifest_path = release / "manifest.json"
    if not manifest_path.is_file():
        if (release / "SHA256SUMS").is_file():
            raise ValueError("signed release manifest is missing")
        return {}, None   # historical flat rollback without a native contract
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    metadata = manifest.get("files", {}).get(CATALOG)
    if metadata is None and manifest.get("schema") != 2:
        return manifest, None  # pre-native release descriptor
    if (not isinstance(metadata, dict)
            or not isinstance(metadata.get("sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", metadata["sha256"])
            or type(metadata.get("size")) is not int or metadata["size"] < 1):
        raise ValueError("signed deployment catalog metadata is missing or invalid")
    version_file = release / "VERSION"
    if not version_file.is_file() or version_file.read_text(encoding="utf-8").strip() != manifest.get("version"):
        raise ValueError("deployment catalog manifest version mismatch")
    return manifest, metadata


def _catalog_valid(data: bytes, metadata: dict, manifest: dict) -> bool:
    if len(data) != metadata["size"] or hashlib.sha256(data).hexdigest() != metadata["sha256"]:
        return False
    try:
        return json.loads(data) == manifest["deployment"]
    except (ValueError, KeyError):
        return False


def _legacy_format(data, level=0) -> str:
    """The literal indentation used by pre-0.0.6.40 deployment inventories.

    This is only a way to recover the original bytes from the signed manifest;
    never use the reconstruction unless its exact signed SHA256 matches.
    """
    if isinstance(data, dict) and level < 2:
        indent = "  " * level
        return "{\n" + ",\n".join(
            indent + "  " + json.dumps(key, ensure_ascii=False) + ": " + _legacy_format(value, level + 1)
            for key, value in data.items()
        ) + "\n" + indent + "}"
    return json.dumps(data, ensure_ascii=False)


def _cached_catalog(root: Path, version: str) -> Path:
    return root / "config/update/deployment-catalogs" / f"{version}.json"


def _recover_catalog(root: Path, release: Path, manifest: dict, metadata: dict) -> bytes:
    version = manifest.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", version):
        raise ValueError("invalid deployment catalog version")
    immutable = release / IMMUTABLE_CATALOG
    # A flat bootstrap install adopted into releases/ by an older launcher lost its runtime/
    # copy: recover it like a legacy one, still only bytes matching the signed hash.
    if IMMUTABLE_CATALOG in manifest["files"] and (immutable.exists() or immutable.is_symlink()):
        if (manifest["files"][IMMUTABLE_CATALOG] != metadata or immutable.is_symlink()
                or not immutable.is_file()):
            raise ValueError("signed immutable deployment catalog is missing or invalid")
        data = immutable.read_bytes()
        if not _catalog_valid(data, metadata, manifest):
            raise ValueError("immutable deployment catalog checksum mismatch")
        return data

    # Legacy installation: a correct shared file or a copy preserved before
    # switching is sufficient. Neither a stale file nor an arbitrary cache is
    # accepted: each candidate must match this release's signed byte hash.
    for path in (release / CATALOG, _cached_catalog(root, version)):
        if path.is_file() and not path.is_symlink():
            data = path.read_bytes()
            if _catalog_valid(data, metadata, manifest):
                return data
    package = root / "config/update/packages" / f"vertep-{version}.tar.gz"
    if package.is_file() and not package.is_symlink():
        try:
            with tarfile.open(package, "r:gz") as archive:
                for member in archive:
                    if not member.isfile() or member.size != metadata["size"]:
                        continue
                    if Path(member.name).parts[-2:] != tuple(Path(CATALOG).parts):
                        continue
                    source = archive.extractfile(member)
                    if source is not None:
                        with source:
                            data = source.read()
                        if _catalog_valid(data, metadata, manifest):
                            return data
        except (OSError, EOFError, tarfile.TarError):
            # A corrupt package cannot be the source; an independently
            # matching manifest reconstruction is still safe if available.
            pass
    # The original package is not retained on some bootstrap installs.
    data = (_legacy_format(manifest.get("deployment")) + "\n").encode("utf-8")
    if _catalog_valid(data, metadata, manifest):
        return data
    raise ValueError(f"cannot recover the signed deployment catalog for {version}")


def _write_host_file(target: Path, data: bytes, mode: int = 0o640) -> None:
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise ValueError(f"invalid deployment catalog destination: {target}")
    if (target.is_file() and target.read_bytes() == data
            and stat.S_IMODE(target.stat().st_mode) == mode):
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    # The directory may have just been created; persist the parent entry.
    parent_fd = os.open(target.parent.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".deployment-sync-", delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(data)
            output.flush()
            os.fchmod(output.fileno(), mode)
            if target.exists():
                existing = target.stat()
                if (existing.st_uid, existing.st_gid) != (os.geteuid(), os.getegid()):
                    os.fchown(output.fileno(), existing.st_uid, existing.st_gid)
            os.fsync(output.fileno())
            os.replace(temporary, target)
            fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            temporary.unlink(missing_ok=True)


def preserve_deployment_catalog(root: Path, release: Path) -> None:
    """Keep the original bytes needed for rollback of a pre-fix release."""
    manifest, metadata = _catalog_manifest(release)
    if metadata is None:
        return
    data = _recover_catalog(root, release, manifest, metadata)
    if (release / IMMUTABLE_CATALOG).is_file():
        return  # already verified an independent rollback source
    cached = _cached_catalog(root, manifest["version"])
    if any(path.is_symlink() for path in (root / "config", root / "config/update", cached.parent)):
        raise ValueError("deployment catalog cache directories must not be symlinks")
    _write_host_file(cached, data)


def sync_deployment_catalog(root: Path, release: Path) -> None:
    """Materialize only the selected release's signed catalog, not local config."""
    manifest, metadata = _catalog_manifest(release)
    if metadata is None:
        return
    data = _recover_catalog(root, release, manifest, metadata)
    config = root / "config"
    if config.is_symlink():
        raise ValueError("host config directory must not be a symlink")
    _write_host_file(root / CATALOG, data)
    if not _catalog_valid((release / CATALOG).read_bytes(), metadata, manifest):
        raise ValueError("effective deployment catalog differs from the signed release")

STORAGE_LAYOUT_MARKER = "# vertep-storage-layout: 651"


def _target_storage_layout(release: Path) -> bool:
    compose = release / "docker-compose.yml"
    return compose.is_file() and STORAGE_LAYOUT_MARKER in compose.read_text(encoding="utf-8")


def _quiesce_storage_writers(root: Path, release: Path) -> None:
    """Stop the signed Compose project's file writers; keep DB/Redis and update lease."""
    compose = ["docker", "compose", "--env-file", str(root / ".env"), "-f",
               str(release / "docker-compose.yml")]
    _, values = read_env(root / ".env")
    gpu = values.get("GPU_VENDOR")
    if gpu in {"amd", "nvidia"} and (release / f"docker-compose.{gpu}.yml").is_file():
        compose += ["-f", str(release / f"docker-compose.{gpu}.yml")]
    result = subprocess.run(compose + ["ps", "--status", "running", "--services"],
                            capture_output=True, text=True, timeout=120, check=True)
    writers = sorted(set(result.stdout.split()) - {"postgres", "redis"})
    if writers:
        subprocess.run(compose + ["stop", *writers], timeout=600, check=True)
    remaining = subprocess.run(compose + ["ps", "--status", "running", "--services"],
                               capture_output=True, text=True, timeout=120, check=True)
    if set(remaining.stdout.split()) - {"postgres", "redis"}:
        raise RuntimeError("Shared storage writers did not stop")


def _prepare_stt_cache(share: Path) -> None:
    """Give the non-root STT runtime its own persistent cache, never other models.

    HF snapshots contain symlinks into the cache blob directory. Walk using
    directory descriptors, refusing the root/ancestor symlinks and never
    following a link or changing a multiply-linked file's ownership.
    """
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(share, flags)
    try:
        for component in ("ai", "models", "stt"):
            if component == "stt":
                try:
                    os.mkdir(component, 0o755, dir_fd=descriptor)
                except FileExistsError:
                    pass
            child = os.open(component, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child

        def repair(directory):
            os.fchown(directory, 10001, 10001)
            os.fchmod(directory, stat.S_IMODE(os.fstat(directory).st_mode) | 0o700)
            for name in os.listdir(directory):
                info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    child = os.open(name, flags, dir_fd=directory)
                    try:
                        repair(child)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    file = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                    try:
                        opened = os.fstat(file)
                        if stat.S_ISREG(opened.st_mode) and opened.st_nlink == 1:
                            os.fchown(file, 10001, 10001)
                            os.fchmod(file, stat.S_IMODE(opened.st_mode) | 0o600)
                    finally:
                        os.close(file)

        repair(descriptor)
    finally:
        os.close(descriptor)


def _prepare_target_stt_cache(release: Path, share: Path) -> None:
    # Old signed releases retain their original storage contract.
    if "# vertep-stt-cache: 690" in (release / "docker-compose.yml").read_text(encoding="utf-8"):
        _prepare_stt_cache(share)


def sync_host_storage_layout(root: Path, release: Path, *, bootstrapping: bool = False) -> None:
    """Bridge from installed pre-cutover launchers via their signed updater hook.

    Their rollback also invokes this installed updater before replacing it with
    the old version, so the model rename can always be reversed first.
    """
    state_path = root / "config" / "storage-layout-651.json"
    target = _target_storage_layout(release)
    if not target and not state_path.exists():
        return
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    share = Path(os.getenv("VERTEP_SHARE_ROOT", "/vertep_share"))
    if target and state.get("phase") == "verified":
        _prepare_target_stt_cache(release, share)
        return
    if not target and state.get("phase") not in {"copying", "verified"}:
        return
    # The migration helpers travel in the signed runtime; during rollback use
    # the installed copy from this release, not the pre-651 target's code.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from core.storage_migration import migrate_host_layout, rollback_host_layout
    if target:
        prior = root
        activation = root / ".activation.json"
        if activation.is_file():
            previous = json.loads(activation.read_text(encoding="utf-8")).get("previous")
            if previous:
                prior = (root / previous).resolve(strict=True)
                if prior.parent != root.resolve() / "releases":
                    raise ValueError("Invalid previous release for storage migration")
        source_version = prior.name if prior != root else "flat"
        # Bootstrap copies the signed files before calling this hook. The old
        # Compose project still has the same service names and no writers can
        # restart until bootstrap starts it again.
        if bootstrapping and not (prior / "docker-compose.yml").is_file():
            prior = release
        migrate_host_layout(root, share, source_version=source_version, target_version=release.name,
                            quiesce=lambda: _quiesce_storage_writers(root, prior))
        _prepare_target_stt_cache(release, share)
    else:
        running_release = root / "releases" / state["target"]
        if running_release.resolve().parent != root.resolve() / "releases":
            raise ValueError("Invalid migration release")
        if not (running_release / "docker-compose.yml").is_file():
            running_release = root
        rollback_host_layout(root, share, quiesce=lambda: _quiesce_storage_writers(root, running_release))


def sync_active_host_worker(root_env: Path, manifest_path: Path, version: str) -> None:
    """Bridge from older launchers, which run the incoming updater but don't sync Worker."""
    root = root_env.absolute().parent
    active = root / "current"
    if root_env.name != ".env" or manifest_path.absolute() != active / "manifest.json":
        return  # preview/prefetch use a staged manifest and a disposable env file
    if not active.is_symlink():
        raise ValueError("active release is not a symlink")
    release = active.resolve(strict=True)
    if release.parent != root.resolve() / "releases" or release.name != version:
        raise ValueError("active release directory does not match the verified update")
    # Verify the incoming catalog and compatibility updater before touching
    # the appliance's shared state (the package signature was verified upstream).
    manifest, metadata = _catalog_manifest(release)
    updater = None
    if metadata is not None:
        _recover_catalog(root, release, manifest, metadata)
        if IMMUTABLE_CATALOG in manifest["files"]:
            source = release / "scripts/update-runtime-env.py"
            entry = manifest["files"].get("scripts/update-runtime-env.py") or {}
            updater = source.read_bytes()
            if (source.is_symlink() or entry.get("size") != len(updater)
                    or entry.get("sha256") != hashlib.sha256(updater).hexdigest()
                    or (root / "scripts").is_symlink()):
                raise ValueError("incoming catalog updater does not match the signed release")
    # The old launcher already activated current but has not restarted services.
    # Preserve the rollback catalog before replacing the shared copy.
    activation = root / ".activation.json"
    if activation.is_file():
        previous = json.loads(activation.read_text(encoding="utf-8")).get("previous")
        if isinstance(previous, str):
            prior = (root / previous).resolve(strict=True)
            if prior.parent != root.resolve() / "releases" or prior == release:
                raise ValueError("invalid previous release for deployment catalog")
            preserve_deployment_catalog(root, prior)
    guard_entry = manifest.get("files", {}).get("scripts/host-launcher.py")
    if guard_entry is not None:
        # This executable is new in this release. Authenticate it against the
        # upstream-verified manifest before executing it, then independently
        # recheck the signature and all host inputs before publishing.
        import importlib.util
        guard = release / "scripts/host-launcher.py"
        data = guard.read_bytes()
        if (guard.is_symlink() or guard_entry.get("size") != len(data)
                or guard_entry.get("sha256") != hashlib.sha256(data).hexdigest()):
            raise ValueError("incoming host launcher does not match signed release")
        spec = importlib.util.spec_from_file_location("host_launcher", guard)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        # Install the independent CLI before an old launcher reaches its
        # in-place sync. A later torn write to flat scripts is then diagnosed.
        module.host_inventory(root, release)
        _write_host_file(root / "scripts/host-launcher.py", data, mode=0o750)
        module.install_cli_link(root)
        # Old launchers still copy the flat scripts in place after this call.
        # Publish signed recovery units first so a reboot never starts those
        # corrupted files without an independent repair check.
        module.install_boot_preflights(root, release)
    sync_host_worker(root, release)
    # The .39 launcher installs the incoming host scripts only AFTER containers
    # restart. Make its rollback entry point catalog-aware before replacing
    # shared data, including if this apply fails before host runtime sync.
    if updater is not None:
        if _target_storage_layout(release):
            helper_path = release / "core/storage_migration.py"
            helper = helper_path.read_bytes()
            entry = manifest["files"].get("core/storage_migration.py") or {}
            if (helper_path.is_symlink() or entry.get("size") != len(helper)
                    or entry.get("sha256") != hashlib.sha256(helper).hexdigest()
                    or (root / "core").is_symlink()):
                raise ValueError("incoming storage migration helper does not match signed release")
            _write_host_file(root / "core/storage_migration.py", helper)
        _write_host_file(root / "scripts/update-runtime-env.py", updater, mode=0o750)
    sync_deployment_catalog(root, release)
    sync_host_storage_layout(root, release)


def update(root_env: Path, manifest_path: Path, version: str) -> None:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("version") != version:
        raise ValueError("release manifest version mismatch")
    images = manifest.get("images")
    if not isinstance(images, dict):
        raise ValueError("release manifest has no image inventory")
    lines, existing = read_env(root_env)
    updates = {"VERTEP_VERSION": version,
               # Installs made before these defaults existed get them with this update.
               "DEMO_MODE": "false",
               "REQUIRE_UPDATE_KEY_LIFECYCLE": "true",
               "VERTEP_UPDATE_SERVER":
                   "https://api.github.com/repos/fylypovych/vertep/releases"}
    mapping = dict(IMAGE_KEYS)
    gpu_service = "comfyui-amd" if existing.get("GPU_VENDOR") == "amd" else "comfyui"
    mapping[gpu_service] = "VERTEP_COMFYUI_IMAGE"
    for service, key in mapping.items():
        image = images.get(service)
        if image is None:
            if service == gpu_service:
                raise ValueError(f"release has no image for selected GPU service {service}")
            continue
        reference, digest = image.get("reference"), image.get("digest")
        if not isinstance(reference, str) or not isinstance(digest, str):
            raise ValueError(f"invalid signed image metadata for {service}")
        # A new tag of the same image would recreate the database under the running update,
        # whose lease lives in a PostgreSQL connection.
        if service in {"postgres", "redis"} and existing.get(key, "").endswith(f"@{digest}"):
            continue
        updates[key] = f"{reference}@{digest}"
    obsolete = {"NODE_ADDITIONAL_ROLES", "NODE_ROLE"}
    output, seen = [], set()
    for line in lines:
        key = line.split("=", 1)[0] if "=" in line else None
        if key in obsolete:
            continue
        if key in updates:
            if key not in seen:
                output.append(f"{key}={updates[key]}")
                seen.add(key)
        else:
            output.append(line)
    output.extend(f"{key}={value}" for key, value in updates.items() if key not in seen)
    sync_active_host_worker(root_env, manifest_path, version)
    mode = stat.S_IMODE(root_env.stat().st_mode)
    _write_host_file(root_env, ("\n".join(output) + "\n").encode("utf-8"), mode=mode)


def main() -> None:
    if sys.argv[1:2] == ["--bootstrap-storage-layout"]:
        parser = argparse.ArgumentParser()
        parser.add_argument("--bootstrap-storage-layout", nargs=2, required=True, type=Path)
        args = parser.parse_args()
        sync_host_storage_layout(*args.bootstrap_storage_layout, bootstrapping=True)
        return
    if sys.argv[1:2] == ["--sync-host-worker"]:
        parser = argparse.ArgumentParser()
        parser.add_argument("--sync-host-worker", nargs=2, required=True, type=Path,
                            metavar=("ROOT", "RELEASE"))
        args = parser.parse_args()
        # Also invoked by the installed launcher during rollback, before it
        # reinstalls the old updater from the selected release.
        sync_host_storage_layout(*args.sync_host_worker)
        sync_deployment_catalog(*args.sync_host_worker)
        sync_host_worker(*args.sync_host_worker)
        root, release = args.sync_host_worker
        guard = root / "scripts/host-launcher.py"
        if guard.is_file() and not guard.is_symlink():
            # The older launcher reaches this command after the containers
            # restart. Keep its previously running host code intact until this
            # point, then publish the whole coherent mirror durably.
            subprocess.run([sys.executable, str(guard), "--sync", str(root), str(release)], check=True)
        return
    if sys.argv[1:2] == ["--preserve-deployment-catalog"]:
        parser = argparse.ArgumentParser()
        parser.add_argument("--preserve-deployment-catalog", nargs=2, required=True, type=Path,
                            metavar=("ROOT", "RELEASE"))
        args = parser.parse_args()
        preserve_deployment_catalog(*args.preserve_deployment_catalog)
        return
    parser = argparse.ArgumentParser()
    parser.add_argument("env", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("version")
    args = parser.parse_args()
    update(args.env, args.manifest, args.version)


if __name__ == "__main__":
    main()
