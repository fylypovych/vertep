"""Issue #671: Worker does not reuse an abandoned GPU prompt or fake cached VRAM."""
from datetime import datetime, timezone
from types import SimpleNamespace
import subprocess

import httpx
import pytest

from adapters.comfyui import ComfyUIAdapter, PromptCancelledError
from adapters.providers import DefaultComputeProvider, get_providers
from core.dispatcher import available_worker
from core.models import Job, JobStatus
from core.version import WORKER_API
from worker import model_memory, role_executor, service


def response(method, url, payload=None, status=200):
    return httpx.Response(status, json=payload, request=httpx.Request(method, url))


@pytest.fixture
def backend(monkeypatch):
    state = {"running": [], "pending": [], "free": 1493, "fail_queue": False,
             "fail_free": False, "delayed_free": False, "posts": []}
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("COMFYUI_URL", "http://comfyui:8188")
    monkeypatch.delenv("VERTEP_COMPUTE_PROVIDER", raising=False)
    monkeypatch.setattr(model_memory, "effective_modules", lambda: {"image"})
    monkeypatch.setattr(model_memory.time, "sleep", lambda _: None)
    monkeypatch.setattr(service.subprocess, "run", lambda args, **_: subprocess.CompletedProcess(
        args, 0, stdout=("NVIDIA GeForce RTX 3060 Laptop GPU, 6144, 578, 51, 12, 550.54.14, 8.6"
                         if len(args) > 1 else "CUDA Version: 13.0")))

    def get(url, **_):
        if url.endswith("/queue"):
            if state["fail_queue"]:
                raise httpx.ConnectError("queue unavailable")
            return response("GET", url, {"queue_running": state["running"],
                                         "queue_pending": state["pending"]})
        if url.endswith("/system_stats"):
            device = {"type": "cuda", "name": "cuda:0 NVIDIA GeForce RTX 3060 Laptop GPU",
                      "vram_total": 6144 * 1048576, "vram_free": state["free"] * 1048576}
            return response("GET", url, {"devices": [device]})
        raise AssertionError(url)

    def post(url, json, **_):
        state["posts"].append((url.rsplit("/", 1)[-1], json))
        if url.endswith("/free"):
            assert not state["running"] and not state["pending"]
            if state["fail_free"]:
                return response("POST", url, {}, 503)
            if not state["delayed_free"]:
                state["free"] = 4466
        elif url.endswith("/queue"):
            state["pending"] = [p for p in state["pending"] if p[1] not in json["delete"]]
        else:
            raise AssertionError(url)
        return response("POST", url, {})

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(httpx, "post", post)
    return state


def worker():
    now = datetime.now(timezone.utc)
    return {**service.gpu_info(), "worker_api": WORKER_API, "node_name": "gpu-01", "status": "READY",
            "last_seen": now.isoformat(), "capabilities": ["image_generation"],
            "allowed_capabilities": ["image_generation"], "supported_workflows": ["*"],
            "self_test": {"status": "PASSED", "checked_at": now.isoformat(),
                          "module_results": {"image": {"status": "PASSED"}}}}


def job(job_id):
    return Job(job_id=job_id, topic="test", character_id="character", priority=5,
               status=JobStatus.NEW, created_at="2026-08-25T00:00:00+00:00")


def test_small_gpu_claims_second_scene_and_next_job_after_real_remeasurement(backend):
    first = worker()
    assert first["free_vram_mb"] == 1493
    assert available_worker([first], job("scene-two"), task_type="image", min_vram_mb=4096) is None
    assert model_memory.release_idle_comfyui()
    assert backend["posts"] == [("free", {"unload_models": True, "free_memory": True})]
    second = worker()
    assert second["free_vram_mb"] == second["gpus"][0]["free_vram_mb"] == 4466
    assert available_worker([second], job("scene-two"), task_type="image", min_vram_mb=4096)
    backend["free"] = 1493  # scene-two completes and loads the cache again
    assert model_memory.release_idle_comfyui()
    assert available_worker([worker()], job("next-job"), task_type="image", min_vram_mb=4096)


@pytest.mark.parametrize("queue", ["running", "pending"])
def test_idle_cleanup_defers_when_a_neighbour_owns_work(backend, queue):
    backend[queue] = [[1, "other"]]
    assert not model_memory.release_idle_comfyui()
    assert backend["posts"] == []
    assert service.gpu_info()["free_vram_mb"] == 1493
    backend[queue] = []
    assert model_memory.release_idle_comfyui()


def test_failed_free_or_queue_probe_never_fabricates_memory(backend, caplog):
    backend["fail_queue"] = True
    assert not model_memory.release_idle_comfyui()
    assert backend["posts"] == []
    backend.update(fail_queue=False, fail_free=True)
    assert not model_memory.release_idle_comfyui()
    assert "Idle ComfyUI memory release failed" in caplog.text
    assert service.gpu_info()["free_vram_mb"] == 1493
    assert available_worker([worker()], job("scene-two"), task_type="image", min_vram_mb=4096) is None
    backend["fail_free"] = False
    assert model_memory.release_idle_comfyui()


def test_drains_only_own_running_prompt_before_next_lease(backend):
    adapter = ComfyUIAdapter()
    provider = DefaultComputeProvider(adapter)
    task = {"task": "image", "task_id": "t", "job_id": "j", "cancelled": True}
    adapter.current_prompt_id = "mine"
    backend.update(running=[[0, "mine"]], pending=[[1, "other"]])
    assert not provider.cancel()
    assert not service._cancelled_compute_drained(provider, task)
    backend["fail_queue"] = True
    assert not service._cancelled_compute_drained(provider, task)
    backend.update(fail_queue=False, running=[])
    assert service._cancelled_compute_drained(provider, task)
    # Own prompt is gone, but cache reclamation still respects the other job.
    assert not model_memory.release_idle_comfyui()
    assert backend["posts"] == []
    backend["pending"] = []
    assert model_memory.release_idle_comfyui()
    assert backend["posts"] == [("free", {"unload_models": True, "free_memory": True})]


def test_cancel_before_prompt_exists_is_retried_after_submission(monkeypatch, backend):
    adapter = ComfyUIAdapter()
    provider = DefaultComputeProvider(adapter)
    task = {"task": "image", "task_id": "t", "job_id": "j"}
    monkeypatch.setattr(service, "renew_active_task", lambda *args: [{"task_id": "t"}])
    monkeypatch.setattr("worker.gpu_routing.cancel", lambda _: False)
    service._renew_running_task(None, "core", "node", provider, task)
    assert task["cancelled"]
    assert adapter.current_prompt_id is None
    adapter.current_prompt_id = "late-prompt"
    backend["pending"] = [[0, "late-prompt"], [1, "other"]]
    service._renew_running_task(None, "core", "node", provider, task)
    assert backend["pending"] == [[1, "other"]]
    assert backend["posts"] == [("queue", {"delete": ["late-prompt"]})]


def test_late_success_is_fenced_even_after_view_download(monkeypatch):
    task = {"task": "image", "kind": "image_storyboard", "job_id": "j", "task_id": "t"}
    monkeypatch.setattr(service, "make_room", lambda _: None)

    def run(_):
        task["cancelled"] = True
        return [{"filename": "late.png", "kind": "image", "data_base64": "data"}]

    monkeypatch.setattr(service, "execute_role_task", run)
    result = service.execute_task(None, task, "node")
    assert result["cancelled"] and not result["success"]
    assert "artifacts" not in result and "image_base64" not in result
    assert not service._fence_task_result({"node_name": "node", "success": True,
                                           "artifacts": ["late"]}, task)["success"]


def test_cancelled_multiscene_executor_never_submits_next_prompt(monkeypatch):
    task = {"task": "image", "job_id": "j", "task_id": "t", "script": {"scenes": [{}, {}]}}
    calls = []

    def generate(*args):
        calls.append(args)
        task["cancelled"] = True
        return b"data", "late.png", "image"

    monkeypatch.setattr(get_providers(), "compute", lambda: SimpleNamespace(generate_output=generate))
    monkeypatch.setattr(role_executor, "_fetch_character_references", lambda _: [])
    with pytest.raises(PromptCancelledError):
        role_executor.execute_image(task)
    assert len(calls) == 1


def test_accepted_but_delayed_free_retries_until_measured_capacity(backend):
    backend["delayed_free"] = True
    metrics, complete = service._cleanup_comfyui_metrics(service.gpu_info(), 4096)
    assert not complete
    assert metrics["free_vram_mb"] == 1493
    backend["delayed_free"] = False
    metrics, complete = service._cleanup_comfyui_metrics(metrics, 4096)
    assert complete and metrics["free_vram_mb"] == 4466
    assert len(backend["posts"]) == 2


def test_worker_loop_waits_for_own_prompt_and_fences_late_success(monkeypatch, tmp_path, backend):
    import threading
    from tests.test_issues_404_414_416_followup import FakeCore, _LoopTime, _Stop

    started = threading.Event()
    core = FakeCore(409, 200, started)
    adapter = ComfyUIAdapter()
    provider = DefaultComputeProvider(adapter)
    backend["running"] = [[0, "mine"]]
    cancelled_payloads = []
    real_post = core.post

    def post(url, json=None, **kwargs):
        if url.endswith("/api/tasks/result"):
            assert not backend["running"]
            cancelled_payloads.append(json)
        return real_post(url, json=json, **kwargs)

    core.post = post

    def execute(_provider, task, node):
        adapter.current_prompt_id = "mine"
        started.set()
        return {"job_id": task["job_id"], "task_id": task["task_id"],
                "node_name": node, "success": True, "artifacts": ["late"]}

    ticks = []
    wait_ticks = []

    def sleep(_):
        ticks.append(1)
        if core.claims == 1 and not cancelled_payloads:
            assert started.wait(5)
            assert "/api/tasks/result" not in core.calls
            wait_ticks.append(1)
            if len(wait_ticks) == 3:
                backend["running"] = []
        if len(ticks) > 10:
            raise _Stop

    monkeypatch.setenv("CORE_ADDRESS", "http://core")
    monkeypatch.setenv("NODE_NAME", "n")
    monkeypatch.setenv("NODE_CONFIG_PATH", str(tmp_path / "node.json"))
    monkeypatch.setenv("WORKER_REQUIRE_GPU", "false")
    monkeypatch.setattr(service.httpx, "Client", core)
    monkeypatch.setattr(service, "time", _LoopTime(sleep))
    monkeypatch.setattr(service, "execute_task", execute)
    monkeypatch.setattr(service, "worker_self_test", lambda *a, **k: {"status": "PASSED", "module_results": {}})
    monkeypatch.setattr(service, "module_probe_names", lambda: [])
    monkeypatch.setattr(service, "detect_hardware_capabilities", lambda *a: ["image_generation"])
    monkeypatch.setattr(service, "supported_tasks", lambda: ["image"])
    monkeypatch.setattr(service, "enroll", lambda *a: "token")
    monkeypatch.setattr(service, "renew_if_needed", lambda *a: "token")
    monkeypatch.setattr(service, "text_model_catalog", lambda: [])
    monkeypatch.setattr(service, "host_metrics", lambda: {})
    monkeypatch.setattr(get_providers(), "compute", lambda: provider)
    monkeypatch.setattr("worker.gpu_routing.cancel", lambda _task: False)
    with pytest.raises(_Stop):
        service.main()
    assert len(wait_ticks) == 3 and core.claims >= 2
    assert len(cancelled_payloads) == 1
    assert cancelled_payloads[0]["cancelled"] and not cancelled_payloads[0]["success"]
    assert "artifacts" not in cancelled_payloads[0]
    assert backend["posts"] == [("free", {"unload_models": True, "free_memory": True})]


def test_dynamic_workflow_executor_sees_live_task_cancellation(monkeypatch):
    task = {"task": "image", "job_id": "j", "task_id": "t", "architecture_workflow": True}
    monkeypatch.setattr(service, "make_room", lambda _: None)
    monkeypatch.setattr("worker.workflow_inputs.prepare_workflow_task", lambda raw: dict(raw))

    def run(prepared):
        task["cancelled"] = True
        assert prepared["cancelled"] is True
        return [{"filename": "late.png", "kind": "image", "data_base64": "data"}]

    monkeypatch.setattr(service, "execute_role_task", run)
    assert service.execute_task(None, task, "node")["cancelled"]
