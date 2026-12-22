"""Offline build context and local image preflight for the Character Engine module."""

import argparse
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODULE = HERE.parent
PREFIX = "modules/character_engine/"
ADAPTER = PREFIX + "module_app.py"
UI = PREFIX + "extension/index.html"
RUNTIME_FILES = ("ce5_postgres.py", "ce5_runtime.py", "ce5_support_postgres.py", "characters_gateway.py", "cognition.py", "condition.py", "cycle_journal.py",
                 "api_v1.py", "api_store.py", "api_access.py", "dbapi.py", "domain.py", "evolution.py", "goals.py", "memory.py", "modes.py", "package.py", "postgres_store.py",
                 "reflection.py", "session_postgres.py", "sessions.py", "simulation.py", "simulation_runtime.py", "store.py",
                 "telegram_bot.py", "telegram_internal.py", "telegram_text.py", "text_gateway.py",
                 "turn_runtime.py", "turn_service.py", "unified_memory.py")
WHEELS = {
    "asn1crypto-1.5.1-py2.py3-none-any.whl": "db4e40728b728508912cbb3d44f19ce188f218e9eba635821bb4b68564f8fd67",
    "pg8000-1.31.6-py3-none-any.whl": "1ffe27af94fa5b37ce6885b98d591dc75562ff076859bf50ca7729af59345a80",
    "python_dateutil-2.9.0.post0-py2.py3-none-any.whl": "a8b2bc7bffae282281c8140a97d3aa9c14da0b136dfe83f850eea9a5f7470427",
    "scramp-1.5.0-py3-none-any.whl": "8280608f568e81da9e9c9d69cac1331b836622d9b48bf5c5e400e16129c6d1fa",
    "six-1.17.0-py2.py3-none-any.whl": "4721f391ed90541fddacab5acf947aa0d3dc7d27b2e1e8eda2be8970586c3274",
}
DOCKER = ("docker", "--host", "unix:///var/run/docker.sock")
PINNED = re.compile(r"[a-z0-9][a-z0-9._/:-]*@sha256:[0-9a-f]{64}")
REVISION = re.compile(r"[0-9a-f]{40}")


def read(path: Path) -> bytes:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 256 * 1024:
        raise ValueError(f"not a bounded regular build input: {path.name}")
    return path.read_bytes()


def sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def wheel_inputs(wheelhouse: Path) -> dict[str, bytes]:
    """Only these five bytestrings can reach the deterministic TAR."""
    if wheelhouse.is_symlink() or not wheelhouse.is_dir():
        raise ValueError("wheelhouse must be a real directory")
    files = {}
    for name, digest in sorted(WHEELS.items()):
        # Do not accept symlinks or special files, or read an unbounded payload.
        with os.fdopen(os.open(wheelhouse / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError(f"not a regular wheel: {name}")
            payload = source.read(256 * 1024 + 1)
        if len(payload) > 256 * 1024 or sha(payload) != digest:
            raise ValueError(f"wheel SHA-256 mismatch: {name}")
        files[f"wheelhouse/{name}"] = payload
    return files


def inputs(revision: str) -> tuple[dict[str, bytes], dict[str, str]]:
    adapter = read(MODULE / "module_app.py")
    ui = read(MODULE / "extension/index.html")
    identities = {
        "SOURCE_REVISION": revision,
        "ADAPTER_SHA256": sha(adapter),
        "UI_SHA256": sha(ui),
    }
    return {
        "Dockerfile": read(HERE / "Dockerfile"),
        "runtime-requirements.txt": read(HERE / "runtime-requirements.txt"),
        ADAPTER: adapter,
        **{PREFIX + name: read(MODULE / name) for name in RUNTIME_FILES},
        UI: ui,
        UI + ".sha256": (identities["UI_SHA256"] + "\n").encode("ascii"),
    }, identities


def context(output: Path, files: dict[str, bytes]) -> None:
    with output.open("xb") as target, tarfile.open(fileobj=target, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for path, data in sorted(files.items()):
            item = tarfile.TarInfo(path)
            item.size, item.mode = len(data), 0o444
            tar.addfile(item, io.BytesIO(data))


def inspect_local(image: str) -> dict:
    response = subprocess.run(
        [*DOCKER, "image", "inspect", image],
        capture_output=True, check=True, text=True, timeout=20,
    )
    entries = json.loads(response.stdout)
    if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
        raise ValueError("unexpected local image inspection response")
    return entries[0]


def healthcheck_command() -> str:
    """The only health probe the image may carry: the one in the reviewed Dockerfile."""
    return re.search(r"^HEALTHCHECK .*\\\n\s+CMD (.+)$", (HERE / "Dockerfile").read_text(encoding="utf-8"), re.M).group(1)


def validate_image(data: dict, image: str, identities: dict[str, str]) -> None:
    config = data.get("Config") or {}
    labels = config.get("Labels") or {}
    if image not in (data.get("RepoDigests") or ()):
        raise ValueError("exact qualified image digest not present in the local image store")
    if (
        data.get("Os") != "linux"
        or config.get("WorkingDir") != "/app"
        or config.get("User") != "65532:65532"
        or config.get("Entrypoint") != ["python", "-m", "modules.character_engine.module_app"]
        or config.get("Cmd") not in (None, [])
        or set(config.get("ExposedPorts") or {}) != {"8080/tcp"}
        or config.get("Volumes")
        or (config.get("Healthcheck") or {}).get("Test") != ["CMD-SHELL", healthcheck_command()]
    ):
        raise ValueError("local image configuration does not match the Worker module contract")
    expected = {
        "org.opencontainers.image.revision": identities["SOURCE_REVISION"],
        "io.vertep.character_engine.adapter-sha256": identities["ADAPTER_SHA256"],
        "io.vertep.character_engine.ui-sha256": identities["UI_SHA256"],
    }
    if any(labels.get(key) != value for key, value in expected.items()):
        raise ValueError("local image labels do not match the candidate checkout inputs")
    env_names = [entry.partition("=")[0] for entry in config.get("Env") or []]
    if any(name.startswith(("VERTEP_", "PG")) for name in env_names):
        raise ValueError("runtime Vertep/PostgreSQL values must not be baked into the image")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    pack = sub.add_parser("context")
    pack.add_argument("--base-image", required=True)
    pack.add_argument("--output", required=True, type=Path)
    pack.add_argument("--wheelhouse", required=True, type=Path)
    preflight = sub.add_parser("preflight")
    preflight.add_argument("--image", required=True)
    for command in (pack, preflight):
        command.add_argument("--source-revision", required=True)
    args = parser.parse_args(argv)
    pinned = args.base_image if args.command == "context" else args.image
    if PINNED.fullmatch(pinned) is None:
        parser.error("supply a repository-qualified immutable sha256 image reference, not a local ID/tag")
    if REVISION.fullmatch(args.source_revision) is None:
        parser.error("supply the full 40-character source revision")
    try:
        files, identities = inputs(args.source_revision)
        if args.command == "context":
            context(args.output, {**files, **wheel_inputs(args.wheelhouse)})
            print(json.dumps({"BASE_IMAGE": pinned, **identities}, sort_keys=True))
        else:
            validate_image(inspect_local(pinned), pinned, identities)
            print("Local image configuration checked; signing and runtime qualification remain blocked")
    except subprocess.SubprocessError:
        parser.error("unable to inspect exact image in the local Docker store; no pull attempted")
    except (OSError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
