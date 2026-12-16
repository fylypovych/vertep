"""Socket-free CE4 Worker staging contracts with synthetic inputs only."""
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import httpx
from core.module.manifest import ModuleManifest
from worker import application_container as container
from worker import application_supervisor as supervisor

MODULE = "character_engine"
NETWORK = "vertep-mod-character_engine"
ALIAS = "vertep-mod-character-engine"
ENDPOINT = f"http://{ALIAS}:8080"
IMAGE = "example.invalid/character-engine@sha256:" + "1" * 64
CORE_URL = "http://core:8000"
TOKEN = "synthetic-token-for-offline-worker-test-only"


def manifest():
    return ModuleManifest.from_dict({
        "schema_version": "2.0", "name": MODULE, "module_id": MODULE,
        "kind": "application", "version": "0.0.0",
        "container": {"image": IMAGE, "port": 8080},
        "capabilities": [], "dependencies": [], "resource_requirements": {},
    })


class WorkerStagingTests(unittest.TestCase):
    def test_digest_image_default_entrypoint_has_isolated_arguments(self):
        argv = container.run_arguments(
            manifest(), core_url=CORE_URL, module_token=TOKEN, host_port=None,
        )
        self.assertEqual(argv[:2], ["docker", "run"])
        self.assertEqual(argv[-1], IMAGE)  # No argv overriding OCI CMD.
        self.assertFalse(any(value.startswith(("--entrypoint", "--publish")) or value in {"-p", "-P"}
                             for value in argv))
        for value in (
            "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--user=65532:65532", f"--network={NETWORK}", f"--network-alias={ALIAS}",
            f"--mount=type=volume,src={NETWORK}-data,dst=/data",
            f"--env=VERTEP_MODULE_ID={MODULE}", f"--env=VERTEP_MODULE_TOKEN={TOKEN}",
            f"--env=VERTEP_CORE_URL={CORE_URL}",
        ):
            self.assertIn(value, argv)

    def test_start_creates_own_bridge_when_needed_with_no_real_docker(self):
        # The default Docker bridge driver is not an egress-disabled network.
        absent, created = CompletedProcess([], 1), CompletedProcess([], 0)
        started = CompletedProcess([], 0, stdout="synthetic-container\n")
        with (patch.object(container, "_docker", side_effect=[absent, created]) as docker,
              patch.object(container.subprocess, "run", return_value=started) as run):
            name = container.start(manifest(), core_url=CORE_URL, module_token=TOKEN, host_port=None)
        self.assertEqual(name, "synthetic-container")
        self.assertEqual(docker.call_args_list[0].args, ("network", "inspect", NETWORK))
        self.assertEqual(docker.call_args_list[1].args,
                         ("network", "create", "--label", f"vertep.module={MODULE}", NETWORK))
        self.assertIn(f"--network={NETWORK}", run.call_args.args[0])

    def test_host_inventory_requires_started_version_and_boolean_ready(self):
        record = {"requested": {MODULE: "0.0.0"},
                  "updated_at": datetime.now(timezone.utc).isoformat(),
                  "modules": {MODULE: {"version": "0.0.0", "endpoint": ENDPOINT}}}
        options = {
            "client": Mock(), "core_url": CORE_URL, "node_name": "synthetic-node",
            "desired": {MODULE: manifest()}, "packages": {MODULE: {}},
        }
        with (TemporaryDirectory() as directory,
              patch.object(supervisor, "_host_dir", return_value=Path(directory)),
              patch.object(supervisor, "_host_state", return_value=record),
              patch.object(supervisor.httpx, "get") as get):
            for status, body, ready in (
                (200, {"ready": True}, True), (200, {"ready": 1}, False),
                (200, {"ready": False}, False), (503, {"ready": True}, False),
            ):
                with self.subTest(status=status, body=body):
                    get.return_value = httpx.Response(status, json=body)
                    [item] = supervisor._reconcile_on_host(**options)
                    self.assertIs(item["ready"], ready)
                    self.assertEqual(item["endpoint"], ENDPOINT)
                    get.assert_called_with(f"{ENDPOINT}/health", timeout=3, trust_env=False)

            get.reset_mock()
            record["modules"][MODULE]["version"] = "0.0.1"
            [item] = supervisor._reconcile_on_host(**options)
            self.assertFalse(item["ready"])
            get.assert_not_called()
        options["client"].post.assert_not_called()

    def test_host_executor_invokes_image_without_host_port_or_command(self):
        script = Path(__file__).resolve().parents[1] / "scripts/apply-deployment.py"
        spec = importlib.util.spec_from_file_location("ce4_apply_deployment_test", script)
        executor = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(executor)
        package = {"synthetic": True}
        req_data = {"node_name": "synthetic-node", "modules": [
            {"module_id": MODULE, "package": package, "token": TOKEN},
        ]}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            request = root / executor.MODULE_REQUEST
            request.parent.mkdir(parents=True)
            request.write_text(json.dumps(req_data), encoding="utf-8")
            runner = Mock(return_value=CompletedProcess([], 0, stdout=""))
            verified = manifest()
            with (patch("core.module.packages.verify_package", return_value=verified) as verify,
                  patch("core.module.trust.TrustStore.from_root"),
                  patch.object(container, "stop"),
                  patch.object(container, "start") as start,
                  patch.object(executor, "_attach_module_network") as attach):
                result = executor.apply_modules(root, runner)
            verify.assert_called_once()
            self.assertEqual(verify.call_args.args[0], package)
            start.assert_called_once_with(verified, core_url=executor.MODULE_CORE_URL,
                                          module_token=TOKEN, host_port=None)
            attach.assert_called_once_with(root, MODULE, runner, database=False)
            self.assertEqual(result["modules"][MODULE]["endpoint"], ENDPOINT)
            self.assertFalse(request.exists())
