"""CE0–CE1 Character packages and the separate CE4 synthetic lab seed.

The caller must confine the lab seed to an explicitly enabled dev app.
Hashes bind bytes for integrity checks, not provenance or publisher identity.
"""

import hashlib
import io
import json
import math
import re
import stat
import struct
import zlib
from dataclasses import dataclass
from decimal import Decimal
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

FORMAT = "vertep.ce4.lab-seed.v1"
MAX_ARCHIVE_BYTES = 16 * 1024
MAX_MANIFEST_BYTES = 1024
MAX_PERSONALITY_BYTES = 8 * 1024
_MAX_TRAITS = 32
_MEMBERS = {"manifest.json": MAX_MANIFEST_BYTES, "personality.json": MAX_PERSONALITY_BYTES}
_TRAIT_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
_FIXED_DECIMAL = re.compile(r"(?:0|[1-9][0-9]?|100)\.[0-9]{4}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


class PackageError(ValueError):
    """The supplied bytes do not represent a valid package or lab seed."""


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PackageError("duplicate JSON key")
        result[key] = value
    return result


def _reject_json_number(_value):
    raise PackageError("JSON numbers not allowed; use canonical decimal strings")


def _json(raw):
    try:
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_pairs,
            parse_int=_reject_json_number,
            parse_float=_reject_json_number,
            parse_constant=_reject_json_number,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise PackageError("invalid UTF-8 JSON") from exc


def _exact_keys(value, keys):
    return isinstance(value, dict) and value.keys() == keys


def _read_members(data):
    if not isinstance(data, bytes) or not 1 <= len(data) <= MAX_ARCHIVE_BYTES:
        raise PackageError("invalid ZIP size")
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if archive.comment or len(members) != len(_MEMBERS):
                raise PackageError("ZIP must contain exactly manifest.json and personality.json")
            seen = set()
            for item in members:
                name = item.orig_filename
                if name not in _MEMBERS or name in seen:
                    raise PackageError("unexpected or duplicate ZIP filename")
                seen.add(name)
                mode = stat.S_IFMT(item.external_attr >> 16)
                if (
                    item.compress_type != ZIP_STORED
                    or item.compress_size != item.file_size
                    or not 0 < item.file_size <= _MEMBERS[name]
                    or item.flag_bits & ~0x800  # optional UTF-8 filename bit only
                    or item.extra
                    or item.comment
                    or item.external_attr & 0x10  # DOS directory bit
                    or mode not in {0, stat.S_IFREG}
                ):
                    raise PackageError("unsupported ZIP member metadata or size")
            result = {}
            for item in members:
                limit = _MEMBERS[item.orig_filename]
                with archive.open(item) as entry:
                    raw = entry.read(limit + 1)
                if len(raw) != item.file_size or len(raw) > limit:
                    raise PackageError("ZIP member length mismatch")
                result[item.orig_filename] = raw
            return result
    except (BadZipFile, EOFError, UnicodeDecodeError, RuntimeError, NotImplementedError) as exc:
        raise PackageError("invalid or unsupported ZIP") from exc


def _validated_personality(raw):
    personality = _json(raw)
    if not _exact_keys(personality, {"traits"}):
        raise PackageError("invalid personality fields")
    traits = personality["traits"]
    if not isinstance(traits, dict) or not 1 <= len(traits) <= _MAX_TRAITS:
        raise PackageError("invalid trait count")
    for name, trait in traits.items():
        if not _TRAIT_NAME.fullmatch(name) or not _exact_keys(trait, {"value", "min", "max", "protected"}):
            raise PackageError("invalid trait fields")
        if type(trait["protected"]) is not bool:
            raise PackageError("protected must be a boolean")
        values = [trait[field] for field in ("min", "value", "max")]
        if not all(isinstance(value, str) and _FIXED_DECIMAL.fullmatch(value) for value in values):
            raise PackageError("trait bounds and value require four decimal places")
        lower, value, upper = map(Decimal, values)
        if not 0 <= lower <= value <= upper <= 100:
            raise PackageError("trait value outside permitted bounds")
    return personality


def load_seed(data: bytes) -> dict:
    """Validate bounded ZIP bytes in memory and return the personality object.

    Exactly two stored members: manifest.json with format, source and files;
    personality.json with a bounded traits object. No character registry IDs,
    private fields, memory, imports, extraction, or activation.
    """
    members = _read_members(data)
    manifest = _json(members["manifest.json"])
    if (
        not _exact_keys(manifest, {"format", "source", "files"})
        or manifest["format"] != FORMAT
        or manifest["source"] != "synthetic"
        or not _exact_keys(manifest["files"], {"personality.json"})
    ):
        raise PackageError("invalid lab seed manifest")
    expected = manifest["files"]["personality.json"]
    raw = members["personality.json"]
    if not isinstance(expected, str) or not _SHA256.fullmatch(expected) or hashlib.sha256(raw).hexdigest() != expected:
        raise PackageError("personality digest mismatch")
    return _validated_personality(raw)


CHARACTER_PACKAGE_FORMAT = "character-package/1"
CHARACTER_PACKAGE_DOCUMENTS = (
    "identity.json", "personality.json", "values.json", "preferences.json",
    "appearance.json", "relationships.json", "state.json", "self_model.json", "policies.json",
)
CHARACTER_PACKAGE_IDENTITY_FIELDS = frozenset({"character_id", "owner_brand_id", "timeline_id"})
MAX_CHARACTER_ARCHIVE_BYTES = 8 * 1024 * 1024
MAX_CHARACTER_EXPANDED_BYTES = 8 * 1024 * 1024
MAX_CHARACTER_MEMORY_RECORDS = 8192
_CHARACTER_PAYLOAD = frozenset((*CHARACTER_PACKAGE_DOCUMENTS, "memory.jsonl"))
_CHARACTER_LIMITS = {
    **dict.fromkeys(CHARACTER_PACKAGE_DOCUMENTS, 512 * 1024),
    "manifest.json": 32 * 1024,
    "memory.jsonl": 4 * 1024 * 1024,
}
_VISIBILITY = frozenset({"public", "personal", "journal", "relationship-confidential", "private"})
_REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_SECRET_KEY = re.compile(
    r"(?:^|_)(?:password|passwords|passwd|secret|secrets|api_key|access_token|refresh_token|"
    r"auth_token|credentials|private_key|client_secret|authorization|connection_string)(?:$|_)",
    re.IGNORECASE,
)
_SECRET_TEXT = re.compile(
    r"-----BEGIN [^-\r\n]*PRIVATE KEY-----|"
    r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,})\b|"
    r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}", re.IGNORECASE,
)


@dataclass(frozen=True)
class CharacterPackage:
    manifest: dict
    documents: dict
    memory: tuple[dict, ...] = ()


def _require_reference(value, label):
    if not isinstance(value, str) or not _REFERENCE.fullmatch(value):
        raise PackageError(f"invalid {label}")


def _walk_json(value, depth=0):
    if depth > 64:
        raise PackageError("JSON nesting exceeds limit")
    if value is None or type(value) in {int, bool}:
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise PackageError("non-finite JSON number")
        return
    if isinstance(value, str):
        if _SECRET_TEXT.search(value):
            raise PackageError("credentials are not allowed in a Character package")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise PackageError("invalid UTF-8 JSON string") from exc
        return
    if isinstance(value, list):
        for item in value:
            _walk_json(item, depth + 1)
        return
    if not isinstance(value, dict):
        raise PackageError("unsupported JSON value")
    visibility = value.get("visibility")
    if visibility is not None and (not isinstance(visibility, str) or visibility not in _VISIBILITY):
        raise PackageError("invalid visibility")
    for key, item in value.items():
        if not isinstance(key, str):
            raise PackageError("JSON keys must be strings")
        snake = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", key)
        snake = re.sub(r"[^A-Za-z0-9]+", "_", snake)
        if _SECRET_KEY.search(snake):
            raise PackageError("credentials are not allowed in a Character package")
        _walk_json(key, depth + 1)
        _walk_json(item, depth + 1)


def _character_json(raw, name):
    def invalid_constant(_value):
        raise PackageError("non-finite JSON number")

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs, parse_constant=invalid_constant)
    except PackageError:
        raise
    except (ValueError, RecursionError) as exc:
        raise PackageError(f"invalid UTF-8 JSON in {name}") from exc
    if not isinstance(value, dict):
        raise PackageError(f"{name} must be a JSON object")
    _walk_json(value)
    return value


def _read_character_members(data):
    if not isinstance(data, bytes) or not 1 <= len(data) <= MAX_CHARACTER_ARCHIVE_BYTES:
        raise PackageError("invalid Character ZIP size")
    # Reject archive comments, trailing or prepended content, and hidden local
    # entries not indexed by the central directory. We do not extract files.
    if not data.startswith(b"PK\x03\x04") or data[-22:-18] != b"PK\x05\x06":
        raise PackageError("invalid Character ZIP envelope")
    _, disk, central_disk, local_count, total_count, central_size, central_offset, comment_len = struct.unpack(
        "<4s4H2LH", data[-22:],
    )
    if (
        disk or central_disk or comment_len or local_count != total_count
        or total_count != len(_CHARACTER_LIMITS)
        or central_offset + central_size != len(data) - 22
    ):
        raise PackageError("unsupported Character ZIP envelope")
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) != len(_CHARACTER_LIMITS):
                raise PackageError("invalid Character ZIP member count")
            seen = set()
            end = 0
            central_length = 0
            expanded = 0
            for item in sorted(members, key=lambda member: member.header_offset):
                name = item.orig_filename
                if name not in _CHARACTER_LIMITS or name in seen:
                    raise PackageError("unexpected or duplicate Character ZIP filename")
                seen.add(name)
                mode = item.external_attr >> 16
                expanded += item.file_size
                if (
                    item.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
                    or not 0 <= item.file_size <= _CHARACTER_LIMITS[name]
                    or (name != "memory.jsonl" and not item.file_size)
                    or expanded > MAX_CHARACTER_EXPANDED_BYTES
                    or item.flag_bits & ~0x800
                    or item.extra or item.comment or item.external_attr & 0x10
                    or stat.S_IFMT(mode) not in {0, stat.S_IFREG} or mode & 0o7111
                    or item.header_offset != end
                    or data[end:end + 4] != b"PK\x03\x04"
                    or end + 30 > central_offset
                ):
                    raise PackageError("unsupported Character ZIP member metadata or size")
                _, flags, method, _, _, crc, compressed, length, filename_len, extra_len = struct.unpack(
                    "<5H3L2H", data[end + 4:end + 30],
                )
                if (
                    extra_len or flags != item.flag_bits or method != item.compress_type
                    or crc != item.CRC or compressed != item.compress_size or length != item.file_size
                    or data[end + 30:end + 30 + filename_len] != name.encode("ascii")
                    or (method == ZIP_STORED and compressed != length)
                ):
                    raise PackageError("Character ZIP local header mismatch")
                end += 30 + filename_len + item.compress_size
                central_length += 46 + filename_len
            if end != central_offset or central_length != central_size:
                raise PackageError("unexpected Character ZIP content")
            result = {}
            for item in members:
                limit = _CHARACTER_LIMITS[item.orig_filename]
                # ZipExtFile truncates output to the advertised size before
                # returning it. Validate the entire bounded deflate stream.
                name_length = len(item.orig_filename)
                offset = item.header_offset + 30 + name_length
                compressed = data[offset:offset + item.compress_size]
                if item.compress_type == ZIP_STORED:
                    raw = compressed
                else:
                    decoder = zlib.decompressobj(-15)
                    raw = decoder.decompress(compressed, limit + 1)
                    if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                        raise PackageError("invalid Character ZIP compressed member")
                if len(raw) != item.file_size or len(raw) > limit or zlib.crc32(raw) != item.CRC:
                    raise PackageError("Character ZIP member length or CRC mismatch")
                result[item.orig_filename] = raw
            return result
    except (BadZipFile, EOFError, UnicodeDecodeError, RuntimeError, NotImplementedError, zlib.error) as exc:
        raise PackageError("invalid or unsupported Character ZIP") from exc


def _validate_character_manifest(manifest, supported_features):
    if not isinstance(manifest, dict):
        raise PackageError("manifest.json must be a JSON object")
    _walk_json(manifest)
    if manifest.get("schema_version") != CHARACTER_PACKAGE_FORMAT:
        raise PackageError("unsupported Character package schema_version")
    _require_reference(manifest.get("package_id"), "package_id")
    _require_reference(manifest.get("version"), "package version")
    if not isinstance(manifest.get("provenance"), dict):
        raise PackageError("invalid package provenance")
    features = manifest.get("required_features")
    if (
        not isinstance(features, list)
        or any(not isinstance(value, str) or not _REFERENCE.fullmatch(value) for value in features)
        or len(set(features)) != len(features)
    ):
        raise PackageError("invalid Character package required_features")
    if not set(features).issubset(supported_features):
        raise PackageError("unsupported required Character package feature")


def _validate_character_payload(documents, memory):
    if not _exact_keys(documents, set(CHARACTER_PACKAGE_DOCUMENTS)):
        raise PackageError("invalid Character package documents")
    for name, value in documents.items():
        if not isinstance(value, dict):
            raise PackageError(f"{name} must be a JSON object")
        _walk_json(value)
    identity = documents["identity.json"]
    for field in sorted(CHARACTER_PACKAGE_IDENTITY_FIELDS):
        _require_reference(identity.get(field), f"identity {field}")
    traits = documents["personality.json"].get("traits")
    if traits is not None:
        if not isinstance(traits, dict):
            raise PackageError("personality traits must be an object or null")
        for trait in traits.values():
            if trait is not None and not isinstance(trait, dict):
                raise PackageError("personality trait must be an object or null")
            if trait is None:
                continue
            bounds = []
            for field in ("min", "value", "max"):
                value = trait.get(field)
                if value is None:
                    bounds.append(None)
                    continue
                if not isinstance(value, str) or not _FIXED_DECIMAL.fullmatch(value) or Decimal(value) > 100:
                    raise PackageError("personality trait ratings require four decimals within 0..100")
                bounds.append(Decimal(value))
            known = [number for number in bounds if number is not None]
            if known != sorted(known):
                raise PackageError("personality trait ratings outside bounds")
            if trait.get("protected") is not None and type(trait["protected"]) is not bool:
                raise PackageError("protected must be a boolean or null")
    if not isinstance(memory, (tuple, list)) or len(memory) > MAX_CHARACTER_MEMORY_RECORDS:
        raise PackageError("Character package memory record count exceeds limit")
    seen = set()
    for row in memory:
        if not isinstance(row, dict):
            raise PackageError("memory record must be a JSON object")
        _walk_json(row)
        row_id = row.get("id")
        _require_reference(row_id, "memory record ID")
        if row_id in seen:
            raise PackageError("duplicate memory record ID")
        seen.add(row_id)


def load_character_package(data: bytes, *, supported_features=()) -> CharacterPackage:
    """Validate all package bytes and schemas before the caller starts a transaction.

    Digests verify integrity, not origin. Provenance is untrusted metadata.
    """
    raw = _read_character_members(data)
    manifest = _character_json(raw["manifest.json"], "manifest.json")
    _validate_character_manifest(manifest, supported_features)
    if not _exact_keys(manifest.get("files"), _CHARACTER_PAYLOAD):
        raise PackageError("invalid Character manifest file inventory")
    for name, digest in manifest["files"].items():
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest) or hashlib.sha256(raw[name]).hexdigest() != digest:
            raise PackageError(f"Character package digest mismatch: {name}")
    documents = {name: _character_json(raw[name], name) for name in CHARACTER_PACKAGE_DOCUMENTS}
    lines = raw["memory.jsonl"].splitlines()
    if len(lines) > MAX_CHARACTER_MEMORY_RECORDS:
        raise PackageError("Character package memory record count exceeds limit")
    memory = tuple(_character_json(line, "memory.jsonl") for line in lines)
    _validate_character_payload(documents, memory)
    return CharacterPackage(manifest, documents, memory)


def _public_json(value):
    """Remove explicitly nonpublic subtrees from a public projection."""
    if isinstance(value, dict):
        if "visibility" in value and value["visibility"] != "public":
            return None
        return {key: _public_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_public_json(item) for item in value]
    return value


def _dump_character_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def export_character_package(package: CharacterPackage, *, include_private=False) -> bytes:
    """Serialize a validated projection, with private data requiring caller authorization."""
    manifest = dict(package.manifest)
    features = manifest.get("required_features")
    _validate_character_manifest(manifest, features if isinstance(features, list) else ())
    _validate_character_payload(package.documents, package.memory)
    if include_private is True:
        documents = package.documents
        memory = package.memory
    else:
        identity = package.documents["identity.json"]
        documents = {
            name: _public_json(value) if value.get("visibility") == "public" else {}
            for name, value in package.documents.items()
        }
        documents["identity.json"].update({field: identity[field] for field in CHARACTER_PACKAGE_IDENTITY_FIELDS})
        memory = tuple(_public_json(row) for row in package.memory if row.get("visibility") == "public")
        # No unclassified provenance text or future manifest fields leave a
        # public export. A public provenance object can carry reviewed details.
        manifest = {key: manifest[key] for key in ("schema_version", "package_id", "version", "required_features")}
        provenance = package.manifest["provenance"]
        manifest["provenance"] = _public_json(provenance) if provenance.get("visibility") == "public" else {}
    raw = {name: _dump_character_json(value) for name, value in documents.items()}
    raw["memory.jsonl"] = b"".join(_dump_character_json(row) + b"\n" for row in memory)
    manifest["files"] = {name: hashlib.sha256(data).hexdigest() for name, data in raw.items()}
    raw["manifest.json"] = _dump_character_json(manifest)
    if (
        sum(map(len, raw.values())) > MAX_CHARACTER_EXPANDED_BYTES
        or any(len(value) > _CHARACTER_LIMITS[name] for name, value in raw.items())
    ):
        raise PackageError("Character package size exceeds limit")
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for name, data in raw.items():
            archive.writestr(name, data)
    data = buffer.getvalue()
    if len(data) > MAX_CHARACTER_ARCHIVE_BYTES:
        raise PackageError("Character compressed package size exceeds limit")
    return data
