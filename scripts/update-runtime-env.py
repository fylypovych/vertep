#!/usr/bin/env python3
"""Atomically switch managed image references while preserving appliance secrets."""

import argparse
import json
import os
import stat
import sys
import tempfile
from pathlib import Path


IMAGE_KEYS = {
    "proxy": "VERTEP_PROXY_IMAGE",
    "web-ui": "VERTEP_WEB_UI_IMAGE",
    "core": "VERTEP_CORE_IMAGE",
    "license-manager": "VERTEP_LICENSE_MANAGER_IMAGE",
    "dispatcher": "VERTEP_DISPATCHER_IMAGE",
    "scheduler": "VERTEP_SCHEDULER_IMAGE",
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
        with tempfile.NamedTemporaryFile(dir=target, prefix=".host-worker-", delete=False) as output:
            temporary = Path(output.name)
            try:
                output.write(path.read_bytes())
                output.flush()
                os.fchmod(output.fileno(), 0o640)
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)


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
    sync_host_worker(root, release)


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
        updates[key] = f"{reference}@{digest}"
    obsolete = {"NODE_ADDITIONAL_ROLES"}
    try:
        plan = json.loads((root_env.parent / "config" / "deployment-plan.json").read_text(encoding="utf-8"))
        if isinstance(plan, dict) and plan.get("schema") == 2:
            obsolete.add("NODE_ROLE")
    except (OSError, ValueError):
        pass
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
    temporary = root_env.with_name(f".{root_env.name}.{os.getpid()}.tmp")
    temporary.write_text("\n".join(output) + "\n", encoding="utf-8")
    os.chmod(temporary, mode)
    temporary.replace(root_env)


def main() -> None:
    if sys.argv[1:2] == ["--sync-host-worker"]:
        parser = argparse.ArgumentParser()
        parser.add_argument("--sync-host-worker", nargs=2, required=True, type=Path,
                            metavar=("ROOT", "RELEASE"))
        args = parser.parse_args()
        sync_host_worker(*args.sync_host_worker)
        return
    parser = argparse.ArgumentParser()
    parser.add_argument("env", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("version")
    args = parser.parse_args()
    update(args.env, args.manifest, args.version)


if __name__ == "__main__":
    main()
