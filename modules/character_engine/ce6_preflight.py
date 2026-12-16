"""Offline inspection of unsigned fictional character-package/1 fixtures.

Expected SHA-256 must come from a trusted fixture inventory, not from the
untrusted archive or a caller merely echoing its hash. This is not a module
installer, production import, signature verifier, or activation interface.
"""

import hashlib
import io
import json
import re
import stat
import struct
import zlib
from dataclasses import dataclass
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

FORMAT = "character-package/1"
MAX_ARCHIVE_BYTES = 256 * 1024
MAX_MEMBER_BYTES = 64 * 1024
MAX_TOTAL_BYTES = 256 * 1024
_PAYLOADS = {
    "personality.json", "values.json", "preferences.json", "appearance.json",
    "relationships.json", "memory.jsonl", "state.json", "self_model.json", "policies.json",
}
_SECTIONS = {name.split(".")[0] for name in _PAYLOADS} | {"canon_materials", "emotion_baselines", "biography", "goals"}
_COUNTS = {
    "traits", "protected_traits", "values", "preferences_before_dedup",
    "preference_categories", "emotion_dimensions_provisional",
}
_MANIFEST = {
    "schema_version", "package_id", "version", "fictional", "purpose", "completeness",
    "identity", "required_features", "provenance", "files", "missing_sections",
}
_SHA256 = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[a-z][a-z0-9._-]{0,62}")
_PACKAGE_ID = re.compile(r"[a-z][a-z0-9._-]{2,63}")
_SLUG = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})")
_DESIGN_LOCATOR = "https://github.com/fylypovych/vertep/issues/539"


class PreflightError(ValueError):
    """The package is not an allowed offline fixture."""


@dataclass(frozen=True)
class PreflightReceipt:
    archive_sha256: str
    manifest_sha256: str
    schema_version: str
    version: str
    status: str
    files: tuple[str, ...]
    missing_sections: tuple[str, ...]
    declared_counts: tuple[tuple[str, int], ...]
    activation_allowed: bool = False


def _need(condition, reason):
    if not condition:
        raise PreflightError(reason)


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _keys(value, required, optional=()):
    return isinstance(value, dict) and required <= value.keys() <= required.union(optional)


def _strings(value, limit, check):
    return (
        isinstance(value, list) and len(value) <= limit
        and all(isinstance(item, str) and check(item) for item in value)
        and len(set(value)) == len(value)
    )


def _safe_label(value, max_length):
    return isinstance(value, str) and 1 <= len(value) <= max_length and value.isprintable()


def _pairs(items):
    result = {}
    for key, value in items:
        _need(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_):
    raise PreflightError("nonfinite JSON value")


def _json(raw):
    try:
        # Keep standard numeric JSON available to synthetic payloads, while
        # rejecting a nonfinite float even when introduced by exponent overflow.
        def finite_float(value):
            number = float(value)
            _need(float("-inf") < number < float("inf"), "nonfinite JSON value")
            return number
        return json.loads(
            raw.decode("utf-8"), object_pairs_hook=_pairs,
            parse_constant=_reject_constant, parse_float=finite_float,
        )
    except PreflightError:
        raise
    except (ValueError, RecursionError, OverflowError) as exc:
        raise PreflightError("invalid bounded UTF-8 JSON") from exc


def _archive(data):
    """Reject alternate namespaces, overlays, file descriptors and ZIP metadata."""
    try:
        end = len(data) - 22
        magic, disk, disk_cd, disk_count, count, cd_size, cd_offset, comment = struct.unpack_from("<4s4H2LH", data, end)
        _need(
            magic == b"PK\x05\x06" and disk == disk_cd == comment == 0
            and disk_count == count and 2 <= count <= len(_PAYLOADS) + 1 and cd_offset + cd_size == end,
            "noncanonical ZIP directory",
        )
        with ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            _need(len(members) == count and not archive.comment, "unexpected ZIP members")
            seen = set()
            offsets = set()
            ranges = {}
            total = 0
            central_bytes = 0
            for item in members:
                name = item.orig_filename
                _need(
                    name in _PAYLOADS | {"manifest.json"} and name not in seen,
                    "unexpected or duplicate ZIP filename",
                )
                seen.add(name)
                central_bytes += 46 + len(name)
                mode = stat.S_IFMT(item.external_attr >> 16)
                _need(
                    item.compress_type in {ZIP_STORED, ZIP_DEFLATED} and not item.flag_bits & ~0x800
                    and not item.extra and not item.comment and mode in {0, stat.S_IFREG}
                    and not item.external_attr & 0x10 and 0 <= item.file_size <= MAX_MEMBER_BYTES,
                    "unsupported ZIP member metadata or size",
                )
                total += item.file_size
                _need(total <= MAX_TOTAL_BYTES, "expanded ZIP exceeds limit")
                offset = item.header_offset
                _need(0 <= offset < cd_offset, "invalid ZIP member offset")
                local = struct.unpack_from("<4s5H3L2H", data, offset)
                _, _, flags, method, _, _, crc, packed, size, name_len, extra_len = local
                end_name = offset + 30 + name_len
                _need(
                    local[0] == b"PK\x03\x04" and flags == item.flag_bits and method == item.compress_type
                    and (crc, packed, size) == (item.CRC, item.compress_size, item.file_size)
                    and not extra_len and data[offset + 30:end_name] == name.encode("ascii")
                    and end_name + packed <= cd_offset,
                    "local ZIP member disagrees with central directory",
                )
                offsets.add((offset, end_name + packed))
                ranges[name] = end_name, end_name + packed
            previous = 0
            for start, stop in sorted(offsets):
                _need(start == previous, "noncanonical ZIP gaps or overlaps")
                previous = stop
            _need(
                len(offsets) == count and previous == cd_offset and central_bytes == cd_size,
                "noncanonical ZIP body",
            )
            result = {}
            for entry in members:
                start, stop = ranges[entry.orig_filename]
                compressed = data[start:stop]
                if entry.compress_type == ZIP_DEFLATED:
                    inflater = zlib.decompressobj(-zlib.MAX_WBITS)
                    raw = inflater.decompress(compressed, entry.file_size + 1)
                    _need(
                        inflater.eof and not inflater.unused_data and not inflater.unconsumed_tail,
                        "noncanonical compressed ZIP stream",
                    )
                else:
                    raw = compressed
                _need(len(raw) == entry.file_size and zlib.crc32(raw) == entry.CRC, "ZIP length or CRC mismatch")
                result[entry.orig_filename] = raw
            return result
    except (BadZipFile, EOFError, UnicodeDecodeError, RuntimeError, NotImplementedError, struct.error, zlib.error) as exc:
        raise PreflightError("invalid ZIP") from exc


def _manifest(m):
    _need(_keys(m, _MANIFEST, {"declared_counts"}), "invalid manifest fields")
    _need(
        m["schema_version"] == FORMAT and m["fictional"] is True
        and _matches(_PACKAGE_ID, m["package_id"]) and _matches(_VERSION, m["version"]),
        "unsupported package metadata",
    )
    _need(m["required_features"] == [], "required features are not supported offline")
    identity = m["identity"]
    _need(
        _keys(identity, {"slug", "authority"}, {"display_name"}) and _matches(_SLUG, identity["slug"])
        and identity["authority"] == "characters"
        and ("display_name" not in identity or _safe_label(identity["display_name"], 120)),
        "invalid identity metadata",
    )
    profile = m["purpose"], m["completeness"]
    synthetic = profile == ("synthetic_fixture", "fixture")
    _need(synthetic or profile == ("metadata_quarantine", "incomplete"), "package is not an offline fixture")
    missing = m["missing_sections"]
    counts = m.get("declared_counts", {})
    _need(_strings(missing, 16, _SECTIONS.__contains__), "unknown or duplicate missing section")
    _need(_keys(counts, set(), _COUNTS), "invalid declared counts")
    _need(all(type(n) is int and 0 <= n <= 1_000_000 for n in counts.values()), "invalid declared count value")
    _need((not synthetic and bool(missing)) or (synthetic and not counts), "invalid offline completeness")
    sources = {}
    _need(isinstance(m["provenance"], list) and 1 <= len(m["provenance"]) <= 32, "invalid provenance count")
    for row in m["provenance"]:
        _need(
            _keys(row, {"source_id", "source_version", "kind", "rights_status"}, {"locator"})
            and _matches(_ID, row["source_id"]) and row["source_id"] not in sources
            and _safe_label(row["source_version"], 64),
            "invalid or duplicate provenance",
        )
        pair = row["kind"], row["rights_status"]
        if synthetic:
            _need(pair == ("synthetic", "synthetic_only") and "locator" not in row, "fixture provenance is not synthetic")
        else:
            _need(
                pair == ("design_metadata", "unconfirmed") and row.get("locator") in (None, _DESIGN_LOCATOR),
                "quarantine requires design metadata only",
            )
        sources[row["source_id"]] = row
    return synthetic, sources


def preflight(data: bytes, *, expected_sha256: str) -> PreflightReceipt:
    """Check trusted fixture digest, format, member integrity and provenance.

    No filesystem extraction, network, registry writes, returned payload or
    accepted signatures. A valid quarantine receipt explicitly stays blocked.
    """
    _need(isinstance(data, bytes) and 22 <= len(data) <= MAX_ARCHIVE_BYTES, "invalid ZIP size")
    _need(_matches(_SHA256, expected_sha256), "trusted fixture SHA-256 is required")
    archive_digest = hashlib.sha256(data).hexdigest()
    _need(archive_digest == expected_sha256, "archive digest mismatch")
    entries = _archive(data)
    _need("manifest.json" in entries, "missing manifest")
    raw_manifest = entries.pop("manifest.json")
    m = _json(raw_manifest)
    synthetic, sources = _manifest(m)
    file_map = m["files"]
    _need(isinstance(file_map, dict) and bool(file_map) and file_map.keys() == entries.keys(), "manifest file inventory mismatch")
    if not synthetic:
        _need(file_map.keys() == {"state.json"}, "quarantine cannot contain content sections")
    for name, metadata in file_map.items():
        raw = entries[name]
        _need(name.split(".")[0] not in m["missing_sections"], "present file declared missing")
        _need(
            _keys(metadata, {"sha256", "bytes", "source_ids"})
            and _matches(_SHA256, metadata["sha256"])
            and type(metadata["bytes"]) is int and metadata["bytes"] == len(raw)
            and hashlib.sha256(raw).hexdigest() == metadata["sha256"],
            "payload integrity mismatch",
        )
        ids = metadata["source_ids"]
        _need(_strings(ids, 32, sources.__contains__) and bool(ids), "payload source not declared")
        if not synthetic:
            state = _json(raw)
            _need(
                _keys(state, {"source_id"}, {"age_base", "aging_enabled", "goals", "place", "profession"})
                and state["source_id"] in ids
                and all(state.get(key) is None for key in ("goals", "place", "profession"))
                and ("age_base" not in state or type(state["age_base"]) is int and 0 <= state["age_base"] <= 150)
                and ("aging_enabled" not in state or type(state["aging_enabled"]) is bool),
                "quarantine contains non-design content",
            )
        elif name == "memory.jsonl":
            lines = raw.split(b"\n")
            if lines and not lines[-1]:
                lines.pop()
            _need(len(lines) <= 256, "too many JSONL rows")
            for line in lines:
                _need(isinstance(_json(line), dict), "invalid JSONL row")
        else:
            _json(raw)
    return PreflightReceipt(
        archive_digest, hashlib.sha256(raw_manifest).hexdigest(), FORMAT, m["version"],
        "OFFLINE_FIXTURE" if synthetic else "QUARANTINED", tuple(sorted(entries)),
        tuple(sorted(m["missing_sections"])), tuple(sorted(m.get("declared_counts", {}).items())),
    )
