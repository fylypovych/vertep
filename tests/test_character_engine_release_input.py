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
    package = release_input.unsigned_package(image, commit, "0.0.5.97")
    manifest = package["manifest"]
    assert manifest["module_id"] == "character_engine" and manifest["version"] == "0.0.0.2"
    assert manifest["container"]["image"] == image and manifest["provenance"]["revision"] == commit
    assert manifest["core_compatibility"] == {"min": "0.0.5.97", "max": "0.0.5.97"}
    assert set(package["files"]) == {"index.html", *release_input.SQL_PATHS}
    assert [entry["name"] for entry in manifest["requires"]] == ["text_generation", "characters_conversation_memory"]
    assert set(package) == {"manifest", "files"}  # Nothing is installable before signing.
    with pytest.raises(ValueError, match="only for CORE"):
        release_input.unsigned_package(image, commit, "0.0.5.78")
    with pytest.raises(ValueError, match="digest"):
        release_input.unsigned_package("fixture.invalid/engine:tag", commit, "0.0.5.97")


def test_candidate_signature_binds_ui_and_exact_source(monkeypatch, tmp_path):
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    public = key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    trust = TrustStore({"vertep": Publisher("vertep", {release_input.KEY_ID: public},
                                           ["github.com/fylypovych/vertep"])})
    image = "fixture.invalid/engine@sha256:" + "1" * 64
    commit = "2" * 40
    candidate = release_input.unsigned_package(image, commit, "0.0.5.97")
    package = sign_package(candidate, private, release_input.KEY_ID)
    bytes_on_disk = (release_input.MODULE_ROOT / "extension/index.html").read_bytes()
    assert package["manifest"]["ui"]["files"]["index.html"] == hashlib.sha256(bytes_on_disk).hexdigest()
    release_input.verify_candidate(package, trust, image, commit, "0.0.5.97")
    with pytest.raises(ValueError, match="exact sources"):
        release_input.verify_candidate(package, trust, image, "3" * 40, "0.0.5.97")
    with pytest.raises(ValueError, match="exact sources"):
        release_input.verify_candidate(package, trust, image.replace("1", "3"), commit, "0.0.5.97")
    broader = copy.deepcopy(candidate)
    broader["manifest"]["core_compatibility"]["min"] = "0.0.5.95"
    unqualified = sign_package(broader, private, release_input.KEY_ID)
    with pytest.raises(ValueError, match="exact sources"):
        release_input.verify_candidate(unqualified, trust, image, commit, "0.0.5.97")
    candidate_ui = tmp_path / "extension/index.html"
    candidate_ui.parent.mkdir()
    candidate_ui.write_bytes(bytes_on_disk + b"\n")
    for path in release_input.SQL_PATHS:
        target = tmp_path / path
        target.parent.mkdir(exist_ok=True)
        target.write_bytes((release_input.MODULE_ROOT / path).read_bytes())
    monkeypatch.setattr(release_input, "MODULE_ROOT", tmp_path)
    with pytest.raises(ValueError, match="exact sources"):
        release_input.verify_candidate(package, trust, image, commit, "0.0.5.97")


def test_qualification_only_separates_signed_candidate_from_publication():
    jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
    engine_job = "build-first-run-character-engine"
    assert "release-gate" in jobs[engine_job]["needs"]
    assert jobs[engine_job]["permissions"]["contents"] == "read"
    for job in ("build-module-images", "build-images", "publish-release"):
        assert "!inputs.engine_qualification_only" in jobs[job]["if"]
    steps = jobs[engine_job]["steps"]
    verification = next(step for step in steps if step.get("id") == "engine")
    assert "packaging.image preflight" in verification["run"]
    assert "smoke-character-engine-image.sh" in verification["run"]
    assert "qualification-$GITHUB_SHA" in verification["run"]
    assert "engine_qualification_only" in verification["if"]
    assert engine_job in jobs["build-module-images"]["needs"]
    assert engine_job in jobs["build-images"]["needs"]
    signer = next(step for step in steps if "MODULE_SIGNING_PRIVATE_KEY" in step.get("env", {}))
    assert steps.index(verification) < steps.index(signer)
    assert '--revision "$GITHUB_SHA"' in signer["run"]
    assert "character_engine.json.sha256" in signer["run"]
    stable_fetch = next(step for step in steps if "fetch-character-engine-transition.sh" in step.get("run", ""))
    assert "!inputs.engine_qualification_only" in stable_fetch["if"]
    assert '"$GITHUB_SHA" verified-first-run-package' in stable_fetch["run"]
    download = next(step for step in jobs["build-images"]["steps"]
                    if step.get("with", {}).get("name") == "first-run-character-engine")
    assert download["with"]["path"] == "config/first-run-packages"
    assert "matrix.name == 'core'" in download["if"]


@pytest.mark.skipif(shutil.which("bash") is None, reason="GitHub release step uses Bash")
@pytest.mark.parametrize(("version", "qualification_only", "expected_matches", "ref", "success"), [
    ("0.0.5.97", "false", True, "refs/heads/main", True),
    ("0.0.5.97", "true", True, "refs/heads/main", True),
    ("0.0.5.97", "true", False, "refs/heads/main", False),
    ("0.0.5.97", "true", True, "refs/heads/feature", False),
    ("0.0.5.96", "true", True, "refs/heads/main", False),
])
def test_prepare_checks_qualification_only_dispatch(tmp_path, version, qualification_only,
                                                           expected_matches, ref, success):
    jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
    run = next(step["run"] for step in jobs["prepare"]["steps"]
               if step.get("name") == "Require Character Engine transition qualification")
    (tmp_path / "VERSION").write_text(version + "\n")
    result = subprocess.run(["bash", "-c", run], cwd=tmp_path, env={
        **os.environ, "QUALIFICATION_ONLY": qualification_only, "ACTUAL_SHA": "a" * 40,
        "ACTUAL_REF": ref, "EXPECTED_SHA": "a" * 40 if expected_matches else "b" * 40,
    }, capture_output=True, text=True, timeout=10)
    assert (result.returncode == 0) == success, result.stdout + result.stderr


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
