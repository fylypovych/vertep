"""Regression checks for the coordinated node configuration cutover."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException


def test_file_registry_archives_unproven_grants_outside_authorizing_records(tmp_path, monkeypatch):
    from core import node_registry

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("NODE_REGISTRY_BACKEND", "file")
    path = tmp_path / "node-registry.json"
    old = {
        "tokens": {},
        "nodes": {
            "known-explicit": {"node_id": "known-explicit", "role": "core",
                               "capabilities_managed": True, "capabilities": ["text_generation"],
                               "certificate_serial": "A1", "credential_generation": 4},
            "needs-review": {"node_id": "needs-review", "role": "core",
                             "capabilities": ["video_assembly"], "certificate_serial": "A2",
                             "credential_generation": 5},
        },
        "revoked_serials": [],
    }
    path.write_text(json.dumps(old))
    migrated = node_registry._load()
    assert json.loads(path.read_text()) == old  # Reading does not overwrite the source.
    assert migrated["nodes"]["known-explicit"]["capabilities"] == ["text_generation"]
    assert migrated["nodes"]["needs-review"]["capabilities"] == []
    assert migrated["unverified_previous_capabilities"] == {"needs-review": ["video_assembly"]}
    node_registry._save(migrated)
    published = {entry["node_id"]: entry for entry in node_registry.registered_nodes()}
    for key in old["nodes"]:
        assert "role" not in published[key]
        assert published[key]["credential_generation"] == old["nodes"][key]["credential_generation"]
        assert published[key]["certificate_serial"] == old["nodes"][key]["certificate_serial"]
    assert "unverified_previous_capabilities" not in published["needs-review"]
    assert path.stat().st_mode & 0o777 == 0o600


def test_status_only_self_test_cannot_create_or_replace_module_evidence(monkeypatch):
    from core import node_registry
    from core.api import nodes
    from core.models import utc_now
    from core.version import WORKER_API

    requested = SimpleNamespace(json=AsyncMock(return_value={
        "status": "passed", "capabilities": ["text_generation", "image_generation"]}))
    worker_id = "fixture-worker"
    worker_store = SimpleNamespace(workers={}, load_workers=lambda: [], save_worker=lambda *_: None)
    monkeypatch.setattr(nodes, "store", worker_store)
    monkeypatch.setattr(nodes, "_valid_worker_request", lambda *_: True)  # Auth tested in registry/API integration.
    monkeypatch.setattr(node_registry, "_node_record", lambda *_: {"capabilities": ["text_generation"]})
    record = []
    def record_test(_node, _status, capabilities):
        record.append(capabilities)
        return {"runtime_status": "ONLINE", "self_test_capabilities": capabilities,
                "last_self_test_at": utc_now()}
    monkeypatch.setattr(nodes, "record_self_test", record_test)
    with pytest.raises(HTTPException) as missing:
        asyncio.run(nodes.submit_node_self_test(worker_id, requested))
    assert missing.value.status_code == 409
    assert record == []

    receipt = {"status": "PASSED", "checked_at": utc_now(),
               "module_results": {"text": {"status": "PASSED"}}}
    worker = {"worker_api": WORKER_API, "capabilities": ["text_generation"],
              "allowed_capabilities": ["text_generation"], "self_test": receipt.copy()}
    worker_store.workers[worker_id] = worker
    result = asyncio.run(nodes.submit_node_self_test(worker_id, requested))
    assert result["self_test_capabilities"] == ["text_generation"]
    assert worker["self_test"] == receipt
