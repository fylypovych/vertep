"""Fixture-only CE4 canonical payload checks. No signatures, keys, or network."""

import base64
import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from modules.character_engine.packaging import bundle_source as bundle

FIXTURE_FILES = {bundle.UI: "<p>Кандидат</p>".encode(), bundle.SQL: b"-- synthetic SQL fixture only\n"}


def qualification():
    digest = lambda payload: hashlib.sha256(payload).hexdigest()
    return bundle.Qualification(
        "fixture.invalid/qualification/status-only@sha256:" + digest(b"synthetic OCI identity, not an image"),
        "0123456789abcdef0123456789abcdef01234567", "0.0.5.66",
        digest(FIXTURE_FILES[bundle.UI]), digest(FIXTURE_FILES[bundle.SQL]),
    )


def manifest(q):
    return {
        "schema_version": "2.0", "name": bundle.MODULE, "module_id": bundle.MODULE,
        "version": "0.0.1", "kind": "application", "description": "Синтетичний кандидат",
        "core_compatibility": {"min": q.core_version, "max": q.core_version},
        "placement": {"target": "any", "scaling": "single_owner", "requires_gpu": False},
        "resource_requirements": {"min_vram_mb": 0},
        "api": {"namespace": bundle.MODULE, "version": "1.0", "routes": ["/status"]},
        "ui": {"entry": bundle.UI, "files": {bundle.UI: q.ui_sha256}, "navigation": []},
        "migrations": [{"id": bundle.MIGRATION_ID, "version": "0.0.1"}],
        "health": {"self_test": "health", "timeout_seconds": 30}, "publisher": "fixture",
        "provenance": {"repository": bundle.REPOSITORY, "revision": q.source_revision},
        "container": {"image": q.image, "port": 8080},
        **{key: [] for key in bundle.EMPTY},
    }


def raw_manifest(q):
    return json.dumps(manifest(q), indent=2).encode()


def test_deterministic_matches_core_canonicalization():
    q = qualification()
    raw = bundle.build_unsigned(raw_manifest(q), FIXTURE_FILES, q)
    other = bundle.build_unsigned(json.dumps(manifest(q), ensure_ascii=False, sort_keys=True).encode(),
                                  dict(reversed(list(FIXTURE_FILES.items()))), q)
    # This is the canonical serialization actually used in core/module/packages.py.
    expected = json.dumps(
        {"manifest": manifest(q), "files": {k: base64.b64encode(v).decode() for k, v in FIXTURE_FILES.items()}},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode()
    assert raw == other == expected
    assert "Синтетичний кандидат".encode() in raw
    assert set(json.loads(raw)) == {"manifest", "files"}
    bundle.validate_unsigned(raw, q)


@pytest.mark.parametrize(("field", "bad"), [
    ("schema_version", "2.1"),
    ("name", "characters"),
    ("module_id", "characters"),
    ("permissions", ["characters.read"]),
    ("api", {"namespace": bundle.MODULE, "version": "1.0", "routes": ["/status", "/event"]}),
    ("core_compatibility", {"min": "0.0.5.64", "max": "0.0.5.66"}),
    ("migrations", [{"id": "m002_ce5_turns", "version": "0.0.1"}]),
    ("ui", None),
])
def test_rejects_wider_or_incomplete_manifest(field, bad):
    q = qualification()
    data = manifest(q)
    data[field] = bad
    with pytest.raises(ValueError):
        bundle.build_unsigned(json.dumps(data).encode(), FIXTURE_FILES, q)


def test_refuses_bad_image_revision_ui_and_sql():
    q = qualification()
    raw = raw_manifest(q)
    with pytest.raises(ValueError, match="qualification input"):
        replace(q, image="fixture.invalid/latest")
    with pytest.raises(ValueError, match="container"):
        bundle.build_unsigned(raw, FIXTURE_FILES, replace(q, image=q.image[:-1] + ("0" if q.image[-1] != "0" else "1")))
    with pytest.raises(ValueError, match="revision"):
        bundle.build_unsigned(raw, FIXTURE_FILES, replace(q, source_revision="1234567890abcdef" * 2 + "12345678"))
    with pytest.raises(ValueError, match="digest mismatch"):
        bundle.build_unsigned(raw, {**FIXTURE_FILES, bundle.UI: b"other"}, q)
    with pytest.raises(ValueError, match="digest mismatch"):
        bundle.build_unsigned(raw, {**FIXTURE_FILES, bundle.SQL: b"-- other SQL"}, q)
    with pytest.raises(ValueError, match="allowlist"):
        bundle.build_unsigned(raw, {**FIXTURE_FILES, "../extra": b"x"}, q)


def test_refuses_duplicates_signed_or_noncanonical_payloads():
    q = qualification()
    raw = bundle.build_unsigned(raw_manifest(q), FIXTURE_FILES, q)
    with pytest.raises(ValueError, match="duplicate"):
        bundle.build_unsigned(raw_manifest(q).replace(b'{', b'{"name":"character_engine",', 1), FIXTURE_FILES, q)
    with pytest.raises(ValueError, match="not canonical"):
        bundle.validate_unsigned(raw + b"\n", q)
    with pytest.raises(ValueError, match="signer/signature"):
        bundle.validate_unsigned(bundle.canonical({**json.loads(raw), "signer": "fixture"}), q)
    content = json.loads(raw)
    content["files"][bundle.UI] += "!"
    with pytest.raises(ValueError, match="base64"):
        bundle.validate_unsigned(bundle.canonical(content), q)


def test_local_cli_exclusive_create_and_validate(tmp_path: Path):
    q = qualification()
    opts = ["--image", q.image, "--source-revision", q.source_revision, "--core-version", q.core_version,
            "--ui-sha256", q.ui_sha256, "--migration-sha256", q.migration_sha256]
    ma, ui, sql = (tmp_path / name for name in ("manifest.json", "index.html", "m001_initial.sql"))
    ma.write_bytes(raw_manifest(q))
    ui.write_bytes(FIXTURE_FILES[bundle.UI])
    sql.write_bytes(FIXTURE_FILES[bundle.SQL])
    out = tmp_path / "candidate.unsigned.json"
    create = ["create", *opts, "--manifest", str(ma), "--ui", str(ui), "--migration", str(sql), "--out", str(out)]
    assert bundle.main(create) == 0
    assert bundle.main(["validate", *opts, "--bundle", str(out)]) == 0
    first = out.read_bytes()
    with pytest.raises(SystemExit) as exc:
        bundle.main(create)
    assert exc.value.code == 2
    assert first == out.read_bytes()
