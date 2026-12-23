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
        self.assertIn("isolated warm A→B and isolated cold B Docker stores", plan)

    def test_base_variant_has_independent_source_tree(self):
        script = SCRIPT.read_text()
        # Execute the actual archive and variant preparation with builds stubbed.
        archive = script[script.index('mkdir "$scratch/'):script.index("printf 'source=")]
        variants = script[script.index('for component in core web publisher; do build baseline'):script.index('for variant in identity web-code dependency shared-contract base; do\n    for component in')]
        with tempfile.TemporaryDirectory() as work:
            scratch = Path(work)
            source = scratch / "source"
            source.mkdir()
            for path, contents in {
                "Dockerfile": "FROM python:3.12-slim AS build\n",
                "modules/publisher/app/Dockerfile": "FROM python:3.12-slim\n",
                "docker/web-ui/Dockerfile": "FROM node:24-slim AS build\nFROM nginx:1.27-alpine\n",
                "web-v2/src/index.html": "<title>Panel</title>\n",
                "requirements.txt": "httpx==0.28.1\n",
                "core/logging_config.py": "# logging\n",
            }.items():
                file = source / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(contents)
            # The fixture is a tar stream rather than a new repository/commit.
            report = scratch / "report"
            report.mkdir()
            setup = r'''set -euo pipefail
scratch=$1
root=$scratch/source
report=$scratch/report
commit=sha
version=0.0.0
python_pin=python-test
node_pin=node-test
nginx_a=nginx-a
nginx_b=nginx-b
a=builder-a
b=builder-b
function git() { tar -C "$root" -cf - .; }
function build() { :; }
function new_builder() { :; }
function docker() { :; }
d=(docker)
'''
            subprocess.run(["bash", "-c", setup + archive + variants, "bash", work], check=True)
            original = (scratch / "baseline/docker/web-ui/Dockerfile").read_text()
            candidate = (scratch / "base/docker/web-ui/Dockerfile").read_text()
            self.assertIn("FROM nginx-a", original)
            self.assertIn("FROM nginx-b", candidate)
            self.assertNotIn("FROM nginx-b", original)
            self.assertFalse((scratch / "base/baseline").exists())
            self.assertIn("Dockerfile", (report / "base.inputs.diff").read_text())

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
                    for kind, transferred in (("seed", 20), ("warm", 11), ("cold", 30)):
                        (scratch / f"{stem}-{kind}.registry.log").write_text(
                            f'http.request.method=GET http.request.uri="/v2/{component}/manifests/'
                            f'{ "baseline" if kind == "seed" else scenario}" http.response.status=200\n'
                            f'http.request.method=GET http.request.uri=/v2/{component}/blobs/b '
                            f'http.response.status=200 http.response.written={transferred}\n'
                        )
                        (scratch / f"{stem}-{kind}.pull.ndjson").write_text(
                            '{"observed_ns":10,"status":"Downloading"}\n'
                            '{"observed_ns":19,"status":"Download complete"}\n'
                        )
                    (scratch / f"{stem}.build.log").write_text(" CACHED")
            command = [sys.executable, "-c", parser, work]
            subprocess.run(command, check=True)
            result = json.loads((scratch / "result.json").read_text())
            self.assertIn("fresh stores", result["pull_measurement_scope"])
            self.assertTrue(result["blob_metrics_complete"])
            self.assertEqual(result["oci_measurement_status"], "PASS")
            self.assertEqual(result["deployment_pull_recreate"], "NOT_RUN")
            self.assertEqual(len(result["rows"]), 15)
            self.assertTrue(all(row["matches_expected"] for row in result["rows"]))
            row = next(r for r in result["rows"] if r["scenario"] == "web-code" and r["component"] == "web")
            self.assertEqual(row["predicted_new_compressed_layer_bytes"], 29)
            self.assertEqual(row["observed_warm_b_blob_payload_bytes"], 11)
            self.assertEqual(row["observed_cold_b_blob_payload_bytes"], 30)
            # Containerd warm cache validation may be HEAD-only for the exact
            # requested manifest. HEAD blob probes must not count payload bytes.
            warm = scratch / "publisher-identity-warm.registry.log"
            original_warm = warm.read_text()
            head_manifest = ('http.request.method=HEAD http.request.uri="/v2/publisher/manifests/identity" '
                             'http.response.status=200\n')
            warm.write_text(head_manifest +
                'http.request.method=HEAD http.request.uri=/v2/publisher/blobs/b '
                'http.response.status=200 http.response.written=999\n')
            subprocess.run(command, check=True)
            row = next(r for r in json.loads((scratch / "result.json").read_text())["rows"]
                       if r["scenario"] == "identity" and r["component"] == "publisher")
            self.assertEqual(row["observed_warm_b_blob_payload_bytes"], 0)
            # HEAD manifest can establish the pull, but only blob GET 200/206
            # supplies observed payload. A failed manifest is not evidence.
            warm.write_text(head_manifest +
                'http.request.method=GET http.request.uri=/v2/publisher/blobs/b '
                'http.response.status=206 http.response.written=7\n')
            subprocess.run(command, check=True)
            row = next(r for r in json.loads((scratch / "result.json").read_text())["rows"]
                       if r["scenario"] == "identity" and r["component"] == "publisher")
            self.assertEqual(row["observed_warm_b_blob_payload_bytes"], 7)
            for invalid in (head_manifest.replace("status=200", "status=404"),
                            head_manifest.replace("/identity", "/different"),
                            head_manifest.replace("/publisher/", "/web/")):
                warm.write_text(invalid)
                self.assertEqual(subprocess.run(command, check=False).returncode, 2)
            warm.write_text(original_warm)
            # HEAD alone cannot establish bytes transferred for an independent cold store.
            cold = scratch / "publisher-identity-cold.registry.log"
            original_cold = cold.read_text()
            cold.write_text(head_manifest)
            self.assertEqual(subprocess.run(command, check=False).returncode, 2)
            cold.write_text(original_cold)
            # Traffic from another repository cannot turn an unobserved cold pull green.
            (scratch / "web-web-code-cold.registry.log").write_text(
                'http.request.method=GET http.request.uri=/v2/core/manifests/web-code http.response.status=200\n'
                'http.request.method=GET http.request.uri=/v2/core/blobs/b '
                'http.response.status=200 http.response.written=30\n'
            )
            self.assertEqual(subprocess.run(command, check=False).returncode, 2)
            # Likewise a failing pull is not evidence that a warm store needed zero bytes.
            warm = scratch / "web-web-code-warm.registry.log"
            warm_log = warm.read_text()
            warm.write_text(
                'http.request.method=GET http.request.uri="/v2/web/manifests/web-code" '
                'http.response.status=200\n'
                'http.request.method=GET http.request.uri=/v2/web/blobs/b http.response.status=500\n'
            )
            self.assertEqual(subprocess.run(command, check=False).returncode, 2)
            result = json.loads((scratch / "result.json").read_text())
            row = next(r for r in result["rows"] if r["scenario"] == "web-code" and r["component"] == "web")
            self.assertIsNone(row["observed_warm_b_blob_payload_bytes"])
            warm.write_text(warm_log)
            # A manifest lookup without successful blob bytes is not a cold-pull measurement.
            (scratch / "web-web-code-cold.registry.log").write_text(
                'http.request.method=GET http.request.uri=/v2/web/manifests/a\n'
            )
            self.assertEqual(subprocess.run(command, check=False).returncode, 2)
            result = json.loads((scratch / "result.json").read_text())
            self.assertEqual(result["oci_measurement_status"], "INCOMPLETE")
            self.assertFalse(result["blob_metrics_complete"])
            row = next(r for r in result["rows"] if r["scenario"] == "web-code" and r["component"] == "web")
            self.assertIsNone(row["observed_cold_b_blob_payload_bytes"])
            (scratch / "web-web-code.headers").write_text("Docker-Content-Digest: sha256:" + "a" * 64)
            self.assertEqual(subprocess.run(command, check=False).returncode, 1)

    def test_release_impact_respects_isolated_and_shared_build_inputs(self):
        command = [sys.executable, str(SCRIPT.with_name("component-release.py")), "impact", "--files"]
        def impact(path):
            return json.loads(subprocess.check_output([*command, path], text=True))
        web = impact("web-v2/src/index.html")
        self.assertEqual(web["components"], ["web-ui"])
        self.assertEqual(web["release_components"], ["web-ui"])
        for path in ("core/logging_config.py", "core/__init__.py"):
            shared = impact(path)
            self.assertEqual(shared["components"], ["core", "publisher"])
            self.assertEqual(shared["release_components"], ["publisher"])
            self.assertTrue(shared["full_suite"])


if __name__ == "__main__":
    unittest.main()
