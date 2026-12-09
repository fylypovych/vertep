from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from core import local_node, pull_executor
from core.api import system as system_api


def test_sync_local_core_server_certificate_updates_pinned_cert(tmp_path, monkeypatch):
    cert = tmp_path / "vertep.crt"
    pki = tmp_path / "pki"
    pki.mkdir()
    pinned = pki / "core-server.crt"
    cert.write_text("NEW-CERT", encoding="utf-8")
    pinned.write_text("OLD-CERT", encoding="utf-8")
    monkeypatch.setenv("CORE_CERTIFICATE_PATH", str(cert))
    monkeypatch.setenv("NODE_PKI_DIR", str(pki))

    assert local_node.sync_local_core_server_certificate() is True
    assert pinned.read_text(encoding="utf-8") == "NEW-CERT"
    assert local_node.sync_local_core_server_certificate() is False


def test_delete_missing_ollama_model_returns_404_not_502():
    err = HTTPException(status_code=502, detail="Сервіс OLLAMA_URL повернув помилку (HTTP 404)")
    with patch.object(system_api, "_internal_api", new=AsyncMock(side_effect=err)):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(system_api.delete_system_model("nonexistent-test-model:latest", SimpleNamespace()))
    assert exc_info.value.status_code == 404


def test_start_pull_rejects_when_free_space_below_model_download_bytes(tmp_path, monkeypatch):
    monkeypatch.setenv("OLLAMA_MODELS_DIR", str(tmp_path))
    monkeypatch.setenv("OLLAMA_MIN_FREE_BYTES", str(512 * 1024 * 1024))
    fake_usage = SimpleNamespace(free=1024 * 1024 * 1024)  # 1 GiB > 512 MiB min, < 4 GiB model
    with (
        patch("shutil.disk_usage", return_value=fake_usage),
        patch("core.model_catalog.load_catalog", return_value={"models": [{"name": "qwen2.5:7b", "download_bytes": 4 * 1024 * 1024 * 1024}]}),
    ):
        with pytest.raises(pull_executor.PlacementError) as exc_info:
            pull_executor.start_pull("qwen2.5:7b")
    assert exc_info.value.status_code == 507
