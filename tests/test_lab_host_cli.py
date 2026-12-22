"""Host CLI is tested against isolated filesystem/Compose fixtures; no real LAB is touched."""
import base64
import hashlib
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy/lab/vertep-lab.py"
loader = importlib.machinery.SourceFileLoader("lab_host_cli", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
cli = importlib.util.module_from_spec(spec)
loader.exec_module(cli)


@pytest.fixture
def lab(tmp_path, monkeypatch):
    root = tmp_path / "lab"
    root.mkdir()
    (root / "lab.env").write_text("LAB_VERSION=0.0.4.44\nLAB_OWNER_TOKEN=synthetic-secret\nLAB_WEB_PORT=9444\n")
    (root / "docker-compose.yml").write_text("name: vertep-lab-web\nservices: {}\n")
    (root / ".vertep-lab-installation").write_text("Vertep LAB\n")
    state = tmp_path / "state"
    (state / "workspace/.lab").mkdir(parents=True)
    (state / "task.txt").write_text("old state")
    obj = cli.Lab(root)
    calls = []
    def docker_output(args):
        if args[1] == "ps":
            return "existing-container"
        if args[1] == "inspect":
            return str(obj.runtime)
        return ""
    monkeypatch.setattr(cli, "output", docker_output)
    monkeypatch.setattr(obj, "volumes", lambda: {"lab-web-state": state})
    def command(files, *args, **kwargs):
        calls.append((tuple(args), tuple(files)))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(obj, "compose", command)
    return obj, state, calls


def signed_package(monkeypatch, tmp_path, *, manifest_version="0.0.4.45"):
    from core import components
    private = Ed25519PrivateKey.generate()
    monkeypatch.setattr(cli, "TRUST_KEY", private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    images = {f"lab-{x}": f"ghcr.io/fylypovych/vertep-lab-{x}@sha256:" + digit*64
              for x, digit in (("control", "a"), ("web", "b"), ("eval", "c"))}
    package = components.build_package("lab", image=images["lab-control"],
                                       extra_images={k:v for k,v in images.items() if k != "lab-control"})
    package["manifest"]["version"] = manifest_version
    key = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    package = components.sign_package(package, key, "vertep-modules-1")
    path = tmp_path / "package.json"
    sidecar = tmp_path / "package.json.sha256"
    path.write_text(json.dumps(package))
    sidecar.write_text(hashlib.sha256(path.read_bytes()).hexdigest() + "  package.json\n")
    return "lab." + manifest_version, path, sidecar


def test_status_is_read_only_even_when_disk_is_low(lab, capsys, monkeypatch):
    obj, _, calls = lab
    monkeypatch.setattr(cli.shutil, "disk_usage", lambda _: SimpleNamespace(free=3*1024**3))
    before = obj.env.read_bytes()
    obj.status()
    message = capsys.readouterr().out
    assert "0.0.4.44" in message and "3072 MiB" in message
    assert "synthetic-secret" not in message and obj.env.read_bytes() == before
    assert [a for a,_ in calls] == [("ps", "--all")]


def test_scope_conflict_refused(lab, monkeypatch):
    obj, _, calls = lab
    def output(args):
        if args[1] == "ps":
            return "container-id"
        return "/opt/foreign/docker-compose.yml"
    monkeypatch.setattr(cli, "output", output)
    with pytest.raises(cli.LabError, match="different or mixed"):
        obj.remove(True, False, True)
    assert not calls and obj.env.exists()


def test_keep_data_removes_only_lab_runtime(lab):
    obj, state, calls = lab
    obj.remove(True, False, True)
    assert calls == [(("--profile", "*", "down", "--rmi", "all", "--remove-orphans"), (obj.runtime,))]
    assert obj.env.exists() and (state / "task.txt").exists()


def test_purge_requires_explicit_acknowledgement_and_removes_only_marked_root(lab, monkeypatch):
    obj, _, calls = lab
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(cli.LabError, match="Cancelled"):
        obj.remove(False, True, False)
    assert not calls and obj.env.exists()
    obj.remove(False, True, True)
    assert "--volumes" in calls[0][0]
    assert not obj.root.exists()


def test_purge_refuses_unmarked_custom_root(lab):
    obj, _, calls = lab
    (obj.root / ".vertep-lab-installation").unlink()
    with pytest.raises(cli.LabError, match="unmarked"):
        obj.remove(False, True, True)
    assert not calls and obj.root.exists()


def test_busy_lab_refuses_remove(lab):
    obj, state, calls = lab
    (state / "workspace/.lab/queue.json").write_text('[{"state":"RUNNING"}]')
    with pytest.raises(cli.LabError, match="running"):
        obj.remove(True, False, True)
    assert not calls and obj.env.exists()


def test_signed_package_carries_host_cli_and_rejects_tampering(tmp_path, monkeypatch):
    tag, path, digest = signed_package(monkeypatch, tmp_path)
    compose, values, script = cli.verify_package(path, digest, tag)
    assert compose == (ROOT / "deploy/lab/docker-compose.web.yml").read_bytes()
    assert values["LAB_VERSION"] == "0.0.4.45" and script == SCRIPT.read_bytes()
    bad = json.loads(path.read_text())
    bad["files"]["vertep-lab"] = base64.b64encode(b"VERTEP LAB HOST CLI malicious").decode()
    path.write_text(json.dumps(bad))
    digest.write_text(hashlib.sha256(path.read_bytes()).hexdigest())
    from cryptography.exceptions import InvalidSignature
    with pytest.raises(InvalidSignature):
        cli.verify_package(path, digest, tag)


def test_update_preserves_configuration_and_state_backup(lab, tmp_path, monkeypatch):
    obj, state, calls = lab
    tag, path, digest = signed_package(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "download", lambda _: (tag, path, digest))
    obj.update()
    assert "LAB_OWNER_TOKEN=synthetic-secret" in obj.env.read_text()
    assert "LAB_WEB_PORT=9444" in obj.env.read_text()
    assert "LAB_VERSION=0.0.4.45" in obj.env.read_text()
    assert (state / "task.txt").read_text() == "old state"
    assert calls[0][0] == ("config", "-q") and calls[1][0] == ("pull", "-q")
    assert calls[-1][0] == ("up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "180")
    assert (obj.root / "package/package.json").exists()
    assert not (obj.root / ".update-pending").exists()
    assert len(list((obj.root / "backups").glob("*/lab-web-state.tar.gz"))) == 1


def test_pull_failure_never_stops_or_changes_installation(lab, tmp_path, monkeypatch):
    obj, state, calls = lab
    tag, path, digest = signed_package(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "download", lambda _: (tag, path, digest))
    def fail(files, *args, **kwargs):
        calls.append((args, files))
        if args[0] == "pull":
            raise subprocess.CalledProcessError(1, ["docker", "pull"])
    monkeypatch.setattr(obj, "compose", fail)
    before = obj.env.read_bytes()
    with pytest.raises(subprocess.CalledProcessError):
        obj.update()
    assert [a[0] for a,_ in calls] == ["config","pull"]
    assert obj.env.read_bytes() == before and (state / "task.txt").exists()


def test_failed_new_runtime_restores_old_config_and_volume(lab, tmp_path, monkeypatch):
    obj, state, calls = lab
    tag, path, digest = signed_package(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "download", lambda _: (tag, path, digest))
    old_env, old_compose = obj.env.read_bytes(), obj.runtime.read_bytes()
    def fail_new(files, *args, **kwargs):
        calls.append((args, files))
        if args[0] == "up" and "LAB_VERSION=0.0.4.45" in obj.env.read_text():
            (state / "task.txt").write_text("changed by new runtime")
            (state / "new.txt").write_text("new state")
            raise subprocess.CalledProcessError(1, ["docker", "up"])
    monkeypatch.setattr(obj, "compose", fail_new)
    with pytest.raises(subprocess.CalledProcessError):
        obj.update()
    assert obj.env.read_bytes() == old_env and obj.runtime.read_bytes() == old_compose
    assert (state / "task.txt").read_text() == "old state"
    assert not (state / "new.txt").exists()
    assert calls[-1][0][0] == "up"
    assert not (obj.root / ".update-pending").exists()


def test_bootstrap_cli_only_is_before_clean_install_resource_check():
    text = (ROOT / "bootstrap-lab.sh").read_text()
    recovery = text.index('if [[ $CLI_ONLY == 1 || ( -f $LAB_ROOT/lab.env')
    assert recovery < text.index("disk_mb=$(df")
    assert text.index('install_from_release cli', recovery) < text.index("disk_mb=$(df")


def test_low_disk_existing_install_can_recover_cli_without_apt_or_docker(tmp_path, monkeypatch):
    tag, package, checksum = signed_package(monkeypatch, tmp_path)
    root, binaries, destination = tmp_path / "installed", tmp_path / "bin", tmp_path / "usr-bin"
    root.mkdir()
    binaries.mkdir()
    (root / "lab.env").write_text("LAB_VERSION=0.0.4.44\nLAB_OWNER_TOKEN=secret-fixture\n")
    (root / "docker-compose.yml").write_text("name: vertep-lab-web\n")
    before = {p.name:p.read_bytes() for p in root.iterdir()}
    trust = tmp_path / "publishers.json"
    trust.write_text(json.dumps({"vertep":{"keys":{"vertep-modules-1":cli.TRUST_KEY.decode()},
                                         "repositories":["github.com/fylypovych/vertep"]}}))
    curl = binaries / "curl"
    curl.write_text(f"""#!/bin/bash
set -e
out=""
for arg in "$@"; do
  [[ ${{prev:-}} == -o ]] && out="$arg"
  prev=$arg
done
case "$*" in
  *package.json.sha256*) cp {checksum} "$out";;
  *package.json*) cp {package} "$out";;
  *) exit 99;;
esac
""")
    curl.chmod(0o755)
    for name in ("apt-get", "docker", "df"):
        bin_path = binaries / name
        bin_path.write_text("#!/bin/sh\nexit 99\n")
        bin_path.chmod(0o755)
    import os
    source = (ROOT / "bootstrap-lab.sh").read_text()
    # Real verified CLI-only path on a disposable directory; bypass only the
    # actual host-Ubuntu/root gate (the test process is not the appliance).
    a = source.index("[[ ${EUID")
    b = source.index("if [[ $CONNECT_ONLY", a)
    result = subprocess.run(["bash", "-s", "--", "--install-cli"],
                            input=source[:a]+source[b:], capture_output=True, text=True, timeout=30,
                            env={**os.environ,
                                 "PATH": f"{binaries}:{Path(sys.executable).parent}:/usr/bin:/bin",
                                 "VERTEP_LAB_ROOT":str(root), "VERTEP_LAB_BIN_DIR":str(destination),
                                 "VERTEP_LAB_TAG":tag, "VERTEP_LAB_TRUST_FILE":str(trust)})
    assert result.returncode == 0, result.stderr
    assert (destination / "vertep-lab").read_bytes() == SCRIPT.read_bytes()
    assert (destination / "vertep-lab").stat().st_mode & 0o111
    assert {p.name:p.read_bytes() for p in root.iterdir()} == before
