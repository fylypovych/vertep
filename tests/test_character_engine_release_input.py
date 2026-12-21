import copy
import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

from core.components import sign_package
from core.module.trust import Publisher, TrustStore
from modules.character_engine.packaging import release_input


ROOT = Path(__file__).resolve().parents[1]


def test_character_engine_release_uses_complete_paired_package():
    image = "fixture.invalid/engine@sha256:" + "1" * 64
    commit = "2" * 40
    package = release_input.unsigned_package(image, commit)
    manifest = package["manifest"]
    assert manifest["module_id"] == "character_engine"
    assert manifest["version"] == (ROOT / "modules/character_engine/VERSION").read_text().strip()
    assert manifest["container"]["image"] == image and manifest["provenance"]["revision"] == commit
    # An independent module like Brands: one package serves a CORE range, not one CORE build.
    assert manifest["core_compatibility"] == {"min": "0.0.5.95", "max": "0.0.9.99"}
    assert set(package["files"]) == {"index.html", *release_input.SQL_PATHS}
    assert [entry["name"] for entry in manifest["requires"]] == ["text_generation", "characters_conversation_memory"]
    assert manifest["dependencies"] == [{"name": "characters", "min_version": "0.0.4.24"}]
    assert manifest["provides"] == [{"type": "api", "name": "character_engine", "version": "1.0"}]
    assert manifest["permissions"] == [
        "character_engine.characters.read", "character_engine.text.private",
        "character_engine.telegram.private", "character_engine.memory.unified",
    ]
    assert manifest["resource_requirements"] == {"min_vram_mb": 0, "min_cpu_cores": 1, "min_ram_mb": 512}
    assert manifest["migrations"][-2:] == [
        {"id": "m013_ce1_packages", "version": manifest["version"]},
        {"id": "m014_ce1_protected_approvals", "version": manifest["version"]},
    ]
    assert "migrations/m013_ce1_packages.sql" in package["files"]
    assert "migrations/m014_ce1_protected_approvals.sql" in package["files"]
    from modules.character_engine.api_v1 import ROUTES
    assert set(ROUTES) <= set(manifest["api"]["routes"])
    assert "/instances/{id}/conversations/{cid}/turns" in manifest["api"]["routes"]
    assert set(package) == {"manifest", "files"}  # Nothing is installable before signing.
    with pytest.raises(ValueError, match="digest"):
        release_input.unsigned_package("fixture.invalid/engine:tag", commit)


@pytest.mark.parametrize("provider_case", ["absent", "old-module", "old-memory-api", "compatible"])
def test_ce1_registry_dependency_rejects_missing_or_incompatible_characters(provider_case):
    from core.module.manifest import ModuleManifest
    from core.module.registry import ModuleRegistry

    registry = ModuleRegistry({"core_runtime": release_input.CORE_MIN})
    manifest = release_input.unsigned_package("fixture.invalid/engine@sha256:" + "1" * 64, "2" * 40)["manifest"]
    engine = ModuleManifest.from_dict(manifest)
    if provider_case != "absent":
        provider = yaml.safe_load((ROOT / "modules/characters/manifest.yaml").read_text())
        if provider_case == "old-module":
            provider["version"] = "0.0.4.23"
        if provider_case == "old-memory-api":
            memory = next(item for item in provider["provides"] if item["name"] == "characters_conversation_memory")
            memory["version"] = "0.9"
        assert registry.register_module(ModuleManifest.from_dict(provider))
    assert registry.register_module(engine) is (provider_case == "compatible")
    if provider_case == "compatible":
        assert not registry.unregister_module("characters")


def test_package_signature_binds_ui_and_exact_source(monkeypatch, tmp_path):
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    public = key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    trust = TrustStore({"vertep": Publisher("vertep", {release_input.KEY_ID: public},
                                           ["github.com/fylypovych/vertep"])})
    image = "fixture.invalid/engine@sha256:" + "1" * 64
    commit = "2" * 40
    candidate = release_input.unsigned_package(image, commit)
    package = sign_package(candidate, private, release_input.KEY_ID)
    bytes_on_disk = (release_input.MODULE_ROOT / "extension/index.html").read_bytes()
    assert package["manifest"]["ui"]["files"]["index.html"] == hashlib.sha256(bytes_on_disk).hexdigest()
    release_input.verify_candidate(package, trust, image, commit)
    with pytest.raises(ValueError, match="exact sources"):
        release_input.verify_candidate(package, trust, image, "3" * 40)
    with pytest.raises(ValueError, match="exact sources"):
        release_input.verify_candidate(package, trust, image.replace("1", "3"), commit)
    narrower = copy.deepcopy(candidate)
    narrower["manifest"]["core_compatibility"]["max"] = "0.0.5.95"
    with pytest.raises(ValueError, match="exact sources"):
        release_input.verify_candidate(sign_package(narrower, private, release_input.KEY_ID), trust, image, commit)
    candidate_ui = tmp_path / "extension/index.html"
    candidate_ui.parent.mkdir()
    candidate_ui.write_bytes(bytes_on_disk + b"\n")
    for path in release_input.SQL_PATHS:
        target = tmp_path / path
        target.parent.mkdir(exist_ok=True)
        target.write_bytes((release_input.MODULE_ROOT / path).read_bytes())
    monkeypatch.setattr(release_input, "MODULE_ROOT", tmp_path)
    with pytest.raises(ValueError, match="exact sources"):
        release_input.verify_candidate(package, trust, image, commit)


def _module_release_step() -> str:
    jobs = yaml.safe_load((ROOT / ".github/workflows/component-release.yml").read_text())["jobs"]
    return next(step["run"] for step in jobs["publish"]["steps"]
                if 'image builder)" = "character_engine"' in step.get("run", ""))


def test_character_engine_is_released_as_its_own_module():
    from core import components
    spec = components.load_registry()["components"]["character_engine"]
    assert spec["kind"] == "module" and spec["image"]["builder"] == "character_engine"
    assert components.tag_name("character_engine", "0.0.0.2") == "character_engine.0.0.0.2"
    run = _module_release_step()
    engine = run.split('image builder)" = "character_engine"', 1)[1].split("elif", 1)[0]
    assert "packaging.image preflight" in engine and "smoke-character-engine-image.sh" in engine
    assert engine.index("smoke-character-engine-image.sh") < engine.index("component-release.py package")
    assert '--revision "$GITHUB_SHA"' in engine
    # The CORE release no longer builds the engine; it only fetches the published module package.
    jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
    assert "build-first-run-character-engine" not in jobs
    fetch = jobs["first-run-character-engine"]
    assert "fetch-character-engine-package.sh" in next(s["run"] for s in fetch["steps"] if s.get("id") == "fetch")
    download = next(step for step in jobs["build-images"]["steps"]
                    if step.get("with", {}).get("name") == "first-run-character-engine")
    assert download["with"]["path"] == "config/first-run-packages"
    assert "available == 'true'" in download["if"]


@pytest.mark.skipif(shutil.which("bash") is None, reason="GitHub release step uses Bash")
@pytest.mark.parametrize(
    ("inspect_mode", "attempts", "error"),
    [
        ("ready", 1, None),
        ("transient", 2, None),
        ("offline", 3, "Failed to inspect"),
        ("invalid", 1, "did not return a valid digest"),
    ],
)
def test_release_base_image_resolution_consumes_inspect_output(tmp_path, inspect_mode, attempts, error):
    run = _module_release_step()
    resolution = 'base="docker.io' + run.split('base="docker.io', 1)[1].split("python -m pip download", 1)[0]
    resolution = resolution.replace("${out}", "$TEST_OUT")
    mock = r"""
sleep() { :; }
docker() {
    [[ "$*" == "buildx imagetools inspect docker.io/library/python:3.12-slim-bookworm" ]] || return 42
    printf 'attempt\n' >> "$TEST_ATTEMPTS"
    if [[ "$TEST_MODE" == offline || ( "$TEST_MODE" == transient && "$(wc -l < "$TEST_ATTEMPTS")" == 1 ) ]]; then
        printf 'registry unavailable\n' >&2
        return 255
    fi
    if [[ "$TEST_MODE" == invalid ]]; then
        printf 'Digest: not-a-digest\n'
        return
    fi
    printf 'Digest: sha256:%064d\n' 0
    # More than a pipe buffer, so a parser that exits on Digest breaks the writer.
    for ((line = 0; line < 12000; line++)); do
        printf '  Platform: linux/amd64\n' || return 255
    done
    touch "$TEST_FINISHED"
}
"""
    attempts_log = tmp_path / "attempts"
    finished = tmp_path / "finished"
    proc = subprocess.run(
        ["bash", "-c", mock + resolution + '\nprintf "%s\\n" "$base_digest"'],
        env={
            **os.environ,
            "TEST_MODE": inspect_mode,
            "TEST_ATTEMPTS": str(attempts_log),
            "TEST_FINISHED": str(finished),
            "TEST_OUT": str(tmp_path),
        },
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert attempts_log.read_text().splitlines() == ["attempt"] * attempts
    if error is None:
        assert proc.returncode == 0, proc.stderr
        assert finished.is_file()
        assert proc.stdout.splitlines()[-1] == "sha256:" + "0" * 64
    else:
        assert proc.returncode == 1
        assert error in proc.stdout
        assert not finished.exists()
