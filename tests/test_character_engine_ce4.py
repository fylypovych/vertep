"""Offline Character Engine CE4 contracts, using only synthetic lab profiles."""

import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import zipfile

from modules.character_engine.domain import apply_event
from modules.character_engine.package import load_seed


def personality():
    return {
        "traits": {
            "trust": {
                "value": "98.0000",
                "min": "95.0000",
                "max": "100.0000",
                "protected": True,
            }
        }
    }


def seed_zip(profile=None):
    raw = json.dumps(personality() if profile is None else profile).encode("utf-8")
    manifest = {
        "format": "vertep.ce4.lab-seed.v1",
        "source": "synthetic",
        "files": {"personality.json": hashlib.sha256(raw).hexdigest()},
    }
    package = io.BytesIO()
    with zipfile.ZipFile(package, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("personality.json", raw)
    return package.getvalue()


class SeedTests(unittest.TestCase):
    def test_synthetic_seed_preserves_protected_policy_and_decimal_strings(self):
        self.assertEqual(load_seed(seed_zip()), personality())


class ReducerTests(unittest.TestCase):
    def move(self, state, delta, spent):
        return apply_event(state, {"trait": "trust", "delta": delta}, spent=spent)

    def test_protected_trait_moves_inside_its_bounds_without_changing_policy(self):
        original = personality()
        snapshot = copy.deepcopy(original)
        spent = {}
        updated, _, _ = self.move(original, "-2", spent)
        self.assertEqual(original, snapshot)
        self.assertEqual(spent, {})
        self.assertEqual(updated["traits"]["trust"], {
            "value": "96.0000", "min": "95.0000", "max": "100.0000", "protected": True,
        })

    def test_per_event_cap_and_absolute_budget_are_separate(self):
        state, _, spent = self.move(personality(), "-8", {})
        self.assertEqual(state["traits"]["trust"]["value"], "96.0000")
        state, _, spent = self.move(state, "2", spent)
        self.assertEqual(state["traits"]["trust"]["value"], "97.0000")
        state, _, _ = self.move(state, "-2", spent)
        self.assertEqual(state["traits"]["trust"]["value"], "97.0000")

    def test_bound_only_charges_actual_change(self):
        original = personality()
        original["traits"]["trust"]["value"] = "95.5000"
        state, _, spent = self.move(original, "-2", {})
        self.assertEqual(state["traits"]["trust"]["value"], "95.0000")
        state, _, spent = self.move(state, "2", spent)
        self.assertEqual(state["traits"]["trust"]["value"], "97.0000")
        state, _, _ = self.move(state, "1", spent)
        self.assertEqual(state["traits"]["trust"]["value"], "97.5000")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@unittest.skipUnless(os.environ.get("VERTEP_CE4_LOOPBACK_TESTS") == "1",
                     "opt in to disposable loopback HTTP: VERTEP_CE4_LOOPBACK_TESTS=1")
class LoopbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix="vertep-ce4-")
        cls.addClassCleanup(directory.cleanup)
        cls.token = "synthetic-ce4-demo-token-not-production"
        cls.client = build_opener(ProxyHandler({}), NoRedirect())
        # Do not inherit a developer's real API tokens or proxy configuration.
        env = {name: os.environ[name] for name in ("PATH", "SYSTEMROOT", "WINDIR")
               if name in os.environ}
        env["VERTEP_CE4_TOKEN"] = cls.token
        log = (Path(directory.name) / "server.log").open("w+b")
        cls.addClassCleanup(log.close)
        proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "modules.character_engine.app", "--db",
             str(Path(directory.name) / "engine.sqlite"), "--port", "0"],
            cwd=Path(__file__).resolve().parents[1], env=env,
            stdout=log, stderr=subprocess.STDOUT,
        )
        cls.addClassCleanup(cls.stop_process, proc)
        deadline = time.monotonic() + 5.0
        while proc.poll() is None and time.monotonic() < deadline:
            lines = (Path(directory.name) / "server.log").read_text().splitlines()
            if lines and lines[0].startswith("http://127.0.0.1:"):
                port = lines[0].removeprefix("http://127.0.0.1:")
                if port.isdecimal() and 0 < int(port) <= 65535:
                    cls.origin = f"http://127.0.0.1:{port}"
                    return
            time.sleep(.025)
        log.seek(0)
        raise RuntimeError(f"CE4 did not start on loopback: {log.read().decode(errors='replace')}")

    @staticmethod
    def stop_process(proc):
        if proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)

    def call(self, method, path, body=None, content_type=None):
        headers = {"Authorization": f"Bearer {self.token}"}
        if content_type:
            headers["Content-Type"] = content_type
        request = Request(self.origin + path, data=body, headers=headers, method=method)
        try:
            response = self.client.open(request, timeout=2)
        except HTTPError as err:
            response = err
        with response:
            return response.status, json.load(response)

    def new_instance(self, reference):
        status, created = self.call(
            "POST", "/api/instances?character_ref=" + reference,
            seed_zip(), "application/zip",
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["character_ref"], reference)
        self.assertEqual(created["revision"], 0)
        self.assertEqual(created["state"], personality())
        self.assertEqual(created["events"], [])
        return created

    def event(self, instance, event_id, revision, delta):
        return self.call(
            "POST", "/api/instances/" + instance["id"] + "/events",
            json.dumps({
                "event_id": event_id, "expected_revision": revision,
                "trait": "trust", "delta": delta,
            }).encode("utf-8"), "application/json",
        )

    def test_api_receipt_revision_conflict_and_independent_instances(self):
        left = self.new_instance("synthetic-left")
        right = self.new_instance("synthetic-right")

        applied_status, applied = self.event(left, "synthetic-event", 0, "-2")
        self.assertEqual(applied_status, 200)
        self.assertEqual(applied["revision"], 1)
        self.assertEqual(applied["state"]["traits"]["trust"]["value"], "96.0000")
        self.assertEqual([entry["event_id"] for entry in applied["events"]], ["synthetic-event"])

        self.assertEqual(self.event(left, "synthetic-event", 0, "-2"), (200, applied))
        self.assertEqual(self.event(left, "synthetic-event", 0, "2"),
                         (409, {"error": "event_id_conflict"}))
        self.assertEqual(self.event(left, "stale-event", 0, "1"),
                         (409, {"error": "revision_conflict"}))
        self.assertEqual(self.call("GET", "/api/instances/" + left["id"]), (200, applied))
        self.assertEqual(self.call("GET", "/api/instances/" + right["id"]), (200, right))

        status, updated_right = self.event(right, "synthetic-event", 0, "2")
        self.assertEqual(status, 200)
        self.assertEqual(updated_right["revision"], 1)
        self.assertEqual(updated_right["state"]["traits"]["trust"]["value"], "100.0000")
        self.assertEqual(self.call("GET", "/api/instances/" + left["id"]), (200, applied))


if __name__ == "__main__":
    unittest.main()
