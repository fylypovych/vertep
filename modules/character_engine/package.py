"""Read a CE4 synthetic lab seed, not a production Character package.

The caller must confine this unsigned format to an explicitly enabled dev app.
Hashes bind bytes for integrity checks, not provenance or publisher identity.
"""

import hashlib
import io
import json
import re
import stat
from decimal import Decimal
from zipfile import ZIP_STORED, BadZipFile, ZipFile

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
    """The supplied bytes do not represent a valid synthetic CE4 seed."""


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
