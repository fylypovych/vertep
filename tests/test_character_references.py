"""Reference images: storage, default use in image tasks, delivery to ComfyUI."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from adapters import comfyui
from core import character_references as refs
from core.api import job_helpers
from core.app import app
from tests.test_gpu_media_fixtures import PNG_VALID


@pytest.fixture
def characters(monkeypatch, tmp_path):
    monkeypatch.setenv("CHARACTERS_ROOT", str(tmp_path))
    (tmp_path / "hero").mkdir()
    return tmp_path


def test_rejects_non_images_and_too_many(characters):
    with pytest.raises(ValueError):
        refs.save_reference("hero", b"<html>not an image")
    for index in range(refs.MAX_REFERENCES):
        refs.save_reference("hero", PNG_VALID + bytes([index]))
    with pytest.raises(ValueError):
        refs.save_reference("hero", PNG_VALID + b"extra")
    assert refs.reference_bytes("hero", "../../secret.png") is None


def test_api_upload_list_preview_delete(characters):
    client = TestClient(app)
    created = client.post("/api/characters/hero/references", content=PNG_VALID)
    assert created.status_code == 200, created.text
    name = created.json()["filename"]
    assert client.get("/api/characters/hero/references").json()[0]["filename"] == name
    assert client.get(f"/api/characters/hero/references/{name}").content == PNG_VALID
    assert client.post("/api/characters/hero/references", content=b"bad").status_code == 422
    assert client.delete(f"/api/characters/hero/references/{name}").status_code == 200
    assert client.get("/api/characters/hero/references").json() == []


def test_image_task_uses_references_by_default(characters, monkeypatch):
    saved = refs.save_reference("hero", PNG_VALID)
    fields = job_helpers.reference_task_fields("hero", "workflows/image/demo.json", "image")
    assert fields["workflow"] == "workflows/image/ip-adapter.json"
    assert fields["character_references"] == [{"filename": saved["filename"], "sha256": saved["sha256"]}]
    assert job_helpers.reference_task_fields("hero", "workflows/image/my.json", "image")["workflow"] == "workflows/image/my.json"
    assert job_helpers.reference_task_fields("hero", "workflows/image/demo.json", "video") == {}
    assert job_helpers.reference_task_fields("other", "workflows/image/demo.json", "image") == {}


@pytest.mark.parametrize(("prompt", "attached"), [
    ("Отець Панасій стоїть біля вівтаря", True),
    ("Камера наближається до Панасія", True),
    ("Анімація карти Європи з ключовими подіями", False),
    ("Отець Василь говорить із вірянами", False),
])
def test_only_frames_that_name_the_character_get_its_references(monkeypatch, prompt, attached):
    from types import SimpleNamespace
    monkeypatch.setattr(refs, "job_references", lambda job: [{"filename": "a.png", "sha256": "0" * 64}])
    monkeypatch.setattr("core.configuration.job_character", lambda job: SimpleNamespace(name="Отець Панасій"))
    fields = job_helpers.reference_task_fields("hero", "workflows/image/demo.json", "image",
                                               job=SimpleNamespace(), prompt=prompt)
    assert bool(fields) is attached


@pytest.mark.parametrize(("answers", "expected"), [
    (['{"english": "A map of Europe (ПЦУ)."}'], "A map of Europe."),
    (['{"english": "Мапа Європи"}', "not json", '{"english": "A map"}'], "A map"),
    (['{"english": "Мапа Європи"}'] * 3, "Мапа Європи (ПЦУ)"),
    ([OSError("no text model")], "Мапа Європи (ПЦУ)"),
])
def test_worker_gives_the_image_model_an_english_description(monkeypatch, answers, expected):
    from unittest.mock import Mock
    from worker import model_memory, role_executor
    llm = Mock()
    llm.complete.side_effect = answers
    monkeypatch.setattr(role_executor.providers, "llm", lambda: llm)
    released = []
    monkeypatch.setattr(model_memory, "make_room", released.append)
    assert role_executor._english_prompt("Мапа Європи (ПЦУ)") == expected
    assert released == ["text", "image"]
    llm.reset_mock()
    assert role_executor._english_prompt("A map") == "A map"
    llm.complete.assert_not_called()


def _workflow():
    return json.loads(Path("workflows/image/ip-adapter.json").read_text(encoding="utf-8"))


def test_several_references_are_batched_into_one_input():
    workflow = comfyui.apply_references(_workflow(), ["a.png", "b.png", "c.png"])
    loads = [node for node in workflow.values() if node["class_type"] == "LoadImage"]
    assert sorted(node["inputs"]["image"] for node in loads) == ["a.png", "b.png", "c.png"]
    source = workflow["13"]["inputs"]["image"][0]
    assert workflow[source]["class_type"] == "ImageBatch"


def test_workflow_without_a_reference_input_fails_instead_of_ignoring_them():
    with pytest.raises(RuntimeError, match="REFERENCE_IMAGE"):
        comfyui.apply_references({"1": {"class_type": "SaveImage", "inputs": {}}}, ["a.png"])


def test_worker_fetches_verified_bytes_and_refuses_a_changed_file(monkeypatch):
    from worker import role_executor

    class Response:
        status_code = 200
        content = PNG_VALID
        text = ""
    monkeypatch.setenv("CORE_ADDRESS", "http://core")
    monkeypatch.setenv("NODE_NAME", "gpu")
    monkeypatch.setattr(role_executor.httpx, "get", lambda *a, **k: Response())
    import hashlib
    good = {"filename": "a.png", "sha256": hashlib.sha256(PNG_VALID).hexdigest()}
    task = {"task_id": "t", "character_references": [good]}
    assert role_executor._fetch_character_references(task) == [("a.png", PNG_VALID)]
    with pytest.raises(RuntimeError, match="digest"):
        role_executor._fetch_character_references({"task_id": "t", "character_references": [{**good, "sha256": "0"}]})


def test_module_character_references_are_listed_and_served(characters, monkeypatch):
    """#499: a module character's references live in the module volume, not in CHARACTERS_ROOT."""
    import hashlib
    from core.module import gateway
    digest = hashlib.sha256(PNG_VALID).hexdigest()
    name = f"{digest[:16]}.png"

    def call_module(module_id, method, route, raw=False, **kwargs):
        assert module_id == "characters" and method == "GET"
        if route == "/characters/mod_hero/references":
            return 200, [{"filename": name, "sha256": digest, "size": len(PNG_VALID)},
                         {"filename": "../evil.png", "sha256": digest}]
        if route == f"/characters/mod_hero/references/{name}" and raw:
            return 200, PNG_VALID
        return 404, None

    monkeypatch.setattr(gateway, "call_module", call_module)
    assert refs.list_references("mod_hero") == [{"filename": name, "sha256": digest, "size": len(PNG_VALID)}]
    assert refs.reference_bytes("mod_hero", name) == PNG_VALID
    assert refs.reference_bytes("mod_hero", "0123456789abcdef.png") is None


def test_storyboard_preview_task_carries_the_character_references(characters, monkeypatch):
    from types import SimpleNamespace
    from core import image_storyboard
    refs.save_reference("hero", PNG_VALID)
    job = SimpleNamespace(job_id="J", created_at="test", brand_id="brand", character_id="hero", workflow=None, task_type="image", topic="t", priority=5, min_vram_mb=0)
    monkeypatch.setattr("core.configuration.job_character", lambda job: SimpleNamespace(name="Герой"))
    scene = SimpleNamespace(index=1, scene_id="sb-1-1", image_prompt=None, prompt="Герой на площі")
    task = image_storyboard._image_task_for(job, 1, scene, 1)
    assert task["workflow"] == "workflows/image/ip-adapter.json"
    assert [item["filename"] for item in task["character_references"]] == \
        [item["filename"] for item in refs.list_references("hero")]
