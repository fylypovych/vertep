from types import SimpleNamespace
import subprocess

import httpx
import pytest


@pytest.mark.parametrize("system,expected,source", [
    ({"cuda_version":"12.8"}, "12.8", "comfyui"),
    ({"pytorch_version":"2.7.0+cu128"}, "12.8", "comfyui_pytorch_build"),
    ({}, None, "driver_max"),
])
def test_cuda_runtime_and_driver_ceiling_are_distinct(monkeypatch, system, expected, source):
    from worker import service
    monkeypatch.delenv("CUDA_VERSION", raising=False)
    monkeypatch.setenv("COMFYUI_URL", "http://comfyui:8188")
    monkeypatch.delenv("VERTEP_COMPUTE_PROVIDER", raising=False)
    def run(args, **_):
        stdout = ("NVIDIA RTX, 6144, 578, 51, 12, 550.54.14, 8.6"
                  if len(args) > 1 else "CUDA Version: 13.0")
        return subprocess.CompletedProcess(args, 0, stdout=stdout)
    monkeypatch.setattr(service.subprocess, "run", run)
    device = {"type":"cuda","name":"cuda:0 NVIDIA RTX : cudaMallocAsync",
              "vram_total":6144*1048576,"vram_free":4466*1048576}
    monkeypatch.setattr(service.httpx,"get",lambda url, **_: httpx.Response(
        200, json={"system":system,"devices":[device]},request=httpx.Request("GET",url)))
    metrics = service.gpu_info()
    assert metrics["free_vram_mb"] == 4466
    assert metrics["cuda_runtime_version"] == expected
    assert metrics["cuda_driver_max_version"] == "13.0"
    assert metrics["cuda_version"] == (expected or "13.0")
    assert metrics["cuda_version_source"] == source


def test_new_telemetry_survives_heartbeat_model():
    from core.models import WorkerHeartbeat
    model = WorkerHeartbeat(node_name="gpu-01", gpu_available=True, cuda_version="12.8",
                            cuda_runtime_version="12.8", cuda_driver_max_version="13.0",
                            cuda_version_source="comfyui")
    dumped = model.model_dump()
    assert dumped["cuda_runtime_version"] == "12.8"
    assert dumped["cuda_driver_max_version"] == "13.0"


def test_list_and_detail_update_cuda_of_previously_enrolled_node(monkeypatch):
    from core.api import nodes as api
    record = {"node_id":"gpu-01","hardware":{"cuda_version":"unknown","other":"keep"}}
    live = {"node_name":"gpu-01","status":"READY","gpu_available":True,
            "cuda_version":"12.8","cuda_runtime_version":"12.8","cuda_driver_max_version":"13.0",
            "cuda_version_source":"comfyui"}
    monkeypatch.setattr(api, "registered_nodes", lambda:[record])
    monkeypatch.setattr(api, "workers", lambda:[live])
    monkeypatch.setattr(api.store, "load_workers", lambda:[live])
    monkeypatch.setattr("core.workflow.runtime.module_runtime",lambda:None)
    monkeypatch.setattr("core.local_node.is_core_local_node",lambda _:False)
    for result in (api.nodes()[0], api.node_detail("gpu-01")):
        assert result["hardware"] == {"cuda_version":"12.8","other":"keep",
                                      "cuda_runtime_version":"12.8","cuda_driver_max_version":"13.0",
                                      "cuda_version_source":"comfyui"}
        assert result["runtime"]["cuda_version"] == "12.8"
    assert record["hardware"] == {"cuda_version":"unknown","other":"keep"}
    live["cuda_version"] = "unknown"
    assert api.nodes()[0]["hardware"]["cuda_version"] == "unknown"


def test_pending_probe_does_not_display_previous_online_status(monkeypatch):
    from core.api import nodes as api
    record = {"node_id":"gpu-01", "hardware":{}, "runtime_status":"ONLINE"}
    live = {"node_name":"gpu-01", "status":"SELF_TESTING", "self_test":{"status":"PENDING"}}
    monkeypatch.setattr(api, "registered_nodes", lambda:[record])
    monkeypatch.setattr(api, "workers", lambda:[live])
    monkeypatch.setattr(api.store, "load_workers", lambda:[live])
    monkeypatch.setattr("core.workflow.runtime.module_runtime",lambda:None)
    monkeypatch.setattr("core.local_node.is_core_local_node",lambda _:False)
    assert api.nodes()[0]["runtime_status"] == "PENDING_SELF_TEST"
    assert api.node_detail("gpu-01")["runtime_status"] == "PENDING_SELF_TEST"
    for state in ("REVOKED", "QUARANTINED", "OFFLINE"):
        live["status"] = state
        record["runtime_status"] = state
        assert api.nodes()[0]["runtime_status"] == state
        assert api.node_detail("gpu-01")["runtime_status"] == state
