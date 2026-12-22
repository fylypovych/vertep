#!/usr/bin/env python3
"""Remove old local Vertep images after a successful update (#517).

Old images piled up on the host after every update (154 images on one stand, `<none>`
entries that `dangling=true` did not even report under the containerd snapshotter).

  record --root R --version V   after a successful install/update: remember the version and
                                every image reference in .env (config/installed-versions.json)
  prune  --root R [--keep 3] [--dry-run]
                                remove Vertep images outside the last `keep` successful
                                versions (current included)

An image is removed only when ALL hold:
  * it belongs to Vertep: every repository it carries is a Vertep repository, or an untagged
    (`<none>`) image carries the label org.opencontainers.image.source of the Vertep repo;
  * no kept CORE release or retained module lifecycle record refers to it;
  * no container, running or stopped, uses it.
Other projects' images, containers and volumes are never touched. `dangling=true` is not used:
every local image is inspected. Nothing is forced: `docker image rm` refuses anything in use.
Run only after success: a failed update keeps every version available for rollback.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

RECORD = Path("config") / "installed-versions.json"
SOURCE_LABEL = "org.opencontainers.image.source"
VERTEP_SOURCE = "https://github.com/fylypovych/vertep"
DEFAULT_PREFIXES = ("ghcr.io/fylypovych/vertep-",)
IMAGE_KEY = re.compile(r"^VERTEP_[A-Z0-9_]*IMAGE$")
MODULE_REPO_PREFIX = DEFAULT_PREFIXES[0] + "module-"
# The observed historical local name is exact, not a prefix ownership grant.
LOCAL_MONITORING_REPO = "vertep-module-monitoring"
PINNED_IMAGE = re.compile(r"[^\s]+@sha256:[0-9a-f]{64}")
MODULE_LIFECYCLE = Path("config/module-lifecycle")


def _env(root: Path) -> dict[str, str]:
    values = {}
    try:
        for line in (root / ".env").read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return values


def _load(root: Path) -> list[dict]:
    try:
        data = json.loads((root / RECORD).read_text(encoding="utf-8"))
        return [item for item in data.get("versions", []) if isinstance(item, dict) and item.get("version")]
    except (OSError, ValueError, AttributeError):
        return []


def record(root: Path, version: str, now: float | None = None) -> dict:
    images = sorted({value for key, value in _env(root).items() if IMAGE_KEY.match(key) and value})
    versions = [item for item in _load(root) if item["version"] != version]
    versions.append({"version": version, "images": images, "recorded_at": now or time.time()})
    path = root / RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps({"versions": versions[-10:]}, indent=2) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)
    return {"version": version, "images": len(images)}


def _repository(reference: str) -> str:
    """repo from repo:tag, repo@digest or repo:tag@digest (a registry port is kept)."""
    name = reference.split("@", 1)[0]
    last = name.rsplit("/", 1)[-1]
    return name[: len(name) - len(last)] + last.split(":", 1)[0]


def _digest(reference: str) -> str | None:
    return reference.split("@", 1)[1] if "@" in reference else None


def _docker(runner, *args: str) -> str:
    return runner(["docker", *args], capture_output=True, text=True, check=True).stdout



def _module_protection(root: Path, versions: list[dict], include_legacy_releases: bool) -> tuple[dict[str, set[str]], set[str], bool]:
    """Read the actual retained rollback records, independent of CORE version numbering.

    Do not traverse snapshot paths persisted inside the container (/data/config):
    the host has the same files beneath config/module-lifecycle. Retaining every
    snapshot still on disk is intentional; lifecycle.prune owns their retention.
    A journal or unreadable record is not proof that an image is obsolete.
    """
    refs: dict[str, set[str]] = {}
    installed: set[str] = set()
    uncertain = False
    lifecycle = root / MODULE_LIFECYCLE

    def add_manifest(module_id: str, manifest: dict) -> None:
        if not isinstance(manifest, dict) or manifest.get("module_id", manifest.get("name")) != module_id:
            raise ValueError("unrecognized module manifest")
        container = manifest.get("container")
        if container is None and manifest.get("kind") != "application":
            return
        image = container["image"]
        if not isinstance(image, str) or not PINNED_IMAGE.fullmatch(image):
            raise ValueError("module image is not pinned")
        refs.setdefault(module_id, set()).add(image)

    def add_record(module_id: str, record: dict, *, current: bool = False) -> None:
        if record is None and not current:
            return  # snapshot of the state before initial installation
        if not isinstance(record, dict) or record.get("module_id") != module_id:
            raise ValueError("unrecognized module record")
        add_manifest(module_id, record["package"]["manifest"])
        if current:
            previous = record.get("previous")
            if previous:
                add_manifest(module_id, previous["package"]["manifest"])
                snapshot_name = Path(previous["snapshot"]).name
                if not snapshot_name or not (lifecycle / "snapshots" / module_id / snapshot_name / "snapshot.json").is_file():
                    raise ValueError("rollback snapshot is missing")
            installed.add(module_id)

    try:
        # iterdir instead of glob lets permission and traversal errors fail closed.
        # Missing lifecycle is fine, but an inaccessible one is not.
        try:
            lifecycle.stat()
        except FileNotFoundError:
            pass
        else:
            states = lifecycle / "state"
            snapshots = lifecycle / "snapshots"
            journal = lifecycle / "journal"
            if journal.exists() and any(p.suffix == ".json" for p in journal.iterdir()):
                uncertain = True
            if states.exists():
                for path in states.iterdir():
                    if path.suffix == ".json":
                        add_record(path.stem, json.loads(path.read_text(encoding="utf-8")), current=True)
            if snapshots.exists():
                for module_dir in snapshots.iterdir():
                    if not module_dir.is_dir():
                        raise ValueError("unrecognized snapshot directory")
                    for folder in module_dir.iterdir():
                        raw = (folder / "snapshot.json").read_bytes()
                        checksum = json.loads((folder / "checksum.json").read_text(encoding="utf-8"))
                        if checksum["snapshot"] != hashlib.sha256(raw).hexdigest():
                            raise ValueError("unverified rollback snapshot")
                        data = json.loads(raw)
                        add_record(module_dir.name, data["record"])
        # A bundled module's effective image can differ from its saved record:
        # host apply_modules reads the immutable release's manifest. Keep those
        # of every retained CORE release and the active/legacy bundle as well.
        candidates = []
        current = root / "current"
        if current.is_symlink():
            active = current.resolve(strict=True)
            if active.parent != root.resolve() / "releases":
                raise ValueError("current points outside release directory")
            candidates.append(active / "runtime/module-manifests.json")
        elif current.exists():
            raise ValueError("unrecognized current release")
        else:
            candidates.append(root / "runtime/module-manifests.json")
        if include_legacy_releases:
            candidates.extend((root / "releases").glob("*/runtime/module-manifests.json"))
        for version in versions:
            name = version["version"]
            if not isinstance(name, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}(?:[-+][A-Za-z0-9.-]+)?", name):
                raise ValueError("unrecognized release version")
            candidates.append(root / "releases" / name / "runtime/module-manifests.json")
        for path in candidates:
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8"))
                for module_id, manifest in data.items():
                    add_manifest(module_id, manifest)
    except (OSError, ValueError, AttributeError, KeyError, TypeError, RuntimeError):
        uncertain = True
    return refs, installed, uncertain


def _module_name(repo: str) -> str | None:
    if repo == LOCAL_MONITORING_REPO:
        return "monitoring"
    if repo.startswith(MODULE_REPO_PREFIX):
        name = repo[len(MODULE_REPO_PREFIX):]
        return "character_engine" if name == "character-engine" else name
    return None


def prune(root: Path, keep: int = 3, dry_run: bool = False, runner=subprocess.run) -> dict:
    if keep < 1:
        raise ValueError("at least the current version is kept")
    versions = _load(root)
    kept_versions = versions[-keep:]
    kept_refs = {ref for item in kept_versions for ref in item.get("images", [])}
    kept_refs.update(value for key, value in _env(root).items() if IMAGE_KEY.match(key) and value)  # current, always
    if len(versions) < keep:
        # Versions installed before this record existed: keep what the host still references
        # for them (immutable releases and bootstrap snapshots) instead of guessing.
        for manifest in (root / "releases").glob("*/manifest.json"):
            try:
                images = json.loads(manifest.read_text(encoding="utf-8")).get("images") or {}
                kept_refs.update(f"{item['reference']}@{item['digest']}" for item in images.values()
                                 if isinstance(item, dict) and item.get("reference") and item.get("digest"))
            except (OSError, ValueError):
                continue
        # #651 keeps config under /opt/vertep but moves backups to the share.
        # Read both locations while the old copies are retained for rollback.
        share = Path(os.getenv("VERTEP_SHARE_ROOT") or _env(root).get("VERTEP_SHARE_ROOT") or "/vertep_share")
        for backup_root in (root / "backups", share / "system" / "backups"):
            for env in backup_root.glob("bootstrap-*/.env"):
                kept_refs.update(value for key, value in _env(env.parent).items() if IMAGE_KEY.match(key) and value)
    module_refs, installed_modules, uncertain_modules = _module_protection(root, kept_versions, len(versions) < keep)
    # Keep module digest references regardless of their repository aliases.
    module_digests = {module_id: {_digest(ref) for ref in refs}
                      for module_id, refs in module_refs.items()}
    protected_module_digests = set().union(*module_digests.values())
    kept_digests = {(_repository(ref), _digest(ref)) for ref in kept_refs if _digest(ref)}
    kept_tags = {ref.split("@", 1)[0] for ref in kept_refs if ":" in ref.split("@", 1)[0].rsplit("/", 1)[-1]}
    prefixes = set(DEFAULT_PREFIXES)
    repository = _env(root).get("VERTEP_IMAGE_REPOSITORY")
    if repository:
        prefixes.add(repository.rstrip("/") + "/")
    vertep_repos = {_repository(ref) for item in versions for ref in item.get("images", [])} | {
        _repository(ref) for ref in kept_refs}

    def vertep_repo(repo: str) -> bool:
        return repo in vertep_repos or any(repo.startswith(prefix) for prefix in prefixes)

    in_use = set()
    containers = _docker(runner, "ps", "-aq", "--no-trunc").split()
    if containers:
        in_use = set(_docker(runner, "inspect", "--format", "{{.Image}}", *containers).split())
    image_ids = sorted(set(_docker(runner, "image", "ls", "-aq", "--no-trunc").split()))
    report = {"removed": [], "kept": 0, "foreign": 0, "in_use": 0, "kept_versions": [item["version"] for item in kept_versions],
              "freed_bytes": 0, "dry_run": dry_run}
    if not image_ids:
        return report
    images = json.loads(_docker(runner, "image", "inspect", *image_ids))
    cached_digests = {_digest(digest) for image in images for digest in image.get("RepoDigests") or []}
    for image in images:
        repos = {_repository(tag) for tag in image.get("RepoTags") or [] if tag != "<none>:<none>"}
        repos |= {_repository(digest) for digest in image.get("RepoDigests") or []}
        labels = ((image.get("Config") or {}).get("Labels") or {})
        module_names = {_module_name(repo) for repo in repos} - {None}
        source_is_vertep = labels.get(SOURCE_LABEL) == VERTEP_SOURCE
        owned = (all(source_is_vertep if repo == LOCAL_MONITORING_REPO else vertep_repo(repo)
                     for repo in repos) if repos else source_is_vertep)
        if not owned:
            report["foreign"] += 1
            continue
        if image["Id"] in in_use:
            report["in_use"] += 1
            continue
        referenced = any((_repository(digest), _digest(digest)) in kept_digests for digest in image.get("RepoDigests") or [])
        referenced |= any(tag in kept_tags for tag in image.get("RepoTags") or [])
        referenced |= any(_digest(digest) in protected_module_digests for digest in image.get("RepoDigests") or [])
        # No module is eligible merely because CORE has advanced. The module
        # must have an authoritative lifecycle record, and all its retained
        # pinned images must be identifiable locally. Otherwise even a local
        # unpinned alias could be the only copy of a rollback image.
        if module_names:
            referenced |= uncertain_modules or any(
                name not in installed_modules or not module_digests.get(name)
                or not module_digests[name] <= cached_digests
                for name in module_names)
        elif not repos:
            # An untagged image has no module identity; protect it when rollback
            # metadata cannot be enumerated or any retained module pin is absent.
            referenced |= uncertain_modules or not protected_module_digests <= cached_digests
        if referenced:
            report["kept"] += 1
            continue
        name = (image.get("RepoTags") or image.get("RepoDigests") or ["<none>"])[0]
        if not dry_run:
            # A module operation may have started while inspecting Docker. Do not
            # remove module/untagged images against a changed lifecycle view.
            if (module_names or not repos) and _module_protection(root, kept_versions, len(versions) < keep) != (
                    module_refs, installed_modules, uncertain_modules):
                report["kept"] += 1
                continue
            result = runner(["docker", "image", "rm", image["Id"]], capture_output=True, text=True, check=False)
            if result.returncode != 0:
                report.setdefault("refused", []).append({"image": name, "error": result.stderr.strip()[:200]})
                continue
        report["removed"].append(name)
        report["freed_bytes"] += int(image.get("Size") or 0)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record")
    rec.add_argument("--root", type=Path, required=True)
    rec.add_argument("--version", required=True)
    pr = sub.add_parser("prune")
    pr.add_argument("--root", type=Path, required=True)
    pr.add_argument("--keep", type=int, default=int(os.getenv("VERTEP_IMAGE_KEEP_VERSIONS", "3")))
    pr.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.command == "record":
        print(json.dumps(record(args.root.resolve(), args.version)))
    else:
        print(json.dumps(prune(args.root.resolve(), args.keep, args.dry_run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
