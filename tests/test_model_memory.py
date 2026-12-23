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
