"""CE0–CE1 Character ZIP boundary (#642); no live character data."""

import hashlib
import io
import json
import stat
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from modules.character_engine.package import (
    CHARACTER_PACKAGE_DOCUMENTS,
    CHARACTER_PACKAGE_FORMAT,
    CharacterPackage,
    PackageError,
    export_character_package,
    load_character_package,
)


def sample():
    docs = dict.fromkeys(CHARACTER_PACKAGE_DOCUMENTS)
    docs.update({name: {} for name in docs})
    docs["identity.json"] = {
        "character_id": "synthetic-01", "owner_brand_id": "brand-01", "timeline_id": "default",
    }
    docs["personality.json"] = {
        "visibility": "public",
        "traits": {
            "patience": {"value": None, "min": "0.0000", "max": "100.0000", "protected": False},
            "empathy": None,
        },
        "new_property": {"unknown": None},
        "private_note": {"visibility": "personal", "text": "classified note"},
    }
    docs["relationships.json"] = {"unclassified_private_input": "private relationship"}
    return CharacterPackage({
        "schema_version": CHARACTER_PACKAGE_FORMAT, "package_id": "synthetic.pkg",
        "version": "0.1.0", "provenance": {"source": "synthetic"},
        "required_features": [], "future_field": None,
    }, docs, (
        {"id": "public-1", "visibility": "public", "text": "public memory", "reliability": None},
        {"id": "journal-2", "visibility": "journal", "text": "private journal memory"},
        {"id": "unclassified-3", "text": "unclassified memory"},
    ))


def raw_members():
    data = export_character_package(sample(), include_private=True)
    with ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def assemble(members, *, extra=(), attrs=None, check=True):
    members = dict(members)
    if check:
        manifest = json.loads(members.pop("manifest.json"))
        manifest["files"] = {name: hashlib.sha256(raw).hexdigest() for name, raw in members.items()}
        members["manifest.json"] = json.dumps(manifest).encode()
    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for name, raw in [*members.items(), *extra]:
            if attrs and name in attrs:
                info = ZipInfo(name)
                info.create_system = 3
                info.external_attr = attrs[name] << 16
                archive.writestr(info, raw)
            else:
                archive.writestr(name, raw)
    return output.getvalue()


def test_explicit_private_roundtrip_preserves_unknowns_and_all_documents():
    expected = sample()
    raw = export_character_package(expected, include_private=True)
    result = load_character_package(raw)
    assert result.documents == expected.documents
    assert result.memory == expected.memory
    assert {key: value for key, value in result.manifest.items() if key != "files"} == expected.manifest
    assert set(result.manifest["files"]) == {*CHARACTER_PACKAGE_DOCUMENTS, "memory.jsonl"}
    assert load_character_package(export_character_package(result, include_private=True)) == result


def test_default_export_fails_closed_for_private_or_unclassified_data():
    raw = export_character_package(sample())
    result = load_character_package(raw)
    assert [row["id"] for row in result.memory] == ["public-1"]
    assert result.documents["identity.json"] == sample().documents["identity.json"]
    assert result.documents["relationships.json"] == {}
    assert result.documents["personality.json"]["private_note"] is None
    assert result.documents["personality.json"]["traits"]["patience"]["value"] is None
    assert result.manifest["provenance"] == {}


@pytest.mark.parametrize("filename", ["../evil.py", "/root/key", "C:\\bad.txt", "unknown.txt"])
def test_rejects_files_outside_exact_schema(filename):
    entries = raw_members()
    del entries["state.json"]
    entries[filename] = b"{}"
    with pytest.raises(PackageError):
        load_character_package(assemble(entries, check=False))


@pytest.mark.parametrize("mode", [stat.S_IFLNK | 0o777, stat.S_IFREG | 0o755, stat.S_IFIFO | 0o600])
def test_rejects_unacceptable_zip_member_modes(mode):
    with pytest.raises(PackageError, match="ZIP member"):
        load_character_package(assemble(raw_members(), attrs={"state.json": mode}))


def test_rejects_tampering_and_smuggled_archive_suffix():
    entries = raw_members()
    entries["state.json"] = b'{"revision":7}'
    digest_invalid = assemble(entries, check=False)
    with pytest.raises(PackageError, match="digest mismatch"):
        load_character_package(digest_invalid)
    valid = export_character_package(sample(), include_private=True)
    for data in (valid + b"hidden", b"hidden" + valid, valid[:-4]):
        with pytest.raises(PackageError, match="ZIP envelope"):
            load_character_package(data)


@pytest.mark.parametrize(("member", "value", "message"), [
    ("state.json", b'{"revision":7,"revision":0}', "duplicate JSON key"),
    ("state.json", b'{"x":[1e999]}', "non-finite"),
    ("state.json", b'{"apiToken":{"refreshToken":"synthetic-secret"}}', "credentials"),
    ("appearance.json", b'{"key":"-----BEGIN PRIVATE KEY-----"}', "credentials"),
    ("identity.json", b'{"character_id":"../remote","owner_brand_id":"team","timeline_id":"main"}', "identity"),
    ("policies.json", b'["not an object"]', "JSON object"),
    ("personality.json", b'{"traits":{"patience":{"min":"60.0000","value":"5.0000"}}}', "outside bounds"),
    ("memory.jsonl", b'{"id":"a"}\n{"id":"a"}\n', "duplicate memory record"),
])
def test_rejects_invalid_schemas_even_when_hash_matches(member, value, message):
    entries = raw_members()
    entries[member] = value
    with pytest.raises(PackageError, match=message):
        load_character_package(assemble(entries))


def test_rejects_oversized_decompressed_data():
    entries = raw_members()
    entries["state.json"] = json.dumps({"pad": "x" * (512 * 1024)}).encode()
    with pytest.raises(PackageError, match="metadata or size"):
        load_character_package(assemble(entries))


def test_rejects_unknown_required_feature_but_retains_when_supported():
    package = sample()
    package.manifest["required_features"] = ["synthetic-extension"]
    raw = export_character_package(package, include_private=True)
    with pytest.raises(PackageError, match="unsupported required"):
        load_character_package(raw)
    assert load_character_package(raw, supported_features={"synthetic-extension"}).manifest["required_features"] == [
        "synthetic-extension",
    ]
