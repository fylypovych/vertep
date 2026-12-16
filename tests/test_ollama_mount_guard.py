"""Opt-in real filesystem / synthetic HTTP test for the Text Worker pull guard."""

import json
import os
from pathlib import Path
import shutil
import threading

import httpx
import pytest

from worker import model_commands


def test_production_compose_worker_guard_and_ollama_share_the_same_bind_source():
    import yaml

    compose = Path(__file__).resolve().parents[1] / "deploy/docker-compose.yml"
    services = yaml.safe_load(compose.read_text())["services"]
    worker = services["worker"]
    target = Path(worker["environment"]["OLLAMA_MODELS_DIR"])
    mappings = []
    for mapping in worker["volumes"]:
        source, destination, *_ = mapping.split(":")
        if target.is_relative_to(destination):
            mappings.append((Path(source), Path(destination)))
    source, destination = max(mappings, key=lambda match: len(match[1].parts))
    actual_source = source / target.relative_to(destination)
    assert f"{actual_source}:/root/.ollama/models" in services["ollama"]["volumes"]


def test_rejects_pull_before_http_on_ollama_models_filesystem(monkeypatch):
    mount = os.getenv("VERTEP_TEST_OLLAMA_MODELS_DIR")
    if not mount:
        pytest.skip("set VERTEP_TEST_OLLAMA_MODELS_DIR to a disposable or stand model filesystem")
    models = Path(mount)
    assert models.is_dir(), f"model path missing: {models}"
    monkeypatch.setenv("OLLAMA_MODELS_DIR", str(models))
    monkeypatch.setenv("OLLAMA_MIN_FREE_BYTES", str(512 * 1024 * 1024))
    monkeypatch.setenv("OLLAMA_URL", "http://ollama.invalid")
    model = "qwen2.5:14b"
    required = model_commands._model_download_bytes(model)
    free = shutil.disk_usage(models).free
    assert 512 * 1024 * 1024 < free < required, (
        f"expected 512 MiB < actual free < {model} download size; free={free}, required={required}"
    )
    assert model_commands._resolve_ollama_models_path() == models

    requests = []

    def synthetic_http(request):
        requests.append(request)
        return httpx.Response(200, json={"cancel_requested": False})

    model_commands._run_model_command(
        "http://core.invalid",
        "fixture-text-worker",
        {"operation_id": "0" * 32, "action": "pull", "model": model},
        {"transport": httpx.MockTransport(synthetic_http), "trust_env": False},
        threading.Event(),
    )
    assert [(r.method, r.url.host, r.url.path) for r in requests] == [
        ("POST", "core.invalid", "/api/workers/model-progress"),
        ("POST", "core.invalid", "/api/workers/model-progress"),
    ]
    first, last = (json.loads(request.content) for request in requests)
    assert first["status"] == "RUNNING"
    assert last["status"] == "FAILED"
    assert f"Insufficient free disk space in {models}" in last["error"]
    assert f"{required} bytes required" in last["error"]
    print(f"filesystem={models}; free={free}; download_bytes={required}; Ollama POST count=0")
