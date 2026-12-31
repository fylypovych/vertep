import json
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from adapters.comfyui import ComfyUIAdapter
from core.dispatcher import available_worker, current_tested_capabilities
from core.version import WORKER_API
from core.models import Job, JobStatus, worker_transition_allowed
from worker.service import request_local_update, worker_self_test


def job() -> Job:
    return Job(job_id="job-1", topic="test", character_id="character", priority=5,
               status=JobStatus.NEW, created_at="2026-08-25T00:00:00+00:00")


def test_worker_and_module_self_tests_are_independent(monkeypatch, tmp_path):
    from worker import service

    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("BACKUP_ROOT", str(tmp_path))
    planned = {"schema": 2, "system_components": ["worker"],
               "selected_modules": ["image", "backup"], "capabilities": []}
    monkeypatch.setattr(service, "effective_modules", lambda *_args: {"backup", "image"})
    result = worker_self_test({"gpu_name": "Test GPU"}, ComfyUIAdapter(), plan=planned)
    assert result["status"] == "PASSED"
    assert result["module_results"]["image"]["status"] == "PASSED"
    assert result["module_results"]["backup"]["status"] == "PASSED"
    assert "role" not in result
    assert not list(tmp_path.iterdir())

    planned["selected_modules"] = []
    assert worker_self_test({}, plan=planned)["module_results"] == {}
    assert worker_self_test({}, plan={"schema": 1})["status"] == "FAILED"


def _image_receipt(now):
    return {"status": "PASSED", "checked_at": now.isoformat(),
            "module_results": {"image": {"status": "PASSED"}}}


def test_dispatch_requires_successful_self_test(monkeypatch):
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    now = datetime.now(timezone.utc)
    base = {"worker_api": WORKER_API, "node_name": "gpu-01", "status": "FREE", "last_seen": now.isoformat(),
            "vram_mb": 16000, "capabilities": ["image_generation"], "allowed_capabilities": ["image_generation"], "supported_workflows": ["*"]}
    assert available_worker([base], job()) is None
    base["self_test"] = _image_receipt(now)
    base["tested_capabilities"] = ["image_generation"]
    assert available_worker([base], job())["node_name"] == "gpu-01"


def test_attestation_expires_and_cannot_add_capabilities(monkeypatch):
    monkeypatch.setenv("WORKER_SELF_TEST_MAX_AGE_SECONDS", "60")
    now = datetime.now(timezone.utc)
    worker = {"worker_api": WORKER_API, "capabilities": ["image_generation"], "allowed_capabilities": ["image_generation"],
              "tested_capabilities": ["image_generation", "publishing"],
              "self_test": _image_receipt(now)}
    assert current_tested_capabilities(worker, now) == {"image_generation"}
    worker["self_test"]["checked_at"] = (now - timedelta(seconds=61)).isoformat()
    assert not current_tested_capabilities(worker, now)


def test_unconfirmed_capabilities_are_not_dispatchable(monkeypatch):
    """Missing tested_capabilities must not fall back to declared capabilities."""
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    now = datetime.now(timezone.utc)
    worker = {"worker_api": WORKER_API, "capabilities": ["image_generation", "video_generation"],
              "allowed_capabilities": ["image_generation"],
              "self_test": _image_receipt(now)}
    worker["self_test"]["module_results"] = {}
    assert current_tested_capabilities(worker, now) == set()
    # A module proof keeps only the capability the administrator actually enabled.
    worker["self_test"] = _image_receipt(now)
    assert current_tested_capabilities(worker, now) == {"image_generation"}
    assert "video_generation" not in current_tested_capabilities(worker, now)


def test_dispatch_respects_runtime_status(monkeypatch):
    """The durable self-test runtime_status gates dispatch when present."""
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    now = datetime.now(timezone.utc)
    base = {"worker_api": WORKER_API, "node_name": "gpu-01", "status": "FREE", "last_seen": now.isoformat(),
            "vram_mb": 16000, "capabilities": ["image_generation"], "allowed_capabilities": ["image_generation"], "supported_workflows": ["*"],
            "self_test": _image_receipt(now),
            "tested_capabilities": ["image_generation"]}
    # A node whose durable self-test outcome is not ready is never selected.
    offline = {**base, "runtime_status": "OFFLINE"}
    assert available_worker([offline], job()) is None
    pending = {**base, "runtime_status": "PENDING_SELF_TEST"}
    assert available_worker([pending], job()) is None
    # A runtime-ready node (or a record without the field) is selected.
    online = {**base, "runtime_status": "ONLINE"}
    assert available_worker([online], job())["node_name"] == "gpu-01"


def test_worker_state_machine_rejects_privilege_transitions():
    assert worker_transition_allowed("READY", "BUSY")
    assert worker_transition_allowed("ONLINE", "READY")
    assert not worker_transition_allowed("QUARANTINED", "READY")
    assert not worker_transition_allowed("REVOKED", "READY")


def test_scheduler_scores_healthy_candidates(monkeypatch):
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    now = datetime.now(timezone.utc)
    attestation = _image_receipt(now)
    common = {"worker_api": WORKER_API, "status": "READY", "last_seen": now.isoformat(),
              "capabilities": ["image_generation"], "allowed_capabilities": ["image_generation"], "tested_capabilities": ["image_generation"],
              "supported_workflows": ["*"], "self_test": attestation}
    busy_gpu = {**common, "node_name": "gpu-busy", "vram_mb": 24000,
                "free_vram_mb": 8000, "gpu_load": 90}
    idle_gpu = {**common, "node_name": "gpu-idle", "vram_mb": 16000,
                "free_vram_mb": 12000, "gpu_load": 10}
    assert available_worker([busy_gpu, idle_gpu], job())["node_name"] == "gpu-idle"


def test_dispatch_requires_the_requested_module_to_pass(monkeypatch):
    """A Worker check and an unrelated successful test cannot authorize image work."""
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    now = datetime.now(timezone.utc)
    worker = {"worker_api": WORKER_API, "node_name": "image-01", "node_id": "image-01", "status": "FREE",
              "last_seen": now.isoformat(), "vram_mb": 16000,
              "capabilities": ["image_generation"], "allowed_capabilities": ["image_generation"], "supported_workflows": ["*"],
              "self_test": _image_receipt(now),
              "tested_capabilities": ["image_generation"], "runtime_status": "ONLINE"}
    worker["self_test"]["module_results"]["image"]["status"] = "FAILED"
    worker["self_test"]["module_results"]["backup"] = {"status": "PASSED"}
    assert available_worker([worker], job()) is None
    worker["self_test"]["module_results"]["image"]["status"] = "PASSED"
    assert available_worker([worker], job())["node_name"] == "image-01"


def test_coordinated_update_request_is_idempotent(monkeypatch, tmp_path):
    request_root = tmp_path / "update" / "requests"
    monkeypatch.setenv("UPDATE_REQUEST_DIR", str(request_root))
    request_local_update("1.2.3")
    request_local_update("1.2.3")
    assert len(list(request_root.glob("*.json"))) == 1
    assert (request_root.parent / "worker-update-target").read_text() == "1.2.3"


def test_rollback_request_is_idempotent(monkeypatch, tmp_path):
    request_root = tmp_path / "update" / "requests"
    monkeypatch.setenv("UPDATE_REQUEST_DIR", str(request_root))
    request_local_update("1.1.0", action="rollback")
    request_local_update("1.1.0", action="rollback")
    request = json.loads(next(request_root.glob("*.json")).read_text())
    assert request["action"] == "rollback"
    assert len(list(request_root.glob("*.json"))) == 1


def test_claim_guard_excludes_disabled_restarting_revoked(monkeypatch):
    """Workers with DISABLED/RESTARTING/REVOKED desired_state must not claim tasks."""
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    now = datetime.now(timezone.utc)
    attestation = _image_receipt(now)
    for state in ("DISABLED", "RESTARTING", "REVOKED"):
        worker = {"worker_api": WORKER_API, "node_name": f"gpu-{state}", "status": "OFFLINE", "last_seen": now.isoformat(),
                  "vram_mb": 16000, "capabilities": ["image_generation"], "allowed_capabilities": ["image_generation"],
                  "tested_capabilities": ["image_generation"], "supported_workflows": ["*"],
                  "self_test": attestation, "desired_state": state}
        assert available_worker([worker], job()) is None


def test_worker_keeps_last_confirmed_provider_config(monkeypatch, tmp_path):
    from core.provider_switch import provider_config_revision
    from worker import service

    monkeypatch.setenv("VERTEP_LLM_PROVIDER", "ollama")
    monkeypatch.setattr(service, "_PROVIDER_CONFIG_REVISION", "")
    monkeypatch.setattr(service, "_PROVIDER_ACTIVATION_ERROR", False)
    monkeypatch.setattr(service, "_executor_resolves", lambda _, value: value != "unsupported")
    snapshot = tmp_path / "worker-provider-config.json"

    def update(config):
        service._sync_provider_config({"provider_config": config,
                                       "provider_config_revision": provider_config_revision(config)}, snapshot)

    accepted = {"VERTEP_LLM_PROVIDER": "openai"}
    update(accepted)
    assert service._provider_snapshot(snapshot) == {"config": accepted, "revision": provider_config_revision(accepted)}
    if os.name == "posix":
        assert stat.S_IMODE(snapshot.stat().st_mode) == 0o600

    update({"VERTEP_LLM_PROVIDER": "unsupported"})
    assert service._provider_snapshot(snapshot)["config"] == accepted
    assert service.executor_provider_config()["VERTEP_LLM_PROVIDER"] == "openai"

    snapshot.write_text(json.dumps({"config": accepted, "revision": "invalid"}))
    assert service._provider_snapshot(snapshot) == {}


def test_required_module_failure_is_not_reported_as_passed(monkeypatch):
    from worker import service
    plan = {"schema": 2, "system_components": ["worker"],
            "selected_modules": ["image"], "capabilities": []}
    monkeypatch.setattr(service, "effective_modules", lambda *_: {"image"})
    def fail(*_):
        raise TimeoutError("cold checkpoint timed out")
    monkeypatch.setattr(service, "_probe_module", fail)
    receipt = service.worker_self_test({"gpu_available": True}, plan=plan)
    assert receipt["module_results"]["image"]["status"] == "FAILED"
    assert receipt["status"] == "DEGRADED"
    assert "image" in receipt["error"]


def test_failed_module_stops_only_its_own_tasks():
    now = datetime.now(timezone.utc)
    worker = {"worker_api": WORKER_API, "status": "READY", "last_seen": now.isoformat(),
              "capabilities": ["text_generation", "image_generation"],
              "allowed_capabilities": ["text_generation", "image_generation"],
              "self_test": {"status": "DEGRADED", "checked_at": now.isoformat(), "module_results": {
                  "text": {"status": "PASSED"}, "image": {"status": "FAILED"}}}}
    assert current_tested_capabilities(worker, now) == {"text_generation"}
    worker["self_test"]["status"] = "FAILED"  # the Worker itself is broken: nothing runs
    assert current_tested_capabilities(worker, now) == set()


def test_gpu_p_uses_matching_cuda_allocator_and_gates_dispatch(monkeypatch):
    from worker import service
    import subprocess
    import httpx

    monkeypatch.setenv("COMFYUI_URL", "http://comfyui:8188")
    monkeypatch.delenv("CUDA_VERSION", raising=False)
    def run(args, **_):
        stdout = ("NVIDIA GeForce RTX 3060 Laptop GPU, 6144, 578, 51, 12, 550.54.14, 8.6"
                  if len(args) > 1 else "CUDA Version: 13.0")
        return subprocess.CompletedProcess(args, 0, stdout=stdout)
    monkeypatch.setattr(service.subprocess, "run", run)
    device = {"type": "cuda", "name": "cuda:0 NVIDIA GeForce RTX 3060 Laptop GPU : cudaMallocAsync",
              "vram_total": 6144*1048576, "vram_free": 4466*1048576}
    def stats(url, **_):
        return httpx.Response(200, json={"devices": [device]}, request=httpx.Request("GET", url))
    monkeypatch.setattr(service.httpx, "get", stats)
    metrics = service.gpu_info()
    assert metrics["free_vram_mb"] == metrics["gpus"][0]["free_vram_mb"] == 4466
    assert metrics["cuda_version"] == "13.0"
    now = datetime.now(timezone.utc)
    worker = {**metrics, "worker_api": WORKER_API, "node_name": "gpu-01", "status": "READY",
              "last_seen": now.isoformat(), "capabilities": ["image_generation"],
              "allowed_capabilities": ["image_generation"], "supported_workflows": ["*"],
              "self_test": _image_receipt(now), "tested_capabilities": ["image_generation"]}
    assert available_worker([worker], job(), min_vram_mb=4096)
    assert not available_worker([worker], job(), min_vram_mb=5000)
    device["name"] = "cuda:0 another GPU"
    assert service.gpu_info()["free_vram_mb"] == 578
    device["name"] = "cuda:0 NVIDIA GeForce RTX 3060 Laptop GPU"
    device["vram_free"] = 7000*1048576
    assert service.gpu_info()["free_vram_mb"] == 578


def test_comfyui_light_probe_does_not_change_default_workflow(monkeypatch):
    from adapters.comfyui import ComfyUIAdapter
    import httpx

    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("WORKFLOWS_ROOT", str(Path("workflows").resolve()))
    adapter = ComfyUIAdapter()
    sent = []
    monkeypatch.setattr(adapter, "submit", lambda workflow: sent.append(workflow) or {"prompt_id": "p"})
    monkeypatch.setattr(adapter, "wait_for_result", lambda _id, _timeout: {"outputs": {"1": {
        "images": [{"filename": "test.png"}]}}})
    monkeypatch.setattr("adapters.comfyui.httpx.get", lambda *_, **__: httpx.Response(
        200, content=b"image" * 10, request=httpx.Request("GET", "http://comfyui/view")))
    adapter.generate_self_test("workflows/image/demo.json")
    adapter.generate_output("workflows/image/demo.json", "ordinary")
    assert sent[0]["3"]["inputs"]["steps"] == 2
    assert sent[0]["5"]["inputs"]["width"] == 512
    assert sent[1]["3"]["inputs"]["steps"] == 20


@pytest.mark.parametrize("probe_status", ["PASSED", "DEGRADED"])
@pytest.mark.parametrize("core_state", ["READY", "OFFLINE", "DRAINING", "ERROR", "UPDATING"])
@pytest.mark.parametrize("cold_probe", [True, False])
def test_slow_probe_keeps_real_worker_loop_heartbeating(monkeypatch, tmp_path, core_state, probe_status, cold_probe):
    import copy
    import threading
    from types import SimpleNamespace
    from worker import service, application_supervisor, module_runtime
    from core.api.workers import _pending_self_test_transition

    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    beats = []
    claims = []
    pauses = 0
    rejected = []
    calls = 0
    enrolled = threading.Event()

    def probe(*_):
        nonlocal calls
        calls += 1
        assert enrolled.is_set(), "cold probe must not block enrollment"
        if cold_probe or calls > 1:
            started.set()
            try:
                assert release.wait(5)
            finally:
                finished.set()
        return {"status": probe_status, "module_results": {"image": {"status": "PASSED"}}}

    class Client:
        def __init__(self, **_):
            self.headers = {}
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def post(self, url, json):
            if url.endswith("/heartbeat"):
                if not worker_transition_allowed(core_state, json["status"]) and not _pending_self_test_transition(core_state, json):
                    rejected.append(json["status"])
                    detail = f"Illegal worker state transition: {core_state} -> {json['status']}"
                    return service.httpx.Response(409, json={"detail": detail},
                                                  request=service.httpx.Request("POST", url))
                if started.is_set():
                    beats.append(copy.deepcopy(json))
                    assert not finished.is_set()
            elif url.endswith("/claim"):
                claims.append(url)
            return SimpleNamespace(status_code=200, json=lambda: {
                "configuration": {"allowed_capabilities": ["image_generation"]}},
                raise_for_status=lambda: None)

    class StopLoop(BaseException):
        pass

    def pause(_):
        nonlocal pauses
        pauses += 1
        if len(beats) >= 3 or pauses >= 50:
            raise StopLoop()
        threading.Event().wait(0.01)

    monkeypatch.setenv("CORE_ADDRESS", "http://localhost:8080")
    monkeypatch.setenv("NODE_CONFIG_PATH", str(tmp_path / "node.json"))
    # #700: the actual Worker entry-point reports its running version even
    # without VERTEP_VERSION, including during a PENDING self-test.
    if cold_probe:
        monkeypatch.setenv("VERTEP_VERSION", "0.0.6.71")
        expected_version = "0.0.6.71"
    else:
        monkeypatch.delenv("VERTEP_VERSION", raising=False)
        monkeypatch.setenv("VERTEP_ROOT", str(tmp_path))
        (tmp_path / "VERSION").write_text("0.0.6.72\n", encoding="utf-8")
        expected_version = "0.0.6.72"
    monkeypatch.setenv("SELF_TEST_INTERVAL_SECONDS", "0")
    monkeypatch.setattr(service, "gpu_info", lambda: {
        "gpu_available": True, "gpu_name": "GPU", "vram_mb": 6144})
    monkeypatch.setattr(service, "worker_self_test", probe)
    monkeypatch.setattr(service, "enroll", lambda *_: enrolled.set() or "test-token")
    monkeypatch.setattr(service, "renew_if_needed", lambda *_: "test-token")
    monkeypatch.setattr(service, "refresh_node_token", lambda *_: "test-token")
    monkeypatch.setattr(service, "text_model_catalog", lambda: [])
    monkeypatch.setattr(service, "detect_hardware_capabilities", lambda *_: ["image_generation"])
    monkeypatch.setattr(service, "read_synced_allowed_capabilities", lambda *_: ["image_generation"])
    monkeypatch.setattr(service, "save_synced_node_config", lambda *_, **__: None)
    monkeypatch.setattr(service, "module_probe_names", lambda: {"image"})
    monkeypatch.setattr(module_runtime, "inventory", lambda: [])
    monkeypatch.setattr(application_supervisor, "enabled", lambda: False)
    monkeypatch.setattr(service.httpx, "Client", Client)
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: 100.0, sleep=pause))
    try:
        with pytest.raises(StopLoop):
            service.main()
        assert len(beats) == 3
        assert all(beat["version"] == expected_version for beat in beats)
        if cold_probe:
            assert all(beat["status"] == "SELF_TESTING" and beat["self_test"]["status"] == "PENDING" for beat in beats)
            assert not rejected
        else:
            # A repeated probe keeps the last receipt, so the node stays healthy and dispatchable.
            assert all(beat["self_test"]["status"] == probe_status for beat in beats)
            assert all(beat["status"] == ("BUSY" if core_state == "READY" else "READY") for beat in beats)
        assert not claims
    finally:
        release.set()
        assert finished.wait(2)


def test_failed_module_is_probed_again_soon_and_then_less_often(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from worker import application_supervisor, module_runtime, service

    clock, probes = [0.0], []

    class StopLoop(BaseException):
        pass

    class Now:
        """Run the probe inline: only its schedule is under test."""
        def __init__(self, *_, **__):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def submit(self, function, *args):
            result = function(*args)
            return SimpleNamespace(done=lambda: True, result=lambda: result)

    def probe(*_):
        probes.append(clock[0])
        if len(probes) == 6:
            raise StopLoop()
        failed = len(probes) <= 4
        return {"status": "DEGRADED" if failed else "PASSED", "evidence": {},
                "module_results": {"image": {"status": "FAILED" if failed else "PASSED"}}}

    def sleep(_):
        clock[0] += 1
        assert clock[0] < 2000

    class Client:
        def __init__(self, **_):
            self.headers = {}
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def post(self, *_, **__):
            return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: {
                "configuration": {"allowed_capabilities": []}})

    monkeypatch.setenv("CORE_ADDRESS", "http://localhost:8080")
    monkeypatch.setenv("NODE_CONFIG_PATH", str(tmp_path / "node.json"))
    monkeypatch.setenv("SELF_TEST_INTERVAL_SECONDS", "100")
    for name, value in {
            "gpu_info": lambda: {"gpu_available": False}, "worker_self_test": probe,
            "enroll": lambda *_: "token", "renew_if_needed": lambda *_: "token",
            "refresh_node_token": lambda *_: "token", "text_model_catalog": lambda: [],
            "detect_hardware_capabilities": lambda *_: [], "read_synced_allowed_capabilities": lambda *_: [],
            "save_synced_node_config": lambda *_, **__: None, "module_probe_names": lambda: {"image"},
            "idle_comfyui_cleanup_applicable": lambda: False, "ThreadPoolExecutor": Now,
            "time": SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep)}.items():
        monkeypatch.setattr(service, name, value)
    monkeypatch.setattr(module_runtime, "inventory", lambda: [])
    monkeypatch.setattr(application_supervisor, "enabled", lambda: False)
    monkeypatch.setattr(service.httpx, "Client", Client)
    with pytest.raises(StopLoop):
        service.main()
    gaps = [later - earlier for earlier, later in zip(probes, probes[1:])]
    assert [round(gap / 5) * 5 for gap in gaps] == [15, 30, 60, 100, 100], gaps
