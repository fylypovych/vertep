"""Non-Docker contract checks for the #612 benchmark."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/test-oci-incremental.sh"
EXPECTED = {
    "identity": {"core", "web"}, "web-code": {"web"}, "dependency": {"core"},
    "shared-contract": {"core", "publisher"}, "base": {"web"},
}


class OciProtocolTest(unittest.TestCase):
    def test_plan_needs_no_daemon(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
        plan = subprocess.check_output(["bash", str(SCRIPT), "--plan"], text=True)
        for scenario in EXPECTED:
            self.assertIn(f"{scenario}:", plan)
        self.assertIn("share daemon state", plan)

    def test_result_summary_separates_predicted_and_observed_and_fails_mismatch(self):
        parser = SCRIPT.read_text().split('python3 - "$report" <<\'PY\'\n', 1)[1]
        parser = parser.rsplit("\nPY\n", 1)[0]
        with tempfile.TemporaryDirectory() as work:
            scratch = Path(work)
            for scenario in ("baseline", *EXPECTED):
                for component in ("core", "web", "publisher"):
                    stem = f"{component}-{scenario}"
                    changed = component in EXPECTED.get(scenario, set())
                    digest = ("b" if changed else "a") * 64
                    layers = [{"digest": "old", "size": 17}]
                    if changed:
                        layers.append({"digest": "new", "size": 29})
                    (scratch / f"{stem}.headers").write_text(f"Docker-Content-Digest: sha256:{digest}\n")
                    (scratch / f"{stem}.manifest.json").write_text(json.dumps({"layers": layers}))
                    (scratch / f"{stem}.registry.log").write_text(
                        'http.request.method=GET http.request.uri=/v2/web/manifests/a\n'
                        'http.request.method=GET http.request.uri=/v2/web/blobs/b '
                        'http.response.status=200 http.response.written=11\n'
                    )
                    (scratch / f"{stem}.pull.ndjson").write_text(
                        '{"observed_ns":10,"status":"Downloading"}\n'
                        '{"observed_ns":19,"status":"Download complete"}\n'
                    )
                    (scratch / f"{stem}.build.log").write_text(" CACHED")
            command = [sys.executable, "-c", parser, work]
            subprocess.run(command, check=True)
            result = json.loads((scratch / "result.json").read_text())
            self.assertIn("shared-daemon", result["pull_measurement_scope"])
            self.assertEqual(len(result["rows"]), 15)
            self.assertTrue(all(row["matches_expected"] for row in result["rows"]))
            row = next(r for r in result["rows"] if r["scenario"] == "web-code" and r["component"] == "web")
            self.assertEqual(row["predicted_new_compressed_layer_bytes"], 29)
            self.assertEqual(row["observed_shared_daemon_candidate_blob_payload_bytes"], 11)
            (scratch / "web-web-code.headers").write_text("Docker-Content-Digest: sha256:" + "a" * 64)
            self.assertEqual(subprocess.run(command, check=False).returncode, 1)


if __name__ == "__main__":
    unittest.main()
