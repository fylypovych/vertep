import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from modules.character_engine.packaging import release_input


ROOT = Path(__file__).resolve().parents[1]


def test_character_engine_release_uses_complete_paired_package():
    image = "fixture.invalid/engine@sha256:" + "1" * 64
    commit = "2" * 40
    package = release_input.unsigned_package(image, commit, "0.0.5.95")
    manifest = package["manifest"]
    assert manifest["module_id"] == "character_engine" and manifest["version"] == "0.0.0.1"
    assert manifest["container"]["image"] == image and manifest["provenance"]["revision"] == commit
    assert manifest["core_compatibility"] == {"min": "0.0.5.95", "max": "0.0.5.95"}
    assert set(package["files"]) == {"index.html", *release_input.SQL_PATHS}
    assert [entry["name"] for entry in manifest["requires"]] == ["text_generation", "characters_conversation_memory"]
    assert set(package) == {"manifest", "files"}  # Nothing is installable before signing.
    with pytest.raises(ValueError, match="only for CORE"):
        release_input.unsigned_package(image, commit, "0.0.5.78")
    with pytest.raises(ValueError, match="digest"):
        release_input.unsigned_package("fixture.invalid/engine:tag", commit, "0.0.5.95")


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
    jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
    steps = jobs["build-first-run-character-engine"]["steps"]
    run = next(step["run"] for step in steps if step.get("id") == "engine")
    resolution = run.split("python -m pip download", 1)[0]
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
