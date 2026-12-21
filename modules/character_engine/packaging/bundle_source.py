"""Build/check unsigned exact CORE input for the CE4 or CE5 candidate.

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
RUNTIME_MIGRATION_ID = "m002_ce5_turns"
RUNTIME_SQL = f"migrations/{RUNTIME_MIGRATION_ID}.sql"
SUPPORT_MIGRATION_ID = "m003_ce5_support"
SUPPORT_SQL = f"migrations/{SUPPORT_MIGRATION_ID}.sql"
DISPATCH_MIGRATION_ID = "m004_ce5_dispatch"
DISPATCH_SQL = f"migrations/{DISPATCH_MIGRATION_ID}.sql"
SESSION_MIGRATION_ID = "m005_session_history"
SESSION_SQL = f"migrations/{SESSION_MIGRATION_ID}.sql"
BOT_MIGRATION_ID = "m006_bot_directory"
BOT_SQL = f"migrations/{BOT_MIGRATION_ID}.sql"
MODE_MIGRATION_ID = "m007_character_modes"
MODE_SQL = f"migrations/{MODE_MIGRATION_ID}.sql"
MEMORY_PERMISSION = "character_engine.memory.unified"
MEMORY_REQUIREMENT = {"type": "api", "name": "characters_conversation_memory", "min_version": "1.0", "max_version": "1.0"}
CHARACTERS_DEPENDENCY = {"name": "characters", "min_version": "0.0.4.24"}
CHARACTERS_PROFILE_API = {"type": "api", "name": "characters", "version": "1.0"}
ENGINE_API = {"type": "api", "name": MODULE, "version": "1.0"}
CE1_RESOURCES = {"min_vram_mb": 0, "min_cpu_cores": 1, "min_ram_mb": 512}

CONDITION_MIGRATION_ID = "m008_character_condition"
CONDITION_SQL = f"migrations/{CONDITION_MIGRATION_ID}.sql"
CYCLE_MIGRATION_ID = "m009_cycle_journal"
CYCLE_SQL = f"migrations/{CYCLE_MIGRATION_ID}.sql"
GOAL_MIGRATION_ID = "m010_character_goals"
GOAL_SQL = f"migrations/{GOAL_MIGRATION_ID}.sql"
REFLECTION_MIGRATION_ID = "m011_character_reflection"
REFLECTION_SQL = f"migrations/{REFLECTION_MIGRATION_ID}.sql"
ENGINE_MODE_MIGRATION_ID = "m012_engine_mode"
ENGINE_MODE_SQL = f"migrations/{ENGINE_MODE_MIGRATION_ID}.sql"
CE1_MIGRATION_ID = "m013_ce1_packages"
CE1_SQL = f"migrations/{CE1_MIGRATION_ID}.sql"
APPROVAL_MIGRATION_ID = "m014_ce1_protected_approvals"
APPROVAL_SQL = f"migrations/{APPROVAL_MIGRATION_ID}.sql"
MODE_ROUTE = "/mode"
BOT_PERMISSION = "character_engine.telegram.private"
TEXT_REQUIREMENT = {"type": "capability", "name": "text_generation", "min_version": "1.0"}
RUNTIME_ROUTE = "/ce5/{instance}/revision"
CHARACTER_ROUTE = "/characters/{brand_id}/{character_id}/profile"
PRIVATE_TEXT_PERMISSION = "character_engine.text.private"
CHARACTER_PERMISSION = "character_engine.characters.read"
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
    runtime_migration_sha256: str | None = None
    support_migration_sha256: str | None = None
    character_profile: bool = False
    dispatch_migration_sha256: str | None = None
    session_migration_sha256: str | None = None
    bot_migration_sha256: str | None = None
    mode_migration_sha256: str | None = None
    unified_memory: bool = False
    condition_migration_sha256: str | None = None
    cycle_migration_sha256: str | None = None
    goal_migration_sha256: str | None = None
    reflection_migration_sha256: str | None = None
    core_max: str | None = None  # None: exactly core_version
    engine_mode_migration_sha256: str | None = None
    ce1_migration_sha256: str | None = None  # Independent release only.
    approval_migration_sha256: str | None = None

    @property
    def ce1_contract(self) -> bool:
        return self.ce1_migration_sha256 is not None

    def __post_init__(self):
        checks = (
            (self.image, IMAGE_REF, "image digest reference"),
            (self.source_revision, REVISION, "full source revision"),
            (self.core_version, VERSION, "tested CORE version"),
            (self.core_max or self.core_version, VERSION, "maximum CORE version"),
            (self.ui_sha256, SHA256, "UI digest"),
            (self.migration_sha256, SHA256, "migration digest"),
        )
        if self.runtime_migration_sha256 is not None:
            checks += ((self.runtime_migration_sha256, SHA256, "CE5 migration digest"),)
        if self.support_migration_sha256 is not None:
            if self.runtime_migration_sha256 is None:
                raise ValueError("CE5 support requires the CE5 runtime migration")
            checks += ((self.support_migration_sha256, SHA256, "CE5 support migration digest"),)
        if self.dispatch_migration_sha256 is not None:
            if self.support_migration_sha256 is None:
                raise ValueError("CE5 dispatch requires the CE5 support migration")
            checks += ((self.dispatch_migration_sha256, SHA256, "CE5 dispatch migration digest"),)
        if self.session_migration_sha256 is not None:
            if self.dispatch_migration_sha256 is None:
                raise ValueError("CE6 conversation history requires CE5 dispatch")
            checks += ((self.session_migration_sha256, SHA256, "CE6 conversation migration digest"),)
        if self.bot_migration_sha256 is not None:
            if self.session_migration_sha256 is None:
                raise ValueError("Telegram authorization requires the conversation store")
            checks += ((self.bot_migration_sha256, SHA256, "Telegram directory migration digest"),)
        if self.mode_migration_sha256 is not None:
            if self.bot_migration_sha256 is None:
                raise ValueError("the mode-aware package requires the full CE5/CE6 storage profile")
            checks += ((self.mode_migration_sha256, SHA256, "character mode migration digest"),)
        if self.condition_migration_sha256 is not None:
            if self.mode_migration_sha256 is None:
                raise ValueError("the condition store requires mode epochs")
            checks += ((self.condition_migration_sha256, SHA256, "character condition migration digest"),)
        if self.cycle_migration_sha256 is not None:
            if self.condition_migration_sha256 is None:
                raise ValueError("the simulation cycle journal requires the advanced storage profile")
            checks += ((self.cycle_migration_sha256, SHA256, "simulation cycle migration digest"),)
        if self.goal_migration_sha256 is not None:
            if self.cycle_migration_sha256 is None:
                raise ValueError("the goal store requires the advanced storage profile")
            checks += ((self.goal_migration_sha256, SHA256, "character goals migration digest"),)
        if self.reflection_migration_sha256 is not None:
            if self.goal_migration_sha256 is None or self.unified_memory is not True:
                raise ValueError("explicit reflection requires unified #506 and the advanced storage profile")
            checks += ((self.reflection_migration_sha256, SHA256, "character reflection migration digest"),)
        if self.engine_mode_migration_sha256 is not None:
            if self.mode_migration_sha256 is None:
                raise ValueError("the module-wide mode requires the two-mode candidate")
            checks += ((self.engine_mode_migration_sha256, SHA256, "engine mode migration digest"),)
        if self.ce1_contract:
            if not self.unified_memory or not self.engine_mode_migration_sha256:
                raise ValueError("the CE1 release contract requires the scoped memory provider and engine mode")
            checks += ((self.ce1_migration_sha256, SHA256, "CE1 API migration digest"),)
        if self.approval_migration_sha256 is not None:
            if not self.ce1_contract:
                raise ValueError("protected approvals require CE1")
            checks += ((self.approval_migration_sha256, SHA256, "protected approvals migration digest"),)
        if type(self.unified_memory) is not bool or (self.unified_memory and not self.mode_migration_sha256):
            raise ValueError("unified #506 memory requires the two-mode candidate")
        if type(self.character_profile) is not bool or (self.character_profile and self.runtime_migration_sha256 is None):
            raise ValueError("scoped character profile requires an explicitly qualified CE5 runtime")
        for value, expression, field in checks:
            if type(value) is not str or len(value) > 256 or expression.fullmatch(value) is None:
                raise ValueError(f"invalid qualification input: {field}")


    @property
    def file_digests(self) -> dict[str, str]:
        expected = {UI: self.ui_sha256, SQL: self.migration_sha256}
        if self.runtime_migration_sha256 is not None:
            expected[RUNTIME_SQL] = self.runtime_migration_sha256
        if self.support_migration_sha256 is not None:
            expected[SUPPORT_SQL] = self.support_migration_sha256
        if self.dispatch_migration_sha256 is not None:
            expected[DISPATCH_SQL] = self.dispatch_migration_sha256
        if self.session_migration_sha256 is not None:
            expected[SESSION_SQL] = self.session_migration_sha256
        if self.bot_migration_sha256 is not None:
            expected[BOT_SQL] = self.bot_migration_sha256
        if self.mode_migration_sha256 is not None:
            expected[MODE_SQL] = self.mode_migration_sha256
        if self.condition_migration_sha256 is not None:
            expected[CONDITION_SQL] = self.condition_migration_sha256
        if self.cycle_migration_sha256 is not None:
            expected[CYCLE_SQL] = self.cycle_migration_sha256
        if self.goal_migration_sha256 is not None:
            expected[GOAL_SQL] = self.goal_migration_sha256
        if self.reflection_migration_sha256 is not None:
            expected[REFLECTION_SQL] = self.reflection_migration_sha256
        if self.engine_mode_migration_sha256 is not None:
            expected[ENGINE_MODE_SQL] = self.engine_mode_migration_sha256
        if self.ce1_migration_sha256 is not None:
            expected[CE1_SQL] = self.ce1_migration_sha256
        if self.approval_migration_sha256 is not None:
            expected[APPROVAL_SQL] = self.approval_migration_sha256
        return expected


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


def qualified_routes(qualified: Qualification) -> list[str]:
    routes = ["/status"]
    if qualified.runtime_migration_sha256:
        routes.append(RUNTIME_ROUTE)
    if qualified.character_profile:
        routes.append(CHARACTER_ROUTE)
    if qualified.mode_migration_sha256:
        routes.append(MODE_ROUTE)
    if qualified.ce1_contract:
        from modules.character_engine.api_v1 import ROUTES as API_V1_ROUTES

        routes.extend(API_V1_ROUTES)
    return routes


def _verify_manifest(data: dict, qualified: Qualification) -> None:
    _fields(data, MANIFEST_FIELDS, "incomplete manifest or unexpected manifest fields")
    permissions = [CHARACTER_PERMISSION] if qualified.character_profile else []
    if qualified.dispatch_migration_sha256:
        permissions.append(PRIVATE_TEXT_PERMISSION)
    if qualified.bot_migration_sha256:
        permissions.append(BOT_PERMISSION)
    requires = [TEXT_REQUIREMENT] if qualified.dispatch_migration_sha256 else []
    if qualified.unified_memory:
        permissions.append(MEMORY_PERMISSION)
        requires.append(MEMORY_REQUIREMENT)
    if (
        data["schema_version"] != "2.0"
        or data["name"] != MODULE
        or data["module_id"] != MODULE
        or data["kind"] != "application"
        or any(data[key] != [] for key in EMPTY if key not in {"permissions", "requires", "dependencies", "provides"})
        or data["dependencies"] != ([CHARACTERS_DEPENDENCY] if qualified.ce1_contract else [])
        or data["provides"] != ([ENGINE_API] if qualified.ce1_contract else [])
        or data["requires"] != requires
        or data["permissions"] != permissions
    ):
        raise ValueError("unexpected module identity, kind or privileges")
    desc, version = data["description"], data["version"]
    if (type(desc) is not str or not 0 < len(desc) <= 512 or not desc.isprintable()
            or type(version) is not str or len(version) > 32 or VERSION.fullmatch(version) is None):
        raise ValueError("complete module description and version are required")
    if data["core_compatibility"] != {"min": qualified.core_version, "max": qualified.core_max or qualified.core_version}:
        raise ValueError("status candidate must declare the qualified CORE range")
    p = _fields(data["placement"], {"target", "scaling", "requires_gpu"}, "unexpected placement")
    if p["target"] != "any" or p["scaling"] != "single_owner" or p["requires_gpu"] is not False:
        raise ValueError("expected single-owner CPU placement")
    resources = data["resource_requirements"]
    if (type(resources) is not dict or "min_vram_mb" not in resources
            or set(resources) - {"min_vram_mb", "min_cpu_cores", "min_ram_mb"}
            or any(type(v) is not int or v < 0 for v in resources.values())
            or resources["min_vram_mb"] != 0
            or (qualified.ce1_contract and resources != CE1_RESOURCES)):
        raise ValueError("invalid status candidate resource requirements")
    if data["container"] != {"image": qualified.image, "port": 8080}:
        raise ValueError("container digest/port does not match the candidate")
    runtime = qualified.runtime_migration_sha256 is not None
    if data["api"] != {"namespace": MODULE, "version": ENGINE_API["version"], "routes": qualified_routes(qualified)}:
        raise ValueError("API routes do not match the explicitly qualified profile")
    health = _fields(data["health"], {"self_test", "timeout_seconds"}, "missing health contract")
    if health["self_test"] != "health":
        raise ValueError("unexpected readiness probe")
    migrations = [{"id": MIGRATION_ID, "version": version}]
    if runtime:
        migrations.append({"id": RUNTIME_MIGRATION_ID, "version": version})
    if qualified.support_migration_sha256 is not None:
        migrations.append({"id": SUPPORT_MIGRATION_ID, "version": version})
    if qualified.dispatch_migration_sha256 is not None:
        migrations.append({"id": DISPATCH_MIGRATION_ID, "version": version})
    if qualified.session_migration_sha256 is not None:
        migrations.append({"id": SESSION_MIGRATION_ID, "version": version})
    if qualified.bot_migration_sha256 is not None:
        migrations.append({"id": BOT_MIGRATION_ID, "version": version})
    if qualified.mode_migration_sha256 is not None:
        migrations.append({"id": MODE_MIGRATION_ID, "version": version})
    if qualified.condition_migration_sha256 is not None:
        migrations.append({"id": CONDITION_MIGRATION_ID, "version": version})
    if qualified.cycle_migration_sha256 is not None:
        migrations.append({"id": CYCLE_MIGRATION_ID, "version": version})
    if qualified.goal_migration_sha256 is not None:
        migrations.append({"id": GOAL_MIGRATION_ID, "version": version})
    if qualified.reflection_migration_sha256 is not None:
        migrations.append({"id": REFLECTION_MIGRATION_ID, "version": version})
    if qualified.engine_mode_migration_sha256 is not None:
        migrations.append({"id": ENGINE_MODE_MIGRATION_ID, "version": version})
    if qualified.ce1_contract:
        migrations.append({"id": CE1_MIGRATION_ID, "version": version})
    if qualified.approval_migration_sha256 is not None:
        migrations.append({"id": APPROVAL_MIGRATION_ID, "version": version})
    if data["migrations"] != migrations:
        raise ValueError("unexpected migration list for candidate profile")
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
    expected = qualified.file_digests
    _fields(files, set(expected), "invalid bundle path allowlist")
    for path in expected:
        limit = FILES.get(path, SQL_LIMIT)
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
    content = {"manifest": manifest, "files": {p: base64.b64encode(files[p]).decode("ascii") for p in qualified.file_digests}}
    raw = canonical(content)
    if len(raw) > BUNDLE_LIMIT:
        raise ValueError("unsigned payload exceeds maximum size")
    return raw


def validate_unsigned(raw: bytes, qualified: Qualification) -> None:
    content = _load(raw, BUNDLE_LIMIT)
    _fields(content, {"manifest", "files"}, "expected unsigned CORE payload; signer/signature forbidden")
    expected = qualified.file_digests
    files = _fields(content["files"], set(expected), "invalid bundle path allowlist")
    decoded = {}
    for name in expected:
        b64 = files[name]
        limit = FILES.get(name, SQL_LIMIT)
        if type(b64) is not str or len(b64) > 4 * ((limit + 2) // 3):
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


def _version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _read_dependency(raw: bytes, label: str) -> ModuleManifest:
    import yaml

    try:
        data = yaml.safe_load(raw)
        if not isinstance(data, dict):
            raise ValueError("manifest must be a mapping")
        return ModuleManifest.from_dict(data)
    except (yaml.YAMLError, ValueError, TypeError, UnicodeError) as error:
        raise ValueError(f"invalid {label} candidate manifest") from error


def validate_characters_dependency(raw: bytes, core_version: str, core_max: str | None = None) -> None:
    """Check the paired source manifest, not its signature or installed state."""
    provider = _read_dependency(raw, "Characters")
    if not (
        provider.module_id == "characters"
        and provider.kind == "application"
        and _version_tuple(provider.version) >= _version_tuple(CHARACTERS_DEPENDENCY["min_version"])
        and provider.api is not None
        and (provider.api["namespace"], provider.api["version"]) == ("characters", "1.0")
        and CHARACTERS_PROFILE_API in provider.provides
        and provider.core_compatible(core_version)
        and provider.core_compatible(core_max or core_version)
        and {"type": "api", "name": MEMORY_REQUIREMENT["name"], "version": "1.0"} in provider.provides
        and {"id": "m004_conversation_memory", "version": "0.0.4.24"} in provider.migrations
    ):
        raise ValueError("unified memory requires Characters 0.0.4.24+ with Characters and memory APIs 1.0 "
                         "and m004 on the tested CORE range")


def validate_text_dependency(raw: bytes, release_core_version: str) -> None:
    """Check the paired bundled Text capability on this release checkout.

    Text advertises Worker capabilities, not a Gateway API. The actual
    selected Worker/lease is validated by CORE at operation time.
    """
    provider = _read_dependency(raw, "Text")
    if not (
        provider.module_id == "text"
        and provider.kind == "execution"
        and TEXT_REQUIREMENT["name"] in provider.capabilities
        and provider.core_compatible(release_core_version)
    ):
        raise ValueError("Character Engine requires the bundled Text text_generation capability on the release CORE")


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
        cmd.add_argument("--runtime-migration-sha256")
        cmd.add_argument("--support-migration-sha256")
        cmd.add_argument("--dispatch-migration-sha256")
        cmd.add_argument("--session-migration-sha256")
        cmd.add_argument("--bot-migration-sha256")
        cmd.add_argument("--mode-migration-sha256")
        cmd.add_argument("--condition-migration-sha256")
        cmd.add_argument("--cycle-migration-sha256")
        cmd.add_argument("--goal-migration-sha256")
        cmd.add_argument("--reflection-migration-sha256")
        cmd.add_argument("--engine-mode-migration-sha256")
        cmd.add_argument("--character-profile", action="store_true")
        cmd.add_argument("--unified-memory", action="store_true")
        cmd.add_argument("--characters-manifest", type=Path, help="Paired manifest required for unified memory")
    for field in ("manifest", "ui", "migration", "out"):
        build.add_argument(f"--{field}", required=True, type=Path)
    build.add_argument("--runtime-migration", type=Path)
    build.add_argument("--support-migration", type=Path)
    build.add_argument("--dispatch-migration", type=Path)
    build.add_argument("--session-migration", type=Path)
    build.add_argument("--bot-migration", type=Path)
    build.add_argument("--mode-migration", type=Path)
    build.add_argument("--condition-migration", type=Path)
    build.add_argument("--cycle-migration", type=Path)
    build.add_argument("--goal-migration", type=Path)
    build.add_argument("--reflection-migration", type=Path)
    build.add_argument("--engine-mode-migration", type=Path)
    check.add_argument("--bundle", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.unified_memory != (args.characters_manifest is not None):
            raise ValueError("--unified-memory requires --characters-manifest, and vice versa")
        if args.characters_manifest is not None:
            validate_characters_dependency(_read(args.characters_manifest, MANIFEST_LIMIT), args.core_version)
        qualified = Qualification(args.image, args.source_revision, args.core_version,
                                  args.ui_sha256, args.migration_sha256, args.runtime_migration_sha256,
                                  args.support_migration_sha256, args.character_profile,
                                  args.dispatch_migration_sha256, args.session_migration_sha256,
                                  args.bot_migration_sha256, args.mode_migration_sha256, args.unified_memory,
                                  args.condition_migration_sha256, args.cycle_migration_sha256, args.goal_migration_sha256, args.reflection_migration_sha256,
                                  engine_mode_migration_sha256=args.engine_mode_migration_sha256)
        if args.command == "create":
            if not args.out.name.endswith(".unsigned.json"):
                raise ValueError("output must end in .unsigned.json")
            if (args.runtime_migration is None) != (qualified.runtime_migration_sha256 is None):
                raise ValueError("provide both the CE5 migration file and its qualified digest")
            if (args.support_migration is None) != (qualified.support_migration_sha256 is None):
                raise ValueError("provide both the CE5 support migration file and its qualified digest")
            files = {UI: _read(args.ui, UI_LIMIT), SQL: _read(args.migration, SQL_LIMIT)}
            if args.runtime_migration is not None:
                files[RUNTIME_SQL] = _read(args.runtime_migration, SQL_LIMIT)
            if args.support_migration is not None:
                files[SUPPORT_SQL] = _read(args.support_migration, SQL_LIMIT)
            if (args.dispatch_migration is None) != (qualified.dispatch_migration_sha256 is None):
                raise ValueError("provide both the CE5 dispatch migration file and its qualified digest")
            if args.dispatch_migration is not None:
                files[DISPATCH_SQL] = _read(args.dispatch_migration, SQL_LIMIT)
            if (args.session_migration is None) != (qualified.session_migration_sha256 is None):
                raise ValueError("provide both the CE6 history migration file and its qualified digest")
            if args.session_migration is not None:
                files[SESSION_SQL] = _read(args.session_migration, SQL_LIMIT)
            if (args.bot_migration is None) != (qualified.bot_migration_sha256 is None):
                raise ValueError("provide both the Telegram directory migration file and its qualified digest")
            if args.bot_migration is not None:
                files[BOT_SQL] = _read(args.bot_migration, SQL_LIMIT)
            if (args.mode_migration is None) != (qualified.mode_migration_sha256 is None):
                raise ValueError("provide both the character mode migration file and its qualified digest")
            if args.mode_migration is not None:
                files[MODE_SQL] = _read(args.mode_migration, SQL_LIMIT)
            if (args.condition_migration is None) != (qualified.condition_migration_sha256 is None):
                raise ValueError("provide both the condition migration file and its qualified digest")
            if args.condition_migration is not None:
                files[CONDITION_SQL] = _read(args.condition_migration, SQL_LIMIT)
            if (args.cycle_migration is None) != (qualified.cycle_migration_sha256 is None):
                raise ValueError("provide both the cycle migration file and its qualified digest")
            if args.cycle_migration is not None:
                files[CYCLE_SQL] = _read(args.cycle_migration, SQL_LIMIT)
            if (args.goal_migration is None) != (qualified.goal_migration_sha256 is None):
                raise ValueError("provide both the goals migration file and its qualified digest")
            if args.goal_migration is not None:
                files[GOAL_SQL] = _read(args.goal_migration, SQL_LIMIT)
            if (args.reflection_migration is None) != (qualified.reflection_migration_sha256 is None):
                raise ValueError("provide both the reflection migration file and its qualified digest")
            if args.reflection_migration is not None:
                files[REFLECTION_SQL] = _read(args.reflection_migration, SQL_LIMIT)
            if (args.engine_mode_migration is None) != (qualified.engine_mode_migration_sha256 is None):
                raise ValueError("provide both the engine mode migration file and its qualified digest")
            if args.engine_mode_migration is not None:
                files[ENGINE_MODE_SQL] = _read(args.engine_mode_migration, SQL_LIMIT)
            raw = build_unsigned(_read(args.manifest, MANIFEST_LIMIT), files, qualified)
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
