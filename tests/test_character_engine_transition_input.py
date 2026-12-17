import hashlib
import json
import subprocess

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
import pytest

from core.components import sign_package
from core.module.trust import Publisher, TrustStore
from modules.character_engine.packaging import bundle_source, release_input, transition_input


@pytest.fixture
def inputs():
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    public = key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    trust = TrustStore({"vertep": Publisher("vertep", {release_input.KEY_ID: public},
                                           ["github.com/fylypovych/vertep"])})
    revision = "a" * 40
    image = "fixture.invalid/engine@sha256:" + "1" * 64
    package = release_input.unsigned_package(image, revision, "0.0.5.97")
    package["manifest"]["core_compatibility"]["min"] = "0.0.5.95"
    payload_digest = hashlib.sha256(bundle_source.canonical(package)).hexdigest()
    signed = bundle_source.canonical(sign_package(package, private, release_input.KEY_ID)) + b"\n"
    signed_digest = hashlib.sha256(signed).hexdigest()
    report = {
        "schema": 1, "candidate_sha": revision, "module": "character_engine",
        "module_version": "0.0.0.2", "tag": "character_engine.0.0.0.2", "image": image,
        "package_sha256": signed_digest, "canonical_payload_sha256": payload_digest,
        "phases": {},
    }
    runtimes = {**transition_input.BASELINES, "0.0.5.97": revision}
    for phase, (version, provenance, checks) in transition_input.PHASES.items():
        report["phases"][phase] = {
            "core_version": version, "source_sha": runtimes[version], "provenance": provenance,
            "runtime_oci_digest": "sha256:" + version[-1] * 64,
            "checks": {name: "9" * 64 for name in checks},
        }
    return dict(package=signed, checksum=f"{signed_digest}  package.json\n".encode(),
                report=json.dumps(report).encode(), revision=revision, trust=trust)


def test_transition_consumer_pins_attestation_to_workflow_repository_sha_and_ref(monkeypatch, inputs):
    def verify_command(args, *, check, timeout):
        assert check is True and timeout > 0
        assert args[:3] == ["gh", "attestation", "verify"]
        assert args[4:] == [
            "--repo", "fylypovych/vertep",
            "--signer-workflow", "fylypovych/vertep/.github/workflows/character-engine-transition.yml",
            "--source-digest", inputs["revision"], "--source-ref", "refs/heads/main",
            "--deny-self-hosted-runners",
        ]
    monkeypatch.setattr(transition_input.subprocess, "run", verify_command)
    transition_input.verify_inputs(**inputs)


def test_transition_consumer_fails_closed_without_trusted_attestation(monkeypatch, inputs, tmp_path):
    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, args[0])
    monkeypatch.setattr(transition_input.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        transition_input.verify_inputs(**inputs)
    with pytest.raises(FileNotFoundError):
        transition_input.ce._read(tmp_path / "qualification.json", 256)


@pytest.mark.parametrize(("field", "message"), [
    ("package", "bind this staged component"),
    ("image", "exact payload"),
    ("revision", "bind this staged component"),
    ("range_source", "incorrect tested runtime identity"),
    ("rollback", "same verified host image"),
    ("stale_manifest", "exact payload"),
    ("checks", "missing successful check"),
    ("phase", "missing qualification phases"),
    ("checksum", "checksum mismatch"),
])
def test_transition_consumer_refuses_incomplete_or_wrong_subject_even_if_attestation_passes(
        field, message, monkeypatch, inputs):
    monkeypatch.setattr(transition_input, "_verify_workflow_attestation", lambda *_: None)
    proof = json.loads(inputs["report"])
    if field == "package":
        proof["package_sha256"] = "0" * 64
    if field == "image":
        proof["image"] = proof["image"].replace("1", "3")
    if field == "revision":
        inputs["revision"] = "0" * 40
    if field == "range_source":
        proof["phases"]["qualify_core_596"]["provenance"] = "signed-release"
    if field == "rollback":
        proof["phases"]["rollback_to_595"]["runtime_oci_digest"] = "sha256:" + "0" * 64
    if field == "stale_manifest":
        proof["canonical_payload_sha256"] = "0" * 64
    if field == "checks":
        del proof["phases"]["upgrade_to_597"]["checks"]["fresh_wizard"]
    if field == "phase":
        del proof["phases"]["upgrade_engine_on_595"]
    if field == "checksum":
        inputs["checksum"] += b"modified"
    inputs["report"] = json.dumps(proof).encode()
    with pytest.raises(ValueError, match=message):
        transition_input.verify_inputs(**inputs)


def test_stable_component_fetch_never_outputs_unproved_package(tmp_path):
    import os
    from pathlib import Path
    import shutil

    for command in ("bash", "jq"):
        if shutil.which(command) is None:
            pytest.skip(f"stable release step uses {command}")
    script = Path(__file__).resolve().parents[1] / "scripts/fetch-character-engine-transition.sh"
    for mode in ("success", "wrong_tag", "missing_tag", "failed_proof", "latest_tag", "missing_assets"):
        destination = tmp_path / mode
        mocks = r"""
git() {
    tag=refs/tags/character_engine.0.0.0.2
    case "$MODE" in
      missing_tag) return 0 ;;
      wrong_tag) printf '%s\t%s\n' "$WRONG_SHA" "$tag" ;;
      *) printf '%s\t%s\n' "$WRONG_SHA" "$tag" "$EXPECTED_SHA" "$tag^{}" ;;
    esac
}
gh() {
    if [[ "$*" == "api repos/fylypovych/vertep/releases/latest --jq .tag_name" ]]; then
        [[ "$MODE" == latest_tag ]] && printf '%s\n' character_engine.0.0.0.2 || printf '%s\n' 0.0.5.95
    elif [[ "$*" == "api repos/fylypovych/vertep/releases/tags/character_engine.0.0.0.2" ]]; then
        if [[ "$MODE" == missing_assets ]]; then printf '%s\n' '{}'; return; fi
        printf '%s\n' '{"tag_name":"character_engine.0.0.0.2","draft":false,"prerelease":false,"assets":[{"name":"package.json","state":"uploaded"},{"name":"package.json.sha256","state":"uploaded"},{"name":"qualification.json","state":"uploaded"}]}'
    else
        test "$1 $2 $3" = "release download character_engine.0.0.0.2"
        test "$4 $5 $6" = "--repo fylypovych/vertep --dir"
        printf '%s\n' 'same signed fixture bytes' > "$7/package.json"
        touch "$7/package.json.sha256" "$7/qualification.json"
    fi
}
python() {
    test "$1 $2" = "-m modules.character_engine.packaging.transition_input"
    test "${10}" = "$EXPECTED_SHA"
    test "$MODE" != failed_proof
}
export -f git gh python
"""
        rev = "a" * 40
        result = subprocess.run(
            ["bash", "-c", mocks + '\nbash "$1" "$EXPECTED_SHA" "$2"', "fixture",
             str(script), str(destination)],
            capture_output=True, timeout=15, text=True,
            env={**os.environ, "MODE": mode, "EXPECTED_SHA": rev, "WRONG_SHA": "b" * 40},
        )
        output = destination / "character_engine.json"
        if mode == "success":
            assert result.returncode == 0, result.stderr + result.stdout
            assert output.read_bytes() == b"same signed fixture bytes\n"
        else:
            assert result.returncode != 0, mode
            assert not output.exists(), mode
