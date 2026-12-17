"""Verify the independently attested Character Engine transition release inputs.

The caller supplies files obtained from the immutable, non-latest component release.
This command never signs a compatibility statement, installs a module, or publishes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

from core.module.packages import verify_package
from core.module.trust import TrustStore

from . import bundle_source as ce
from . import release_input as candidate

REPOSITORY = "fylypovych/vertep"
QUALIFICATION_WORKFLOW = f"{REPOSITORY}/.github/workflows/character-engine-transition.yml"
TAG = f"character_engine.{candidate.MODULE_VERSION}"
FROM_CORE = "0.0.5.95"
BASELINES = {
    FROM_CORE: "1350f397f6dea4c0cc7253a7101abdc50c896fdb",
    "0.0.5.96": "145398ee5ce04074c0786995f9060a3ea618aa40",
}
COMMON = {"active_worker", "gateway_ui", "simple_mode", "unified_memory", "data_preserved"}
PHASES = {
    "upgrade_engine_on_595": (FROM_CORE, "signed-release", COMMON | {"engine_upgrade"}),
    "qualify_core_596": ("0.0.5.96", "exact-source-build", COMMON),
    "upgrade_to_597": (candidate.CORE_VERSION, "exact-source-build", COMMON | {"core_upgrade", "fresh_wizard"}),
    "rollback_to_595": (FROM_CORE, "signed-release", COMMON | {"core_rollback", "latest_engine_retained"}),
}
SHA256 = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
MAX_PACKAGE_BYTES = 16 * 1024 * 1024
MAX_REPORT_BYTES = 64 * 1024


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _verify_workflow_attestation(raw_report: bytes, revision: str) -> None:
    # Copy the exact already-read bytes to a private file before verification.
    # No externally supplied key, repository, workflow path, ref, or trust root.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "qualification.json"
        path.write_bytes(raw_report)
        subprocess.run([
            "gh", "attestation", "verify", str(path),
            "--repo", REPOSITORY, "--signer-workflow", QUALIFICATION_WORKFLOW,
            "--source-digest", revision, "--source-ref", "refs/heads/main",
            "--deny-self-hosted-runners",
        ], check=True, timeout=60)


def verify_inputs(*, package: bytes, checksum: bytes, report: bytes, revision: str,
                  trust: TrustStore) -> None:
    """Fail closed unless provenance and both official signed inputs match."""
    if COMMIT.fullmatch(revision) is None:
        raise ValueError("the runtime candidate must have an exact source SHA")
    if len(package) > MAX_PACKAGE_BYTES or len(report) > MAX_REPORT_BYTES:
        raise ValueError("Character Engine transition input is too large")
    if checksum != f"{_digest(package)}  package.json\n".encode("ascii"):
        raise ValueError("staged component checksum mismatch")
    _verify_workflow_attestation(report, revision)
    proof = json.loads(report)
    if not isinstance(proof, dict) or set(proof) != {
        "schema", "candidate_sha", "module", "module_version", "tag", "image",
        "canonical_payload_sha256", "package_sha256", "phases",
    }:
        raise ValueError("incomplete qualification report")
    if (type(proof["schema"]) is not int or proof["schema"] != 1
            or proof["candidate_sha"] != revision or proof["module"] != "character_engine"
            or proof["module_version"] != candidate.MODULE_VERSION or proof["tag"] != TAG
            or proof["package_sha256"] != _digest(package)):
        raise ValueError("qualification report does not bind this staged component")

    signed = json.loads(package)
    if not isinstance(signed, dict) or set(signed) != {"manifest", "files", "signature", "signer"}:
        raise ValueError("invalid staged package")
    if signed["signer"] != candidate.KEY_ID:
        raise ValueError("staged package must have the official Character Engine signer")
    verify_package(signed, trust)
    claimed = {name: signed[name] for name in ("manifest", "files")}
    expected = candidate.unsigned_package(proof["image"], revision, candidate.CORE_VERSION)
    # This is the only permitted difference from the exact candidate. The producer
    # must exercise these canonical bytes (test-only signature allowed) before this
    # report can be attested and the official package signed.
    expected["manifest"]["core_compatibility"]["min"] = FROM_CORE
    canonical_digest = _digest(ce.canonical(expected))
    if (claimed != expected or proof["canonical_payload_sha256"] != canonical_digest):
        raise ValueError("qualification does not verify the exact payload, image and compatibility")

    phases = proof["phases"]
    if not isinstance(phases, dict) or phases.keys() != PHASES.keys():
        raise ValueError("missing qualification phases")
    runtimes = {**BASELINES, candidate.CORE_VERSION: revision}
    selected_runtime_digests = {}
    for phase, (version, provenance, check_names) in PHASES.items():
        result = phases[phase]
        if not isinstance(result, dict) or result.keys() != {
            "core_version", "source_sha", "provenance", "runtime_oci_digest", "checks",
        }:
            raise ValueError(f"{phase}: incomplete evidence")
        if ((result["core_version"], result["source_sha"], result["provenance"])
                != (version, runtimes[version], provenance)):
            raise ValueError(f"{phase}: incorrect tested runtime identity")
        digest = result["runtime_oci_digest"]
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError(f"{phase}: missing runtime OCI digest")
        if selected_runtime_digests.setdefault(version, digest) != digest:
            raise ValueError(f"{phase}: rollback did not use the same verified host image")
        checks = result["checks"]
        if (not isinstance(checks, dict) or checks.keys() != check_names
                or any(not isinstance(value, str) or SHA256.fullmatch(value) is None
                       for value in checks.values())):
            raise ValueError(f"{phase}: missing successful check evidence")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", required=True, type=Path)
    parser.add_argument("--checksum", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args(argv)
    try:
        verify_inputs(
            package=ce._read(args.package, MAX_PACKAGE_BYTES),
            checksum=ce._read(args.checksum, 256),
            report=ce._read(args.report, MAX_REPORT_BYTES),
            revision=args.revision,
            trust=TrustStore.from_root(candidate.ROOT / "config/module-trust"),
        )
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
