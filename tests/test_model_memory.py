import httpx
import pytest

from worker import model_memory, service


@pytest.fixture
def calls(monkeypatch):
    seen = []
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("OLLAMA_URL", "http://ollama:11434")
    monkeypatch.setenv("COMFYUI_URL", "http://comfyui:8188")
    monkeypatch.delenv("VERTEP_LLM_PROVIDER", raising=False)
    monkeypatch.delenv("VERTEP_PRIVATE_CHARACTER_OLLAMA", raising=False)
    monkeypatch.setattr(model_memory, "effective_modules", lambda: {"text", "image"})
    monkeypatch.setattr(model_memory, "_comfyui_loaded", True)
    monkeypatch.setattr(model_memory.time, "sleep", lambda _seconds: None)

    def post(url, **kwargs):
        seen.append((url, kwargs["json"]))
        return httpx.Response(200, request=httpx.Request("POST", url))

    def get(url, **_kwargs):
        payload = ({"queue_running": [], "queue_pending": []} if url.endswith("/queue")
                   else {"models": [{"name": "aya-expanse:8b"}]})
        return httpx.Response(200, json=payload, request=httpx.Request("GET", url))

    monkeypatch.setattr(model_memory.httpx, "post", post)
    monkeypatch.setattr(model_memory.httpx, "get", get)
    return seen


FREE = ("http://comfyui:8188/free", {"unload_models": True, "free_memory": True})
UNLOAD = ("http://ollama:11434/api/generate", {"model": "aya-expanse:8b", "keep_alive": 0})


def test_only_one_engine_keeps_models(calls):
    for engine in ("text", "text", "image", "text"):
        model_memory.make_room(engine)
    # The second text in a row has nothing to release.
    assert calls == [FREE, UNLOAD, FREE]


def test_single_engine_node_and_cloud_text_release_nothing(calls, monkeypatch):
    monkeypatch.setenv("VERTEP_LLM_PROVIDER", "openai")
    model_memory.make_room("text")
    monkeypatch.delenv("VERTEP_LLM_PROVIDER")
    monkeypatch.setattr(model_memory, "effective_modules", lambda: {"text"})
    model_memory.make_room("text")
    model_memory.make_room(None)
    assert calls == []


def test_failed_release_is_logged_and_retried(calls, monkeypatch, caplog):
    working = model_memory.httpx.post

    def broken(url, **_kwargs):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(model_memory.httpx, "post", broken)
    model_memory.make_room("text")
    assert "Model memory was not released before text" in caplog.text
    monkeypatch.setattr(model_memory.httpx, "post", working)
    model_memory.make_room("text")
    assert calls == [FREE]


@pytest.mark.parametrize("task, engine", [("script", "text"), ("storyboard", "text"), ("video", "image"), ("voice", None)])
def test_every_task_makes_room_first(monkeypatch, task, engine):
    order = []
    monkeypatch.setattr(service, "make_room", lambda name: order.append(name))
    monkeypatch.setattr(service, "execute_role_task", lambda _task: order.append("run") or [
        {"filename": "a", "kind": "text", "data_base64": ""}])
    assert service.execute_task(None, {"task": task, "job_id": "j", "task_id": "t"}, "n")["success"]
    assert order == [engine, "run"]


def test_self_test_makes_room_between_image_and_text(monkeypatch):
    order = []

    class Adapter:
        def generate_output(self, *_args):
            order.append("run image")
            return b"x" * 32, "a.png", "image"

    class Llm:
        def complete(self, *_args, **_kwargs):
            order.append("run text")
            return "OK"

    monkeypatch.setattr(service, "make_room", order.append)
    monkeypatch.setattr(service, "verify_gpu_runtime_inventory", lambda: None)
    monkeypatch.setattr(service, "require_image_model", lambda _adapter: None)
    monkeypatch.setattr(service.providers, "llm", Llm)
    service._probe_module("image", {"gpu_available": True}, Adapter())
    service._probe_module("text", {}, None)
    assert order == ["image", "run image", "text", "run text"]


def test_idle_node_unloads_text_models_and_retries_a_failure(calls, monkeypatch, caplog):
    assert model_memory.release_idle_ollama()
    assert calls == [UNLOAD]

    def broken(*_args, **_kwargs):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(model_memory.httpx, "get", broken)
    assert not model_memory.release_idle_ollama()
    assert "Idle Ollama memory release failed" in caplog.text
    # A node without the text module has no Ollama to ask.
    monkeypatch.setattr(model_memory, "effective_modules", lambda: {"image"})
    assert model_memory.release_idle_ollama()


def test_unattended_self_test_does_not_load_the_text_model(calls, monkeypatch):
    monkeypatch.setenv("OLLAMA_MODEL", "aya-expanse:8b")
    monkeypatch.setattr(service.providers, "llm", lambda: pytest.fail("the model was loaded"))
    assert service._probe_module("text", {}, None, load_text=False) == {"model": "aya-expanse:8b", "loaded": False}
    assert calls == [("http://ollama:11434/api/show", {"model": "aya-expanse:8b"})]


def test_unattended_self_test_fails_without_the_installed_model(calls, monkeypatch):
    monkeypatch.setattr(service.httpx, "post", lambda url, **_kwargs: httpx.Response(
        404, request=httpx.Request("POST", url)))
    with pytest.raises(httpx.HTTPStatusError):
        service._probe_module("text", {}, None, load_text=False)


def test_worker_loop_loads_text_only_on_request_and_unloads_when_idle(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from worker import application_supervisor, module_runtime

    events, clock, requested = [], [0.0], []

    class StopLoop(BaseException):
        pass

    class Inline:
        def __init__(self, *_, **__):
            pass

        def submit(self, function, *args):
            result = function(*args)
            return SimpleNamespace(done=lambda: True, result=lambda: result)

    def probe(_metrics, _adapter, load_text):
        events.append("load" if load_text else "check")
        requested.clear()
        return {"status": "PASSED", "evidence": {}, "module_results": {"text": {"status": "PASSED"}}}

    tasks = [{"job_id": "j", "task_id": "t", "task": "script"}]

    class Client:
        def __init__(self, **_):
            self.headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def post(self, url, json=None, **_):
            body = {"configuration": {"allowed_capabilities": ["text_generation"]},
                    "self_test_requested_at": "now" if requested else None}
            if url.endswith("/tasks/claim"):
                body = {"task": tasks.pop() if tasks and clock[0] == 2 else None}
            return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: body)

    def sleep(_):
        clock[0] += 1
        if clock[0] == 6:
            requested.append(1)
        if clock[0] == 12:
            raise StopLoop()

    monkeypatch.setenv("CORE_ADDRESS", "http://localhost:8080")
    monkeypatch.setenv("NODE_CONFIG_PATH", str(tmp_path / "node.json"))
    for name, value in {
            "gpu_info": lambda: {"gpu_available": False, "gpu_name": None, "vram_mb": 0}, "worker_self_test": probe,
            "enroll": lambda *_: "token", "renew_if_needed": lambda *_: "token",
            "refresh_node_token": lambda *_: "token", "text_model_catalog": lambda: {},
            "detect_hardware_capabilities": lambda *_: ["text_generation"],
            "read_synced_allowed_capabilities": lambda *_: ["text_generation"],
            "supported_tasks": lambda: ["script"], "_authorized_task": lambda *_: True,
            "execute_task": lambda *_: events.append("task") or {}, "submit_result": lambda *_: None,
            "_renew_running_task": lambda *_: None, "_fence_task_result": lambda result, _task: result,
            "_cancelled_compute_drained": lambda *_: True,
            "release_idle_ollama": lambda: events.append("unload") or events.count("unload") > 1,
            "save_synced_node_config": lambda *_, **__: None, "module_probe_names": lambda: {"text"},
            "idle_comfyui_cleanup_applicable": lambda: False, "ThreadPoolExecutor": Inline,
            "time": SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep)}.items():
        monkeypatch.setattr(service, name, value)
    monkeypatch.setattr(module_runtime, "inventory", lambda: [])
    monkeypatch.setattr(application_supervisor, "enabled", lambda: False)
    monkeypatch.setattr(service.httpx, "Client", Client)
    with pytest.raises(StopLoop):
        service.main()
    # The first unload fails and is retried; an idle node is not asked again.
    assert events == ["check", "task", "unload", "unload", "load", "unload"]
