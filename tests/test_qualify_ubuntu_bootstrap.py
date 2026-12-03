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
