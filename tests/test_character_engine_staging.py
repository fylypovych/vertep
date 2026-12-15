"""Offline Character Engine staging contracts (no listener or shared DB)."""

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import sys
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch

from core.module.manifest import ModuleManifest
from modules.character_engine.module_app import dispatch, main
from modules.character_engine.seed_fixture import build_fixture
from modules.character_engine.packaging import check as release_gate

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "modules" / "character_engine"
TOKEN = b"synthetic-unit-test-module-token"
UI = b"<!doctype html><title>Synthetic Character Engine</title>"


def request(method, path, *, authenticated=False, actor=False):
    headers = Message()
    if authenticated:
        headers["x-vertep-module-token"] = TOKEN.decode("ascii")
    if actor:
        headers["x-vertep-user"] = "synthetic-reviewer"
        headers["x-vertep-role"] = "moderator"
    return dispatch(method, path, headers, token=TOKEN, ui=UI)


class ManifestTests(unittest.TestCase):
    def test_actual_blocked_source_cannot_be_parsed_as_installable(self):
        manifest = json.loads(release_gate.SOURCE.read_text(encoding="utf-8"))["manifest"]
        with self.assertRaisesRegex(ValueError, "container.image is required"):
            ModuleManifest.from_dict({**manifest, "version": "0.0.0"})

    def test_package_command_refuses_before_reading_any_source_inputs(self):
        with (patch.object(release_gate, "check_source") as check_source,
              contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc):
            release_gate.main(["package"])
        self.assertEqual(exc.exception.code, 2)
        check_source.assert_not_called()


class SeedBuildInputTests(unittest.TestCase):
    def test_synthetic_fixture_content_is_byte_reproducible(self):
        first, second = build_fixture(), build_fixture()
        self.assertEqual(first, second)
        self.assertEqual(len(first), 476)
        self.assertEqual(hashlib.sha256(first).hexdigest(),
                         "875d139340b8d1a6e0498121ac2fb54f200b25e947d00214b27289140622197c")


class AdapterTests(unittest.TestCase):
    def test_exact_health_and_fixed_status(self):
        code, _, body = request("GET", "/health")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), {"ready": True})
        code, _, body = request("GET", "/status", authenticated=True, actor=True)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), {
            "mode": "synthetic_staging", "status": "available",
        })

    def test_status_requires_gateway_token_and_actor(self):
        for kwargs in ({}, {"authenticated": True}, {"actor": True}):
            with self.subTest(kwargs=kwargs):
                code, _, body = request("GET", "/status", **kwargs)
                self.assertIn(code, (401, 403))
                self.assertNotEqual(json.loads(body).get("status"), "available")

    def test_startup_fails_before_network_bind_when_inputs_unavailable(self):
        digest = hashlib.sha256((MODULE / "extension/index.html").read_bytes()).hexdigest()
        valid_env = {"VERTEP_MODULE_ID": "character_engine",
                     "VERTEP_MODULE_TOKEN": TOKEN.decode("ascii")}
        cases = [
            ("0.0.0.0", digest, valid_env),
            ("10.0.0.1", digest, {"VERTEP_MODULE_ID": "character_engine"}),
            ("10.0.0.1", "0" * 64, valid_env),
        ]
        for address, expected_digest, env in cases:
            with self.subTest(address=address, expected_digest=expected_digest, env_keys=sorted(env)):
                argv = ["char-engine", "--bind", address, "--port", "8080",
                        "--ui-sha256", expected_digest]
                with (patch.object(sys, "argv", argv), patch.dict(os.environ, env, clear=True),
                      patch("modules.character_engine.module_app.Server") as server,
                      contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc):
                    main()
                self.assertEqual(exc.exception.code, 2)
                server.assert_not_called()

    def test_only_extension_asset_is_served_and_writes_are_unavailable(self):
        code, media_type, data = request("GET", "/ui/index.html", authenticated=True)
        self.assertEqual((code, data), (200, UI))
        self.assertTrue(media_type.startswith("text/html"))
        self.assertIn(request("GET", "/ui/index.html")[0], (401, 403))
        for path in ("/", "/api/health", "/api/instances", "/ui/app.js"):
            with self.subTest(path=path):
                self.assertEqual(request("GET", path, authenticated=True, actor=True)[0], 404)
        for method in ("POST", "PUT", "DELETE"):
            with self.subTest(method=method):
                self.assertEqual(request(method, "/status", authenticated=True, actor=True)[0], 405)


@unittest.skipUnless(os.environ.get("VERTEP_CE4_POSTGRES_SMOKE") == "1",
                     "opt in to standalone PostgreSQL over a private Unix socket")
class MigrationTests(unittest.TestCase):
    def test_isolated_migration_and_two_synthetic_scopes(self):
        names = ("initdb", "pg_ctl", "psql")
        tools = {name: shutil.which(name) for name in names}
        if not all(tools.values()):
            self.skipTest("local PostgreSQL binaries unavailable")
        if not hasattr(os, "geteuid") or os.geteuid() == 0:
            self.skipTest("private PostgreSQL startup requires a non-root Unix account")

        env = {key: value for key, value in os.environ.items()
               if key in {"PATH", "HOME", "LANG", "LC_ALL", "LD_LIBRARY_PATH"}}
        with tempfile.TemporaryDirectory(prefix="ce4pg-") as directory:
            tmp = Path(directory)
            cluster, socket_dir = tmp / "cluster", tmp / "socket"
            socket_dir.mkdir(mode=0o700)

            def run(tool, *args, sql=None):
                return subprocess.run(
                    [tools[tool], *map(str, args)], input=sql, text=True, env=env,
                    check=True, capture_output=True, timeout=30,
                ).stdout

            run("initdb", "-D", cluster, "--no-locale", "--encoding=UTF8",
                "--auth=trust", "--username=ce4local")
            try:
                # The cluster is reachable only from its private filesystem socket.
                run("pg_ctl", "-D", cluster, "-l", tmp / "postgres.log", "-w",
                    "-o", f"-c listen_addresses= -k {socket_dir}", "start")
                migration = (MODULE / "migrations" / "m001_initial.sql").read_text(encoding="utf-8")
                sql = "BEGIN; CREATE SCHEMA ce4_test; SET LOCAL search_path = ce4_test;\n"
                sql += migration
                sql += """
                    INSERT INTO ce_instance (scope_id, instance_id, character_ref) VALUES
                    ('00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000003', 'synthetic-a'),
                    ('00000000-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000003', 'synthetic-b');
                    INSERT INTO ce_revision (scope_id, instance_id, revision, state, origin, source_digest, policy_version)
                    SELECT scope_id, instance_id, 0, '{"traits":{}}', 'synthetic_seed', repeat('0',64), 'test-v1'
                    FROM ce_instance;
                    COMMIT;
                    SELECT count(*) FROM ce4_test.ce_instance i
                    JOIN ce4_test.ce_revision r
                    ON (i.scope_id,i.instance_id,i.current_revision) = (r.scope_id,r.instance_id,r.revision);
                """
                self.assertEqual(run("psql", "-XqAt", "-h", socket_dir, "-U", "ce4local",
                                     "-d", "postgres", "-v", "ON_ERROR_STOP=1", sql=sql).strip(), "2")
            finally:
                if (cluster / "postmaster.pid").exists():
                    run("pg_ctl", "-D", cluster, "-m", "fast", "-w", "stop")
