"""Offline context and local image preflight for the status-only module."""

import argparse
import hashlib
import io
import json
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
        ADAPTER: adapter,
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
        or config.get("Healthcheck")
    ):
        raise ValueError("local image configuration does not match the Worker status-only contract")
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
            context(args.output, files)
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
