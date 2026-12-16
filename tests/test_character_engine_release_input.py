from pathlib import Path

import pytest
import yaml

from modules.character_engine.packaging import release_input


ROOT = Path(__file__).resolve().parents[1]


def test_character_engine_release_uses_complete_paired_package():
    image = "fixture.invalid/engine@sha256:" + "1" * 64
    commit = "2" * 40
    package = release_input.unsigned_package(image, commit, "0.0.5.79")
    manifest = package["manifest"]
    assert manifest["module_id"] == "character_engine" and manifest["version"] == "0.0.0.1"
    assert manifest["container"]["image"] == image and manifest["provenance"]["revision"] == commit
    assert manifest["core_compatibility"] == {"min": "0.0.5.79", "max": "0.0.5.79"}
    assert set(package["files"]) == {"index.html", *release_input.SQL_PATHS}
    assert [entry["name"] for entry in manifest["requires"]] == ["text_generation", "characters_conversation_memory"]
    assert set(package) == {"manifest", "files"}  # Nothing is installable before signing.
    with pytest.raises(ValueError, match="only for CORE"):
        release_input.unsigned_package(image, commit, "0.0.5.78")
    with pytest.raises(ValueError, match="digest"):
        release_input.unsigned_package("fixture.invalid/engine:tag", commit, "0.0.5.79")


def test_primary_release_keeps_signed_first_run_package_with_matching_core_image():
    jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
    engine_job = "build-first-run-character-engine"
    assert engine_job in jobs["build-images"]["needs"]
    assert "release-gate" in jobs[engine_job]["needs"]
    steps = jobs[engine_job]["steps"]
    verification = next(step for step in steps if step.get("id") == "engine")
    assert "packaging.image preflight" in verification["run"]
    assert "smoke-character-engine-image.sh" in verification["run"]
    signer = next(step for step in steps if "MODULE_SIGNING_PRIVATE_KEY" in step.get("env", {}))
    assert steps.index(verification) < steps.index(signer)
    assert "--revision \"$GITHUB_SHA\"" in signer["run"]
    build_steps = jobs["build-images"]["steps"]
    download = next(step for step in build_steps if step.get("with", {}).get("name") == "first-run-character-engine")
    assert download["with"]["path"] == "config/first-run-packages"
    assert "matrix.name == 'core'" in download["if"]
    assert build_steps.index(download) < next(i for i, step in enumerate(build_steps) if step.get("id") == "reuse")
