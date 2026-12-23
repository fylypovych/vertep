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


def runtime_candidate():
    runtime_sql = (Path(__file__).resolve().parents[1] /
                   "modules/character_engine/migrations/m002_ce5_turns.sql").read_bytes()
    files = {**FIXTURE_FILES, bundle.RUNTIME_SQL: runtime_sql}
    q = replace(qualification(), runtime_migration_sha256=hashlib.sha256(runtime_sql).hexdigest())
    data = manifest(q)
    data["api"]["routes"].append(bundle.RUNTIME_ROUTE)
    data["migrations"].append({"id": bundle.RUNTIME_MIGRATION_ID, "version": data["version"]})
    return q, data, files


def test_runtime_profile_requires_exact_routes_and_both_bound_migrations():
    q, data, files = runtime_candidate()
    raw = bundle.build_unsigned(bundle.canonical(data), files, q)
    bundle.validate_unsigned(raw, q)
    assert set(json.loads(raw)["files"]) == set(files)
    with pytest.raises(ValueError, match="digest mismatch"):
        bundle.build_unsigned(bundle.canonical(data), {**files, bundle.RUNTIME_SQL: b"-- different"}, q)
    with pytest.raises(ValueError, match="allowlist"):
        bundle.build_unsigned(bundle.canonical(data), FIXTURE_FILES, q)
    data["api"]["routes"].append("/ce5/action")
    with pytest.raises(ValueError, match="API routes"):
        bundle.build_unsigned(bundle.canonical(data), files, q)


def test_runtime_payload_registers_with_core_under_disposable_test_trust(tmp_path):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from core.module.packages import ModulePackages
    from core.module.trust import Publisher, TrustError, TrustStore

    q, data, files = runtime_candidate()
    raw = bundle.build_unsigned(bundle.canonical(data), files, q)
    key = Ed25519PrivateKey.generate()  # in-memory synthetic key, not shipped or reused
    signer = "synthetic-539-test"
    pub = key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    trust = TrustStore({"fixture": Publisher("fixture", {signer: pub}, [bundle.REPOSITORY])})
    path = tmp_path / "module-registry"
    store = ModulePackages(path, trust, {"core_runtime": q.core_version})
    package = {**json.loads(raw), "signer": signer, "signature": base64.b64encode(key.sign(raw)).decode()}
    assert store.install(package)["migrations"] == data["migrations"]
    assert ModulePackages(path, trust, {"core_runtime": q.core_version}).info(bundle.MODULE)["api"] == data["api"]

    tampered = {**package, "files": {**package["files"], bundle.RUNTIME_SQL: "eA=="}}
    with pytest.raises(TrustError, match="signature"):
        store.verify(tampered)
    # This proves CORE package verification and registry persistence, not OCI availability,
    # Worker activation or production trust.


def test_runtime_support_is_explicit_and_never_accepted_without_m002():
    q, manifest_data, files = runtime_candidate()
    support_sql = (Path(__file__).resolve().parents[1] /
                   "modules/character_engine/migrations/m003_ce5_support.sql").read_bytes()
    support_sha = hashlib.sha256(support_sql).hexdigest()
    with pytest.raises(ValueError, match="requires the CE5 runtime migration"):
        replace(qualification(), support_migration_sha256=support_sha)
    with pytest.raises(ValueError, match="allowlist"):
        bundle.build_unsigned(bundle.canonical(manifest_data), {**files, bundle.SUPPORT_SQL: support_sql}, q)
    qualified = replace(q, support_migration_sha256=support_sha)
    manifest_data["migrations"].append({"id": bundle.SUPPORT_MIGRATION_ID, "version": manifest_data["version"]})
    raw = bundle.build_unsigned(bundle.canonical(manifest_data), {**files, bundle.SUPPORT_SQL: support_sql}, qualified)
    bundle.validate_unsigned(raw, qualified)


def test_character_profile_requires_explicit_opt_in_and_only_the_scoped_permission():
    q, manifest_data, files = runtime_candidate()
    q_scoped = replace(q, character_profile=True)
    manifest_data["api"]["routes"].append(bundle.CHARACTER_ROUTE)
    manifest_data["permissions"] = [bundle.CHARACTER_PERMISSION]
    raw = bundle.build_unsigned(bundle.canonical(manifest_data), files, q_scoped)
    bundle.validate_unsigned(raw, q_scoped)
    with pytest.raises(ValueError, match="privileges"):
        bundle.validate_unsigned(raw, q)
    manifest_data["permissions"].append("characters.write")
    with pytest.raises(ValueError, match="privileges"):
        bundle.build_unsigned(bundle.canonical(manifest_data), files, q_scoped)


def test_dispatch_profile_can_only_declare_text_and_exact_migration():
    root = Path(__file__).resolve().parents[1] / "modules/character_engine"
    files = {**FIXTURE_FILES}
    for path in (bundle.RUNTIME_SQL, bundle.SUPPORT_SQL, bundle.DISPATCH_SQL):
        files[path] = (root / path).read_bytes()
    digest = lambda path: hashlib.sha256(files[path]).hexdigest()
    q = replace(qualification(), runtime_migration_sha256=digest(bundle.RUNTIME_SQL),
                support_migration_sha256=digest(bundle.SUPPORT_SQL),
                dispatch_migration_sha256=digest(bundle.DISPATCH_SQL))
    data = manifest(q)
    data["api"]["routes"].append(bundle.RUNTIME_ROUTE)
    for migration in (bundle.RUNTIME_MIGRATION_ID, bundle.SUPPORT_MIGRATION_ID, bundle.DISPATCH_MIGRATION_ID):
        data["migrations"].append({"id": migration, "version": data["version"]})
    data["requires"] = [dict(bundle.TEXT_REQUIREMENT)]
    data["permissions"] = [bundle.PRIVATE_TEXT_PERMISSION]
    bundle.validate_unsigned(bundle.build_unsigned(bundle.canonical(data), files, q), q)
    data["requires"].append({"type": "capability", "name": "voice_generation", "min_version": "1.0"})
    with pytest.raises(ValueError, match="privileges"):
        bundle.build_unsigned(bundle.canonical(data), files, q)
    with pytest.raises(ValueError, match="requires the CE5 support"):
        replace(q, support_migration_sha256=None)


def test_telegram_bundle_opt_in_does_not_expose_internal_route():
    root = Path(__file__).resolve().parents[1] / "modules/character_engine"
    files = {**FIXTURE_FILES}
    optional = [(bundle.RUNTIME_SQL, bundle.RUNTIME_MIGRATION_ID), (bundle.SUPPORT_SQL, bundle.SUPPORT_MIGRATION_ID),
                (bundle.DISPATCH_SQL, bundle.DISPATCH_MIGRATION_ID), (bundle.SESSION_SQL, bundle.SESSION_MIGRATION_ID),
                (bundle.BOT_SQL, bundle.BOT_MIGRATION_ID)]
    for path, _ in optional:
        files[path] = (root / path).read_bytes()
    checksums = [hashlib.sha256(files[path]).hexdigest() for path, _ in optional]
    q = replace(qualification(), runtime_migration_sha256=checksums[0], support_migration_sha256=checksums[1],
                dispatch_migration_sha256=checksums[2], session_migration_sha256=checksums[3],
                bot_migration_sha256=checksums[4])
    data = manifest(q)
    data["api"]["routes"].append(bundle.RUNTIME_ROUTE)
    data["migrations"] += [{"id": name, "version": data["version"]} for _, name in optional]
    data["requires"] = [dict(bundle.TEXT_REQUIREMENT)]
    data["permissions"] = [bundle.PRIVATE_TEXT_PERMISSION, bundle.BOT_PERMISSION]
    bundle.validate_unsigned(bundle.build_unsigned(bundle.canonical(data), files, q), q)
    data["api"]["routes"].append("/_internal/character-text/telegram-update")
    with pytest.raises(ValueError, match="API routes"):
        bundle.build_unsigned(bundle.canonical(data), files, q)


def test_mode_candidate_declares_scoped_route_and_exact_migration():
    root = Path(__file__).resolve().parents[1] / "modules/character_engine"
    files = {**FIXTURE_FILES}
    optional = [(bundle.RUNTIME_SQL, bundle.RUNTIME_MIGRATION_ID), (bundle.SUPPORT_SQL, bundle.SUPPORT_MIGRATION_ID),
                (bundle.DISPATCH_SQL, bundle.DISPATCH_MIGRATION_ID), (bundle.SESSION_SQL, bundle.SESSION_MIGRATION_ID),
                (bundle.BOT_SQL, bundle.BOT_MIGRATION_ID), (bundle.MODE_SQL, bundle.MODE_MIGRATION_ID)]
    for path, _ in optional:
        files[path] = (root / path).read_bytes()
    checksums = [hashlib.sha256(files[path]).hexdigest() for path, _ in optional]
    q = replace(qualification(), runtime_migration_sha256=checksums[0], support_migration_sha256=checksums[1],
                dispatch_migration_sha256=checksums[2], session_migration_sha256=checksums[3],
                bot_migration_sha256=checksums[4], mode_migration_sha256=checksums[5])
    data = manifest(q)
    data["api"]["routes"] += [bundle.RUNTIME_ROUTE, bundle.MODE_ROUTE]
    data["migrations"] += [{"id": name, "version": data["version"]} for _, name in optional]
    data["requires"] = [dict(bundle.TEXT_REQUIREMENT)]
    data["permissions"] = [bundle.PRIVATE_TEXT_PERMISSION, bundle.BOT_PERMISSION]
    bundle.validate_unsigned(bundle.build_unsigned(bundle.canonical(data), files, q), q)
    unified = replace(q, unified_memory=True)
    with pytest.raises(ValueError, match="privileges"):
        bundle.build_unsigned(bundle.canonical(data), files, unified)
    data["requires"].append(dict(bundle.MEMORY_REQUIREMENT))
    data["permissions"].append(bundle.MEMORY_PERMISSION)
    bundle.validate_unsigned(bundle.build_unsigned(bundle.canonical(data), files, unified), unified)
    data["migrations"].pop()
    with pytest.raises(ValueError, match="migration list"):
        bundle.build_unsigned(bundle.canonical(data), files, unified)

def test_characters_source_pair_is_compatible_with_the_engine_core_range():
    import yaml
    from modules.character_engine.packaging.release_input import CORE_MIN

    path = Path(__file__).resolve().parents[1] / "modules/characters/manifest.yaml"
    raw = path.read_bytes()
    bundle.validate_characters_dependency(raw, CORE_MIN)
    original = yaml.safe_load(raw)
    for changes in (
        {"version": "0.0.4.23"},
        {"provides": [{"type": "api", "name": "characters", "version": "1.0"}]},
        {"provides": [dict(type="api", name="characters", version="2.0"), original["provides"][1]]},
        {"api": {**original["api"], "version": "2.0"}},
        {"api": None},
        {"migrations": [m for m in original["migrations"] if m["id"] != "m004_conversation_memory"]},
        {"core_compatibility": {"min": "0.0.6.42", "max": "0.0.9.99"}},
    ):
        paired = yaml.safe_dump({**original, **changes}).encode()
        with pytest.raises(ValueError, match="unified memory requires"):
            bundle.validate_characters_dependency(paired, CORE_MIN)
    with pytest.raises(ValueError, match="invalid Characters"):
        bundle.validate_characters_dependency(b"null", CORE_MIN)


def test_text_source_pair_checks_the_worker_contract_and_core_without_declaring_a_gateway_api():
    import yaml

    path = Path(__file__).resolve().parents[1] / "modules/text/manifest.yaml"
    raw = path.read_bytes()
    original = yaml.safe_load(raw)
    bundle.validate_text_dependency(raw, original["min_core_version"])
    for changes in (
        {"name": "foreign"},
        {"capabilities": []},
        {"min_core_version": "0.0.9.99"},
    ):
        with pytest.raises(ValueError, match="requires the bundled Text text_generation capability"):
            bundle.validate_text_dependency(yaml.safe_dump({**original, **changes}).encode(),
                                            original["min_core_version"])
    for missing in (b"", b"null"):
        with pytest.raises(ValueError, match="invalid Text candidate manifest"):
            bundle.validate_text_dependency(missing, original["min_core_version"])


def test_bundle_cli_requires_paired_characters_manifest(tmp_path, capsys):
    q = qualification()
    opts = ["--image", q.image, "--source-revision", q.source_revision, "--core-version", "0.0.5.78",
            "--ui-sha256", q.ui_sha256, "--migration-sha256", q.migration_sha256]
    bundle_path = tmp_path / "candidate.unsigned.json"
    old = tmp_path / "characters.yaml"
    old.write_text("name: characters\nversion: '0.0.4.23'\n")
    for args, message in (
        (["--unified-memory"], "requires --characters-manifest"),
        (["--characters-manifest", str(old)], "and vice versa"),
        (["--unified-memory", "--characters-manifest", str(old)], "Characters"),
    ):
        with pytest.raises(SystemExit) as exc:
            bundle.main(["validate", *opts, "--bundle", str(bundle_path), *args])
        assert exc.value.code == 2
        assert message in capsys.readouterr().err
