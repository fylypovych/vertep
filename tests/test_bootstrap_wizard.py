"""i.0.0.0.11 — Bootstrap Installer & First Run Wizard: smoke, config, and contract tests."""

import core.api.setup as _owner_core_api_setup
import json
import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import HTTPException


ROOT = Path(__file__).parents[1]


# ── Bootstrap script structure ───────────────────────────────────────

class TestBootstrapPreflight:
    def test_bootstrap_turns_demo_mode_off(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "\nDEMO_MODE=false\n" in bs

    def test_bootstrap_requires_root(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "EUID" in bs or "id -u" in bs

    def test_bootstrap_requires_ubuntu_2404(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "ubuntu" in bs and "24.04" in bs

    def test_bootstrap_checks_ram(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "MemTotal" in bs and "MIN_RAM_MB" in bs

    def test_bootstrap_checks_disk(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "MIN_DISK_MB" in bs and "df" in bs

    def test_bootstrap_checks_architecture(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "dpkg --print-architecture" in bs

    def test_bootstrap_checks_dns(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "getent ahosts" in bs

    def test_bootstrap_checks_ntp(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "NTPSynchronized" in bs

    def test_bootstrap_checks_port(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "8443" in bs

    def test_bootstrap_checks_filesystem(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "findmnt" in bs and "ext4" in bs


class TestBootstrapManifest:
    def test_manifest_schema_check(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert '.schema == 2' in bs and '.product == "vertep"' in bs

    def test_manifest_sbom_format(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "CycloneDX" in bs

    def test_manifest_signature_verification(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "openssl dgst -sha256 -verify" in bs
        assert "BOOTSTRAP_PUBLIC_KEY" in bs

    def test_bootstrap_public_keys_identical_and_match_installer_key(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        blocks = re.findall(r"<<'BOOTSTRAP_PUBLIC_KEY'\n(.*?)\nBOOTSTRAP_PUBLIC_KEY", bs, re.DOTALL)
        assert len(blocks) == 2
        assert blocks[0] == blocks[1]
        expected = (ROOT / "installer/update-public.pem").read_text(encoding="utf-8")
        assert blocks[0].strip() == expected.strip()

    def test_manifest_sha256_checksums(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "sha256sum -c -" in bs

    def test_manifest_signed_deployment_inventory(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "signed execution definitions" in bs
        assert ".deployment == $inventory[0]" in bs and ".roles.profiles" not in bs


class TestBootstrapSecrets:
    def test_postgres_password_persistence(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert 'existing_secret "$INSTALL_ROOT/config/postgres.password" POSTGRES_PASSWORD' in bs

    def test_redis_password_persistence(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert 'existing_secret "$INSTALL_ROOT/config/redis.password" REDIS_PASSWORD' in bs

    def test_secret_store_passphrase(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "secret-store.passphrase" in bs

    def test_tls_certificate_persistence(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "existing TLS certificate/key pair is incomplete" in bs

    def test_deployment_plan_not_overwritten(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert '[[ ! -f "$INSTALL_ROOT/config/deployment-plan.json" ]]' in bs

    def test_secrets_not_overwritten(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert '[[ ! -f "$INSTALL_ROOT/config/secrets.enc.json"' in bs


class TestBootstrapGPU:
    def test_nvidia_container_toolkit(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "nvidia-container-toolkit" in bs and "nvidia-ctk runtime configure" in bs

    def test_amd_rocm_runtime(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "rocm-hip-runtime" in bs and "rocminfo" in bs


class TestBootstrapManagedEnv:
    def test_managed_keys_merge(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "existing_env_tmp=$(mktemp)" in bs
        assert 'managed_keys = {line.split("=", 1)[0]' in bs

    @pytest.mark.parametrize(("plan", "expected"), [
        (None, "setup_pending|"),
        ({"schema": 1, "role": "worker"}, None),
        ({"schema": 2, "system_components": ["core", "worker"],
          "selected_modules": ["text", "audio"]}, "core|text audio"),
        ({"schema": 2, "system_components": ["worker"],
          "selected_modules": []}, "worker|"),
        ({"schema": 2, "setup_pending": True, "system_components": ["core"],
          "selected_modules": []}, "setup_pending|"),
    ])
    def test_preserves_native_deployment_and_rejects_old_schema(self, tmp_path, plan, expected):
        if not (shutil.which("bash") and shutil.which("jq")):
            pytest.skip("bootstrap requires bash and jq")
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        # Run the production selection block without executing the installer.
        start = bs.index('applied_plan="$INSTALL_ROOT/config/deployment-plan.json"\nNODE_KIND')
        selection = bs[start:bs.index("    def services($images):", start)].rsplit("  jq -e", 1)[0]
        (tmp_path / ".env").write_text("NODE_ROLE=old-selection\n", encoding="utf-8")
        if plan is not None:
            (tmp_path / "config").mkdir()
            (tmp_path / "config" / "deployment-plan.json").write_text(
                json.dumps(plan), encoding="utf-8")
        result = subprocess.run(
            ["bash", "-c", 'INSTALL_ROOT=$1; fail() { echo "$*" >&2; exit 1; };\n'
             + selection + 'printf "%s|%s" "$NODE_KIND" "${selected_modules[*]}"', "_", str(tmp_path)],
            capture_output=True, text=True,
        )
        if expected is None:
            assert result.returncode != 0
            assert "native deployment plan required" in result.stderr
        else:
            assert result.returncode == 0, result.stderr
            assert result.stdout == expected

    def test_preserves_existing_web_domain(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "existing_web_domain=$(env_value WEB_DOMAIN)" in bs


class TestBootstrapHealthLoop:
    def test_health_check_function_exists(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert 'required_services_healthy(){' in bs

    def test_migrate_excluded(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert '[[ $service == migrate ]] && continue' in bs

    def test_health_report_interval(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert 'next_health_report=$((SECONDS+30))' in bs


class TestManifestContract:
    def test_manifest_has_system_components_and_all_modules(self):
        manifest = json.loads((ROOT / "installer" / "manifest.json").read_text(encoding="utf-8"))
        assert set(manifest["system_components"]) == {"core", "worker"}
        assert set(manifest["modules"]) == {"image", "text", "audio", "publisher", "backup", "monitoring"}
        assert "roles" not in manifest

    def test_common_packages(self):
        manifest = json.loads((ROOT / "installer" / "manifest.json").read_text(encoding="utf-8"))
        for pkg in ("docker.io", "python3", "ffmpeg", "curl", "ufw"):
            assert pkg in manifest["packages"]

    def test_core_installs_shared_worker_services(self):
        manifest = json.loads((ROOT / "installer" / "manifest.json").read_text(encoding="utf-8"))
        services = set(manifest["system_components"]["core"]["services"]) | set(
            manifest["system_components"]["worker"]["services"])
        assert {"docker", "vertep-core", "vertep-update.path"} <= services


class TestPreflightScript:
    def test_checks_disk(self):
        pf = (ROOT / "installer" / "preflight.sh").read_text(encoding="utf-8")
        assert "Disk available" in pf

    def test_checks_commands(self):
        pf = (ROOT / "installer" / "preflight.sh").read_text(encoding="utf-8")
        for cmd in ("git", "python3", "ffmpeg", "docker"):
            assert cmd in pf

    def test_checks_ssh_key(self):
        pf = (ROOT / "installer" / "preflight.sh").read_text(encoding="utf-8")
        assert "SSH key" in pf

    def test_checks_port(self):
        pf = (ROOT / "installer" / "preflight.sh").read_text(encoding="utf-8")
        assert "8080" in pf


class TestSetupAPI:
    def test_setup_endpoints_exist(self):
        from core.api.setup import router
        paths = {route.path for route in router.routes}
        assert "/api/setup" in paths
        assert "/api/setup/health" in paths
        assert "/api/setup/complete" in paths

    def test_health_check_structure(self, monkeypatch, tmp_path):
        monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
        import core.health_checks as hc
        monkeypatch.setattr(hc, "run_checks",
                            lambda component, **kwargs: {"component": component, "required": ["docker", "postgres", "redis", "core_api"], "checked_at": "x",
                                          "docker": (True, "ok")})
        monkeypatch.setattr(hc, "health_status", lambda c: "HEALTHY")
        from core.api.setup import first_run_health
        result = first_run_health("install_core")
        assert "ready" in result and "checks" in result
        assert result["checks"]["docker"] == "OK"
        assert result["status"] == "UNHEALTHY"  # Missing required checks cannot disagree with ready=False.
        assert result["setup_action"] == "install_core"

    def test_setup_status_when_not_configured(self, monkeypatch, tmp_path):
        monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
        from core.api.setup import first_run_status
        result = first_run_status(type("Req", (), {"state": None})())  # unconfigured: no identity needed
        assert result["configured"] is False
        assert result["setup_actions"] == ["install_core", "join_worker"]
        assert "roles" not in result

    def test_server_reads_ai_backend_field(self):
        """i.0.0.0.98: the complete endpoint must read ``ai_backend``."""
        source = (ROOT / "core" / "api" / "setup.py").read_text(encoding="utf-8")
        assert 'payload.get("ai_backend", "skip")' in source

    def test_health_uses_shared_health_checks_for_redis_ollama_docker(self, monkeypatch, tmp_path):
        """i.0.0.0.98: setup health must actually probe Redis/Ollama/Docker,
        not infer them from config or a static hardware string."""
        monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
        monkeypatch.setenv("REDIS_URL", "redis://probe:6379")
        monkeypatch.setenv("OLLAMA_URL", "http://ollama-probe:11434")
        calls = []
        import core.health_checks as hc

        def fake_run_checks(component, **kwargs):
            calls.append(component)
            return {
                "component": component, "required": ["docker", "postgres", "redis", "core_api"],
                "checked_at": "2026-01-01T00:00:00+00:00",
                "docker": (True, "ok"),
                "postgres": (True, "ok"),
                "redis": (True, "ok"),
                "core_api": (True, "local"),
                "ollama": (True, "ok"),
                "monitoring": (None, "not-applicable"),
            }

        monkeypatch.setattr(hc, "run_checks", fake_run_checks)
        monkeypatch.setattr(hc, "health_status", lambda checks: "HEALTHY")
        from core.api.setup import first_run_health
        result = first_run_health("install_core")
        assert calls == ["core"]
        assert result["checks"]["redis"] == "OK"
        assert result["checks"]["ollama"] == "OK"
        assert result["checks"]["docker"] == "OK"
        assert result["checks"]["monitoring"] == "OPTIONAL"
        assert result["status"] == "HEALTHY"
        assert result["setup_action"] == "install_core"

    def test_health_blocks_on_real_failure(self, monkeypatch):
        """i.0.0.0.98: a genuine OFFLINE/UNAVAILABLE check blocks the ready gate."""
        import core.health_checks as hc
        monkeypatch.setattr(hc, "run_checks", lambda component, **kwargs: {
            "component": component, "required": ["docker", "postgres", "redis", "core_api"], "checked_at": "x",
            "docker": (True, "ok"),
            "postgres": (False, "connection refused"),
        })
        monkeypatch.setattr(hc, "health_status", lambda c: "UNHEALTHY")
        from core.api.setup import first_run_health
        result = first_run_health("install_core")
        assert result["ready"] is False
        assert result["checks"]["postgres"].startswith("OFFLINE")

    def test_join_worker_health_does_not_probe_core_database(self, monkeypatch):
        """i.0.0.0.98: A joining Worker does not probe PostgreSQL/Redis."""
        seen = []
        import core.health_checks as hc
        monkeypatch.setattr(hc, "run_checks",
                            lambda component, **kwargs: seen.append(component) or {
                                "component": component, "required": ["docker", "postgres", "redis", "core_api"], "checked_at": "x",
                                "docker": (True, "ok"),
                                "gpu": (None, "not-applicable"),
                                "cuda": (None, "not-applicable"),
                                "comfyui": (None, "not-applicable"),
                            })
        monkeypatch.setattr(hc, "health_status", lambda c: "HEALTHY")
        from core.api.setup import first_run_health
        result = first_run_health("join_worker")
        assert seen == ["worker"]
        assert "postgres" not in result["checks"] and "redis" not in result["checks"]

    def test_required_service_not_configured_blocks_ready(self, monkeypatch):
        """i.0.0.1.52: core with PG/Redis unconfigured (None) must NOT be ready.

        The audit's control case: docker/core_api/ollama OK but PostgreSQL and
        Redis readiness is ``None`` previously mapped to OPTIONAL and reported
        ready=True.  Required services must fail the gate when unconfigured.
        """
        import core.health_checks as hc
        monkeypatch.setattr(hc, "run_checks", lambda component, **kwargs: {
            "component": component, "required": ["docker", "postgres", "redis", "core_api"], "checked_at": "x",
            "docker": (True, "ok"),
            "core_api": (True, "local"),
            "ollama": (True, "ok"),
            "postgres": (None, "not-applicable: DATABASE_URL is not configured"),
            "redis": (None, "not-applicable: REDIS_URL is not configured"),
        })
        monkeypatch.setattr(hc, "health_status", lambda c: "HEALTHY")
        from core.api.setup import first_run_health
        result = first_run_health("install_core")
        assert result["ready"] is False
        assert result["checks"]["postgres"].startswith("UNKNOWN")
        assert result["checks"]["redis"].startswith("UNKNOWN")
        # Optional Ollama stays OPTIONAL and does not itself block.
        assert result["checks"]["ollama"] == "OK"

    def test_core_ready_when_required_ok_and_optional_absent(self, monkeypatch, tmp_path):
        """i.0.0.1.52: external/skip backend means Ollama is optional on core."""
        monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
        import core.health_checks as hc
        monkeypatch.setattr(hc, "run_checks", lambda component, **kwargs: {
            "component": component, "required": ["docker", "postgres", "redis", "core_api"], "checked_at": "x",
            "docker": (True, "ok"),
            "core_api": (True, "local"),
            "postgres": (True, "ok"),
            "redis": (True, "ok"),
            "ollama": (None, "not-applicable"),
            "monitoring": (None, "not-applicable"),
        })
        monkeypatch.setattr(hc, "health_status", lambda c: "HEALTHY")
        from core.api.setup import first_run_health
        result = first_run_health("install_core")
        assert result["ready"] is True
        assert result["checks"]["ollama"] == "OPTIONAL"
        assert result["checks"]["monitoring"] == "OPTIONAL"

    def test_image_module_missing_gpu_blocks_ready(self, monkeypatch):
        """i.0.0.1.52: the Image module without a detected GPU is not ready."""
        import core.health_checks as hc
        monkeypatch.setattr(hc, "run_checks", lambda component, **kwargs: {
            "component": component, "required": ["docker", "gpu", "cuda", "comfyui"], "checked_at": "x",
            "docker": (True, "ok"),
            "gpu": (None, "not-applicable: no GPU detected"),
            "cuda": (True, "ok"),
            "comfyui": (True, "ok"),
        })
        monkeypatch.setattr(hc, "health_status", lambda c: "HEALTHY")
        from core.api.setup import first_run_health
        result = first_run_health("install_core", selected_modules="image")
        assert result["ready"] is False
        assert result["checks"]["gpu"].startswith("UNKNOWN")

    def test_text_module_requires_ollama(self, monkeypatch):
        """i.0.0.1.52: Ollama is required for the Text module, not optional."""
        import core.health_checks as hc
        monkeypatch.setattr(hc, "run_checks", lambda component, **kwargs: {
            "component": component, "required": ["docker", "ollama"], "checked_at": "x",
            "docker": (True, "ok"),
            "ollama": (None, "not-applicable"),
        })
        monkeypatch.setattr(hc, "health_status", lambda c: "HEALTHY")
        from core.api.setup import first_run_health
        result = first_run_health("install_core", selected_modules="text")
        assert result["ready"] is False
        assert result["checks"]["ollama"].startswith("UNKNOWN")

    def test_unknown_non_tuple_required_status_blocks_ready(self, monkeypatch):
        """i.0.0.1.52: an UNKNOWN required status never reads as ready."""
        import core.health_checks as hc
        monkeypatch.setattr(hc, "run_checks", lambda component, **kwargs: {
            "component": component, "required": ["docker", "postgres", "redis", "core_api"], "checked_at": "x",
            "docker": "UNKNOWN",
            "postgres": (True, "ok"),
            "redis": (True, "ok"),
            "core_api": (True, "local"),
        })
        monkeypatch.setattr(hc, "health_status", lambda c: "HEALTHY")
        from core.api.setup import first_run_health
        result = first_run_health("install_core")
        assert result["ready"] is False

    def test_absent_required_check_blocks_ready(self, monkeypatch):
        """i.0.0.1.52: a required service missing entirely fails the gate."""
        import core.health_checks as hc
        monkeypatch.setattr(hc, "run_checks", lambda component, **kwargs: {
            "component": component, "required": ["docker", "postgres", "redis", "core_api"], "checked_at": "x",
            "docker": (True, "ok"),
            # postgres/redis/core_api absent from the report entirely.
        })
        monkeypatch.setattr(hc, "health_status", lambda c: "HEALTHY")
        from core.api.setup import first_run_health
        result = first_run_health("install_core")
        assert result["ready"] is False


class TestSetupBackendFieldAlignment:
    """i.0.0.0.98: the Angular wizard must send ``ai_backend`` so the server
    actually persists the backend the user selected instead of defaulting to
    ``skip``."""

    def test_wizard_sends_ai_backend_not_backend(self):
        """i.0.0.0.98: the Angular payload key for the AI backend is
        ``ai_backend`` (the server-side field name), not a bare ``backend``
        key that the server would otherwise ignore."""
        source = (ROOT / "web-v2" / "src" / "app" / "setup" / "setup.component.ts").read_text(
            encoding="utf-8")
        complete_call = re.search(
            r"body: JSON\.stringify\(\{\s*setup_action:.*?^\s*\}\),", source.split("private async complete()", 1)[1], re.DOTALL | re.MULTILINE)
        assert complete_call is not None
        payload = complete_call.group(0)
        assert "ai_backend:" in payload
        # The backend *value* source is backend_selected; the bare key must
        # not be used, only backend_model / backend_api_key.
        assert re.search(r"\bbackend:\s", payload) is None
        assert "backend_url:" in payload

    def test_external_backend_requires_url(self, monkeypatch):
        """i.0.0.0.98: the ``external`` backend must require ``backend_url``."""
        import asyncio
        import core.app as core_app
        import core.api.setup as setup_mod

        async def fake_validate(backend, url, model, api_key):
            if backend == "external" and not url:
                raise ValueError("External AI backend requires a URL")

        def fake_complete(*args, **kwargs):
            return {"configured": True}

        class Request:
            base_url = "https://vertep.example/"

            async def json(self):
                return {"setup_action": "install_core", "installation_name": "Vertep",
                        "username": "admin", "password": "a-secure-password",
                        "password_confirmation": "a-secure-password",
                        "ai_backend": "external", "backend_model": "my-model"}

        monkeypatch.setattr(setup_mod, "_validate_ai_backend", fake_validate)
        monkeypatch.setattr(setup_mod, "complete_setup", fake_complete)
        monkeypatch.setattr(setup_mod, "create_registration_token",
                            lambda *a, **k: {"token": "one-time"})
        with pytest.raises(HTTPException, match="422"):
            asyncio.run(_owner_core_api_setup.first_run_complete(Request()))

    def test_backend_selection_is_not_silently_dropped(self, monkeypatch):
        """i.0.0.0.98: the wizard must send ``ai_backend`` and the server must
        actually persist the backend the user selected instead of falling
        back to ``skip``."""
        import asyncio
        import core.app as core_app
        import core.api.setup as setup_mod

        captured = {}

        async def fake_validate(backend, url, model, api_key):
            captured["backend"] = backend

        def fake_complete(*args, **kwargs):
            captured["complete_backend"] = args[4]
            return {"configured": True}

        class Request:
            base_url = "https://vertep.example/"

            async def json(self):
                return {"setup_action": "install_core", "installation_name": "Vertep",
                        "username": "admin", "password": "a-secure-password",
                        "password_confirmation": "a-secure-password",
                        "ai_backend": "ollama"}

        monkeypatch.setattr(setup_mod, "_validate_ai_backend", fake_validate)
        monkeypatch.setattr(setup_mod, "complete_setup", fake_complete)
        monkeypatch.setattr(setup_mod, "create_registration_token",
                            lambda *a, **k: {"token": "one-time"})
        asyncio.run(_owner_core_api_setup.first_run_complete(Request()))
        assert captured["backend"] == "ollama"
        assert captured["complete_backend"] == "ollama"

    def test_wizard_fallback_never_masks_invalid_backend(self):
        """i.0.0.1.51: the UI must hand the selected backend to ``ai_backend``
        without an ``|| "ollama"`` fallback, so the server sees an invalid or
        empty selection and fails closed instead of provisioning "ollama"."""
        source = (ROOT / "web-v2" / "src" / "app" / "setup" / "setup.component.ts").read_text(
            encoding="utf-8")
        complete_call = re.search(
            r"body: JSON\.stringify\(\{\s*setup_action:.*?^\s*\}\),", source.split("private async complete()", 1)[1], re.DOTALL | re.MULTILINE)
        assert complete_call is not None
        payload = complete_call.group(0)
        assert "ai_backend: form.backend" in payload
        assert '|| "ollama"' not in payload


class TestSetupWizardHTML:
    def test_has_all_sections(self):
        html = (ROOT / "web-v2" / "src" / "app" / "setup" / "setup.component.html").read_text(encoding="utf-8")
        for s in ("Встановлення: CORE або вузол", "Назва інсталяції", "Адміністратор", "Секрети", "Обладнання", "AI Backend",
                  "Telegram-бот", "Перевірка вузла", "Підсумок налаштувань", "Ключ резервних копій", "Підсумок першого запуску"):
            assert s in html

    def test_has_admin_fields(self):
        html = (ROOT / "web-v2" / "src" / "app" / "setup" / "setup.component.html").read_text(encoding="utf-8")
        assert 'id="username"' in html and 'id="password"' in html and 'id="confirmation"' in html

    def test_has_core_connection_fields(self):
        html = (ROOT / "web-v2" / "src" / "app" / "setup" / "setup.component.html").read_text(encoding="utf-8")
        for f in ("coreUrl", "coreCertificate", "registrationToken"):
            assert f'id="{f}"' in html

    def test_has_manifest_download(self):
        html = (ROOT / "web-v2" / "src" / "app" / "setup" / "setup.component.html").read_text(encoding="utf-8")
        assert 'id="downloadManifest"' in html and 'downloadManifest()' in html

    def test_completion_section(self):
        html = (ROOT / "web-v2" / "src" / "app" / "setup" / "setup.component.html").read_text(encoding="utf-8")
        assert "Core Certificate" in html and "Registration Token" in html


class TestBootstrapDockerCompose:
    def test_docker_version_check(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "docker_version" in bs and "too old" in bs

    def test_compose_version_check(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "compose_version" in bs and "too old" in bs

    def test_docker_compose_post_install_verification(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "docker compose version" in bs

    def test_docker_min_version(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "24.0" in bs

    def test_compose_min_version(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "v2" in bs

    def test_docker_version_pin(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "DOCKER_APT_VERSION=" in bs
        assert "docker.io=$DOCKER_APT_VERSION" in bs

    def test_compose_version_pin(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "COMPOSE_APT_VERSION=" in bs
        assert "docker-compose-v2=$COMPOSE_APT_VERSION" in bs

    def test_effective_version_verification(self):
        bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        assert "dpkg-query -W -f='${Version}' docker.io" in bs
        assert "Docker apt version mismatch" in bs
        assert "dpkg-query -W -f='${Version}' docker-compose-v2" in bs
        assert "Docker Compose apt version mismatch" in bs

    def _run_effective_runtime_check(self, **versions):
        bash = shutil.which("bash")
        if not bash and Path("C:/Program Files/Git/bin/bash.exe").is_file():
            bash = "C:/Program Files/Git/bin/bash.exe"
        if not bash:
            pytest.skip("bash runtime fixture is exercised by the required Ubuntu CI job")
        source = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        match = re.search(
            r"(?ms)^verify_container_runtime\(\) \{\n.*?^\}",
            source,
        )
        assert match, "bootstrap must define the executable runtime-version gate"
        fixture = textwrap.dedent(
            """
            set -euo pipefail
            existing_runtime=${MOCK_EXISTING_RUNTIME:-false}
            DOCKER_APT_VERSION='29.1.3-0ubuntu3~24.04.2'
            COMPOSE_APT_VERSION='2.40.3+ds1-0ubuntu1~24.04.1'
            fail() { printf '%s\\n' "$*" >&2; exit 1; }
            docker() {
              if [[ "$1" == version && "$2" == --format ]]; then
                case "$3" in
                  '{{.Client.Version}}') printf '%s\\n' "$MOCK_DOCKER_CLIENT_VERSION" ;;
                  '{{.Server.Version}}') printf '%s\\n' "$MOCK_DOCKER_SERVER_VERSION" ;;
                  *) return 2 ;;
                esac
              elif [[ "$1" == compose && "$2" == version && "$3" == --short ]]; then
                printf '%s\\n' "$MOCK_COMPOSE_VERSION"
              else
                return 2
              fi
            }
            """
        )
        result = subprocess.run(
            [bash, "-c", fixture + match.group(0) + "\nverify_container_runtime"],
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "MOCK_DOCKER_CLIENT_VERSION": versions.get("client", "29.1.3"),
                "MOCK_DOCKER_SERVER_VERSION": versions.get("server", "29.1.3"),
                "MOCK_COMPOSE_VERSION": versions.get("compose", "v2.40.3"),
                "MOCK_EXISTING_RUNTIME": versions.get("existing", "false"),
            },
            check=False,
        )
        return result

    def test_effective_runtime_versions_match_all_pins(self):
        result = self._run_effective_runtime_check()
        assert result.returncode == 0, result.stderr

    def test_existing_supported_runtime_is_preserved(self):
        result = self._run_effective_runtime_check(client="27.3.1", server="27.3.1", compose="v2.29.6", existing="true")
        assert result.returncode == 0, result.stderr

    def test_existing_runtime_still_enforces_minimum(self):
        result = self._run_effective_runtime_check(client="23.0.0", server="23.0.0", compose="v2.29.6", existing="true")
        assert result.returncode != 0 and "too old" in result.stderr

    def test_ubuntu_compose_package_suffix_matches_the_pin(self):
        # Ubuntu 24.04 docker-compose-v2 reports the full package version.
        result = self._run_effective_runtime_check(compose="2.40.3+ds1-0ubuntu1~24.04.1")
        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize(
        ("version", "expected_error"),
        [
            ({"client": "29.1.2"}, "Docker Client version mismatch"),
            ({"server": "29.1.2"}, "Docker Server version mismatch"),
            ({"compose": "v2.40.2"}, "Docker Compose runtime version mismatch"),
            ({"compose": "2.40.2+ds1-0ubuntu1~24.04.1"}, "Docker Compose runtime version mismatch"),
        ],
    )
    def test_effective_runtime_version_drift_fails_closed(self, version, expected_error):
        result = self._run_effective_runtime_check(**version)
        assert result.returncode != 0
        assert expected_error in result.stderr
