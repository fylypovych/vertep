#!/usr/bin/python3 -I
"""VERTEP LAB HOST CLI: signed component updates and project-scoped removal."""
from __future__ import annotations

import argparse
import base64
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

PROJECT = "vertep-lab-web"
DEFAULT_ROOT = Path("/opt/vertep-lab")
TRUST_KEY = b"""-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAdrHSMZkcO29DMRYRKSuq2VjMQPq0aZ26qsFDOjGod6c=
-----END PUBLIC KEY-----
"""
TAG = re.compile(r"lab\.(\d+)\.(\d+)\.(\d+)\.(\d+)")
PIN = re.compile(r"ghcr\.io/fylypovych/vertep-lab-(control|web|eval)@sha256:[0-9a-f]{64}")
VOLUMES = {"lab-web-state", "lab-eval-state"}


class LabError(RuntimeError):
    pass


def run(args, *, capture=False, check=True):
    # Compose's shell environment otherwise overrides signed image pins in lab.env.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LAB_", "COMPOSE_"))}
    args = list(args)
    if args[0] == "docker":
        for key in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"):
            env.pop(key, None)
        args[1:1] = ["--host", "unix:///var/run/docker.sock"]
    return subprocess.run([str(x) for x in args], check=check, text=True,
                          capture_output=capture, env=env, stdin=subprocess.DEVNULL)


def output(args):
    return run(args, capture=True).stdout.strip()


def atomic(path, content, mode=0o600):
    fd, temporary = tempfile.mkstemp(prefix=".lab-write-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        dfd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        Path(temporary).unlink(missing_ok=True)


def version(value):
    match = re.fullmatch(r"\d+\.\d+\.\d+\.\d+", value)
    if not match:
        raise LabError("Invalid LAB component version")
    return tuple(map(int, value.split(".")))


def env_value(path, key):
    values = [line.partition("=")[2] for line in path.read_text().splitlines() if line.startswith(key + "=")]
    if len(values) > 1:
        raise LabError(f"Duplicate {key} in lab.env")
    return values[0] if values else ""


def changed_env(previous, values):
    # Preserve settings/comments/secrets literally; do not source an env file.
    managed = {"LAB_CONTROL_IMAGE", "LAB_WEB_IMAGE", "LAB_EVAL_IMAGE", "LAB_VERSION"}
    lines = [line for line in previous.decode().splitlines() if line.partition("=")[0] not in managed]
    return ("\n".join(lines + [f"{k}={v}" for k, v in values.items()]) + "\n").encode()


def fetch(url, path):
    run(["curl", "-fsSL", "--connect-timeout", "10", "--max-time", "90",
         "--max-filesize", "10485760", url, "-o", path])


def verify_package(package_path, checksum_path, tag):
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    raw = package_path.read_bytes()
    expected = checksum_path.read_text().split()
    if not expected or not re.fullmatch(r"[a-f0-9]{64}", expected[0]) or hashlib.sha256(raw).hexdigest() != expected[0]:
        raise LabError("LAB package checksum mismatch")
    package = json.loads(raw)
    manifest, files = package["manifest"], package["files"]
    body = json.dumps({"manifest": manifest, "files": files}, sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False).encode()
    if package.get("signer") != "vertep-modules-1":
        raise LabError("Unknown LAB signer")
    load_pem_public_key(TRUST_KEY).verify(base64.b64decode(package["signature"], validate=True), body)
    if (manifest.get("module_id") != "lab" or manifest.get("name") != "lab"
            or manifest.get("publisher") != "vertep" or manifest["placement"]["target"] != "isolated_lab"
            or manifest["provenance"]["repository"] != "github.com/fylypovych/vertep"
            or tag != "lab." + manifest["version"]):
        raise LabError("LAB signed package identity mismatch")
    images = json.loads(base64.b64decode(files["images.json"], validate=True))
    if not {"lab-control", "lab-web"} <= set(images) <= {"lab-control", "lab-web", "lab-eval"}:
        raise LabError("Unexpected LAB services")
    for service, image in images.items():
        match = PIN.fullmatch(image)
        if not match or service != "lab-" + match.group(1):
            raise LabError("LAB image must be pinned to the correct official digest")
    if images["lab-control"] != manifest["container"]["image"]:
        raise LabError("LAB manifest image mismatch")
    values = {"LAB_" + svc[4:].upper() + "_IMAGE": image for svc, image in images.items()}
    values["LAB_VERSION"] = manifest["version"]
    cli = base64.b64decode(files.get("vertep-lab", ""), validate=True)
    if (cli and b"VERTEP LAB HOST CLI" not in cli) or (not cli and version(manifest["version"]) >= (0, 0, 4, 45)):
        raise LabError("Signed package lacks LAB host CLI")
    return base64.b64decode(files["docker-compose.yml"], validate=True), values, cli


def download(directory):
    catalog = directory / "releases.json"
    fetch("https://api.github.com/repos/fylypovych/vertep/releases?per_page=100", catalog)
    tags = [r["tag_name"] for r in json.loads(catalog.read_text())
            if not r.get("draft") and not r.get("prerelease") and TAG.fullmatch(r.get("tag_name", ""))]
    if not tags:
        raise LabError("No stable signed LAB component release")
    requested = os.environ.get("VERTEP_LAB_TAG")
    if requested and requested not in tags:
        raise LabError("Requested version is not a stable LAB release")
    tag = requested or max(tags, key=lambda x: version(x[4:]))
    base = "https://github.com/fylypovych/vertep/releases/download/" + tag
    package, checksum = directory / "package.json", directory / "package.json.sha256"
    fetch(base + "/package.json", package)
    fetch(base + "/package.json.sha256", checksum)
    return tag, package, checksum


class Lab:
    def __init__(self, path):
        self.root = Path(path)
        if not self.root.is_absolute() or self.root == Path("/") or self.root.resolve() != self.root:
            raise LabError("LAB root must be an absolute, non-symlink path")
        if Path("/opt/vertep/docker-compose.yml").exists() or Path("/opt/vertep/.env").exists():
            raise LabError("Vertep CORE is installed on this host; LAB must be separate")
        self.env = self.root / "lab.env"
        self.runtime = self.root / "docker-compose.yml"
        self.source = (self.root / "src/deploy/lab/docker-compose.web.yml",
                       self.root / "src/deploy/lab/docker-compose.web.build.yml")
        self.backups = self.root / "backups"

    def installed(self):
        return self.env.is_file() and (self.runtime.is_file() or all(p.is_file() for p in self.source))

    def files(self):
        if not self.installed():
            raise LabError("LAB is not installed")
        for path in (self.env, self.root, self.runtime, *self.source):
            if path.is_symlink():
                raise LabError("Unexpected symbolic link in LAB installation")
        ids = output(["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={PROJECT}"]).split()
        possible = [(self.runtime,), self.source]
        selected = None
        for cid in ids:
            label = output(["docker", "inspect", "-f",
                            '{{index .Config.Labels "com.docker.compose.project.config_files"}}', cid])
            match = next((p for p in possible if label == ",".join(map(str, p))), None)
            if match is None or selected is not None and selected != match:
                raise LabError("Docker LAB project belongs to a different or mixed installation")
            selected = match
        if selected is None:
            selected = (self.runtime,) if self.runtime.is_file() else self.source
        if not all(p.is_file() for p in selected):
            raise LabError("LAB Compose configuration missing")
        if not re.search(r"(?m)^name:\s*vertep-lab-web\s*$", selected[0].read_text()):
            raise LabError("Unrecognised LAB Compose project")
        return selected

    def compose(self, files, *args, env=None, capture=False, check=True):
        cmd = ["docker", "compose", "--project-directory", self.root, "--env-file", env or self.env, "-p", PROJECT]
        for path in files:
            cmd.extend(["-f", path])
        return run([*cmd, *args], capture=capture, check=check)

    @contextlib.contextmanager
    def lock(self):
        if not self.installed():
            raise LabError("LAB is not installed")
        fd = os.open(self.root / ".host-cli.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise LabError("Another LAB host operation is active") from None
            yield
        finally:
            os.close(fd)

    def status(self):
        if not self.installed():
            print("LAB: not installed")
            return
        print("LAB:", env_value(self.env, "LAB_VERSION") or "development/unknown")
        print("Root:", self.root)
        print("Free disk:", shutil.disk_usage(self.root).free // (1024**2), "MiB")
        if (self.root / ".update-pending").exists():
            print("WARNING: interrupted update; backup:", (self.root / ".update-pending").read_text())
        self.compose(self.files(), "ps", "--all")

    def volumes(self):
        root = Path(output(["docker", "info", "--format", "{{.DockerRootDir}}"])).resolve()
        result = {}
        names = output(["docker", "volume", "ls", "-q", "--filter", f"label=com.docker.compose.project={PROJECT}"]).split()
        for name in names:
            value = json.loads(output(["docker", "volume", "inspect", "--format", "{{json .}}", name]))
            label = value.get("Labels") or {}
            suffix = label.get("com.docker.compose.volume")
            path = Path(value["Mountpoint"])
            if (suffix not in VOLUMES or name != f"{PROJECT}_{suffix}" or label.get("com.docker.compose.project") != PROJECT
                    or value.get("Driver") != "local" or value.get("Options") or path != root / "volumes" / name / "_data"
                    or path.resolve() != path or not path.is_dir()):
                raise LabError("Unexpected LAB volume; refuses to change state")
            result[suffix] = path
        return result

    def ensure_idle(self, volumes):
        # Check persisted state directly (lab.cli status converts RUNNING rows
        # to PAUSED when it opens a new context). No GPU action is requested.
        state = volumes.get("lab-web-state")
        if state is None:
            return
        queue, lease = state / "workspace/.lab/queue.json", state / "workspace/.lab/lease.json"
        for path in (queue, lease):
            if path.resolve() != path or (path.exists() and not path.is_file()):
                raise LabError("Cannot verify LAB maintenance state")
        if queue.exists():
            value = json.loads(queue.read_text())
            if not isinstance(value, list):
                raise LabError("Cannot verify LAB queue")
            if any(not isinstance(row, dict) or str(row.get("state")).upper() == "RUNNING" for row in value):
                raise LabError("LAB has running or invalid tasks; wait until they finish")
        if lease.exists() and json.loads(lease.read_text()):
            raise LabError("LAB has a GPU lease; release it before maintenance")

    def update(self):
        with self.lock():
            files = self.files()
            if files != (self.runtime,):
                raise LabError("Development install: update through explicit --build-from-source")
            old = env_value(self.env, "LAB_VERSION")
            version(old)
            if (self.root / ".update-pending").exists():
                raise LabError("Interrupted LAB update; inspect backup before retry")
            with tempfile.TemporaryDirectory(prefix=".update-stage-", dir=self.root) as temp:
                stage = Path(temp)
                tag, package, checksum = download(stage)
                compose, values, cli = verify_package(package, checksum, tag)
                if version(values["LAB_VERSION"]) < version(old):
                    raise LabError("Downgrade is not allowed by update")
                had_runtime = bool(output(["docker", "ps", "-aq", "--filter",
                                           f"label=com.docker.compose.project={PROJECT}"]))
                if version(values["LAB_VERSION"]) == version(old) and had_runtime:
                    print("LAB is already current:", old)
                    return
                new_env, new_compose = stage / "lab.env", stage / "docker-compose.yml"
                atomic(new_env, changed_env(self.env.read_bytes(), values))
                atomic(new_compose, compose)
                self.compose((new_compose,), "config", "-q", env=new_env)
                # Pull first, while the old installation remains fully intact.
                self.compose((new_compose,), "pull", "-q", env=new_env)
                volume_paths = self.volumes()
                self.ensure_idle(volume_paths)
                self.backups.mkdir(mode=0o700, exist_ok=True)
                if self.backups.is_symlink():
                    raise LabError("Invalid LAB backup directory")
                backup = Path(tempfile.mkdtemp(prefix=f"update-{old}-", dir=self.backups))
                for path in (self.env, self.runtime):
                    shutil.copy2(path, backup / path.name)
                pkg = self.root / "package"
                if pkg.exists():
                    if pkg.is_symlink():
                        raise LabError("Invalid LAB package directory")
                    shutil.copytree(pkg, backup / "package", symlinks=True)
                installed_cli = Path("/usr/local/bin/vertep-lab")
                replace_cli = bool(cli) and Path(__file__).resolve() == installed_cli and installed_cli.is_file()
                if replace_cli:
                    shutil.copy2(installed_cli, backup / "vertep-lab")
                stopped = switched = False
                archive_hashes = {}
                marker = self.root / ".update-pending"
                atomic(marker, str(backup).encode())
                try:
                    stopped = True
                    # Stop ingress first, then verify work before stopping the
                    # control/executor services. Existing in-flight tasks are
                    # checked again after the graceful stop.
                    self.compose(files, "stop", "-t", "60", "lab-web")
                    self.ensure_idle(volume_paths)
                    self.compose(files, "stop", "-t", "60")
                    self.ensure_idle(volume_paths)
                    # Preserve all named LAB volumes, including eval data, before
                    # the new runtime may mutate them. Originals are not deleted.
                    for name, path in volume_paths.items():
                        archive = backup / (name + ".tar.gz")
                        partial = archive.with_suffix(".partial")
                        try:
                            run(["tar", "-C", path, "-czpf", partial, "."])
                            run(["tar", "-tzf", partial], capture=True)
                            with partial.open("rb") as stream:
                                archive_hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
                                os.fsync(stream.fileno())
                            os.replace(partial, archive)
                        finally:
                            partial.unlink(missing_ok=True)
                    atomic(backup / "volume-sha256.json", json.dumps(archive_hashes, sort_keys=True).encode())
                    switched = True
                    atomic(self.runtime, compose)
                    atomic(self.env, new_env.read_bytes())
                    self.compose(files, "up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "180")
                    pkg.mkdir(mode=0o700, exist_ok=True)
                    atomic(pkg / "package.json", package.read_bytes())
                    atomic(pkg / "package.json.sha256", checksum.read_bytes())
                    atomic(pkg / "images.env", ("\n".join(f"{key}={value}" for key, value in values.items()) + "\n").encode())
                    # The verified component may update its own host CLI.
                    if replace_cli:
                        atomic(installed_cli, cli, mode=0o755)
                    marker.unlink()
                    print("LAB updated:", old, "->", values["LAB_VERSION"], "backup:", backup)
                except BaseException:
                    if switched:
                        # Keep a durable recovery marker if any rollback step fails.
                        self.compose(files, "stop", "-t", "60")
                        atomic(self.runtime, (backup / "docker-compose.yml").read_bytes())
                        atomic(self.env, (backup / "lab.env").read_bytes())
                        current_volumes = self.volumes()
                        if any(current_volumes.get(name) != path for name, path in volume_paths.items()):
                            raise LabError("LAB volume identity changed; rollback requires review")
                        # Verify every archive before touching any volume.
                        for name in volume_paths:
                            archive = backup / (name + ".tar.gz")
                            with archive.open("rb") as stream:
                                if hashlib.file_digest(stream, "sha256").hexdigest() != archive_hashes.get(name):
                                    raise LabError("LAB rollback archive checksum mismatch")
                            run(["tar", "-tzf", archive], capture=True)
                        for name, path in volume_paths.items():
                            archive = backup / (name + ".tar.gz")
                            for entry in path.iterdir():
                                if entry.is_dir() and not entry.is_symlink():
                                    shutil.rmtree(entry)
                                else:
                                    entry.unlink()
                            run(["tar", "-C", path, "-xzpf", archive])
                        if (backup / "package").is_dir():
                            if pkg.is_dir():
                                shutil.rmtree(pkg)
                            shutil.copytree(backup / "package", pkg, symlinks=True)
                        elif pkg.is_dir():
                            shutil.rmtree(pkg)
                        if replace_cli:
                            atomic(installed_cli, (backup / "vertep-lab").read_bytes(), mode=0o755)
                    if stopped:
                        if had_runtime:
                            self.compose(files, "up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "180")
                        else:
                            self.compose(files, "down")
                    marker.unlink(missing_ok=True)
                    raise

    def remove(self, keep, purge, yes):
        with self.lock():
            files = self.files()
            if not keep and not purge:
                if not sys.stdin.isatty():
                    raise LabError("Choose --keep-data or --purge-data explicitly")
                choice = input("1) Видалити LAB, залишити дані, налаштування й бекапи\n2) Видалити LAB разом з усіма даними й бекапами\nВибір [1/2]: ")
                if choice not in {"1", "2"}:
                    raise LabError("Cancelled")
                keep, purge = choice == "1", choice == "2"
            if purge and self.root != DEFAULT_ROOT and not (self.root / ".vertep-lab-installation").is_file():
                raise LabError("Refusing to purge unmarked custom LAB root")
            if not yes:
                if not sys.stdin.isatty() or input("Confirm removal [yes]: ") != "yes":
                    raise LabError("Cancelled")
            if (self.root / ".update-pending").exists() and not purge:
                raise LabError("Interrupted LAB update; inspect backup before removal, or explicitly purge all LAB data")
            self.ensure_idle(self.volumes())
            args = ["--profile", "*", "down", "--rmi", "all", "--remove-orphans"]
            if purge:
                args.append("--volumes")
            self.compose(files, *args)
            if purge:
                shutil.rmtree(self.root)
                print("LAB removed with its data and backups")
            else:
                print("LAB runtime removed; data, volumes, configuration and backups preserved")


def main():
    parser = argparse.ArgumentParser(prog="vertep-lab")
    parser.add_argument("--root", default=os.environ.get("VERTEP_LAB_ROOT", str(DEFAULT_ROOT)))
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    sub.add_parser("update")
    remove = sub.add_parser("remove")
    modes = remove.add_mutually_exclusive_group()
    modes.add_argument("--keep-data", action="store_true")
    modes.add_argument("--purge-data", action="store_true")
    remove.add_argument("--yes", action="store_true")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.exit(1, "Run with sudo: vertep-lab manages the isolated LAB host\n")
    try:
        lab = Lab(args.root)
        if args.command == "remove":
            lab.remove(args.keep_data, args.purge_data, args.yes)
        else:
            getattr(lab, args.command)()
        return 0
    except (LabError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"VERTEP LAB: {error}", file=sys.stderr)
        return 1
    except Exception as error:
        # InvalidSignature etc. Never dump a package or credentials.
        print(f"VERTEP LAB: operation failed ({type(error).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
