"""Contract checks for the #615 CLI; no Docker, GPU, external calls or changes."""
from pathlib import Path
import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone

import pytest

from core.release_contract import sign_release_contract
from test_release_contract import contract_builder, release_fixture

from test_comfyui_smoke import IMAGES, main, run_variant


DIGEST = "sha256:" + "a" * 64
IMAGE_ID = "sha256:" + "b" * 64
CID = "c" * 64
LOCK = {name: {"reference": f"ghcr.io/fylypovych/vertep-{name}:0.0.5.62",
               "digest": DIGEST, "platforms": ["linux/amd64"]}
        for name in IMAGES.values()}


class FakeDocker:
    def __init__(self, variant="nvidia", *, port="127.0.0.1:41253",
                 logs="", fail_at=None, repo_digest=DIGEST, architecture="amd64", container_image=IMAGE_ID):
        self.commands = []
        self.variant = variant
        self.port = port
        self.logs = logs
        self.fail_at = fail_at
        self.repo_digest = repo_digest
        self.architecture = architecture
        self.container_image = container_image

    def execute(self, cmd, **kwargs):
        self.commands.append(cmd)
        action = cmd[3]
        name = IMAGES[self.variant]
        replies = {"image": json.dumps([{"Id": IMAGE_ID, "Os": "linux", "Architecture": self.architecture,
                   "RepoDigests": [f"ghcr.io/fylypovych/vertep-{name}@{self.repo_digest}"]}]),
                   "create": CID, "port": self.port, "container": "true", "logs": self.logs}
        if action == self.fail_at:
            return subprocess.CompletedProcess(cmd, 1, "", action + " failed")
        return subprocess.CompletedProcess(cmd, 0, (self.container_image if "{{.Image}}" in cmd else replies.get(action, "")), "")


class SmokeHarnessTest(unittest.TestCase):
    def smoke(self, fake, payload=None):
        endpoints = []

        def probe(endpoint):
            endpoints.append(endpoint)
            return {"VHS_VideoCombine": {"name": "VHS_VideoCombine"}} if payload is None else payload

        with tempfile.TemporaryDirectory() as work:
            result = run_variant(fake.variant, LOCK, Path(work), execute=fake.execute, probe=probe)
            return result, endpoints, {p.name for p in Path(work).iterdir()}

    def test_isolated_variant_runs_only_pinned_production_images(self):
        names = set()
        for variant in IMAGES:
            fake = FakeDocker(variant)
            for _ in range(2):
                result, endpoints, files = self.smoke(fake)
                self.assertEqual(result["status"], "PASS")
                self.assertEqual((result["oci_digest"], result["local_image_id"]), (DIGEST, IMAGE_ID))
                self.assertEqual(result["platform"], "linux/amd64")
                self.assertIn("object_info_sha256", result)
                self.assertIn("startup_logs_sha256", result)
                self.assertEqual(endpoints, ["http://127.0.0.1:41253/object_info"])
                self.assertEqual(files, {f"{variant}.object-info.json", f"{variant}.docker.log"})
                name = result["container_name"]
                self.assertNotIn(name, names)
                names.add(name)
                create = [cmd for cmd in fake.commands if cmd[3] == "create"][-1]
                self.assertIn("127.0.0.1::8188/tcp", create)
                self.assertEqual(create[-1], IMAGE_ID)
                self.assertEqual(fake.commands[-1][3:], ["rm", "--force", CID])

    def test_missing_vhs_and_import_error_both_fail_and_keep_diagnostics(self):
        for fake, payload in [(FakeDocker(), {}), (FakeDocker(logs="ImportError: libGL.so.1"), None)]:
            result, _, files = self.smoke(fake, payload)
            self.assertEqual(result["status"], "FAIL")
            self.assertIn("nvidia.docker.log", files)
            self.assertEqual(fake.commands[-1][3:], ["rm", "--force", CID])

    def test_nonloopback_cannot_be_probed_and_mismatched_digest_cannot_start(self):
        result, endpoints, _ = self.smoke(FakeDocker(port="0.0.0.0:41253"))
        self.assertEqual((result["status"], endpoints), ("FAIL", []))
        fake = FakeDocker(repo_digest=IMAGE_ID)
        result, endpoints, _ = self.smoke(fake)
        self.assertEqual((result["status"], endpoints), ("FAIL", []))
        self.assertNotIn("create", [cmd[3] for cmd in fake.commands])

    def test_wrong_platform_or_container_image_never_starts(self):
        for fake in (FakeDocker(architecture="arm64"), FakeDocker(container_image=DIGEST)):
            result, endpoints, _ = self.smoke(fake)
            self.assertEqual((result["status"], endpoints), ("FAIL", []))
            self.assertNotIn("start", [cmd[3] for cmd in fake.commands])

    def test_start_failure_cleans_owned_id_but_create_failure_never_removes_by_name(self):
        start = FakeDocker(fail_at="start")
        result, _, files = self.smoke(start)
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("nvidia.docker.log", files)
        self.assertEqual(start.commands[-1][3:], ["rm", "--force", CID])
        create = FakeDocker(fail_at="create")
        result, _, _ = self.smoke(create)
        self.assertEqual(result["status"], "FAIL")
        self.assertNotIn("rm", [cmd[3] for cmd in create.commands])


if __name__ == "__main__":
    unittest.main()


def signed_fixture(tmp_path):
    bundle, image_lock, private, public = release_fixture(tmp_path)
    images = json.loads(image_lock.read_text())
    images.update(LOCK)
    image_lock = bundle / "images.json"
    image_lock.write_text(json.dumps(images))
    contract = contract_builder().build_contract(
        bundle, "0.0.5.70", 570, "stable", "node_roles.json", image_lock,
        "sbom.cdx.json", datetime.now(timezone.utc), 30,
        {"core_api": 1, "worker_api": 1, "database_schema": 7,
         "database_strategy": "expand", "rollback_safe": True, "minimum_version": "0.0.0.5"},
        "a" * 40,
    )
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(sign_release_contract(contract, private)))
    return bundle, manifest, public


@pytest.mark.parametrize("damage", [None, "source", "manifest", "lock"])
def test_offline_preflight_requires_signed_consistent_release(tmp_path, monkeypatch, damage):
    bundle, manifest, public = signed_fixture(tmp_path)
    source = "a" * 40
    if damage == "source":
        source = "b" * 40
    if damage == "manifest":
        contract = json.loads(manifest.read_text())
        contract["images"]["comfyui"]["digest"] = IMAGE_ID
        manifest.write_text(json.dumps(contract))
    if damage == "lock":
        (bundle / "images.json").write_text("{}")
    monkeypatch.setattr("test_comfyui_smoke.run_variant",
                        lambda *args, **kwargs: pytest.fail("No physical call during preflight"))
    report_dir = tmp_path / "fresh-report"
    code = main(["--manifest", str(manifest), "--artifact-root", str(bundle),
                 "--public-key", str(public), "--release-sha", source,
                 "--report-dir", str(report_dir), "--preflight-only", "--variant", "amd"])
    report = json.loads((report_dir / "result.json").read_text())
    assert [item["status"] for item in report["variants"]] == ["NOT RUN", "NOT RUN"]
    if damage:
        assert code == 1 and report["release_preflight"] == "FAIL"
        assert not report.get("signature_verified")
    else:
        assert code == 0 and report["release_preflight"] == "PASS"
        assert report["signature_verified"]
        assert report["variants"][1]["oci_digest"] == DIGEST
        assert report["release_source_sha"] == source


def test_bad_preflight_blocks_physical_smoke(tmp_path, monkeypatch):
    bundle, manifest, public = signed_fixture(tmp_path)
    monkeypatch.setattr("test_comfyui_smoke.run_variant",
                        lambda *args, **kwargs: pytest.fail("Bad signature must not start Docker"))
    code = main(["--manifest", str(manifest), "--artifact-root", str(bundle),
                 "--public-key", str(public), "--release-sha", "b" * 40,
                 "--report-dir", str(tmp_path / "report"), "--disposable", "--variant", "nvidia"])
    assert code == 1
