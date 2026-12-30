#!/usr/bin/env python3
"""Local installation removal. No shell evaluation; all mutations use a confirmed inventory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager

DATA = {"config", "tls", "data", "storage", "models", "logs", "backups", ".env", ".update-backup.key"}
#: The executor's own fence and marker live under config/ until the end of the removal.
KEPT_DURING_REMOVAL = {"config/update/update.lock", "config/update/update.lock.guard",
                       "config/removal-in-progress.json"}
UNIT_NAMES = (
    "vertep-core.service", "vertep-worker.service", "vertep-comfyui.service",
    "vertep-update.service", "vertep-update.path", "vertep-update-check.service", "vertep-update.timer",
    "vertep-worker-update@.service", "vertep-worker-update.path",
    "vertep-deployment.service", "vertep-deployment.path", "vertep-watchdog.service",
    "vertep-watchdog.timer", "vertep-startup-recovery.service",
    "vertep-host-health.service", "vertep-host-health.timer",
)
JOURNAL_BASE = Path("/var/lib/vertep-remove")
# #524: copies made before removal live outside every resource the removal deletes.
BACKUP_BASE = "var/backups/vertep"
BACKUP_MODES = {"full": "повна (файли й БД)", "db": "лише БД", "none": "без резервної копії"}
BACKUP_TIMEOUT = 3600
INVENTORY_ATTEMPTS = 4
INVENTORY_TIMEOUT = 15
AGENT_OWNERSHIP = "config/agent-slot-ownership.json"


def read(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def digest(path):
    if path.is_symlink():
        return "link:" + os.readlink(path)
    value=hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b""):
            value.update(chunk)
    return value.hexdigest()


@contextmanager
def fence(root, path=None):
    """Same local OS lock as UpdateLease; independent recovery script needs no installed imports."""
    path = path or root / "config/update" / ("update.lock.guard" if os.name == "nt" else "update.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0); stream.write("\0"); stream.flush(); stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0); msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(path.name + ".tmp")
    if path.is_symlink() or temp.is_symlink():
        raise RuntimeError("Symlink замість службового файла")
    with temp.open("w", encoding="utf-8") as stream:
        os.chmod(temp, 0o600)
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    temp.replace(path)


_SYSTEM_PREFIXES = ["/etc", "/usr", "/proc", "/sys", "/dev", "/bin", "/sbin", "/var/lib/docker"]


def _check_root_location(path):
    if path in {Path("/"), Path("/opt"), Path("/usr"), Path("/etc"), Path("/var"), Path.home()} or len(path.parts) < 3:
        raise RuntimeError("Небезпечний installation root")
    if any(path.is_relative_to(Path(prefix)) for prefix in _SYSTEM_PREFIXES):
        raise RuntimeError("Installation root перетинається із системним каталогом")


def safe_root(value):
    path = Path(value)
    if not path.is_absolute():
        raise RuntimeError("Потрібен абсолютний installation root без symlink")
    # The location is refused before the filesystem is touched: a system path such as
    # /var/lib/docker may not even be readable, which must not escape as an OS error.
    _check_root_location(Path(os.path.normpath(path)))
    try:
        if path.is_symlink():
            raise RuntimeError("Потрібен абсолютний installation root без symlink")
        path = path.resolve()
    except OSError as error:
        raise RuntimeError("Installation root недоступний для перевірки") from error
    _check_root_location(path)
    return path


class Host:
    def __init__(self, root, runner=subprocess.run, system=Path("/")):
        self.root = safe_root(root)
        self.system = system.resolve()
        self.runner = runner

    def command(self, args, timeout=120):
        result = self.runner(args, capture_output=True, text=True, timeout=timeout, check=False)
        if result.returncode:
            # Do not reflect command output, env values or credentials into receipts.
            raise RuntimeError("Команда не виконана: " + args[0] + " " + args[1])
        return result.stdout

    def docker(self, *args, timeout=120):
        return self.command(["docker", *args], timeout=timeout)

    def inventory(self):
        """Read a complete, stable snapshot or fail closed; never accept partial inspect output.

        Containers can disappear or appear while bootstrap/reconciliation runs Compose.
        Retry the *whole* snapshot, including the list, instead of treating a failed
        inspect as absence. Full IDs prevent ambiguous names/short-ID matches.
        """
        for attempt in range(INVENTORY_ATTEMPTS):
            try:
                ids = self.docker("ps", "-aq", "--no-trunc", timeout=INVENTORY_TIMEOUT).split()
                items = json.loads(self.docker("inspect", *ids, timeout=INVENTORY_TIMEOUT)) if ids else []
                observed = [item["Id"] for item in items] if isinstance(items, list) else []
                after = self.docker("ps", "-aq", "--no-trunc", timeout=INVENTORY_TIMEOUT).split()
                if (isinstance(items, list) and len(ids) == len(set(ids)) == len(observed)
                        and set(ids) == set(observed) == set(after)):
                    return items
            except (RuntimeError, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
                # Docker stderr/inspect output may include secrets: never echo it.
                pass
            if attempt + 1 < INVENTORY_ATTEMPTS:
                time.sleep(0.25 * 2 ** attempt)
        raise RuntimeError("Docker inventory: не вдалося отримати повний стабільний перелік "
                           f"контейнерів за {INVENTORY_ATTEMPTS} спроби; "
                           "перевірте доступність Docker та повторіть операцію")

    def unit_path(self, name):
        return self.system / "etc/systemd/system" / name

    def cli_path(self):
        return self.system / "usr/local/bin/vertep"


def record(host):
    """Record only release-owned files and units pointing at this root, not shared host packages."""
    root = host.root
    path = root / "config/removal-ownership.json"
    previous = read(path, {})
    active=root/"current"
    manifest = read(active/"manifest.json", {}) if active.is_dir() and active.resolve().is_relative_to(root/"releases") else read(root / "manifest.json", {})
    if not isinstance(manifest.get("files"), dict):
        raise RuntimeError("Немає manifest файлів runtime; належність ПЗ не доведена")
    # Files of an earlier, already removed runtime are no longer evidence of ownership.
    files = {name: value for name, value in previous.get("files", {}).items()
             if (root / name).exists() or (root / name).is_symlink()}
    for name in manifest["files"]:
        relative = Path(name)
        candidate = root / relative
        if relative.is_absolute() or ".." in relative.parts:
            raise RuntimeError("Небезпечний шлях manifest")
        if relative.parts[0] in DATA:
            continue
        if candidate.is_file() and candidate.resolve().is_relative_to(root):
            files[name] = digest(candidate)
    # Files copied/generated by bootstrap outside the signed manifest path layout.
    for name in ["manifest.json", "SHA256SUMS", "images.json", "VERSION", "docker-compose.yml",
                 "docker-compose.amd.yml", "docker-compose.nvidia.yml", ".activation.json", ".vertep-last-good"]:
        candidate = root / name
        if candidate.is_file() and not candidate.is_symlink():
            files[name] = digest(candidate)
    # Immutable release trees are software; record each file, never recursively delete an uninspected tree.
    for directory in [root / "releases"]:
        if directory.is_dir() and not directory.is_symlink():
            for candidate in directory.rglob("*"):
                if candidate.is_file() and not candidate.is_symlink() and candidate.resolve().is_relative_to(root):
                    files[candidate.relative_to(root).as_posix()] = digest(candidate)
    current = root / "current"
    if current.is_symlink() and current.resolve().is_relative_to(root / "releases"):
        files["current"] = digest(current)
    units = dict(previous.get("units", {}))
    release_is_active = active.is_symlink() and active.resolve().parent == root / "releases"
    template_roots = [active, active / "installer"] if release_is_active else [root, root / "installer"]
    matching = {}
    for name in UNIT_NAMES:
        unit = host.unit_path(name)
        if not unit.is_file() or unit.is_symlink():
            continue
        content = unit.read_text(encoding="utf-8")
        if any(template.is_file() and not template.is_symlink()
               and content == template.read_text(encoding="utf-8").replace("@VERTEP_ROOT@", str(root))
               for directory in template_roots for template in [directory / name]):
            matching[name] = content
            if str(root) in content:
                units[name] = digest(unit)
    # A timer/path may be root-agnostic: only claim it with its matching service.
    for name in matching:
        service = name.rsplit(".", 1)[0] + ".service"
        if service in matching and str(root) in matching[service]:
            units[name] = digest(host.unit_path(name))
    owned = owned_containers(host, host.inventory(), root)
    # Image provenance: a snapshot is valid only before Vertep created any container for
    # this root. Those images existed before Vertep and are never removed by it.
    provenance = previous.get("image_provenance")
    if not previous and not owned:
        provenance = {"schema": 1, "preexisting": sorted(set(host.docker("image", "ls", "-q", "--no-trunc").split()))}
    resources = previous.get("resources", {"images": [], "volumes": [], "networks": []})
    resources["images"] = sorted(set(resources["images"]) | {item["Image"] for item in owned})
    resources["volumes"] = sorted(set(resources["volumes"]) | {m["Name"] for item in owned for m in item.get("Mounts", []) if m.get("Type") == "volume"})
    for name in sorted({name for item in owned for name in (item.get("NetworkSettings") or {}).get("Networks", {})}):
        value = json.loads(host.docker("network", "inspect", name))[0]
        if (value.get("Labels") or {}).get("com.docker.compose.network"):
            resources["networks"] = sorted(set(resources["networks"]) | {value["Id"]})
    value = {"schema": 1, "root": str(root), "installation_id": previous.get("installation_id") or uuid.uuid4().hex,
             "files": files, "units": units, "resources": resources, "image_provenance": provenance,
             # A new installation must not reuse unbound legacy active.json left
             # after PARTIAL removal; established installations can migrate.
             "agent_slots_reset": previous.get("agent_slots_reset", not previous and (root / "agent").exists()),
             "packages": {}, "package_provenance": "unknown; shared dependencies are retained"}
    atomic(path, value)
    return value


def owned_container(item, root):
    labels = (item.get("Config") or {}).get("Labels") or {}
    directory = labels.get("com.docker.compose.project.working_dir", "")
    configs = labels.get("com.docker.compose.project.config_files", "")
    return (directory and Path(directory).resolve().is_relative_to(root) and configs and
            all(Path(p).resolve().is_relative_to(root) for p in configs.split(",")))


def module_container_name(item):
    labels = (item.get("Config") or {}).get("Labels") or {}
    module = labels.get("vertep.module")
    if not isinstance(module, str) or not re.fullmatch(r"[a-z0-9_.-]+", module):
        return None
    name = "vertep-mod-" + module
    return name if (item.get("Name") or "").lstrip("/") == name else None


def owned_containers(host, items, root):
    owned = [item for item in items if owned_container(item, root)]
    root_ids = {item["Id"] for item in owned}
    for item in items:
        name = module_container_name(item)
        if not name or name not in ((item.get("NetworkSettings") or {}).get("Networks") or {}):
            continue
        network = json.loads(host.docker("network", "inspect", name))[0]
        members = set(network.get("Containers") or {})
        labels = network.get("Labels") or {}
        if labels.get("vertep.module") == name.removeprefix("vertep-mod-") and item["Id"] in members and members & root_ids:
            if item not in owned:
                owned.append(item)
    return owned


def volume_exclusive(value, foreign_volumes, foreign, module_volumes=()):
    vol_name = value.get("Name") or ""
    is_mod_vol = vol_name in module_volumes
    if vol_name in foreign_volumes or (not is_mod_vol and not (value.get("Labels") or {}).get("com.docker.compose.volume")):
        return False
    mountpoint=value.get("Mountpoint")
    if mountpoint:
        location=Path(mountpoint)
        for item in foreign:
            for mount in item.get("Mounts",[]):
                if mount.get("Type")=="bind":
                    source=Path(mount["Source"])
                    if source==location or source.is_relative_to(location) or location.is_relative_to(source):
                        return False
    return True


def signed_image_references(root):
    """repository@digest of images from the signed runtime locks of this root."""
    references = set()
    for path in [root / "images.json", *sorted((root / "releases").glob("*/images.json"))]:
        if not path.is_file() or path.is_symlink():
            continue
        try:
            lock = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        for item in (lock.values() if isinstance(lock, dict) else []):
            if isinstance(item, dict) and isinstance(item.get("reference"), str) and isinstance(item.get("digest"), str):
                reference = item["reference"]
                repository = reference.rsplit(":", 1)[0] if ":" in reference.rsplit("/", 1)[-1] else reference
                references.add(repository + "@" + item["digest"])
    return references


def image_owned(host, ident, provenance, signed):
    """Remove only images Vertep brought to this host; unknown origin is retained."""
    if isinstance(provenance, dict) and isinstance(provenance.get("preexisting"), list):
        if ident in provenance["preexisting"]:
            return False, "Образ існував до інсталяції Vertep: " + ident
        return True, ""
    value = json.loads(host.docker("image", "inspect", ident))[0]
    if signed & set(value.get("RepoDigests") or []):
        return True, ""
    return False, "Походження образу не зафіксоване: " + ident


def data_files(host, selected):
    """Every data file with its SHA256, for --dry-run and the journal only. Not part of
    the confirmation: running services change these until they are stopped (#524)."""
    files = []
    for item in selected.get("data", []):
        path = host.root / item["path"]
        entries = sorted(path.rglob("*")) if path.is_dir() and not path.is_symlink() else [path]
        for entry in entries:
            name = entry.relative_to(host.root).as_posix()
            if entry.is_file() and not entry.is_symlink() and name not in KEPT_DURING_REMOVAL:
                files.append({"path": name, "sha256": digest(entry)})
    return files


def _owned_backup_service(containers, root):
    services = [
        item for item in containers
        if ((item.get("Config") or {}).get("Labels") or {}).get("com.docker.compose.service") == "backup-service"
        and (item.get("State") or {}).get("Running")
        and any(mount.get("Type") == "bind" and mount.get("Source") == str(root / "backups")
                and mount.get("Destination") == "/data/backups" for mount in item.get("Mounts", []))
    ]
    return services[0]["Id"] if len(services) == 1 else None



def _backup_service_directory(host, service):
    """The signed application's only supported backup bind destinations (#651)."""
    mounts = [mount for mount in service.get("Mounts", [])
              if mount.get("Destination") == "/data/backups"]
    allowed = {host.root / "backups", host.system / "vertep_share/system/backups"}
    if len(mounts) != 1 or mounts[0].get("Type") != "bind":
        raise RuntimeError("Backup Service не має однозначного локального каталогу копій")
    directory = Path(mounts[0].get("Source") or "")
    if directory not in allowed or directory.resolve() != directory or not directory.is_dir():
        raise RuntimeError("Каталог копій Backup Service не підтверджено")
    return directory

def _mount_records():
    """Linux mount points, including same-filesystem binds os.path.ismount misses."""
    try:
        lines = Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()
        return {
            Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)),
                        left.split()[4])): right.split()[0]
            for line in lines for left, right in [line.split(" - ", 1)]
        }
    except (OSError, ValueError, IndexError):
        return {}


def _local_backup_directory(directory):
    mounts = _mount_records()
    candidates = [parent for parent in mounts if directory.is_relative_to(parent)]
    if not candidates or directory in mounts or os.path.ismount(directory):
        return False
    kind = mounts[max(candidates, key=lambda parent: len(parent.parts))]
    return kind in {"ext4", "xfs", "btrfs", "zfs", "overlay", "tmpfs"}


def _backup_inventory(host, result, ours):
    root = host.root
    directory = root / "backups"
    result["backup_files"] = {}
    result["backup_snapshots"] = {}
    result["preserve_files"] = []
    # The target shared storage is outside the installation-owned removal tree.
    # Never infer ownership of the shared disk from a Compose bind, even when
    # the operator chose delete-backups. Preserve its key if any data remains.
    shared = host.system / "vertep_share/system/backups"
    if shared.exists() or shared.is_symlink():
        if shared.is_symlink() or not shared.is_dir() or any(shared.iterdir()):
            result["retained"].append("Спільний каталог копій поза installation root: " + str(shared))
            for key in ("config/backup.key", ".update-backup.key"):
                if (root / key).exists() or (root / key).is_symlink():
                    result["preserve_files"].append(key)
    if not directory.exists():
        return
    if not directory.is_dir() or directory.is_symlink() or not _local_backup_directory(directory):
        result["retained"].append("Не підтверджено локальний каталог копій: " + str(directory))
        entries = [directory]
    else:
        entries = sorted(directory.iterdir())
        if result["backup_scope"] == "delete" and _owned_backup_service(ours, root):
            for receipt in entries:
                snapshot = receipt.stem
                if (receipt.suffix != ".json" or receipt.is_symlink() or not receipt.is_file()
                        or not re.fullmatch(r"[A-Za-z0-9_-]+", snapshot)):
                    continue
                try:
                    value = read(receipt, {})
                    if not isinstance(value, dict):
                        continue
                    names = value.get("parts")
                    scope = value.get("scope", "full")
                    if (value.get("snapshot_id") != snapshot or value.get("format") != "VERTEP-BACKUP-v1"
                            or scope not in {"full", "db"} or not isinstance(names, list)
                            or names != [snapshot + ".vtbackup", *[
                                snapshot + f".vtbackup.part{n:04d}" for n in range(1, len(names))
                            ]]):
                        continue
                    paths = [directory / name for name in names]
                    mounted = _mount_records()
                    if any(item.is_symlink() or not item.is_file() or item in mounted or os.path.ismount(item)
                           for item in [*paths, receipt]):
                        continue
                    combined = hashlib.sha256()
                    fingerprints = {}
                    for item in paths:
                        part = hashlib.sha256()
                        with item.open("rb") as stream:
                            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                                combined.update(chunk)
                                part.update(chunk)
                        fingerprints[str(item.relative_to(root))] = part.hexdigest()
                    if combined.hexdigest() != value.get("sha256"):
                        continue
                    fingerprints[str(receipt.relative_to(root))] = digest(receipt)
                    result["backup_files"].update(fingerprints)
                    result["backup_snapshots"][snapshot] = scope
                except (OSError, ValueError, UnicodeError):
                    continue
    retained = [item for item in entries if str(item.relative_to(root)) not in result["backup_files"]]
    if retained:
        result["retained"].extend("Копія або неінвентаризований файл: " + str(item) for item in retained)
        for key in ("config/backup.key", ".update-backup.key"):
            if (root / key).exists() or (root / key).is_symlink():
                if key not in result["preserve_files"]:
                    result["preserve_files"].append(key)


def _verify_backup_candidates(host, selected):
    if not selected.get("backup_snapshots"):
        return
    service = _owned_backup_service(owned_containers(host, host.inventory(), host.root), host.root)
    if not service:
        raise RuntimeError("Немає перевіреного локального Backup Service; копії не видалено")
    for snapshot, scope in selected["backup_snapshots"].items():
        # Authenticate/decrypt using this installation's key and check archive
        # contents, without contacting configured remote backup providers.
        output = host.command(["docker", "exec", service, "python", "-c",
                               "import json,sys; from services.backup_service import verify_snapshot;"
                               "print(json.dumps(verify_snapshot(sys.argv[1], sys.argv[2])))",
                               snapshot, scope], timeout=BACKUP_TIMEOUT)
        receipt = json.loads(output.strip().splitlines()[-1])
        if receipt.get("verified") is not True or receipt.get("snapshot_id") != snapshot:
            raise RuntimeError("Не вдалося підтвердити належність резервної копії")



def _agent_path(root, name, mounts=None):
    """Only exact provenance-recorded slot payload and metadata paths are eligible."""
    if not isinstance(name, str):
        return None
    relative = Path(name)
    parts = relative.parts
    if relative.as_posix() != name or relative.is_absolute() or ".." in parts:
        return None
    if parts != ("agent", "active.json"):
        if (len(parts) < 4 or parts[:2] != ("agent", "slots") or parts[2] not in ("a", "b")
                or not (parts[3:] in (("slot.json",), ("scripts", "update-agent.py"))
                        or (len(parts) > 4 and parts[3] == "core"
                            and "__pycache__" not in parts and relative.suffix != ".pyc"))):
            return None
    path = root / relative
    try:
        if path.resolve() != path or any(
                mount.is_relative_to(root / "agent") and path.is_relative_to(mount)
                for mount in (_mount_records() if mounts is None else mounts)):
            return None
    except (OSError, RuntimeError):
        return None
    return path


def _agent_software(host, ledger, result):
    """A/B files are never claimed by pathname alone, even for full removal."""
    root = host.root
    receipt = root / AGENT_OWNERSHIP
    expected = {}
    if receipt.is_file() and not receipt.is_symlink() and receipt.parent.resolve() == receipt.parent:
        try:
            if receipt.stat().st_uid == os.geteuid() and not receipt.stat().st_mode & 0o077:
                value = read(receipt, {})
                if (isinstance(value, dict) and value.get("schema") == 1
                        and value.get("root") == str(root)
                        and value.get("installation_id") == ledger.get("installation_id")
                        and isinstance(value.get("files"), dict)):
                    expected = value["files"]
        except (OSError, ValueError):
            pass
    mounts = _mount_records()
    for name, fingerprint in expected.items():
        path = _agent_path(root, name, mounts)
        if path is None or not isinstance(fingerprint, str) or not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
            continue
        if not path.exists():
            continue
        if path.is_file() and not path.is_symlink() and digest(path) == fingerprint:
            result["files"][name] = fingerprint
        else:
            result["retained"].append("Не підтверджено змінений файл агента: " + name)
    # List unknown file paths, directories and links explicitly, without following
    # symlinks or bind mounts. Directories implied by a confirmed file are only
    # removed by rmdir after that file is removed.
    agent = root / "agent"
    if not agent.exists() and not agent.is_symlink():
        return
    confirmed = {root / name for name in result["files"] if name.startswith("agent/")}
    parents = {parent for path in confirmed for parent in path.parents if parent.is_relative_to(agent)}
    def visit(path):
        if path in confirmed:
            return
        if path.is_symlink() or path in mounts or not path.is_dir() or path not in parents:
            name = path.relative_to(root).as_posix()
            if "Не підтверджено змінений файл агента: " + name not in result["retained"]:
                result["retained"].append("Неінвентаризований ресурс агента: " + name)
            return
        for item in sorted(path.iterdir()):
            visit(item)
    visit(agent)


def plan(host, purge=False, backup_scope="keep"):
    root = host.root
    if backup_scope not in {"keep", "delete"}:
        raise RuntimeError("Невідомий обсяг резервних копій")
    ledger = read(root / "config/removal-ownership.json")
    if not isinstance(ledger, dict) or ledger.get("schema") != 1 or ledger.get("root") != str(root):
        raise RuntimeError("Немає перевіреного ownership inventory. Стару/часткову інсталяцію слід окремо інвентаризувати; видалення заблоковано")
    result = {"schema": 1, "root": str(root), "installation_id": ledger["installation_id"],
              "purge_data": purge, "backup_scope": backup_scope, "files": {}, "units": {}, "containers": [], "networks": [],
              "images": [], "volumes": [], "data": [], "other": [], "retained": [], "blocked": []}
    software = {name: value for name, value in ledger["files"].items()
                if not name.startswith("agent/") and name != "agent"}
    for name in list(software):
        source = root / name
        if source.suffix == ".py" and not source.parent.is_symlink():
            for cached in (source.parent / "__pycache__").glob(source.stem + ".*.pyc"):
                if not cached.is_symlink() and cached.resolve().is_relative_to(root):
                    software[cached.relative_to(root).as_posix()] = digest(cached)
    for name, expected in software.items():
        relative = Path(name); path = root / relative
        if relative.is_absolute() or ".." in relative.parts or relative.parts[0] in DATA:
            raise RuntimeError("Некоректний software inventory")
        if not path.parent.resolve().is_relative_to(root):
            raise RuntimeError("Шлях виходить за installation root")
        if path.exists() or path.is_symlink():
            actual = digest(path)
            # A full removal confirms the current contents of the installation root.
            if actual != expected and not (purge and not path.is_symlink() and path.is_file()):
                result["blocked"].append("Змінений файл: " + name)
            else:
                result["files"][name] = actual
    _agent_software(host, ledger, result)
    for name, expected in ledger["units"].items():
        if name not in UNIT_NAMES:
            raise RuntimeError("Невідомий systemd unit")
        path = host.unit_path(name)
        if path.exists():
            if path.is_symlink() or digest(path) != expected:
                result["blocked"].append("Змінений unit: " + name)
            else:
                result["units"][name] = expected
    for name in UNIT_NAMES:
        unit=host.unit_path(name)
        if name not in ledger["units"] and unit.is_file() and str(root) in unit.read_text(encoding="utf-8"):
            result["blocked"].append("Unit відсутній в ownership inventory: "+name)
        dropins=unit.with_name(unit.name+".d")
        if name in ledger["units"] and dropins.exists():
            result["blocked"].append("Systemd drop-ins потребують окремої перевірки: "+name)
    cli = host.cli_path()
    targets = {str(root / "scripts/vertep")}
    if "scripts/host-launcher.py" in result["files"]:
        targets.add(str(root / "scripts/host-launcher.py"))
    target = os.readlink(cli) if cli.is_symlink() else None
    result["cli"] = target in targets
    result["cli_target"] = target if result["cli"] else None
    items = host.inventory()  # Docker unavailable is not evidence that its resources are absent.
    ours = owned_containers(host, items, root)
    module_names = {name for item in ours if (name := module_container_name(item))}
    module_volumes = {name + "-data" for name in module_names}
    result["module_containers"] = {item["Id"]: name for item in ours if (name := module_container_name(item))}
    result["module_volumes"] = sorted(module_volumes)
    foreign = [item for item in items if item not in ours]
    # D7: Match foreign containers with vertep-mod-* pattern for module containers
    result["foreign_containers"] = {}
    for item in foreign:
        name = module_container_name(item)
        if name and re.fullmatch(r"vertep-mod-[a-z0-9_.-]+", name):
            result["foreign_containers"][item["Id"]] = {
                "image": item.get("Image"),
                "running": (item.get("State") or {}).get("Running"),
                "module_name": name.removeprefix("vertep-mod-"),
                "is_vertep_module": True
            }
        else:
            result["foreign_containers"][item["Id"]] = {
                "image": item.get("Image"),
                "running": (item.get("State") or {}).get("Running"),
                "is_vertep_module": False
            }
    for item in ours:
        result["containers"].append(item["Id"])
    own_ids = set(result["containers"])
    foreign_images = {item.get("Image") for item in foreign}
    known = ledger.get("resources", {})
    available_images = set(host.docker("image", "ls", "-q", "--no-trunc").split())
    candidates = sorted(({item["Image"] for item in ours} | set(known.get("images", []))) & (available_images - foreign_images))
    signed = signed_image_references(root)
    for ident in candidates:
        owned, reason = image_owned(host, ident, ledger.get("image_provenance"), signed)
        if owned:
            result["images"].append(ident)
        else:
            result["retained"].append(reason)
    foreign_mounts = {m.get("Source") for item in foreign for m in item.get("Mounts", [])}
    for item in foreign:
        for mount in item.get("Mounts",[]):
            if mount.get("Type")=="bind":
                source=Path(mount["Source"]).resolve()
                if source.is_relative_to(root) or root.is_relative_to(source):
                    result["blocked"].append("Сторонній bind mount перетинає installation root: "+str(source))
    foreign_volumes = {m.get("Name") for item in foreign for m in item.get("Mounts", []) if m.get("Type") == "volume"}
    # Networks require all attached containers to belong to this exact root; project name alone is insufficient.
    available_networks = set(host.docker("network", "ls", "-q", "--no-trunc").split())
    names = {name for item in ours for name in (item.get("NetworkSettings") or {}).get("Networks", {})}
    names.update(set(known.get("networks", [])) & available_networks)
    for name in sorted(names):
        network = json.loads(host.docker("network", "inspect", name))[0]
        labels = network.get("Labels") or {}
        network_name = network.get("Name", name)
        is_module_network = (network_name in module_names
                             and labels.get("vertep.module") == network_name.removeprefix("vertep-mod-"))
        if (labels.get("com.docker.compose.network") or is_module_network) and set(network.get("Containers") or {}) <= own_ids:
            if network["Id"] not in result["networks"]:
                result["networks"].append(network["Id"])
        else:
            result["retained"].append("Спільна/невизначена network: " + name)
    for item in ours:
        for mount in item.get("Mounts", []):
            if mount.get("Type") == "volume":
                name = mount["Name"]
                value = json.loads(host.docker("volume", "inspect", name))[0]
                labels = value.get("Labels") or {}
                if purge and volume_exclusive(value, foreign_volumes, foreign, module_volumes):
                    result["volumes"].append(name)
                else:
                    result["retained"].append("Volume: " + name)
            elif mount.get("Type") == "bind":
                source = Path(mount["Source"]).resolve()
                if source.is_relative_to(root) and mount["Source"] in foreign_mounts:
                    result["blocked"].append("Сторонній контейнер використовує " + str(source))
    available_volumes = set(host.docker("volume", "ls", "-q").split())
    for name in set(known.get("volumes", [])) & available_volumes:
        value = json.loads(host.docker("volume", "inspect", name))[0]
        if purge and volume_exclusive(value, foreign_volumes, foreign, module_volumes):
            result["volumes"].append(name)
        else:
            result["retained"].append("Volume: " + name)
    if purge:
        _backup_inventory(host, result, ours)
    for name in sorted(DATA):
        path = root / name
        if purge and (name == "backups" or name in result["preserve_files"]):
            continue
        if path.is_symlink():
            result["blocked"].append("Data symlink потребує окремого рішення: " + name)
            continue
        if not path.exists():
            continue
        if purge:
            paths = sorted(path.rglob("*")) if path.is_dir() else [path]
            if os.path.ismount(path):
                result["blocked"].append("Окреме монтування потребує явної перевірки: " + name)
                continue
            for entry in paths:
                relative = entry.relative_to(root).as_posix()
                if relative in KEPT_DURING_REMOVAL or relative in result["preserve_files"]:
                    continue
                if entry.is_symlink() or not entry.resolve().is_relative_to(root) or os.path.ismount(entry):
                    raise RuntimeError("Symlink або mount у даних; автоматичне видалення заблоковано")
            result["data"].append({"path": str(path.relative_to(root)), "kind": "dir" if path.is_dir() else "file"})
        else:
            result["retained"].append(str(path))
    if purge:
        confirmed_roots = {name.split("/", 1)[0] for name in result["files"]} | DATA
        for entry in sorted(root.iterdir()):
            if entry.name not in confirmed_roots:
                result["retained"].append("Неінвентаризований ресурс: " + str(entry))
    result["volumes"] = sorted(set(result["volumes"]))
    result["retained"] = sorted(set(result["retained"]))
    result["retained"].append("Спільні пакети, apt repositories, Docker/SSH/UFW settings: походження/використання не доведено")
    canonical = json.dumps(result, sort_keys=True).encode()
    result["plan_sha256"] = hashlib.sha256(canonical).hexdigest()
    return result


def components(root):
    """Installed CORE and lifecycle modules with versions, for the operator summary."""
    version = (root / "VERSION").read_text(encoding="utf-8").strip() if (root / "VERSION").is_file() else "невідома"
    modules = []
    for path in sorted((root / "config/module-lifecycle/state").glob("*.json")):
        try:
            value = read(path, {})
        except ValueError:
            value = None
        if isinstance(value, dict):
            modules.append((str(value.get("module_id") or path.stem), str(value.get("version") or "невідома"),
                            str(value.get("state") or "")))
        else:
            modules.append((path.stem, "невідома", "запис пошкоджено"))
    return version, modules


def summary(root, selected):
    """Short operator view; the full inventory with hashes stays in --dry-run and the journal."""
    version, modules = components(root)
    lines = ["Інсталяція Vertep: " + str(root), "  CORE " + version]
    lines += ["  модуль " + name + " " + module_version + (" (" + state + ")" if state else "")
              for name, module_version, state in modules] or ["  модулі: немає встановлених"]
    lines.append("Буде видалено: контейнери %d, образи %d, volumes %d, systemd units %d, файли ПЗ %d, файли даних %d"
                 % (len(selected["containers"]), len(selected["images"]), len(selected["volumes"]),
                    len(selected["units"]), len(selected["files"]), len(selected["data"])))
    if selected["purge_data"]:
        lines.append("Обсяг: повне видалення інсталяції; попередні перевірені локальні копії: "
                     + ("видалити" if selected.get("backup_scope") == "delete" else "зберегти"))
        lines.append(f"Файлів наявних локальних копій у плані: {len(selected.get('backup_files', {}))}")
        lines.extend("Лишається: " + item for item in selected["retained"]
                     if item.startswith(("Копія", "Неінвентаризований", "Не підтверджено")))
        lines.append("Зовнішні локальні та віддалені копії ця команда не видаляє.")
    lines.append("Зберігаються сторонні та спільні ресурси: %d (перелік — у --dry-run і журналі)" % len(selected["retained"]))
    lines += ["Заблоковано: " + reason for reason in selected["blocked"]]
    return "\n".join(lines)


def create_backup(host, mode):
    """Standard Backup Service snapshot, verified inside the service and read back outside the root."""
    root = host.root
    base = host.system / BACKUP_BASE
    if any(p.is_symlink() for p in [base, *base.parents]):
        raise RuntimeError("Symlink у шляху резервної копії")
    if base.resolve().is_relative_to(root) or root.is_relative_to(base.resolve()):
        raise RuntimeError("Каталог резервної копії перетинається з installation root")
    service = [item for item in host.inventory() if owned_container(item, root)
               and ((item.get("Config") or {}).get("Labels") or {}).get("com.docker.compose.service") == "backup-service"
               and (item.get("State") or {}).get("Running")]
    if len(service) != 1:
        raise RuntimeError("Backup Service цієї інсталяції не запущений однозначно")
    directory = _backup_service_directory(host, service[0])
    output = host.command(["docker", "exec", "-e", "BACKUP_REMOTE_CMD=", service[0]["Id"], "python", "-m", "services.backup_service",
                           "removal-snapshot", "--scope", mode], timeout=BACKUP_TIMEOUT)
    receipt = json.loads((output.strip().splitlines() or ["{}"])[-1])
    ident = str(receipt.get("snapshot_id", ""))
    names = [*receipt.get("parts", []), ident + ".json"]
    if (not re.fullmatch(r"[A-Za-z0-9_-]+", ident) or receipt.get("verified") is not True
            or receipt.get("scope") != mode or receipt.get("format") != "VERTEP-BACKUP-v1"
            or not all(isinstance(n, str) and re.fullmatch(re.escape(ident) + r"\.(vtbackup(\.part\d{4})?|json)", n)
                       for n in names)):
        raise RuntimeError("Backup Service не підтвердив перевірку копії")
    sources = [directory / name for name in names] + [root / "config/backup.key"]
    if any(path.is_symlink() or not path.is_file() for path in sources):
        raise RuntimeError("Файли копії або ключ шифрування відсутні")
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = base / ident
    target.mkdir(mode=0o700)
    for source in sources:
        shutil.copy2(source, target / source.name)
        os.chmod(target / source.name, 0o600)
    # Read-back of the copy that survives the removal.
    value = hashlib.sha256()
    for name in receipt["parts"]:
        with (target / name).open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                value.update(chunk)
    if (value.hexdigest() != receipt.get("sha256")
            or (target / "backup.key").read_bytes() != (root / "config/backup.key").read_bytes()):
        raise RuntimeError("Копія поза інсталяцією не пройшла перевірку")
    # The originals leave the installation, so the confirmed inventory is unchanged.
    for name in names:
        (directory / name).unlink()
    return target


def stop_update_units(host, selected):
    """Stop owned triggers before services that may hold the update lock."""
    executors = {
        "vertep-update.service", "vertep-update-check.service", "vertep-deployment.service",
        "vertep-startup-recovery.service", "vertep-watchdog.service",
    }
    units = selected["units"]
    triggers = sorted(name for name in UNIT_NAMES if name in units and name.endswith((".path", ".timer")))
    for name in triggers + sorted(executors & units.keys()):
        target = host.unit_path(name)
        if target.is_symlink() or (target.exists() and digest(target) != units[name]):
            raise RuntimeError("Unit змінився після підтвердження")
        if target.exists():
            host.command(["systemctl", "stop", name])


def _removal_marker(plan):
    return {"plan_sha256": plan["plan_sha256"], "installation_id": plan["installation_id"]}


def _verify_resume_identity(host, state):
    plan = state["plan"]
    config = host.root / "config"
    marker = config / "removal-in-progress.json"
    ledger = config / "removal-ownership.json"
    if config.is_symlink() or marker.is_symlink() or ledger.is_symlink():
        raise RuntimeError("Небезпечний шлях ідентифікації інсталяції")
    current = read(ledger)
    if current is not None and (not isinstance(current, dict)
            or current.get("root") != str(host.root)
            or current.get("installation_id") != plan["installation_id"]):
        raise RuntimeError("На цьому шляху вже інша інсталяція Vertep")
    active = read(marker)
    if active == _removal_marker(plan):
        return
    if active == {"plan_sha256": plan["plan_sha256"]} and current:
        return  # old marker, additionally tied to a still-present ownership record
    if active is not None or not state.get("finalization_cleanup_complete"):
        raise RuntimeError("Маркер видалення відсутній або належить іншому переліку")
    # After the durable cleanup checkpoint, only empty-directory cleanup may
    # run. If a directory was removed and recreated, refuse to touch it.
    identities = state.get("finalization_directories") or {}
    for directory in (host.root, config, config / "update"):
        if directory.is_symlink():
            raise RuntimeError("Шлях фіналізації замінено")
        if directory.exists():
            stat = directory.stat()
            if identities.get(str(directory)) != [stat.st_dev, stat.st_ino]:
                raise RuntimeError("Каталог фіналізації замінено")


def execute(host, selected, journal_dir, resume=False):
    config=host.root/"config"
    if config.is_symlink() or not config.resolve().is_relative_to(host.root):
        raise RuntimeError("Небезпечний шлях конфігурації")
    update=config/"update"
    if update.is_symlink() or not update.resolve().is_relative_to(host.root):
        raise RuntimeError("Небезпечний шлях update fence")
    if host.system==Path("/").resolve():
        for directory in [journal_dir.parent,journal_dir]:
            if directory.exists() and (directory.is_symlink() or directory.stat().st_uid!=0 or directory.stat().st_mode & 0o022):
                raise RuntimeError("Небезпечний каталог recovery journal")
    if selected.get("other"):
        raise RuntimeError("Старий план видаляє неінвентаризовані ресурси; потрібен новий план")
    if selected["blocked"]:
        raise RuntimeError("Є ресурси з непідтвердженою належністю: " + "; ".join(selected["blocked"]))
    if resume:
        state_path = journal_dir / "state.json"
        if any(path.is_symlink() for path in (state_path, journal_dir, *journal_dir.parents)):
            raise RuntimeError("Symlink у шляху журналу видалення")
        state = read(state_path, {})
        if state.get("plan") != selected:
            raise RuntimeError("Журнал належить іншому переліку видалення")
        if state.get("state") in {"SUCCEEDED", "PARTIAL"}:
            return state  # a repeat can read the prior receipt; it cannot start another removal
        _verify_resume_identity(host, state)
        if state.get("state") == "FINALIZING":
            if not selected.get("purge_data"):
                raise RuntimeError("Журнал фіналізації не описує повне видалення")
            return _finalize_removal(host, journal_dir)
    if not resume and plan(host, selected["purge_data"], selected.get("backup_scope", "keep")) != selected:
        raise RuntimeError("Перелік змінився; повторіть dry-run і підтвердження")
    if not resume:
        _verify_backup_candidates(host, selected)
    stop_update_units(host, selected)
    with fence(host.root):
        if not resume and plan(host, selected["purge_data"], selected.get("backup_scope", "keep")) != selected:
            raise RuntimeError("Перелік змінився; повторіть dry-run і підтвердження")
        # Close CORE admission before stopping the confirmed units and containers.
        if resume:
            _verify_resume_identity(host, state)
        atomic(host.root / "config/removal-in-progress.json", _removal_marker(selected))
        state = _execute(host, selected, journal_dir)
    if selected["purge_data"]:
        # After the fence is released its lock file is no longer needed by any executor.
        state = _finalize_removal(host, journal_dir)
    return state


def _finalize_removal(host, journal_dir):
    lock_path = journal_dir / "finalize.lock"
    if lock_path.is_symlink():
        raise RuntimeError("Symlink у шляху фіналізації")
    with fence(host.root, path=lock_path):
        state = read(journal_dir / "state.json")
        if state["state"] in {"SUCCEEDED", "PARTIAL"}:
            return state
        if state["state"] != "FINALIZING":
            raise RuntimeError("Журнал не готовий до фіналізації")
        _verify_resume_identity(host, state)
        return _finish_purge(host, journal_dir, state)


def _finish_purge(host, journal_dir, state):
    """Remove the installation root with all content confirmed in the plan; anything newer is kept and reported."""
    root = host.root
    if not state.get("finalization_cleanup_complete"):
        for name in ["config/update/update.lock", "config/update/update.lock.guard"]:
            target = root / name
            if target.is_file() and not target.is_symlink() and target.parent.resolve().is_relative_to(root):
                try:
                    target.unlink()
                except OSError:
                    pass
        mounted = _mount_records()
        for name in sorted(DATA):
            directory = root / name
            if (directory.is_dir() and not directory.is_symlink() and directory not in mounted
                    and not os.path.ismount(directory) and not any(directory.iterdir())):
                directory.rmdir()
        state["finalization_directories"] = {}
        for directory in (root, root / "config", root / "config/update"):
            if directory.is_dir() and not directory.is_symlink():
                stat = directory.stat()
                state["finalization_directories"][str(directory)] = [stat.st_dev, stat.st_ino]
        state["finalization_cleanup_complete"] = True
        atomic(journal_dir.resolve() / "state.json", state)
    # The marker is the last file removed from config after all substantive
    # steps. Keep FINALIZING until even empty directory cleanup has completed.
    marker = root / "config/removal-in-progress.json"
    if marker.parent.is_dir() and not marker.parent.is_symlink():
        marker.unlink(missing_ok=True)
        for directory in (root / "config/update", marker.parent):
            if directory.is_dir() and not directory.is_symlink() and not any(directory.iterdir()):
                directory.rmdir()
    leftovers = sorted(str(item) for item in root.iterdir()) if root.is_dir() else []
    if state["plan"].get("backup_scope") == "keep":
        intentionally_kept = {str(root / name) for name in state["plan"].get("preserve_files", [])}
        if (root / "backups").is_dir():
            intentionally_kept.add(str(root / "backups"))
        config = root / "config"
        if config.is_dir() and not config.is_symlink() and all(str(item) in intentionally_kept for item in config.iterdir()):
            intentionally_kept.add(str(config))
        leftovers = [name for name in leftovers if name not in intentionally_kept]
    # Earlier "not empty" notes are stale once the confirmed tree is gone.
    state["retained_unknown"] = leftovers
    if root.is_dir() and not any(root.iterdir()):
        root.rmdir()
    state["state"] = "PARTIAL" if state.get("retained_unknown") else "SUCCEEDED"
    atomic(journal_dir.resolve() / "state.json", state)
    return state


def find_journal(base, root):
    """The one unfinished journal of this installation root, independent of its directory key."""
    found = []
    for path in sorted(base.glob("*/state.json")) if base.is_dir() else []:
        if path.is_symlink() or path.parent.is_symlink():
            continue
        state = read(path, {})
        if isinstance(state, dict) and (state.get("plan") or {}).get("root") == str(root) and state.get("state") not in {"SUCCEEDED", "PARTIAL"}:
            found.append(path.parent)
    if not found:
        raise RuntimeError("Немає незавершеного журналу видалення для " + str(root))
    marker = read(root / "config/removal-in-progress.json", {})
    if len(found) > 1 and isinstance(marker, dict) and marker.get("plan_sha256"):
        matched = [item for item in found
                   if (read(item / "state.json", {}).get("plan") or {}).get("plan_sha256")
                   == marker["plan_sha256"]]
        if len(matched) == 1:
            return matched[0]
    if len(found) > 1:
        raise RuntimeError("Кілька незавершених журналів; запустіть потрібний збережений executor: "
                           + ", ".join(f"sudo python3 {item / 'remove.py'} --root {root} --resume" for item in found))
    return found[0]


def _execute(host, selected, journal_dir):
    if any(p.is_symlink() for p in [journal_dir,*journal_dir.parents]):
        raise RuntimeError("Symlink у шляху журналу видалення")
    journal_dir = journal_dir.resolve()
    if journal_dir.is_relative_to(host.root):
        raise RuntimeError("Журнал видалення має бути поза installation root")
    journal_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(journal_dir, 0o700)
    path = journal_dir / "state.json"
    if path.is_symlink() or (journal_dir/"remove.py").is_symlink():
        raise RuntimeError("Symlink у журналі видалення")
    state = read(path, {"state": "RUNNING", "plan": selected, "done": [],
                        "data_files": data_files(host, selected)})
    if state["plan"] != selected:
        raise RuntimeError("Журнал належить іншому переліку видалення")
    state["state"]="RUNNING"
    state.pop("retained_unknown",None)
    state.pop("error",None)
    # A self-contained recovery executor survives removal of the installation and CLI.
    if Path(__file__).resolve() != (journal_dir / "remove.py").resolve():
        shutil.copyfile(Path(__file__), journal_dir / "remove.py")
    os.chmod(journal_dir / "remove.py", 0o700)
    def step(key, action):
        if key in state["done"]:
            return
        action()
        state["done"].append(key)
        atomic(path, state)
    atomic(path, state)
    try:
        for name in sorted(selected["units"], key=lambda n: not n.endswith((".timer", ".path"))):
            def stop(n=name):
                target=host.unit_path(n)
                if target.exists():
                    if target.is_symlink() or digest(target) != selected["units"][n]:
                        raise RuntimeError("Unit змінився після підтвердження")
                    host.command(["systemctl", "disable", "--now", n])
            step("stop:" + name, stop)
        mod_containers = selected.get("module_containers") or {}
        mod_volumes = selected.get("module_volumes") or ()
        for ident in selected["containers"]:
            def remove_container(i=ident):
                current=next((item for item in host.inventory() if item["Id"]==i),None)
                if current is not None:
                    is_mod = i in mod_containers and module_container_name(current) == mod_containers[i]
                    if not owned_container(current,host.root) and not is_mod:
                        raise RuntimeError("Змінилася належність контейнера")
                    host.docker("rm", "-f", i)
            step("container:" + ident, remove_container)
        for kind, plural in [("network", "networks"), ("volume", "volumes"), ("image", "images")]:
            for ident in selected[plural]:
                def remove_resource(k=kind,i=ident):
                    inventory=host.docker(k,"ls","-q",*(["--no-trunc"] if k!="volume" else [])).split()
                    if i in inventory:
                        if k=="volume":
                            containers=host.inventory()
                            foreign=[item for item in containers if not owned_container(item,host.root) and item["Id"] not in mod_containers]
                            names={m.get("Name") for item in foreign for m in item.get("Mounts",[]) if m.get("Type")=="volume"}
                            value=json.loads(host.docker("volume","inspect",i))[0]
                            if not volume_exclusive(value,names,foreign,mod_volumes):
                                raise RuntimeError("Volume став спільним після підтвердження")
                        host.docker(k,"rm",i)
                step(kind + ":" + ident, remove_resource)
        for name, expected in selected["units"].items():
            def remove_unit(n=name, expected=expected):
                target = host.unit_path(n)
                if target.exists():
                    if target.is_symlink() or digest(target) != expected:
                        raise RuntimeError("Unit змінився після підтвердження")
                    target.unlink()
            step("unit:" + name, remove_unit)
        step("reload", lambda: host.command(["systemctl", "daemon-reload"]))
        for name, expected in selected["files"].items():
            def remove_file(n=name, e=expected):
                target = host.root / n
                if not target.parent.resolve().is_relative_to(host.root):
                    raise RuntimeError("Змінився шлях після підтвердження")
                if target.exists() or target.is_symlink():
                    if n.startswith("agent/") and (_agent_path(host.root, n) != target
                                                   or target.is_symlink() or not target.is_file()):
                        raise RuntimeError("Шлях файла агента змінився після підтвердження: " + n)
                    if digest(target) != e:
                        raise RuntimeError("Файл змінився після підтвердження: " + n)
                    target.unlink()
            step("file:" + name, remove_file)
        # Backup payloads are explicit, fingerprinted files, never a recursive
        # directory removal. Verify again before touching any planned copy.
        pending_backups = [
            (name, expected) for name, expected in selected.get("backup_files", {}).items()
            if "backup:" + name not in state["done"]
        ]
        for name, expected in pending_backups:
            backup_path = host.root / name
            if (backup_path.parent != host.root / "backups" or backup_path.parent.is_symlink()
                    or not _local_backup_directory(backup_path.parent) or backup_path.is_symlink()
                    or backup_path in _mount_records()
                    or (backup_path.exists() and (not backup_path.is_file() or digest(backup_path) != expected))):
                raise RuntimeError("Змінився файл резервної копії: " + name)
        for name, _ in pending_backups:
            step("backup:" + name, lambda item=host.root / name: item.unlink(missing_ok=True))
        for item in selected["data"]:
            def remove_data(item=item):
                # Services are stopped by now; everything in the confirmed data root goes,
                # including files written after the confirmation. Symlinks are removed, never followed.
                target = host.root / item["path"]
                if target.is_symlink() or not target.exists():
                    if target.is_symlink():
                        target.unlink()
                    return
                if not target.resolve().is_relative_to(host.root):
                    raise RuntimeError("Дані поза каталогом інсталяції")
                if target.is_file():
                    target.unlink()
                    return
                entries = sorted(target.rglob("*"), key=lambda p: len(p.parts), reverse=True)
                mounts = _mount_records()
                if (os.path.ismount(target) or any(mount.is_relative_to(target) for mount in mounts)
                        or any(entry.is_dir() and os.path.ismount(entry) for entry in entries)):
                    raise RuntimeError("Нове монтування всередині інсталяції; видалення заблоковано")
                for entry in entries:
                    if entry.relative_to(host.root).as_posix() in (KEPT_DURING_REMOVAL | set(selected.get("preserve_files", []))):
                        continue
                    if entry.is_symlink() or entry.is_file():
                        entry.unlink()
                    elif entry.is_dir():
                        try:
                            entry.rmdir()
                        except OSError:
                            pass  # holds the executor's own fence; removed at the end
            step("data:" + item["path"], remove_data)
        if selected["cli"]:
            def unlink_cli():
                target = host.cli_path()
                expected = selected.get("cli_target", str(host.root / "scripts/vertep"))
                if target.is_symlink():
                    if os.readlink(target) != expected:
                        raise RuntimeError("CLI symlink змінився після підтвердження")
                    target.unlink()
            step("cli", unlink_cli)
        remaining=host.inventory()
        if any(owned_container(item,host.root) for item in remaining):
            raise RuntimeError("Залишилися контейнери інсталяції")
        by_id={item["Id"]:item for item in remaining}
        for ident,evidence in selected["foreign_containers"].items():
            item=by_id.get(ident)
            if item is None or item.get("Image")!=evidence["image"] or (item.get("State") or {}).get("Running")!=evidence["running"]:
                raise RuntimeError("Змінився стан стороннього контейнера; потрібна перевірка")
        for name in selected["units"]:
            if host.unit_path(name).exists():raise RuntimeError("Залишився systemd unit")
        # Only directories implied by confirmed software records are ours
        # to remove; do not strip handmade empty trees in those directories.
        roots = {parent for name in selected["files"] for parent in Path(name).parents if parent != Path(".")}
        for name in sorted(roots, key=lambda path: len(path.parts), reverse=True):
            directory = host.root / name
            if (directory.is_dir() and not directory.is_symlink()
                    and directory.resolve().is_relative_to(host.root) and not os.path.ismount(directory)):
                try:
                    directory.rmdir()
                except OSError:
                    state.setdefault("retained_unknown", []).append(str(directory))
        if selected["purge_data"]:
            state["state"] = "FINALIZING"
        else:
            (host.root / "config/removal-in-progress.json").unlink(missing_ok=True)
            state["state"] = "PARTIAL" if state.get("retained_unknown") else "SUCCEEDED"
        atomic(path, state)
        return state
    except Exception as error:
        state["state"] = "FAILED"
        state["error"] = str(error)
        atomic(path, state)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="Видалення лише підтверджених ресурсів інсталяції Vertep")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    # Both scopes remove the installed runtime and its data; backup scope
    # is intentionally never inferred from this legacy flag.
    parser.add_argument("--purge-data", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--scope", choices=("delete-backups", "keep-backups"),
                        help="Обсяг щодо вже наявних локальних копій")
    parser.add_argument("--backup", choices=sorted(BACKUP_MODES),
                        help="Окрема нова копія перед видаленням (поза installation root)")
    parser.add_argument("--record", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--confirm", default="", help="SHA256 переліку, показаного dry-run")
    parser.add_argument("--resume", action="store_true")
    args=parser.parse_args(argv)
    try:
        if sys.platform != "linux" or os.geteuid() != 0:
            raise RuntimeError("Потрібні Linux та права root")
        host=Host(args.root)
        previous = {}
        if args.resume:
            if args.scope is not None or args.backup is not None:
                raise RuntimeError("Під час --resume обсяг і копія вже визначені журналом")
            recovery = Path(__file__).resolve().parent
            if (recovery/"state.json").exists() and recovery.is_relative_to(JOURNAL_BASE):
                journal = recovery
            else:
                journal = find_journal(JOURNAL_BASE, host.root)
            state_file = journal / "state.json"
            if any(path.is_symlink() for path in (state_file, journal, *journal.parents)):
                raise RuntimeError("Symlink у шляху журналу видалення")
            previous = read(state_file, {})
            selected = previous.get("plan") or {}
            if selected.get("root") != str(host.root):
                raise RuntimeError("Журнал іншої інсталяції")
        for protected in [host.root, host.root/"config"]:
            # A confirmed purge can already have removed these empty directories.
            if (args.resume and previous.get("state") == "FINALIZING"
                    and not protected.exists() and not protected.is_symlink()):
                continue
            if protected.is_symlink() or not protected.is_dir() or protected.stat().st_uid != 0 or protected.stat().st_mode & 0o022:
                raise RuntimeError("Installation root/config мають належати root і не дозволяти сторонній запис")
        if args.record:
            try:
                record(host)
            except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
                # The inventory is committed only after all Docker and filesystem
                # evidence was collected. Do not mask a persistent failure or
                # print arbitrary Docker inspect content.
                raise RuntimeError(
                    "Етап запису ownership inventory (--record) не завершено; "
                    "попередній inventory не замінено. "
                    f"Після відновлення виконайте sudo python3 {host.root / 'scripts/remove-vertep.py'} "
                    f"--root {host.root} --record"
                    + (f". {error}" if isinstance(error, RuntimeError) else "")
                ) from error
            return 0
        if not args.resume:
            scope = args.scope
            if scope is None and not args.confirm and sys.stdin.isatty():
                print("1) Повністю видалити інсталяцію та її перевірені локальні резервні копії")
                print("2) Повністю видалити інсталяцію, але зберегти її локальні резервні копії")
                scope = {"1": "delete-backups", "2": "keep-backups"}.get(input("Оберіть 1 або 2: ").strip())
            if scope is None:
                raise RuntimeError("Потрібно явно обрати --scope delete-backups|keep-backups")
            ledger = read(host.root/"config/removal-ownership.json", {})
            key = hashlib.sha256((str(host.root)+str(ledger.get("installation_id",""))).encode()).hexdigest()[:24]
            selected = plan(host, True, scope.split("-")[0])
            journal = JOURNAL_BASE / (key+"-"+selected["plan_sha256"][:16])
        if args.resume:
            _verify_resume_identity(host, previous)
        if args.dry_run or args.resume:
            print(json.dumps({**selected, "data_files": data_files(host, selected)},ensure_ascii=False,indent=2))
        else:
            print(summary(host.root,selected))
        if args.dry_run: return 0 if not selected["blocked"] else 2
        backup="none"
        if not args.resume:
            if selected["blocked"]:
                raise RuntimeError("Є ресурси з непідтвердженою належністю")
            backup=args.backup
            if backup is None and not args.confirm and sys.stdin.isatty():
                print("Окрема НОВА копія перед видаленням, поза інсталяцією (не змінює обсяг наявних копій): full — "+BACKUP_MODES["full"]+"; db — "+BACKUP_MODES["db"]+"; none — "+BACKUP_MODES["none"])
                backup=input("Оберіть копію [full/db/none]: ").strip().lower()
            if backup not in BACKUP_MODES:
                raise RuntimeError("Не вибрано резервну копію: --backup full|db|none")
            print("Резервна копія: "+BACKUP_MODES[backup])
        if args.confirm:
            confirmed = args.confirm == selected["plan_sha256"]
        elif sys.stdin.isatty():
            confirmed = input("Підтвердити видалення за цим переліком? [YES/NO]: ").strip().upper() == "YES"
        else:
            confirmed = False
        if not confirmed:
            raise RuntimeError("Видалення не підтверджене")
        if backup!="none":
            try:
                copy=create_backup(host,backup)
            except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
                raise RuntimeError("Резервну копію не створено або не перевірено; видалення не починалося: "+str(error)) from error
            print("Резервну копію збережено поза інсталяцією: "+str(copy))
        result=execute(host,selected,journal,resume=args.resume)
        print("Результат видалення: " + result["state"] + "; журнал: " + str(journal/"state.json"))
        for item in selected.get("retained", []):
            if item.startswith(("Копія", "Неінвентаризований", "Не підтверджено")):
                print("Збережено: " + item)
        for item in result.get("retained_unknown",[]):
            print("Лишилося (невідомий вміст не видаляється): "+item)
        return 0 if result["state"] == "SUCCEEDED" else 2
    except (EOFError, OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        print("Видалення заблоковано або не завершено: " + str(error),file=sys.stderr)
        if "journal" in locals() and (journal/"state.json").is_file():
            print(f"Збережений executor для продовження: sudo python3 {journal / 'remove.py'} --root {host.root} --resume", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
