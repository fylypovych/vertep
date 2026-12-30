import hashlib
import threading
from pathlib import Path

import httpx
import pytest

from core.comfyui_templates import convert_template, input_candidates, template_models
from core.comfyui_model_downloads import download_model, model_status
from core.workflows import WorkflowRegistry, character_workflow


SCHEMA = {
    "Text": {"input": {"required": {"text": ["STRING", {}]}}},
    "SaveImage": {"input": {"required": {"images": ["IMAGE", {}], "filename_prefix": ["STRING", {}]}},
                  "output_node": True},
}


def test_converter_nested_subgraph_and_widgets():
    graph = {"nodes": [
        {"id": 10, "type": "sub", "widgets_values": [],
         "properties": {"proxyWidgets": []}},
        {"id": 11, "type": "SaveImage", "inputs": [{"name": "images", "link": 1}],
         "widgets_values": ["output"]}],
        "links": [[1, 10, 0, 11, 0, "IMAGE"]],
        "definitions": {"subgraphs": [
            {"id": "sub", "nodes": [{"id": 1, "type": "Text", "inputs": [
                {"name": "text", "widget": {"name": "text"}, "link": 4}], "widgets_values": ["hello"]}],
             "inputs": [{"name": "text"}], "links": [
                 {"id": 4, "origin_id": -10, "origin_slot": 0, "target_id": 1, "target_slot": 0},
                 {"id": 5, "origin_id": 1, "origin_slot": 0, "target_id": -20, "target_slot": 0}]}]}}
    result = convert_template(graph, SCHEMA)
    assert result["10:1"]["inputs"]["text"] == "hello"
    assert result["11"]["inputs"]["images"] == ["10:1", 0]
    assert input_candidates(result)["text"] == [{"node_id": "10:1", "input": "text"}]
    graph["definitions"]["subgraphs"][0]["nodes"][0]["type"] = "NotInstalled"
    with pytest.raises(ValueError, match="not installed"):
        convert_template(graph, SCHEMA)


def test_model_manifest_extracts_nested_models():
    manifest = {"name": "base.safetensors", "directory": "checkpoints",
                "url": "https://huggingface.co/owner/repo/resolve/main/base.safetensors"}
    assert template_models({"definitions": {"subgraphs": [
        {"nodes": [{"properties": {"models": [manifest]}}]}]}}) == [manifest]


def test_metadata_snapshots_and_typed_selection(tmp_path):
    registry = WorkflowRegistry(tmp_path)
    graph = {"1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "old"}}}
    old_meta = {"license": "Apache-2.0", "min_vram_mb": 8192,
                "required_models": ["model"], "origin": "comfyui", "verified": True}
    registry.save("image", "t.json", graph, metadata=old_meta)
    graph = {"1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "changed"}}}
    registry.save("image", "t.json", graph, force=True)
    data = registry.load("image", "t.json")
    assert data["meta"]["license"] == "Apache-2.0"
    assert data["meta"]["min_vram_mb"] == 8192
    assert data["meta"]["verified"] is False
    registry.restore_version("image", "t.json", registry.get_versions("image", "t.json")[0]["version"])
    assert registry.load("image", "t.json")["meta"]["verified"] is True
    registry.copy("image", "t.json", "copy.json")
    assert registry.load("image", "copy.json")["meta"]["required_models"] == ["model"]
    class Character:
        generation = {"workflow": "workflows/image/t.json", "video_workflow": "workflows/video/v.json"}
        workflow = None
    assert character_workflow(Character(), "image") == "workflows/image/t.json"
    assert character_workflow(Character(), "video") == "workflows/video/v.json"


class Stream(httpx.SyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
    def __iter__(self):
        yield from self.chunks


def _entry(raw=b"model"):
    return {"directory": "checkpoints", "name": "model.safetensors", "size": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "url": "https://huggingface.co/owner/repo/resolve/main/model.safetensors"}


def test_model_download_complete_and_no_overwrite(tmp_path):
    raw = b"model"
    client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=Stream([raw]))))
    entry = _entry(raw)
    download_model(entry, root=tmp_path, client=client)
    assert model_status([entry], tmp_path)["files"][0]["state"] == "ready"
    assert (tmp_path / "checkpoints/model.safetensors").read_bytes() == raw
    # Must not perform any request for a file that already exists.
    client.close()
    download_model(entry, root=tmp_path, client=client)


@pytest.mark.parametrize("status,chunks,message", [
    (200, [b"sho"], "не повністю"),
    (403, [], "ліцензії"),
    (200, [b"wrong"], "Контрольна сума"),
])
def test_model_download_failure_never_commits_partial(tmp_path, status, chunks, message):
    entry = _entry()
    client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(status, stream=Stream(chunks))))
    with pytest.raises(ValueError, match=message):
        download_model(entry, root=tmp_path, client=client)
    assert not list(tmp_path.rglob("*.partial"))
    assert not (tmp_path / "checkpoints/model.safetensors").exists()


def test_model_download_cancellation_and_untrusted_redirect(tmp_path):
    stop = threading.Event()
    stop.set()
    raw = b"model"
    client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=Stream([raw]))))
    with pytest.raises(InterruptedError):
        download_model(_entry(raw), root=tmp_path, stop=stop, client=client)
    client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(302, headers={"Location": "https://127.0.0.1/x"})))
    with pytest.raises(ValueError, match="дозволених джерел"):
        download_model(_entry(raw), root=tmp_path, client=client)


def test_required_models_missing_and_path_rejection(tmp_path):
    from core.comfyui_model_downloads import require_models, model_path
    with pytest.raises(RuntimeError, match="checkpoints/model.safetensors"):
        require_models([_entry()], tmp_path)
    with pytest.raises(ValueError, match="тека моделі"):
        model_path({**_entry(), "directory": "../"}, tmp_path)


def test_api_catalog_filters_paid_and_unsupported(monkeypatch):
    from core import comfyui_templates as templates
    monkeypatch.setattr(templates, "_fetch_json", lambda _url: [{"type": "image", "templates": [
        {"name": "local", "tags": ["Text to Image"]},
        {"name": "paid", "openSource": False, "tags": ["Text to Image"]},
        {"name": "edit", "tags": ["Image Edit"]}]}])
    result = templates.catalog()
    assert [entry["id"] for entry in result] == ["local", "edit"]
    assert [entry["supported"] for entry in result] == [True, False]


def test_wizard_owner_only_and_import(monkeypatch, tmp_path):
    from fastapi import HTTPException, Request
    from core import state
    from core.api import workflow_library
    registry = WorkflowRegistry(tmp_path)
    monkeypatch.setattr(state, "workflow_registry", registry)
    prepared = {"entry": {"kind": "image", "mode": "text_image", "title": "local"},
                "workflow": {"1": {"class_type": "Text", "inputs": {"text": "old"}}},
                "inputs": {"text": [{"node_id": "1", "input": "text"}], "image": []},
                "required_models": [], "models": {"files": []}}
    monkeypatch.setattr(workflow_library, "_prepare", lambda _name: prepared)
    request = Request({"type": "http", "state": {"vertep_identity": ("m", "moderator")}})
    with pytest.raises(HTTPException) as error:
        workflow_library.save_template("local", {}, request)
    assert error.value.status_code == 403
    request.state.vertep_identity = ("a", "admin")
    result = workflow_library.save_template("local", {"name": "local.json"}, request)
    assert result["valid"]
    meta = registry.load("image", "local.json")["meta"]
    assert meta["verified"] is False
    assert meta["license"] is None
    assert registry.load("image", "local.json")["workflow"]["1"]["inputs"]["text"] == "{{TOPIC}}"


def test_probe_only_verified_matching_worker_media(monkeypatch, tmp_path):
    import base64
    from core import state, workflow_probe
    from core.models import TaskResult
    from types import SimpleNamespace
    from unittest.mock import Mock
    registry = WorkflowRegistry(tmp_path)
    graph = {"1": {"class_type": "SaveImage", "inputs": {}}}
    registry.save("image", "probe.json", graph, metadata={"origin": "comfyui", "verified": False})
    monkeypatch.setattr(state, "workflow_registry", registry)
    monkeypatch.setattr(workflow_probe, "_probes", {})
    task_id = "workflow-probe-a"
    task = {"task": "image", "workflow": "workflows/image/probe.json",
            "workflow_sha256": workflow_probe.digest(graph)}
    workflow_probe._probes[task_id] = {"task":task,"status":"running","owner":"worker","error":None}
    monkeypatch.setattr(state, "task_queue", SimpleNamespace(inflight_active=lambda *a, **k: True, ack=Mock()))
    monkeypatch.setattr(state, "store", SimpleNamespace(workers={}))
    from PIL import Image
    from io import BytesIO
    buffer = BytesIO()
    Image.new("RGB", (4, 4), (30, 40, 50)).save(buffer, format="PNG")
    raw = buffer.getvalue()
    artifact = {"kind": "image", "filename": "probe.png", "data_base64":base64.b64encode(raw).decode(),
                "contract": {"format": "media_contract/v1", "size": len(raw), "sha256":hashlib.sha256(raw).hexdigest(),
                             "mime_type":"image/png", "kind":"image", "workflow":task["workflow"]}}
    result = TaskResult(job_id=workflow_probe.JOB_ID, task_id=task_id,node_name="foreign",success=True,artifacts=[artifact])
    assert not workflow_probe.complete(result)
    assert registry.load("image", "probe.json")["meta"]["verified"] is False
    result.node_name = "worker"
    assert workflow_probe.complete(result)
    assert registry.load("image", "probe.json")["meta"]["verified"] is True, workflow_probe.snapshot(task_id)


def test_probe_queue_uses_atomic_claim_owner(monkeypatch):
    from core.queue import TaskQueue
    monkeypatch.delenv("REDIS_URL", raising=False)
    queue = TaskQueue()
    task = {"task_id": "workflow-probe-test", "kind": "workflow_probe",
            "job_id": "workflow-probe", "priority": 5, "task": "image"}
    queue.enqueue(task)
    claimed = queue.claim(node_name="worker")
    assert claimed["task_id"] == task["task_id"]
    assert queue.inflight_active(task["task_id"], preview_owner="worker")
    assert not queue.inflight_active(task["task_id"], preview_owner="foreign")
    assert not queue.renew(task["task_id"], active_only=True, preview_owner="foreign")


def test_converter_accepts_current_editor_formats():
    """Constructs of the installed library: upload button value, dynamic combo, autogrow, new subgraph values."""
    schema = {
        **SCHEMA,
        "LoadImage": {"input": {"required": {"image": [["a.png"], {"image_upload": True}]}}},
        "Math": {"input": {"required": {"expression": ["STRING", {}], "values": ["COMFY_AUTOGROW_V3", {}]}}},
        "Save": {"input": {"required": {"video": ["VIDEO", {}], "format": ["COMFY_DYNAMICCOMBO_V3", {"options": [
            {"key": "auto", "inputs": {"required": {"codec": ["COMBO", {}]}}}]}]}}, "output_node": True},
    }
    graph = {"nodes": [
        {"id": 1, "type": "LoadImage", "widgets_values": ["a.png", "image"]},
        {"id": 2, "type": "Math", "inputs": [{"name": "values.a", "link": 1}], "widgets_values": ["a/2"]},
        {"id": 3, "type": "Save", "inputs": [{"name": "video", "link": 2}], "widgets_values": ["auto", "h264"]},
        {"id": 4, "type": "sub", "inputs": [], "widgets_values": ["from host"]},
        {"id": 5, "type": "SaveImage", "mode": 4}],
        "links": [[1, 1, 0, 2, 0, "INT"], [2, 2, 0, 3, 0, "VIDEO"]],
        "definitions": {"subgraphs": [{"id": "sub", "inputs": [{"name": "text", "type": "STRING"}], "nodes": [
            {"id": 1, "type": "Text", "inputs": [{"name": "text", "widget": {"name": "text"}, "link": 7}],
             "widgets_values": ["old"]}],
            "links": [{"id": 7, "origin_id": -10, "origin_slot": 0, "target_id": 1, "target_slot": 0}]}]}}
    result = convert_template(graph, schema)
    assert result["1"]["inputs"] == {"image": "a.png"}
    assert result["2"]["inputs"] == {"expression": "a/2", "values.a": ["1", 0]}
    assert result["3"]["inputs"] == {"format": "auto", "format.codec": "h264", "video": ["2", 0]}
    assert result["4:1"]["inputs"]["text"] == "from host"
    assert "5" not in result
    graph["nodes"][2]["widgets_values"].append("unknown")
    with pytest.raises(ValueError, match="Ambiguous"):
        convert_template(graph, schema)


def test_scene_text_never_replaces_the_negative_prompt():
    prompt = {
        "scene": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "a queen"}},
        "pos": {"class_type": "CLIPTextEncode", "inputs": {"text": ["scene", 0]}},
        "neg": {"class_type": "CLIPTextEncode", "inputs": {"text": "ugly"}},
        "cond": {"class_type": "LTXVConditioning", "inputs": {"positive": ["pos", 0], "negative": ["neg", 0]}},
        "guide": {"class_type": "CFGGuider", "inputs": {"positive": ["cond", 0], "negative": ["cond", 1]}}}
    assert input_candidates(prompt)["text"] == [{"node_id": "scene", "input": "value"}]


def test_model_download_follows_hugging_face_storage(tmp_path):
    from core.comfyui_model_downloads import _validate_url
    assert _validate_url("https://us.aws.cdn.hf.co/file")
    for url in ("https://evilhf.co/file", "https://hf.co.evil.com/file", "http://us.aws.cdn.hf.co/file"):
        with pytest.raises(ValueError):
            _validate_url(url)


def test_storyboard_frame_reaches_only_the_assigned_worker(monkeypatch, tmp_path):
    import base64
    import json
    from types import SimpleNamespace as NS
    from core import workflow_probe, workflows
    from core.api.job_helpers import scene_tasks
    raw = b"approved frame"
    (tmp_path / "job").mkdir()
    (tmp_path / "job/frame.png").write_bytes(raw)
    monkeypatch.setattr(scene_tasks, "store", NS(root=tmp_path))
    monkeypatch.setattr(workflows, "workflow_metadata", lambda _path: {"input_mode": "image_video"})
    scene = NS(scene_id="s1", index=1, task_id="t1", prompt="p", video_prompt="v", voiceover="", duration=3)
    artifact = NS(artifact_id="a1", path="frame.png", sha256=hashlib.sha256(raw).hexdigest())
    job = NS(job_id="job", task_type="video", workflow="workflows/video/v.json", active_storyboard_version=1,
             storyboards=[NS(version=1, scenes=[NS(scene_id="s1", index=1, image_artifact_id="a1")])],
             artifacts=[artifact], script=None, active_task_id=None, priority=5, min_vram_mb=0,
             topic="t", character_id="c")
    task = scene_tasks._task_for(job, scene)
    encoded = base64.b64encode(raw).decode()
    assert task["workflow_input_artifact"] == {"artifact_id": "a1", "sha256": artifact.sha256}
    assert encoded not in json.dumps(task)
    assert scene_tasks.with_workflow_input(job, task)["workflow_input_image"] == encoded
    assert "workflow_input_image" not in task
    (tmp_path / "job/frame.png").write_bytes(b"replaced")
    assert "workflow_input_image" not in scene_tasks.with_workflow_input(job, task)
    with pytest.raises(ValueError, match="no longer matches"):
        scene_tasks._task_for(job, scene)

    probe = {"task_id": "workflow-probe-x"}
    monkeypatch.setattr(workflow_probe, "_probes", {"workflow-probe-x": {"task": probe, "reference": encoded}})
    assert workflow_probe.delivery(probe)["probe_reference"] == encoded
    assert "probe_reference" not in probe


def test_editor_offers_only_installed_free_steps_with_typed_inputs(monkeypatch):
    from core import comfyui_templates

    monkeypatch.setattr(comfyui_templates, "_fetch_json", lambda url: {
        "KSampler": {"display_name": "KSampler", "category": "sampling", "output": ["LATENT"], "input": {
            "required": {"model": ["MODEL"], "steps": ["INT", {"default": 20}], "sampler_name": [["euler", "ddim"]],
                         "scheduler": ["COMBO", {"options": ["normal", "karras"]}], "text": ["STRING", {"forceInput": True}]},
            "optional": {"mask": ["MASK", {}]}}},
        "PaidStep": {"api_node": True, "input": {"required": {}}, "output": ["IMAGE"]},
        "DynamicStep": {"input": {"required": {"format": ["COMFY_DYNAMICCOMBO_V3", {"options": []}]}}, "output": []},
    })

    (step,) = comfyui_templates.steps()

    inputs = {item["name"]: item for item in step["inputs"]}
    assert step["name"] == "KSampler" and step["outputs"] == ["LATENT"]
    assert [name for name, item in inputs.items() if item["link"]] == ["model", "text", "mask"]
    assert inputs["steps"]["default"] == 20
    assert inputs["sampler_name"]["default"] == "euler" and inputs["scheduler"]["choices"] == ["normal", "karras"]
    assert inputs["mask"]["required"] is False


def test_link_to_a_removed_step_is_rejected_by_the_server(tmp_path):
    registry = WorkflowRegistry(tmp_path)
    graph = {"2": {"class_type": "SaveImage", "inputs": {"images": ["1", 0], "filename_prefix": "x"}}}
    assert registry.validate(graph)["valid"] is False
    with pytest.raises(ValueError):
        registry.save("image", "broken.json", graph)
    graph["1"] = {"class_type": "LoadImage", "inputs": {"image": "a.png"}, "_meta": {"position": [10, 20]}}
    assert registry.validate(graph)["valid"] is True


def test_editor_steps_are_for_administrators_only():
    from fastapi import HTTPException, Request
    from core.api import workflow_library

    with pytest.raises(HTTPException) as refused:
        workflow_library.steps(Request({"type": "http", "state": {"vertep_identity": ("m", "moderator")}}))
    assert refused.value.status_code == 403
