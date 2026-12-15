"""Build/check unsigned exact CORE signing input for the CE4 status candidate.

No credentials, signing, OCI lookup, deployment, or inference. Candidate
identity and verified digests must come from an independent qualification.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from core.module.manifest import ModuleManifest

MODULE = "character_engine"
UI = "index.html"
MIGRATION_ID = "m001_initial"
SQL = f"migrations/{MIGRATION_ID}.sql"
REPOSITORY = "github.com/fylypovych/vertep"
IMAGE_REF = re.compile(r"[a-z0-9][a-z0-9._/:-]*@sha256:[0-9a-f]{64}")
SHA256 = re.compile(r"[0-9a-f]{64}")
REVISION = re.compile(r"[0-9a-f]{40}")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:\.[0-9]+)?")
UI_LIMIT, SQL_LIMIT = 256 * 1024, 64 * 1024
MANIFEST_LIMIT, BUNDLE_LIMIT = 16 * 1024, 512 * 1024
FILES = {UI: UI_LIMIT, SQL: SQL_LIMIT}
EMPTY = ("capabilities", "dependencies", "provides", "requires", "secret_refs", "services", "permissions")
MANIFEST_FIELDS = set(EMPTY) | {
    "schema_version", "name", "module_id", "version", "kind", "description",
    "core_compatibility", "placement", "resource_requirements", "api", "ui",
    "migrations", "health", "publisher", "provenance", "container",
}


@dataclass(frozen=True)
class Qualification:
    image: str
    source_revision: str
    core_version: str
    ui_sha256: str
    migration_sha256: str

    def __post_init__(self):
        checks = (
            (self.image, IMAGE_REF, "image digest reference"),
            (self.source_revision, REVISION, "full source revision"),
            (self.core_version, VERSION, "tested CORE version"),
            (self.ui_sha256, SHA256, "UI digest"),
            (self.migration_sha256, SHA256, "migration digest"),
        )
        for value, expression, field in checks:
            if type(value) is not str or len(value) > 256 or expression.fullmatch(value) is None:
                raise ValueError(f"invalid qualification input: {field}")


def canonical(content: dict) -> bytes:
    # Matches core/module/packages.py:verify_package exactly for allowed values.
    return json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _pairs(items: list[tuple]) -> dict:
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _integer(raw: str) -> int:
    if re.fullmatch(r"[0-9]{1,9}", raw) is None:
        raise ValueError("unsupported integer")
    return int(raw)


def _forbid_number(_: str) -> None:
    raise ValueError("unsupported JSON number")


def _load(raw: bytes, limit: int) -> dict:
    if type(raw) is not bytes or not 0 < len(raw) <= limit:
        raise ValueError("input size outside allowed bounds")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_int=_integer,
                          parse_float=_forbid_number, parse_constant=_forbid_number)
    except (UnicodeDecodeError, RecursionError) as error:
        raise ValueError("invalid bounded UTF-8 JSON") from error
    if type(data) is not dict:
        raise ValueError("JSON root must be an object")
    return data


def _fields(value: object, fields: set[str], error: str) -> dict:
    if type(value) is not dict or set(value) != fields:
        raise ValueError(error)
    return value


def _verify_manifest(data: dict, qualified: Qualification) -> None:
    _fields(data, MANIFEST_FIELDS, "incomplete manifest or unexpected manifest fields")
    if (
        data["schema_version"] != "2.0"
        or data["name"] != MODULE
        or data["module_id"] != MODULE
        or data["kind"] != "application"
        or any(data[key] != [] for key in EMPTY)
    ):
        raise ValueError("unexpected module identity, kind or privileges")
    desc, version = data["description"], data["version"]
    if (type(desc) is not str or not 0 < len(desc) <= 512 or not desc.isprintable()
            or type(version) is not str or len(version) > 32 or VERSION.fullmatch(version) is None):
        raise ValueError("complete module description and version are required")
    if data["core_compatibility"] != {"min": qualified.core_version, "max": qualified.core_version}:
        raise ValueError("status candidate must pin the exact tested CORE version")
    p = _fields(data["placement"], {"target", "scaling", "requires_gpu"}, "unexpected placement")
    if p["target"] != "any" or p["scaling"] != "single_owner" or p["requires_gpu"] is not False:
        raise ValueError("expected single-owner CPU placement")
    resources = data["resource_requirements"]
    if (type(resources) is not dict or "min_vram_mb" not in resources
            or set(resources) - {"min_vram_mb", "min_cpu_cores", "min_ram_mb"}
            or any(type(v) is not int or v < 0 for v in resources.values())
            or resources["min_vram_mb"] != 0):
        raise ValueError("invalid status candidate resource requirements")
    if data["container"] != {"image": qualified.image, "port": 8080}:
        raise ValueError("container digest/port does not match the candidate")
    if data["api"] != {"namespace": MODULE, "version": "1.0", "routes": ["/status"]}:
        raise ValueError("API must only declare the status route")
    health = _fields(data["health"], {"self_test", "timeout_seconds"}, "missing health contract")
    if health["self_test"] != "health":
        raise ValueError("unexpected readiness probe")
    if data["migrations"] != [{"id": MIGRATION_ID, "version": version}]:
        raise ValueError("unexpected migration list")
    if data["provenance"] != {"repository": REPOSITORY, "revision": qualified.source_revision}:
        raise ValueError("repository/source revision do not match the candidate")
    if type(data["publisher"]) is not str or not data["publisher"]:
        raise ValueError("candidate publisher is required")

    ui = _fields(data["ui"], {"entry", "files", "navigation"}, "missing complete UI declaration")
    if ui["entry"] != UI or ui["files"] != {UI: qualified.ui_sha256}:
        raise ValueError("UI allowlist or digest does not match the candidate")
    navigation = ui["navigation"]
    if type(navigation) is not list or len(navigation) > 1:
        raise ValueError("unexpected navigation")
    for item in navigation:
        item = _fields(item, {"id", "label", "admin_only"}, "unexpected navigation entry")
        label = item["label"]
        if (item["id"] != MODULE or item["admin_only"] is not True
                or type(label) is not str or not 0 < len(label) <= 80 or not label.isprintable()):
            raise ValueError("navigation must not expose another route")
    ModuleManifest.from_dict(data)


def _verify_files(files: dict[str, bytes], qualified: Qualification) -> None:
    _fields(files, set(FILES), "invalid bundle path allowlist")
    expected = {UI: qualified.ui_sha256, SQL: qualified.migration_sha256}
    for path, limit in FILES.items():
        data = files[path]
        if type(data) is not bytes or not 0 < len(data) <= limit:
            raise ValueError(f"invalid size of {path}")
        if hashlib.sha256(data).hexdigest() != expected[path]:
            raise ValueError(f"digest mismatch for {path}")


def build_unsigned(manifest_raw: bytes, files: dict[str, bytes], qualified: Qualification) -> bytes:
    """Return canonical signing payload only; no signer or signature fields."""
    manifest = _load(manifest_raw, MANIFEST_LIMIT)
    _verify_manifest(manifest, qualified)
    _verify_files(files, qualified)
    content = {"manifest": manifest, "files": {p: base64.b64encode(files[p]).decode("ascii") for p in FILES}}
    raw = canonical(content)
    if len(raw) > BUNDLE_LIMIT:
        raise ValueError("unsigned payload exceeds maximum size")
    return raw


def validate_unsigned(raw: bytes, qualified: Qualification) -> None:
    content = _load(raw, BUNDLE_LIMIT)
    _fields(content, {"manifest", "files"}, "expected unsigned CORE payload; signer/signature forbidden")
    files = _fields(content["files"], set(FILES), "invalid bundle path allowlist")
    decoded = {}
    for name in FILES:
        b64 = files[name]
        if type(b64) is not str or len(b64) > 4 * ((FILES[name] + 2) // 3):
            raise ValueError(f"invalid base64 payload for {name}")
        try:
            decoded[name] = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError) as error:
            raise ValueError(f"invalid base64 payload for {name}") from error
    # Compare exact bytes: reject equivalent JSON formatting and noncanonical base64 padding.
    try:
        expected = build_unsigned(canonical(content["manifest"]), decoded, qualified)
    except UnicodeEncodeError as error:
        raise ValueError("invalid UTF-8 in manifest") from error
    if raw != expected:
        raise ValueError("not canonical unsigned payload bytes")


def _read(path: Path, limit: int) -> bytes:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("candidate input must be a regular file, not a symlink")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if not 0 < len(raw) <= limit:
        raise ValueError("candidate input size outside allowed bounds")
    return raw


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build, check = commands.add_parser("create"), commands.add_parser("validate")
    for cmd in (build, check):
        cmd.add_argument("--image", required=True)
        cmd.add_argument("--source-revision", required=True)
        cmd.add_argument("--core-version", required=True)
        cmd.add_argument("--ui-sha256", required=True)
        cmd.add_argument("--migration-sha256", required=True)
    for field in ("manifest", "ui", "migration", "out"):
        build.add_argument(f"--{field}", required=True, type=Path)
    check.add_argument("--bundle", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        qualified = Qualification(args.image, args.source_revision, args.core_version,
                                  args.ui_sha256, args.migration_sha256)
        if args.command == "create":
            if not args.out.name.endswith(".unsigned.json"):
                raise ValueError("output must end in .unsigned.json")
            raw = build_unsigned(_read(args.manifest, MANIFEST_LIMIT),
                                 {UI: _read(args.ui, UI_LIMIT), SQL: _read(args.migration, SQL_LIMIT)}, qualified)
            with args.out.open("xb") as stream:
                stream.write(raw)
        else:
            raw = _read(args.bundle, BUNDLE_LIMIT)
            validate_unsigned(raw, qualified)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(f"Unsigned canonical payload SHA-256: {hashlib.sha256(raw).hexdigest()}; not installable")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
