
import core.api.setup as _owner_core_api_setup
import httpx as _owner_httpx
import asyncio
import importlib
from pathlib import Path

import pytest


core_app = importlib.import_module("core.app")
setup_mod = importlib.import_module("core.api.setup")


class Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def test_ai_backend_validation_checks_model_and_credentials(monkeypatch):
    calls = []

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url, **kwargs):
            calls.append(("GET", url, kwargs))
            return Response({"data": [{"id": "gpt-production"}]})

    monkeypatch.setattr(_owner_httpx, "AsyncClient", Client)
    asyncio.run(_owner_core_api_setup._validate_ai_backend(
        "openai", "https://ai.example/v1", "gpt-production", "secret-key"))
    assert calls[0][1] == "https://ai.example/v1/models"
    assert calls[0][2]["headers"]["Authorization"] == "Bearer secret-key"
    with pytest.raises(ValueError, match="API key"):
        asyncio.run(_owner_core_api_setup._validate_ai_backend(
            "external", "https://ai.example/v1", "gpt-production", ""))


def test_ollama_validation_can_install_selected_model(monkeypatch):
    calls = []

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url, **kwargs):
            return Response({"models": []})

        async def post(self, url, **kwargs):
            calls.append((url, kwargs["json"]))
            return Response({"status": "success"})

    monkeypatch.setattr(_owner_httpx, "AsyncClient", Client)
    asyncio.run(_owner_core_api_setup._validate_ai_backend(
        "ollama", "http://ollama:11434", "llama3.2", ""))
    assert calls == [("http://ollama:11434/api/pull", {"name": "llama3.2", "stream": False})]


def test_managed_ollama_validation_is_deferred_until_deployment(monkeypatch):
    class Client:
        def __init__(self, *args, **kwargs):
            raise AssertionError("managed Ollama must not be contacted before its container is deployed")

    monkeypatch.setattr(_owner_httpx, "AsyncClient", Client)
    asyncio.run(_owner_core_api_setup._validate_ai_backend("ollama", None, "llama3.2", ""))


def test_ai_backend_rejects_empty_backend_value():
    """i.0.0.1.51: with the UI fallback removed, an empty selection must fail
    closed server-side instead of provisioning "ollama" silently."""
    with pytest.raises(ValueError, match="Unsupported AI backend"):
        asyncio.run(_owner_core_api_setup._validate_ai_backend("", None, "llama3.2", ""))
    with pytest.raises(ValueError, match="Unsupported AI backend"):
        asyncio.run(_owner_core_api_setup._validate_ai_backend("anthropic", None, "claude", ""))


def test_first_run_creates_registration_token_before_committing_setup(monkeypatch):
    events = []

    class Request:
        base_url = "https://vertep.example/"

        async def json(self):
            return {"setup_action": "install_core", "installation_name": "Production", "username": "admin",
                    "password": "a-secure-password", "password_confirmation": "a-secure-password",
                    "ai_backend": "skip"}

    async def validate(*_args):
        events.append("validate")

    def create_token(**_kwargs):
        events.append("token")
        return {"token": "one-time"}

    def complete(*_args):
        events.append("complete")
        return {"configured": True}

    monkeypatch.setattr(setup_mod, "_validate_ai_backend", validate)
    monkeypatch.setattr(setup_mod, "create_registration_token", create_token)
    monkeypatch.setattr(setup_mod, "complete_setup", complete)

    result = asyncio.run(_owner_core_api_setup.first_run_complete(Request()))

    assert events == ["validate", "token", "complete"]
    assert result["registration_token"] == {"token": "one-time"}


def test_zero_shell_routes_are_present():
    paths = {route.path for route in core_app.app.routes}
    assert {"/api/system/backups", "/api/system/backups/{snapshot_id}/restore",
            "/api/system/models", "/api/system/models/pull",
            "/api/system/certificates", "/api/system/certificates/renew",
            "/api/system/installation-manifest"} <= paths


def test_gpu_bootstrap_contains_production_runtimes():
    root = Path(__file__).parents[1]
    bootstrap = (root / "bootstrap.sh").read_text(encoding="utf-8")
    assert "nvidia-container-toolkit" in bootstrap
    assert "nvidia-ctk runtime configure" in bootstrap
    assert "rocm-hip-runtime" in bootstrap and "rocminfo" in bootstrap
    assert (root / "deploy/docker-compose.amd.yml").is_file()
    assert (root / "deploy/docker-compose.nvidia.yml").is_file()


def test_nvidia_overlay_gives_gpu_to_llm_and_stt():
    import yaml
    root = Path(__file__).parents[1]
    services = yaml.safe_load((root / "deploy/docker-compose.nvidia.yml").read_text(encoding="utf-8"))["services"]
    for name in ("ollama", "stt"):
        devices = services[name]["deploy"]["resources"]["reservations"]["devices"]
        assert devices[0]["capabilities"] == ["gpu"], name
    assert services["stt"]["environment"]["STT_DEVICE"] == "${STT_DEVICE:-cuda}"
    assert "nvidia-cudnn-cu12" in (root / "docker/stt/Dockerfile").read_text(encoding="utf-8")


def test_runtime_configuration_has_no_mutable_source_overlays():
    compose = (Path(__file__).parents[1] / "deploy/docker-compose.yml").read_text(encoding="utf-8")
    for mount in ("./runtime/proxy.conf", "./monitoring/prometheus.yml",
                  "./monitoring/loki.yml", "./monitoring/promtail.yml",
                  "./monitoring/grafana/provisioning"):
        assert mount not in compose
