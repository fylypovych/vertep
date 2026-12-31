"""Modules work in the default static workflow mode (0.0.4.17 regression).

The module registry and lifecycle lived only inside the dynamic WorkflowRuntime, so a
standard installation (no WORKFLOW_DEFINITIONS_ROOT) answered the «Модулі» page with
409 «Workflow templates are not configured». Nothing is patched here: the real app,
the static mode and a Worker heartbeat with its module inventory.
"""

import pytest
from fastapi.testclient import TestClient

TOKEN = "static-mode-node-token"


@pytest.fixture
def static_core(tmp_path, monkeypatch):
    monkeypatch.delenv("WORKFLOW_DEFINITIONS_ROOT", raising=False)
    for name, value in {"VERTEP_MODULE_LIFECYCLE_ROOT": str(tmp_path / "lifecycle"),
                        "VERTEP_MODULE_PLACEMENT_FILE": str(tmp_path / "placement.json"),
                        "WORKFLOW_STATE_ROOT": str(tmp_path / "workflow-state"),
                        "VERTEP_MODULE_AUDIT_FILE": str(tmp_path / "audit.jsonl"),
                        "NODE_API_TOKEN": TOKEN}.items():
        monkeypatch.setenv(name, value)
    from core.app import app
    from core.workflow.runtime import workflow_runtime
    assert workflow_runtime() is None  # the default static pipeline
    return TestClient(app)


def test_the_module_catalog_registry_and_node_reports_work_without_dynamic_workflows(static_core, monkeypatch):
    from tests import media_harness as media
    from worker import node_role
    monkeypatch.setattr(node_role, "modular_plan", lambda: {"schema": 2, "selected_modules": ["text"]})
    from worker.migration import inventory
    beat = media.heartbeat(static_core, "text-node", capabilities=["text_generation"], vram_mb=0,
                           cpu_cores=4, ram_mb=8192, status="FREE", runtime_instance_id="text-node-1",
                           gpu_available=False, module_inventory=inventory())
    assert beat.status_code == 200, beat.text
    assert beat.json()["workflow_execution_enabled"] is False  # still the static pipeline

    catalog = static_core.get("/api/nodes/module-catalog")
    assert catalog.status_code == 200, catalog.text
    modules = {item["module_id"]: item for item in catalog.json()["modules"]}
    assert {"characters", "brands", "storyboard", "publisher", "monitoring"} <= set(modules)
    text_nodes = {node["node_id"]: node for node in modules["text"]["nodes"]}
    assert text_nodes["text-node"]["compatible_reasons"] == []

    registry = static_core.get("/api/nodes/module-registry")
    assert registry.status_code == 200, registry.text
    assert any(item.get("node_id") == "text-node" for item in registry.json().get("instances", []))
    assert static_core.get("/api/modules/ui-extensions").status_code == 200


def test_688_a_recreated_core_learns_the_modules_of_a_drained_node(static_core, monkeypatch, tmp_path):
    """The stand update to 0.0.6.75 rolled back: the node stays drained until the health
    gate passes, and the gate waited for modules only an undrained node could report."""
    from core.state import store
    from core.workflow.runtime import module_runtime
    from tests import media_harness as media
    from worker import node_role
    monkeypatch.setattr(node_role, "modular_plan", lambda: {"schema": 2, "selected_modules": ["text"]})
    from worker.migration import inventory
    monkeypatch.setenv("SYSTEM_STATE_BACKEND", "file")
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path / "update"))
    (tmp_path / "update").mkdir()

    def beat():
        response = media.heartbeat(static_core, "text-node", capabilities=["text_generation"], vram_mb=0,
                                   cpu_cores=4, ram_mb=8192, status="FREE", runtime_instance_id="text-node-1",
                                   gpu_available=False, module_inventory=inventory())
        assert response.status_code == 200, response.text

    beat()
    states = {i.module_id: i.state for i in module_runtime().modules.instances() if i.node_id == "text-node"}
    assert states
    store.workers["text-node"].update(desired_state="DRAINING", drain_operation_id="a" * 32)
    store.save_worker(store.workers["text-node"])
    module_runtime().revoke_node("text-node")  # the new CORE process starts with an empty registry
    from core.system_state import SystemState, set_system_state
    set_system_state(SystemState.UPDATING, "update", "a" * 32)
    beat()
    assert store.workers["text-node"]["status"] == "DRAINING"
    assert {i.module_id: i.state for i in module_runtime().modules.instances()
            if i.node_id == "text-node"} == states
    assert module_runtime().dispatcher.query_worker_status("text-node") is None  # still no new work
