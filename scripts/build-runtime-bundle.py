#!/usr/bin/env python3
"""Build the signed, deterministic appliance payload consumed by bootstrap.sh."""

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from adapters.comfyui_runtime import pinned_document
from core.release_contract import sign_release_contract
from core.version import CORE_API, WORKER_API


def _load_script(name: str):
    path = Path(__file__).with_name(name)
    spec = importlib.util.spec_from_file_location(name.removesuffix(".py").replace("-", "_"), path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load release helper: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


generate = _load_script("generate-sbom.py").generate
_runtime_contract = _load_script("runtime-contract.py")
build_contract = _runtime_contract.build_contract
database_compatibility = _runtime_contract.database_compatibility


def manifest_validity_days() -> int:
    """Lifetime of the signed manifest; update checks fail once it has expired.

    The default stays one year. The release workflow can raise or lower it through the
    repository variable RUNTIME_MANIFEST_VALIDITY_DAYS (30..730).
    """
    days = int(os.getenv("RUNTIME_MANIFEST_VALIDITY_DAYS") or "365")
    if not 30 <= days <= 730:
        raise ValueError("RUNTIME_MANIFEST_VALIDITY_DAYS must be between 30 and 730")
    return days


FILES = {
    "deploy/docker-compose.yml": "docker-compose.yml",
    "deploy/docker-compose.amd.yml": "docker-compose.amd.yml",
    "deploy/docker-compose.nvidia.yml": "docker-compose.nvidia.yml",
    "deploy/proxy.conf": "runtime/proxy.conf",
    "deploy/workflow-definitions/standard.yaml": "workflow-definitions/standard.yaml",
    "config/deployment-services.json": "config/deployment-services.json",
    "core/deployment_plan.py": "runtime/deployment-plan.py",
    # apply-deployment.py (vertep-deployment.service) runs on the host and imports it;
    # stdlib-only, so it travels without the rest of adapters/.
    "adapters/__init__.py": "adapters/__init__.py",
    "adapters/comfyui_runtime.py": "adapters/comfyui_runtime.py",
    # The same service starts application module containers on the host: it verifies
    # each signed package against this trust root and runs the hardened argument list.
    "config/module-trust/publishers.json": "runtime/module-trust/publishers.json",
    "worker/__init__.py": "worker/__init__.py",
    "worker/application_container.py": "worker/application_container.py",
    "VERSION": "VERSION",
    "bootstrap-lab.sh": "bootstrap-lab.sh",
    "docs/runtime-readiness.md": "docs/runtime-readiness.md",
}

SCRIPTS = (
    "apply-deployment.py", "migrate.py", "release-layout.py", "safe-extract.py",
    "startup-recovery.py", "status.py", "update-agent.py", "vertep", "watchdog.py",
    "update-runtime-env.py", "host-launcher.py", "host-health.py", "remove-vertep.py", "agent-slots.py", "prune-images.py",
)

UNITS = (
    "vertep-update.service", "vertep-update.path", "vertep-update-check.service",
    "vertep-update.timer", "vertep-deployment.service", "vertep-deployment.path",
    "vertep-watchdog.service", "vertep-watchdog.timer",
    "vertep-startup-recovery.service",
    "vertep-host-health.service", "vertep-host-health.timer",
)

MONITORING = (
    "monitoring/prometheus.yml", "monitoring/alerts.yml", "monitoring/loki.yml",
    "monitoring/promtail.yml", "monitoring/grafana/provisioning/datasources/vertep.yml",
    "monitoring/grafana/provisioning/dashboards/vertep.yml",
    "monitoring/grafana/dashboards/fleet.json",
)


def _copy(source: Path, destination: Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(source, destination)  # keeps the executable bit of scripts/vertep


def build(root: Path, output: Path, version: str, sequence: int,
          image_lock: Path, private_key: Path, source_commit_sha: str) -> Path:
    if output.exists():
        raise FileExistsError(output)
    output.mkdir(parents=True)
    for source, destination in FILES.items():
        _copy(root / source, output / destination)
    # The release layout links config/ to persistent, mutable host data. Keep an
    # independent signed copy outside that link so even an older updater cannot
    # discard the incoming deployment inventory before applying it.
    _copy(output / "config/deployment-services.json", output / "runtime/deployment-services.json")
    for name in SCRIPTS:
        _copy(root / "scripts" / name, output / "scripts" / name)
    for name in UNITS:
        _copy(root / "installer" / name, output / name)
    for name in MONITORING:
        _copy(root / name, output / name)
    _copy(root / "installer/update-public.pem", output / "installer/update-public.pem")
    # Manifests of the application modules shipped inside the release, with the images the
    # release built (config/module-images.json, written by the release workflow): the host
    # executor takes a bundled module's manifest only from here, never from the request.
    if (root / "config/module-images.json").is_file():
        from core.module.lifecycle import BUNDLED, bundled_manifest
        manifests = {name: bundled_manifest(name) for name in BUNDLED}
        manifests = {name: data for name, data in manifests.items() if data.get("kind") == "application"}
        (output / "runtime/module-manifests.json").write_text(
            json.dumps(manifests, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    # The immutable ComfyUI component pins travel with the bundle: the host has
    # no source checkout, so the deployment needs them to write the expected
    # runtime inventory the GPU-capable Worker verifies itself against (Issue #120/#178.1).
    (output / "config/comfyui-runtime-pins.json").write_text(
        json.dumps(pinned_document(
            (root / "docker/comfyui-nvidia/Dockerfile").read_text(encoding="utf-8")),
            ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    shutil.copytree(root / "core", output / "core",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(root / "db", output / "db",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    images = json.loads(image_lock.read_text(encoding="utf-8"))
    (output / "images.json").write_text(
        json.dumps(images, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sbom = generate(root, image_lock, version)
    (output / "sbom.cdx.json").write_text(
        json.dumps(sbom, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    contract = build_contract(
        output, version, sequence, "stable",
        output / "images.json", "sbom.cdx.json", datetime.now(timezone.utc), manifest_validity_days(),
        {"core_api": CORE_API, "worker_api": WORKER_API, **database_compatibility(root / "db")},
        source_commit_sha,
        deployment=json.loads((output / "config/deployment-services.json").read_text(encoding="utf-8")),
    )
    signed = sign_release_contract(contract, private_key)
    (output / "manifest.json").write_text(
        json.dumps(signed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    checksums = [
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(output).as_posix()}"
        for path in sorted(output.rglob("*")) if path.is_file()
    ]
    (output / "SHA256SUMS").write_text("\n".join(checksums) + "\n", encoding="utf-8")
    return output


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).parents[1])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--sequence", type=int, required=True)
    parser.add_argument("--image-lock", type=Path, required=True)
    parser.add_argument("--private-key", type=Path, required=True)
    parser.add_argument("--source-commit-sha", required=True,
                        help="Full 40-char source commit SHA this release was built from")
    args = parser.parse_args()
    print(build(args.root.resolve(), args.output.resolve(), args.version, args.sequence,
                args.image_lock.resolve(), args.private_key.resolve(),
                args.source_commit_sha))


if __name__ == "__main__":
    main()
