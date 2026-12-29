"""Issue #673: real CORE behind a single panel, independent visual preferences.

The existing disposable HTTP fixture supplies a real CORE and isolated data roots.
No browser request is intercepted by page.route. Existing module-container and
mutation acceptance tests still exercise the deeper product workflows.
"""
import re

import pytest

# Reuse the optional browser dependency gate: collection skips locally without
# Playwright and fails in dedicated Browser E2E CI when it is required.
from tests.test_media_browser_e2e import browser, core, expect  # noqa: F401
from tests.test_core_access_browser_e2e import access_backend  # noqa: F401
from tests.test_system_state_mutation_matrix import actual_backend  # noqa: F401


def _select(page, testid):
    toggle = page.get_by_test_id("mc-theme-toggle")
    item = page.get_by_test_id(testid)
    expect(toggle).to_have_attribute("aria-expanded", "false")
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    item.click()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(item).to_have_count(0)


@pytest.mark.parametrize("role", ["admin", "moderator"])
@pytest.mark.parametrize("width", [1280, 390])
def test_unified_ui_real_core_matrix(access_backend, role, width):
    context, page = access_backend["login"](role)
    page.set_viewport_size({"width": width, "height": 900})
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    root = page.locator("html")
    try:
        # Legacy deep links enter the same functional MC tree.
        page.goto(access_backend["url"] + "/workflows?source=legacy#catalog")
        expect(page).to_have_url(
            re.compile(r"/mc/workflows\?source=legacy#catalog$")
        )
        expect(page.get_by_test_id("workflows-page")).to_be_visible()
        expect(page.locator("app-mc-layout")).to_have_count(1)
        original = page.request.get(access_backend["url"] + "/api/workflows")
        assert original.ok, original.text()
        original_data = original.json()
        for layout in ("mc", "glass"):
            for palette in ("light", "void"):
                _select(page, "mc-layout-" + layout)
                _select(page, "mc-theme-" + palette)
                expect(root).to_have_attribute("data-vertep-ui-layout", layout)
                expect(root).to_have_attribute("data-vertep-mc-theme", palette)
                expect(page.get_by_test_id("workflows-page")).to_be_visible()
                expect(page.locator("app-mc-layout")).to_have_count(1)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                expected_url = page.url
                page.reload()
                expect(root).to_have_attribute("data-vertep-ui-layout", layout)
                expect(root).to_have_attribute("data-vertep-mc-theme", palette)
                assert page.url == expected_url
                data = page.request.get(access_backend["url"] + "/api/workflows")
                assert data.ok and data.json() == original_data
                # Actual CORE authorization, in addition to the visual guards.
                if role == "moderator":
                    expect(page.get_by_test_id("create-workflow-button")).to_be_disabled()
                    forbidden = page.request.get(access_backend["url"] + "/api/settings/users")
                    assert forbidden.status == 403
        assert errors == []
    finally:
        context.close()


def test_unified_ui_real_core_workflow_mutation(access_backend):
    """The actual editor saves through CORE in every appearance combination."""
    import json
    from tests.test_system_state_mutation_matrix import WORKFLOW_BODY

    context, page = access_backend["login"]("admin")
    try:
        page.goto(access_backend["url"] + "/mc/workflows")
        expect(page.get_by_test_id("workflows-page")).to_be_visible()
        for layout in ("mc", "glass"):
            for palette in ("light", "void"):
                _select(page, "mc-layout-" + layout)
                _select(page, "mc-theme-" + palette)
                name = f"issue673-{layout}-{palette}.json"
                create = page.get_by_test_id("create-workflow-button")
                expect(create).to_be_enabled()
                create.click()
                editor = page.get_by_test_id("workflow-editor-modal")
                expect(editor).to_be_visible()
                editor.get_by_test_id("workflow-name-input").fill(name)
                editor.get_by_test_id("workflow-file").set_input_files(
                    {"name": name, "mimeType": "application/json", "buffer": json.dumps(WORKFLOW_BODY).encode()})
                # Prefer the visible action, not an injected request.
                with page.expect_response(
                    lambda response: "/api/workflows/" in response.url
                    and response.request.method == "PUT"
                ) as saved:
                    editor.get_by_role("button", name="Зберегти", exact=True).click()
                assert saved.value.ok, saved.value.text()
                expect(editor).to_have_count(0)
                assert (access_backend["workflows"] / "image" / name).is_file()
                expect(page.locator("html")).to_have_attribute("data-vertep-ui-layout", layout)
                expect(page.locator("html")).to_have_attribute("data-vertep-mc-theme", palette)
    finally:
        context.close()


@pytest.mark.parametrize("role", ["admin", "moderator"])
def test_unified_ui_real_core_screens_matrix(access_backend, role):
    """Dashboard, Jobs, Queue, Production Board and Virtual Studio share one CORE in every combination."""
    context, page = access_backend["login"](role)
    page.set_viewport_size({"width": 1280, "height": 900})
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    root = page.locator("html")
    screens = [
        ("/mc", "dashboard"),
        ("/mc/jobs", "jobs-page"),
        ("/mc/queue", "queue-page"),
        ("/mc/production-board", "production-board"),
        ("/mc/virtual-studio", "virtual-studio"),
    ]
    try:
        for layout in ("mc", "glass"):
            for palette in ("light", "void"):
                page.goto(access_backend["url"] + "/mc")
                expect(page.get_by_test_id("dashboard")).to_be_visible()
                _select(page, "mc-layout-" + layout)
                _select(page, "mc-theme-" + palette)
                for path, testid in screens:
                    page.goto(access_backend["url"] + path)
                    expect(page.get_by_test_id(testid)).to_be_visible()
                    expect(page.locator("app-mc-layout")).to_have_count(1)
                    expect(root).to_have_attribute("data-vertep-ui-layout", layout)
                    expect(root).to_have_attribute("data-vertep-mc-theme", palette)
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
                        f"Horizontal overflow on {path} ({layout}/{palette}, {role})"
                    )
                page.reload()
                expect(root).to_have_attribute("data-vertep-ui-layout", layout)
                expect(root).to_have_attribute("data-vertep-mc-theme", palette)
        assert errors == []
    finally:
        context.close()


def test_unified_ui_real_core_module_iframe_matrix(core, browser, monkeypatch, tmp_path):  # noqa: F811
    """Signed module iframe stays isolated and usable across MC/Glass x Light/Void."""
    import hashlib
    import threading
    from http.server import ThreadingHTTPServer
    from core.module.instances import ModuleInstanceRegistry, PlacementStore
    from tests.test_module_trust_isolation import ModuleHandler, app_manifest
    from tests.test_module_ui_browser_e2e import PROBE_HTML

    server = ThreadingHTTPServer(("127.0.0.1", 0), ModuleHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ModuleHandler.ui, ModuleHandler.seen = PROBE_HTML, []
    endpoint = f"http://127.0.0.1:{server.server_address[1]}"
    monkeypatch.setenv("VERTEP_MODULE_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    registry = ModuleInstanceRegistry({"core_runtime": "0.0.3.88"}, PlacementStore(tmp_path / "p.json"))
    monkeypatch.setattr("core.module.gateway._modules_or_none", lambda: registry)

    digest = hashlib.sha256(PROBE_HTML).hexdigest()
    ui = {"entry": "index.html", "navigation": [{"id": "notes", "label": "Нотатки"}], "files": {"index.html": digest}}
    registry.report_node("app-node", [{**app_manifest("notes", ui=ui), "ready": True, "endpoint": endpoint}])
    registry.set_placement("notes", ["app-node"])

    page = browser["page"]
    root = page.locator("html")
    try:
        page.goto(f"{browser['url']}/mc/modules/notes")
        for layout in ("mc", "glass"):
            for palette in ("light", "void"):
                _select(page, "mc-layout-" + layout)
                _select(page, "mc-theme-" + palette)
                expect(root).to_have_attribute("data-vertep-ui-layout", layout)
                expect(root).to_have_attribute("data-vertep-mc-theme", palette)
                frame_element = page.get_by_test_id("module-extension-frame")
                expect(frame_element).to_be_visible()
                assert frame_element.get_attribute("sandbox") == "allow-scripts"
                frame = page.frame_locator("[data-testid=module-extension-frame]")
                expect(frame.locator("#ext")).to_have_text("Extension OK")
                expect(frame.locator("#probe")).to_have_text("parent-blocked,no-cookie")
        # Deactivated module degrades gracefully without breaking the shell.
        registry.report_node("app-node", [])
        page.goto(f"{browser['url']}/mc/modules/notes")
        expect(page.get_by_test_id("module-extension-unavailable")).to_be_visible()
    finally:
        server.shutdown()
