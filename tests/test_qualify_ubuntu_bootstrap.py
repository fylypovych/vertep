import json
import importlib.util
from pathlib import Path


def module():
    path = Path(__file__).parents[1] / "scripts" / "qualify_ubuntu_bootstrap.py"
    spec = importlib.util.spec_from_file_location("qualify_ubuntu_bootstrap", path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def test_containers_are_ready_only_when_every_serving_container_runs_healthy():
    target = module()
    healthy = [{"service": "core", "state": "running", "health": "healthy"},
               {"service": "proxy", "state": "running", "health": ""},
               {"service": "migrate", "state": "exited", "health": ""}]
    assert target.containers_ready(healthy)
    assert not target.containers_ready([*healthy, {"service": "backup-service",
                                                   "state": "restarting", "health": "unhealthy"}])
    assert not target.containers_ready([{"service": "migrate", "state": "exited", "health": ""}])


def test_credentials_are_compared_without_the_regenerated_setup_token(tmp_path, monkeypatch):
    target = module()
    monkeypatch.setattr(target, "INSTALL_ROOT", tmp_path)
    (tmp_path / ".env").write_text("POSTGRES_PASSWORD=a\nJWT_SECRET=b\nSETUP_TOKEN=c\nVERTEP_VERSION=1\n",
                                   encoding="utf-8")
    fingerprints = target.secret_fingerprints()
    assert set(fingerprints) == {"POSTGRES_PASSWORD", "JWT_SECRET"}
    assert "a" not in fingerprints.values()


# ── B3 rollback probe: release selection (temporary exception removed in 0.0.3.78) ──

import io
import json

import pytest


def _releases(monkeypatch, target, tags):
    payload = json.dumps([{"tag_name": tag, "draft": False, "prerelease": False} for tag in tags]).encode()

    class Answer(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    monkeypatch.delenv("VERTEP_ROLLBACK_PROBE_RELEASE", raising=False)
    monkeypatch.setattr(target.urllib.request, "urlopen", lambda *a, **k: Answer(payload))


def test_a_single_published_release_fails_the_probe_again(monkeypatch):
    target = module()
    _releases(monkeypatch, target, ["0.0.4.91"])
    with pytest.raises(RuntimeError, match="no other published release"):
        target.rollback_probe_release("0.0.4.91")


def test_another_published_release_is_probed(monkeypatch):
    target = module()
    _releases(monkeypatch, target, ["0.0.4.91", "0.0.4.89"])
    assert target.rollback_probe_release("0.0.4.91") == "0.0.4.89"


def test_component_releases_are_never_probed_as_a_runtime(monkeypatch):
    """Component releases (#510) share the list and are newer: CI 0.0.4.25 probed web-ui.0.0.4.20."""
    target = module()
    _releases(monkeypatch, target, ["web-ui.0.0.4.20", "0.0.4.91", "monitoring.0.0.4.15", "0.0.4.89"])
    assert target.rollback_probe_release("0.0.4.91") == "0.0.4.89"


def test_configured_probe_release_wins(monkeypatch):
    target = module()
    monkeypatch.setenv("VERTEP_ROLLBACK_PROBE_RELEASE", "0.0.4.89")
    assert target.rollback_probe_release("0.0.4.91") == "0.0.4.89"


def test_the_temporary_not_run_exception_is_gone():
    source = (Path(__file__).parents[1] / "scripts" / "qualify_ubuntu_bootstrap.py").read_text(encoding="utf-8")
    assert "NoRollbackProbeRelease" not in source and "not_run" not in source
    assert 'return 0 if report["result"] == "PASS" else 1' in source


def test_every_core_image_service_switches_to_the_checkout_build_and_nothing_else():
    target = module()
    core = "ghcr.io/fylypovych/vertep-core:0.0.4.80@sha256:" + "a" * 64
    env = (f"VERTEP_VERSION=0.0.4.80\nVERTEP_CORE_IMAGE={core}\nVERTEP_CERTIFICATE_MANAGER_IMAGE={core}\n"
           "VERTEP_PROXY_IMAGE=nginx:1.27-alpine\n# VERTEP_CORE_IMAGE comment\nPOSTGRES_PASSWORD=x\n")
    switched = target.checkout_env(env, core)
    assert switched == ("VERTEP_VERSION=0.0.4.80\nVERTEP_CORE_IMAGE=vertep-core:checkout\n"
                        "VERTEP_CERTIFICATE_MANAGER_IMAGE=vertep-core:checkout\n"
                        "VERTEP_PROXY_IMAGE=nginx:1.27-alpine\n# VERTEP_CORE_IMAGE comment\nPOSTGRES_PASSWORD=x\n")


def test_the_renewal_runs_on_the_checkout_core():
    source = (Path(__file__).parents[1] / "scripts" / "qualify_ubuntu_bootstrap.py").read_text(encoding="utf-8")
    assert source.index("use_checkout_core_image()\n        renew_certificate()") > source.index("def main")


def test_releases_before_the_bootstrap_rollback_fix_are_not_probed(monkeypatch):
    """CI 0.0.4.94 probed 0.0.4.85, whose bootstrap stops on jq before rolling back."""
    target = module()
    _releases(monkeypatch, target, ["0.0.4.91", "0.0.4.85", "0.0.4.80"])
    assert target.rollback_probe_release("0.0.4.91") is None
    _releases(monkeypatch, target, ["0.0.4.95", "0.0.4.91", "0.0.4.85"])
    assert target.rollback_probe_release("0.0.4.95") == "0.0.4.91"


def test_rollback_probe_triggers_post_activation_failure_without_corrupting_plan(tmp_path, monkeypatch):
    target = module()
    bootstrap_source = (Path(__file__).parents[1] / "bootstrap.sh").read_text(encoding="utf-8")
    failure_text = "existing node CA certificate/key pair is incomplete"
    assert bootstrap_source.index(failure_text) > bootstrap_source.index("activate_installed_release \"$bundle_root\" \"$version\"")

    install_root = tmp_path / "install"
    (install_root / "config").mkdir(parents=True)
    (install_root / "tls").mkdir(parents=True)
    (install_root / "releases" / "0.0.4.91").mkdir(parents=True)
    plan_bytes = b'{"schema":2,"system_components":["core"],"selected_modules":[]}'
    (install_root / "config" / "deployment-plan.json").write_bytes(plan_bytes)
    ca_key = install_root / "tls" / "node-ca.key"
    ca_key.write_bytes(b"PRIVATE-CA-KEY")
    ca_key.chmod(0o600)
    (install_root / "tls" / "node-ca.crt").write_text("CA-CERT", encoding="utf-8")
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()

    seen = []

    def fake_bootstrap(log_path, overrides=None, *, expect_failure=False, on_line=None):
        entry = {
            "expect_failure": expect_failure,
            "plan": (install_root / "config" / "deployment-plan.json").read_bytes(),
            "ca_key_exists": ca_key.exists(),
        }
        seen.append(entry)
        lines = ["==> Backing up the installed system before changing it\n",
                 f"VERTEP: {failure_text}\n",
                 "VERTEP: bootstrap failed; restoring the previous release\n"]
        for line in lines:
            if on_line:
                on_line(line)
            if "restoring the previous release" in line:
                # The rollback starts CORE, which needs the node CA key back.
                entry["ca_key_at_rollback"] = ca_key.exists()
        log_path.write_text("".join(lines), encoding="utf-8")
        return {"log": str(log_path), "returncode": 1 if expect_failure else 0}

    monkeypatch.setattr(target, "INSTALL_ROOT", install_root)
    monkeypatch.setattr(target, "adopt_release_layout", lambda: {"migrated": False, "release": "0.0.4.95"})
    monkeypatch.setattr(target, "active_release", lambda: "0.0.4.95")
    monkeypatch.setattr(target, "secret_fingerprints", lambda: {"JWT_SECRET": "abc"})
    monkeypatch.setattr(target, "certificate_sha256", lambda: "cert-sha")
    monkeypatch.setattr(target, "markers_present", lambda: {"postgres_rows": 1, "storage_file": True})
    monkeypatch.setattr(target, "rollback_probe_release", lambda _installed: "0.0.4.91")
    monkeypatch.setattr(target, "bootstrap", fake_bootstrap)
    monkeypatch.setattr(target, "handshake", lambda: {"health_status_line": "HTTP/1.1 200 OK", "presented_sha256": "cert-sha"})
    monkeypatch.setattr(target, "containers", lambda: [{"service": "core", "state": "running", "health": "healthy"}])
    monkeypatch.setattr(target, "containers_ready", lambda rows: bool(rows))

    report = target.bootstrap_failure_rollback(evidence_dir)
    assert len(seen) == 2
    assert seen[0]["expect_failure"] is True and seen[0]["plan"] == plan_bytes and seen[0]["ca_key_exists"] is False
    assert seen[0]["ca_key_at_rollback"] is True
    assert seen[1]["expect_failure"] is False and seen[1]["ca_key_exists"] is True
    assert (install_root / "config" / "deployment-plan.json").read_bytes() == plan_bytes
    assert ca_key.read_bytes() == b"PRIVATE-CA-KEY"
    assert (ca_key.stat().st_mode & 0o777) == 0o600
    assert report["preflight"]["failed_after_activation"] is True
    assert report["preflight"]["rollback_failed"] is False


def test_services_retired_by_the_checkout_keep_the_published_image():
    """#637: 0.0.6.19 still runs scheduler/dispatcher, whose code the new core image no longer has."""
    current = module().current_core_services()
    assert {"core", "certificate-manager"} <= current
    assert not {"scheduler", "dispatcher"} & current


def test_upgrade_expects_the_plan_the_installed_updater_writes(tmp_path):
    from core.deployment_plan import create_modular_plan, verify_plan

    target = module()
    inventory = json.loads((target.ROOT / "config/deployment-services.json").read_text(encoding="utf-8"))
    (tmp_path / "config").mkdir()
    (tmp_path / "config/deployment-services.json").write_text(json.dumps(inventory), encoding="utf-8")
    saved = create_modular_plan(inventory, "core", "0.0.6.39", [])

    assert target.plan_after_upgrade(saved, tmp_path, "0.0.6.43", "legacy updater") == saved
    current = (target.ROOT / "scripts/vertep").read_text(encoding="utf-8")
    upgraded = target.plan_after_upgrade(saved, tmp_path, "0.0.6.43", current)
    assert verify_plan(upgraded)
    assert upgraded["version"] == "0.0.6.43"
    assert {**upgraded, "version": 0, "sha256": 0} == {**saved, "version": 0, "sha256": 0}


def test_adopted_release_keeps_its_signed_catalog_copy(tmp_path, monkeypatch):
    target = module()
    monkeypatch.setattr(target, "INSTALL_ROOT", tmp_path)
    for name, text in (("VERSION", "0.0.6.44\n"), ("runtime/deployment-services.json", "{}"),
                       ("scripts/release-layout.py", (Path(target.__file__).parent / "release-layout.py").read_text(encoding="utf-8"))):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    assert target.adopt_release_layout() == {"migrated": True, "release": "0.0.6.44"}
    assert (tmp_path / "releases/0.0.6.44/runtime/deployment-services.json").read_text() == "{}"
