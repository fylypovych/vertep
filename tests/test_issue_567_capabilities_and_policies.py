"""Issue #567: administrative capability control, local synced copy, and dispatch policies."""
from __future__ import annotations

import os
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from core.app import app
from core.dispatcher import available_worker
from core.models import Job, JobStatus
from core.node_registry import create_node_csr, create_registration_token, enroll_node
from core.security import _session_token, session_secret
from core.version import WORKER_API


def _client(tmp_path, monkeypatch, role: str = "admin") -> TestClient:
    config = tmp_path / "config"
    config.mkdir(parents=True, exist_ok=True)
    (config / "installation.json").write_text('{"completed_at": "2026-01-01"}', encoding="utf-8")
    monkeypatch.setenv("CONFIG_ROOT", str(config))
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path / "update"))
    monkeypatch.setenv("NODE_CA_KEY_PATH", str(config / "pki/ca.key"))
    monkeypatch.setenv("NODE_CA_CERT_PATH", str(config / "pki/ca.crt"))
    monkeypatch.setenv("NODE_CRL_PATH", str(config / "node-ca.crl"))
    monkeypatch.setenv("SYSTEM_STATE_BACKEND", "file")
    monkeypatch.setenv("STATE_BACKEND", "file")
    monkeypatch.setenv("VERTEP_ADMIN_PASSWORD", "test-admin-password-123")
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    from core.state import store

    store.workers.clear()
    client = TestClient(app)
    token = _session_token("user-" + role, role)
    client.cookies.set("vertep_session", token)
    client.headers["x-csrf-token"] = "csrf-test"
    client.cookies.set("vertep_csrf", "csrf-test")
    return client


def test_universal_node_capabilities_admin_control_and_rbac(tmp_path, monkeypatch):
    admin = _client(tmp_path, monkeypatch, "admin")
    tok = create_registration_token(ttl_seconds=900)["token"]
    csr = create_node_csr("u-node-1", tmp_path / "node-pki")
    enrolled = enroll_node(tok, "u-node-1", ["text_generation"], {"cpu_cores": 4}, "0.0.4.88", csr)
    assert "role" not in enrolled
    assert enrolled["configuration"]["capabilities"] == []

    now = datetime.now(timezone.utc).isoformat()
    hb_headers = {"X-Vertep-Token": enrolled["jwt"]}
    hb_body = {
        "worker_api": WORKER_API,
        "node_name": "u-node-1",
        "status": "FREE",
        "capabilities": [],
        "detected_capabilities": ["text_generation", "video_assembly"],
        "supported_tasks": [],
        "self_test": {"status": "PASSED", "checked_at": now, "module_results": {"text": {"status": "PASSED"}}},
    }
    incompatible = admin.post("/api/workers/heartbeat", json={**hb_body, "worker_api": 1}, headers=hb_headers)
    assert incompatible.status_code == 409
    first = admin.post("/api/workers/heartbeat", json=hb_body, headers=hb_headers)
    assert first.status_code == 200, first.text
    assert first.json()["configuration"]["allowed_capabilities"] == ["text_generation", "video_assembly"]
    from core.state import store

    assert store.workers["u-node-1"]["system_only"] is False
    assert store.workers["u-node-1"]["capabilities"] == []

    # Moderator cannot modify node capabilities (RBAC).
    moderator = _client(tmp_path, monkeypatch, "moderator")
    refused = moderator.put("/api/nodes/u-node-1/capabilities", json={"allowed_capabilities": ["text_generation"]})
    assert refused.status_code == 403

    # Admin enables text_generation for u-node-1.
    allowed = admin.put("/api/nodes/u-node-1/capabilities", json={"allowed_capabilities": ["text_generation"]})
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["allowed_capabilities"] == ["text_generation"]
    assert allowed.json()["detected_capabilities"] == ["text_generation", "video_assembly"]

    detail = admin.get("/api/nodes/u-node-1")
    assert detail.status_code == 200
    assert detail.json()["allowed_capabilities"] == ["text_generation"]
    assert detail.json()["detected_capabilities"] == ["text_generation", "video_assembly"]

    # A Worker only advertises the capability after consuming the config from CORE.
    hb_body["capabilities"] = ["text_generation"]
    hb_body["supported_tasks"] = ["text"]
    second = admin.post("/api/workers/heartbeat", json=hb_body, headers=hb_headers)
    assert second.status_code == 200
    assert second.json()["configuration"]["allowed_capabilities"] == ["text_generation"]
    assert store.workers["u-node-1"]["system_only"] is False
    assert store.workers["u-node-1"]["capabilities"] == ["text_generation"]
    assert "text" in store.workers["u-node-1"]["supported_tasks"]

    # Admin revokes capability -> worker becomes system_only again.
    revoked = admin.put("/api/nodes/u-node-1/capabilities", json={"allowed_capabilities": []})
    assert revoked.status_code == 200
    third = admin.post("/api/workers/heartbeat", json=hb_body, headers=hb_headers)
    assert third.status_code == 200
    assert third.json()["configuration"]["allowed_capabilities"] == []
    assert store.workers["u-node-1"]["system_only"] is True
    assert store.workers["u-node-1"]["capabilities"] == []


def test_worker_synced_node_config_file_permissions_and_restart_autonomy(tmp_path, monkeypatch):
    from worker.node_role import read_synced_allowed_capabilities, save_synced_node_config

    config_file = tmp_path / "node/synced-node-config.json"
    saved = save_synced_node_config({"allowed_capabilities": ["text_generation", "video_assembly"], "heartbeat_seconds": 15}, config_file)
    assert saved == config_file
    assert (os.stat(config_file).st_mode & 0o777) == 0o600
    assert read_synced_allowed_capabilities(config_file) == ["text_generation", "video_assembly"]


def test_dispatch_policies_rbac_and_worker_filtering(tmp_path, monkeypatch):
    admin = _client(tmp_path, monkeypatch, "admin")
    moderator = _client(tmp_path, monkeypatch, "moderator")

    assert moderator.put("/api/settings/dispatch", json={"allow_core_worker_execution": False}).status_code == 403

    # Backward-compatible timeout-only update still works.
    r1 = admin.put("/api/settings/dispatch", json={"worker_turn_timeout_seconds": 30})
    assert r1.status_code == 200
    assert r1.json()["worker_turn_timeout_seconds"] == 30
    assert r1.json()["allow_core_worker_execution"] is True

    # Enable policy restrictions: disallow core execution and pin text_generation to node-b.
    r2 = admin.put("/api/settings/dispatch", json={
        "allow_core_worker_execution": False,
        "require_self_test": True,
        "capability_nodes": {"text_generation": ["node-b"]},
    })
    assert r2.status_code == 200
    policy = admin.get("/api/settings/dispatch").json()
    assert policy["worker_turn_timeout_seconds"] == 30
    assert policy["allow_core_worker_execution"] is False
    assert policy["require_self_test"] is True
    assert policy["capability_nodes"] == {"text_generation": ["node-b"]}

    now = datetime.now(timezone.utc).isoformat()
    job = Job(job_id="j-pol", topic="t", character_id="c", task_type="text",
              priority=0, status=JobStatus.SCRIPT_QUEUED, created_at=now)
    core_worker = {
        "worker_api": WORKER_API, "node_name": "core-local", "is_core_local": True, "status": "READY", "last_seen": now,
        "capabilities": ["text_generation"], "allowed_capabilities": ["text_generation"], "tested_capabilities": ["text_generation"],
        "self_test": {"status": "PASSED", "checked_at": now, "module_results": {"text": {"status": "PASSED"}}},
    }
    node_a = {
        "worker_api": WORKER_API, "node_name": "node-a", "status": "READY", "last_seen": now,
        "capabilities": ["text_generation"], "allowed_capabilities": ["text_generation"], "tested_capabilities": ["text_generation"],
        "self_test": {"status": "PASSED", "checked_at": now, "module_results": {"text": {"status": "PASSED"}}},
    }
    node_b_untested = {
        "worker_api": WORKER_API, "node_name": "node-b", "status": "READY", "last_seen": now,
        "capabilities": ["text_generation"], "allowed_capabilities": ["text_generation"], "tested_capabilities": [],
        "self_test": {"status": "FAILED", "checked_at": now},
    }
    node_b_ready = {
        **node_b_untested,
        "tested_capabilities": ["text_generation"],
        "self_test": {"status": "PASSED", "checked_at": now, "module_results": {"text": {"status": "PASSED"}}},
    }

    assert available_worker([core_worker, node_a, node_b_untested], job) is None
    chosen = available_worker([core_worker, node_a, node_b_ready], job)
    assert chosen is not None and chosen["node_name"] == "node-b"


def test_a_new_node_gets_the_rights_of_its_modules_and_keeps_the_administrators_choice(tmp_path, monkeypatch):
    """Owner decision 19.12.2026: no manual step before a joined node may work."""
    from core.node_registry import registered_nodes, set_node_capabilities
    from core.workflow.runtime import module_runtime

    client = _client(tmp_path, monkeypatch, "admin")

    def join():
        return enroll_node(create_registration_token()["token"], "auto-1", [], {}, "0.0.6.9",
                           create_node_csr("auto-1", tmp_path / "auto-pki"))

    def beat(jwt, detected, modules):
        response = client.post("/api/workers/heartbeat", headers={"X-Vertep-Token": jwt}, json={
            "worker_api": WORKER_API, "node_name": "auto-1", "status": "READY", "capabilities": detected,
            "detected_capabilities": detected, "self_test": {
                "status": "PASSED", "checked_at": datetime.now(timezone.utc).isoformat(),
                "module_results": {module: {"status": "PASSED"} for module in modules}}})
        assert response.status_code == 200, response.text
        return response.json()["configuration"]["allowed_capabilities"]

    node = join()
    assert node["configuration"]["capabilities"] == []
    text = ["text_generation", "video_assembly"]
    assert beat(node["jwt"], [*text, "made_up_right"], ["text"]) == text
    # A module added later brings its rights; a module switched off on this node takes its own away.
    both = [*text, "speech_synthesis"]
    assert beat(node["jwt"], both, ["text", "audio"]) == sorted(both)
    placement = module_runtime().modules.placement
    monkeypatch.setattr(placement, "excluded", {"audio": ["auto-1"]})
    assert beat(node["jwt"], both, ["text", "audio"]) == text
    monkeypatch.setattr(placement, "excluded", {})
    # A LAB node gets nothing on its own.
    monkeypatch.setattr(placement, "nodes", {"auto-1": {"environment": "nonproduction", "isolation": "vm"}})
    assert beat(node["jwt"], both, ["text", "audio"]) == text
    monkeypatch.setattr(placement, "nodes", {})

    set_node_capabilities("auto-1", [])  # the administrator's choice, even an empty one, is final
    assert beat(node["jwt"], both, ["text", "audio"]) == []
    assert beat(join()["jwt"], both, ["text", "audio"]) == []  # joining again does not lift it
    assert next(n for n in registered_nodes() if n["node_id"] == "auto-1")["capabilities_managed"] is True
