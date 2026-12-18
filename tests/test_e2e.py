"""End-to-end integration tests for Vertep deployment roles and workflows."""

import core.first_run as _owner_core_first_run

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def test_all_modules_have_valid_plans():
    from core import deployment_plan as core_plan
    from core.deployment_plan import deployment_services
    planner = importlib.util.spec_from_file_location(
        "deployment_plan", Path("scripts/deployment-plan.py"))
    module = importlib.util.module_from_spec(planner)
    planner.loader.exec_module(module)
    inventory = deployment_services(Path("config/deployment-services.json"))
    modules = {"text", "image", "audio", "publisher", "backup", "monitoring"}
    assert modules.issubset(set(inventory["modules"]))
    for kind in ("core", "worker"):
        for name in sorted(modules):
            plan = module.create_modular_plan(inventory, kind, "0.0.0.5", [name])
            assert core_plan.verify_plan(plan)
            assert plan["version"] == "0.0.0.5" and plan["selected_modules"] == [name]
            assert "role" not in plan


def test_installer_supports_all_components_and_modules():
    """Every system component and module of the installer manifest resolves to its declared services."""
    manifest = json.loads(Path("installer/manifest.json").read_text(encoding="utf-8"))
    assert set(manifest["system_components"]) == {"core", "worker"}
    assert set(manifest["modules"]) == {"text", "image", "audio", "publisher", "backup", "monitoring"}
    base = [sys.executable, "installer/role-plan.py", "installer/manifest.json"]
    for component in ("core", "worker"):
        out = subprocess.run(base + [component, "services"], capture_output=True, text=True, check=True)
        assert set(manifest["system_components"][component]["services"]) <= set(out.stdout.split()), component
    for name, spec in manifest["modules"].items():
        out = subprocess.run(base + ["worker", "services", "--modules", name],
                             capture_output=True, text=True, check=True)
        assert set(spec["services"]) <= set(out.stdout.split()), name


def test_health_checks_for_all_components():
    import sys
    sys.path.insert(0, str(Path(".").resolve()))
    from core.health_checks import run_checks
    for component in ("core", "worker"):
        checks = run_checks(component)
        assert checks["component"] == component
        assert "role" not in checks
        assert "checked_at" in checks


def test_worker_update_agent_accepts_skip_drain():
    import sys
    result = pytest.importorskip("subprocess").run(
        [sys.executable, "scripts/update-agent.py", "--help"],
        capture_output=True, text=True, check=True
    )
    assert "--skip-drain" in result.stdout


def test_setup_wizard_has_manifest_step():
    html = Path("web-v2/src/app/setup/setup.component.html").read_text(encoding="utf-8")
    assert "Підсумок налаштувань" in html
    assert "downloadManifest" in html
    for element_id in ("coreConnection", "coreUrl", "coreCertificate", "registrationToken"):
        assert f'id="{element_id}"' in html
    source = Path("web-v2/src/app/setup/setup.component.ts").read_text(encoding="utf-8")
    assert "manifest.json" in source
    assert "window.location.replace(target)" in source
    assert "this.askCode.set(true)" in source
    assert "backup_key: _omitted" in source, "the downloaded manifest must not carry the backup key"


def test_bootstrap_redirects_to_setup():
    script = Path("bootstrap.sh").read_text(encoding="utf-8")
    assert "/setup?token=" in script
    assert "xdg-open" in script


def test_setup_alias_preserves_token(monkeypatch):
    from core import app as core_app
    from fastapi.testclient import TestClient

    from core.api import auth as core_auth
    monkeypatch.setattr(core_auth, "is_configured", lambda: False)
    monkeypatch.setattr(_owner_core_first_run, "is_configured", lambda: False)
    client = TestClient(core_app.app)
    response = client.get("/setup?token=one-time-code", follow_redirects=False)
    assert response.status_code != 503, "the wizard page must open before configuration"
    assert client.get("/", follow_redirects=False).headers["location"] == "/setup"
    if Path("web-v2/dist/vertep-admin-v2").is_dir():
        assert response.status_code == 200 and "<app-root" in response.text


def test_bootstrap_supports_push_based_enrollment():
    script = Path("bootstrap.sh").read_text(encoding="utf-8")
    assert "VERTEP_NODE_TOKEN" in script
    assert "VERTEP_CORE_URL" in script


def test_domain_support_in_setup():
    html = Path("web-v2/src/app/setup/setup.component.html").read_text(encoding="utf-8")
    assert "domain" in html.lower()
    assert "WEB_DOMAIN" in Path("core/first_run.py").read_text(encoding="utf-8")
