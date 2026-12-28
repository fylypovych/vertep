"""Issue #673: real CORE behind a single panel, independent visual preferences.

The existing disposable HTTP fixture supplies a real CORE and isolated data roots.
No browser request is intercepted by page.route. Existing module-container and
mutation acceptance tests still exercise the deeper product workflows.
"""
import re

import pytest

# Reuse the optional browser dependency gate: collection skips locally without
# Playwright and fails in dedicated Browser E2E CI when it is required.
from tests.test_media_browser_e2e import expect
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
