"""Regression coverage for host Worker code across update and rollback."""
import base64
import hashlib
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
UPDATER = REPO / "scripts" / "update-runtime-env.py"
GUARD = REPO / "scripts" / "host-launcher.py"
SYNC_HOST = (REPO / "scripts" / "vertep").read_text(encoding="utf-8").split(
    "sync_host_runtime(){\n", 1
)[1].split("\n}\nupdate_progress(){", 1)[0]


@unittest.skipUnless(shutil.which("bash") and sys.platform != "win32", "Linux host updater")
class HostWorkerRuntimeSync(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "host"
        self.root.mkdir()
        (self.root / "scripts").mkdir()
        (self.root / "worker").mkdir()
        (self.root / "worker/__init__.py").write_text("", encoding="utf-8")
        (self.root / "worker/application_container.py").write_text(
            "# Older flat helper has no host_endpoint\n", encoding="utf-8"
        )
        self.env = self.root / ".env"
        self.env.write_text("VERTEP_VERSION=0.0.5.95\n", encoding="utf-8")
        self.current = self.root / "current"
        self.key = None

    def release(self, version, *, complete=True):
        release = self.root / "releases" / version
        for directory in ("scripts", "core", "worker"):
            (release / directory).mkdir(parents=True)
        (release / "VERSION").write_text(version + "\n", encoding="utf-8")
        (release / "manifest.json").write_text(json.dumps({
            "version": version,
            "images": {"comfyui": {"reference": "fixture/unused", "digest": "sha256:" + "0" * 64}},
        }), encoding="utf-8")
        shutil.copyfile(UPDATER, release / "scripts/update-runtime-env.py")
        (release / "worker/__init__.py").write_text("", encoding="utf-8")
        (release / "worker/other.py").write_text("# not a host dependency\n", encoding="utf-8")
        if complete:
            (release / "worker/application_container.py").write_text(
                f"def host_endpoint(): return {version!r}\n", encoding="utf-8"
            )
        (release / "scripts/apply-deployment.py").write_text(
            "import sys\nfrom pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n"
            "from worker.application_container import host_endpoint\n"
            "print(host_endpoint())\n", encoding="utf-8"
        )
        return release

    def activate(self, release):
        self.current.unlink(missing_ok=True)
        self.current.symlink_to(release.relative_to(self.root), target_is_directory=True)

    def sign_host_fixture(self):
        # The host sync now authenticates runtime bytes even during rollback.
        # Keep the legacy unsigned fixture on the separate updater-only tests.
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
        release = self.current.resolve()
        if self.key is None:
            self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            trust = self.root / "installer/update-public.pem"
            trust.parent.mkdir()
            trust.write_bytes(self.key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
            shutil.copyfile(GUARD, self.root / "scripts/host-launcher.py")
            (self.root / "scripts/host-launcher.py").chmod(0o750)
        for name in ("vertep", "update-agent.py", "startup-recovery.py",
                     "release-layout.py", "remove-vertep.py"):
            (release / "scripts" / name).write_text("#!/usr/bin/env python3\n")
        # No new storage-layout work is being tested here.
        catalog = release / "config/deployment-services.json"
        catalog.parent.mkdir(exist_ok=True)
        catalog.write_text("{}\n")
        (release / ".release.json").write_text(json.dumps({"version": release.name}))
        files = {path.relative_to(release).as_posix(): {
            "size": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            for path in release.rglob("*") if path.is_file()
            and path.name not in ("manifest.json", ".release.json")}
        document = {"schema": 2, "product": "vertep", "version": release.name, "deployment": {}, "files": files}
        raw = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        document["signature"] = base64.b64encode(self.key.sign(raw, padding.PKCS1v15(), hashes.SHA256())).decode()
        (release / "manifest.json").write_text(json.dumps(document))

    def sync(self, *, check=True):
        self.sign_host_fixture()
        return subprocess.run(
            ["bash", "-euo", "pipefail", "-c",
             'ROOT=$1\nsync_host_runtime(){\n' + SYNC_HOST + '\n}\nsync_host_runtime "$2"',
             "host-sync", str(self.root), str(self.current)],
            check=check, capture_output=True, text=True,
        )

    def endpoint(self):
        return subprocess.check_output(
            [sys.executable, "-B", str(self.root / "scripts/apply-deployment.py")], text=True,
        ).strip()

    def test_existing_launcher_bootstrap_copies_worker_only_after_activation(self):
        release = self.release("0.0.5.96")
        preview_env = self.root / ".prefetch.env"
        shutil.copyfile(self.env, preview_env)
        subprocess.run(
            [sys.executable, release / "scripts/update-runtime-env.py",
             preview_env, release / "manifest.json", release.name], check=True,
        )
        stale = self.root / "worker/application_container.py"
        self.assertIn("Older flat", stale.read_text(encoding="utf-8"))
        self.activate(release)
        # Exact invocation by the installed (old) bash launcher, before it copies
        # the new deployment executor without updating the flat Worker helper.
        subprocess.run(
            [sys.executable, self.current / "scripts/update-runtime-env.py",
             self.env, self.current / "manifest.json", release.name], check=True,
        )
        shutil.copyfile(release / "scripts/apply-deployment.py", self.root / "scripts/apply-deployment.py")
        self.assertEqual(self.endpoint(), release.name)
        self.assertEqual(stat.S_IMODE(stale.stat().st_mode), 0o640)
        self.assertFalse((self.root / "worker/other.py").exists())

    def test_host_sync_updates_and_rolls_back_both_dependencies_together(self):
        previous = self.release("0.0.5.95")
        target = self.release("0.0.5.96")
        shutil.copyfile(UPDATER, self.root / "scripts/update-runtime-env.py")
        for release in (target, previous):
            self.activate(release)
            self.sync()
            self.assertEqual(self.endpoint(), release.name)
        partial = self.release("0.0.5.97", complete=False)
        self.activate(partial)
        result = self.sync(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("incomplete host Worker runtime", result.stderr)
        self.assertEqual(self.endpoint(), previous.name)

    def test_active_sync_refuses_a_worker_directory_symlink(self):
        release = self.release("0.0.5.96")
        self.activate(release)
        unchanged = self.root / "unchanged"
        (self.root / "worker").rename(unchanged)
        (self.root / "worker").symlink_to(unchanged, target_is_directory=True)
        result = subprocess.run(
            [sys.executable, self.current / "scripts/update-runtime-env.py",
             self.env, self.current / "manifest.json", release.name],
            capture_output=True, text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("host Worker directory must not be a symlink", result.stderr)
        self.assertIn("Older flat", (unchanged / "application_container.py").read_text(encoding="utf-8"))
        self.assertIn("VERTEP_VERSION=0.0.5.95", self.env.read_text(encoding="utf-8"))

    def test_sync_allows_a_legacy_bundle_without_host_worker_files(self):
        release = self.release("0.0.5.93", complete=False)
        (release / "worker/__init__.py").unlink()
        shutil.copyfile(UPDATER, self.root / "scripts/update-runtime-env.py")
        self.activate(release)
        self.sync()
        self.assertIn("Older flat", (self.root / "worker/application_container.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
