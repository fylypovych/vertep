"""#687: real Chromium → CORE route → disposable Ollama HTTP service."""
import json
from tests.test_media_browser_e2e import browser, core, expect  # noqa: F401 (fixtures)
from tests.test_issue_461_installed_models import FakeOllama


def test_687_delete_existing_model_without_reload(core, browser, monkeypatch):
    ollama = FakeOllama()
    name = "smollm2:135m"
    neighbor = "qwen2.5:0.5b"
    ollama.models = [{"name": neighbor}, {"name": name}]
    ollama.stateful_delete = True
    ollama.delete_body = ""
    monkeypatch.setenv("OLLAMA_URL", ollama.url)
    monkeypatch.setenv("OLLAMA_MODEL", neighbor)
    try:
        page = browser["page"]
        page.goto(core["url"] + "/mc/settings?tab=models")
        expect(page.get_by_test_id("model-row-" + name)).to_be_visible()
        expect(page.get_by_test_id("model-row-" + neighbor)).to_be_visible()
        original_url = page.url
        page.get_by_test_id("model-delete-" + name).click()
        dialog = page.get_by_role("dialog")
        expect(dialog).to_be_visible()
        before = len(ollama.requests)
        with page.expect_response(lambda response: response.request.method == "DELETE"
                                  and "/api/system/models/" in response.url) as delete:
            dialog.get_by_role("button", name="Підтвердити").click()
        assert delete.value.status == 200, delete.value.text()
        assert delete.value.json() == {"status": "deleted"}
        expect(page.get_by_test_id("model-row-" + name)).to_have_count(0)
        expect(page.get_by_test_id("model-row-" + neighbor)).to_be_visible()
        assert page.url == original_url
        assert [(method, path) for method, path, _ in ollama.requests[before:]][:2] == [
            ("DELETE", "/api/delete"), ("GET", "/api/tags")]
        assert json.loads(ollama.requests[before][2]) == {"name": name}
        assert ollama.models == [{"name": neighbor}]
    finally:
        ollama.close()
