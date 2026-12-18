"""#575 D4: LTX-2.3 ComfyUI video workflow on native ComfyUI LTXV nodes (owner decision 04.12.2026)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from adapters.comfyui import _substitute_placeholders, placeholder_values
from core.dispatcher import available_worker
from core.models import Job, JobStatus
from core.protocol.task import PROTOCOL_VERSION
from core.version import WORKER_API, application_version
from tests.media_harness import worker_probe
from core.workflows import WorkflowRegistry, workflow_min_vram_mb

ROOT = Path(__file__).resolve().parents[1]
REL = "workflows/video/ltx23-t2v.json"


def test_ltx23_workflow_is_valid_and_declares_license_vram_and_nodes():
    listed = {item["path"]: item for item in WorkflowRegistry(ROOT / "workflows").list()}
    wf = listed[REL]
    assert wf["valid"] is True and wf["errors"] == []
    assert wf["min_vram_mb"] == 32768
    assert wf["meta"]["license"] == "LTX-2 Community License"
    assert any("10M" in note for note in wf["meta"]["license_notes"])
    assert set(wf["meta"]["supported_gpu_vendors"]) == {"nvidia", "amd"}
    graph = json.loads((ROOT / REL).read_text(encoding="utf-8"))
    used = {node["class_type"] for node in graph.values()}
    assert used == set(wf["meta"]["required_nodes"])
    # Video only: the LTX audio track is never wired into the output (Vertep voices scenes itself).
    assert "audio" not in graph["18"]["inputs"]
    assert workflow_min_vram_mb(REL, ROOT / "workflows") == 32768


def test_ltx23_graph_links_point_to_existing_nodes():
    graph = json.loads((ROOT / REL).read_text(encoding="utf-8"))
    for node_id, node in graph.items():
        for value in node["inputs"].values():
            if isinstance(value, list) and len(value) == 2 and isinstance(value[1], int):
                assert value[0] in graph, f"node {node_id} links to missing node {value[0]}"


def test_ltx23_placeholders_resolve(monkeypatch):
    monkeypatch.setenv("COMFYUI_LTX_MODEL", "my-ltx.safetensors")
    monkeypatch.setenv("COMFYUI_LTX_TEXT_ENCODER", "my-gemma.safetensors")
    monkeypatch.setenv("COMFYUI_LTX_DISTILLED_LORA", "my-lora.safetensors")
    raw = json.loads((ROOT / REL).read_text(encoding="utf-8"))
    dumped = json.dumps(_substitute_placeholders(raw, placeholder_values("Світанок над Дніпром")), ensure_ascii=False)
    assert "{{" not in dumped
    for value in ("my-ltx.safetensors", "my-gemma.safetensors", "my-lora.safetensors", "Світанок над Дніпром"):
        assert value in dumped


def test_dispatcher_requires_32gb_for_ltx23():
    now = datetime.now(timezone.utc).isoformat()

    def gpu(name: str, vram: int) -> dict:
        return {
            "node_name": name, "status": "READY", "gpu_available": True,
            "vram_mb": vram, "free_vram_mb": vram, "supported_tasks": ["video"],
            "capabilities": ["video_generation"], "tested_capabilities": ["video_generation"], "last_seen": now,
            "worker_api": WORKER_API, "protocol_version": PROTOCOL_VERSION, "version": application_version(),
            "allowed_capabilities": ["video_generation"], "self_test": worker_probe({"image"}),
        }

    job = Job(job_id="job-ltx", topic="t", character_id="c1", priority=5, status=JobStatus.NEW,
              task_type="video", workflow=REL, min_vram_mb=workflow_min_vram_mb(REL, ROOT / "workflows"),
              created_at=now)
    assert available_worker([gpu("g24", 24576)], job, task_type="video") is None
    assert available_worker([gpu("g24", 24576), gpu("g48", 49152)], job, task_type="video")["node_name"] == "g48"


def test_comfyui_images_inventory_ltx23_nodes_on_nvidia_and_amd():
    graph = json.loads((ROOT / REL).read_text(encoding="utf-8"))
    for vendor in ("nvidia", "amd"):
        dockerfile = (ROOT / "docker" / f"comfyui-{vendor}" / "Dockerfile").read_text(encoding="utf-8")
        assert '"ltx23_nodes"' in dockerfile
        for node in {n["class_type"] for n in graph.values()} - {"CLIPTextEncode"}:
            assert f'"{node}"' in dockerfile, f"{node} missing in {vendor} Dockerfile"
