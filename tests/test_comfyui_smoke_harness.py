"""Contract checks for the #615 CLI; no Docker, GPU, external calls or changes."""
from pathlib import Path
import json
import subprocess
import tempfile
import unittest

from test_comfyui_smoke import IMAGES, run_variant


DIGEST = "sha256:" + "a" * 64
IMAGE_ID = "sha256:" + "b" * 64
CID = "c" * 64
LOCK = {name: {"reference": f"ghcr.io/fylypovych/vertep-{name}:0.0.5.62",
               "digest": DIGEST, "platforms": ["linux/amd64"]}
        for name in IMAGES.values()}


class FakeDocker:
    def __init__(self, variant="nvidia", *, port="127.0.0.1:41253",
                 logs="", fail_at=None, repo_digest=DIGEST):
        self.commands = []
        self.variant = variant
        self.port = port
        self.logs = logs
        self.fail_at = fail_at
        self.repo_digest = repo_digest

    def execute(self, cmd, **kwargs):
        self.commands.append(cmd)
        action = cmd[3]
        name = IMAGES[self.variant]
        replies = {"image": json.dumps([{"Id": IMAGE_ID,
                   "RepoDigests": [f"ghcr.io/fylypovych/vertep-{name}@{self.repo_digest}"]}]),
                   "create": CID, "port": self.port, "container": "true", "logs": self.logs}
        if action == self.fail_at:
            return subprocess.CompletedProcess(cmd, 1, "", action + " failed")
        return subprocess.CompletedProcess(cmd, 0, replies.get(action, ""), "")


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
