"""i.0.0.4.93 (#493) AC4/AC7: signed module UI extension isolation in a real browser.

Real CORE on a socket, the production web-v2 bundle in Chromium and a real
HTTP module process. A working extension renders in a sandboxed iframe that
cannot reach the panel; a tampered extension and a deactivated one degrade to
a notice while the rest of the panel keeps working.
"""

import hashlib
import threading
from http.server import ThreadingHTTPServer

from tests.test_media_browser_e2e import browser, core, expect  # noqa: F401  (fixtures)
from tests.test_module_trust_isolation import UI_HTML, ModuleHandler, app_manifest

PROBE_HTML = (b"<!doctype html><html><body><h1 id='ext'>Extension OK</h1><p id='probe'></p><script>"
              b"var r=[];try{r.push(parent.document.title?'parent-dom':'none')}catch(e){r.push('parent-blocked')}"
              b"try{r.push(document.cookie?'cookie':'no-cookie')}catch(e){r.push('no-cookie')}"
              b"document.getElementById('probe').textContent=r.join(',')</script></body></html>")


def test_signed_ui_extension_is_isolated_and_failures_stay_local(core, browser, monkeypatch, tmp_path):  # noqa: F811
    from core.module.instances import ModuleInstanceRegistry, PlacementStore
    server = ThreadingHTTPServer(("127.0.0.1", 0), ModuleHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ModuleHandler.ui, ModuleHandler.seen = PROBE_HTML, []
    endpoint = f"http://127.0.0.1:{server.server_address[1]}"
    monkeypatch.setenv("VERTEP_MODULE_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    registry = ModuleInstanceRegistry({"core_runtime": "0.0.3.88"}, PlacementStore(tmp_path / "p.json"))

    # Keep the real CORE runtime, lifecycle and watchdog running; only the
    # disposable extension registry is provided by this test.
    monkeypatch.setattr("core.module.gateway._modules_or_none", lambda: registry)

    def extension(name, label, digest):
        ui = {"entry": "index.html", "navigation": [{"id": name, "label": label}], "files": {"index.html": digest}}
        return {**app_manifest(name, ui=ui), "ready": True, "endpoint": endpoint}
    registry.report_node("app-node", [extension("notes", "Нотатки", hashlib.sha256(PROBE_HTML).hexdigest()),
                                      extension("broken", "Зламане", hashlib.sha256(UI_HTML).hexdigest())])
    for name in ("notes", "broken"):
        registry.set_placement(name, ["app-node"])
    page = browser["page"]
    try:
        page.goto(f"{browser['url']}/")
        # Legacy entry URLs are redirects to the sole active Mission Control
        # shell; verify the real module links in that shell, not the retired V2
        # sidebar.
        expect(page).to_have_url(f"{browser['url']}/mc")
        nav = page.locator("#mc-navigation")
        notes = nav.get_by_role("link", name="Нотатки")
        expect(notes).to_be_visible()
        expect(notes).to_have_attribute("href", "/mc/modules/notes")
        notes.click()
        expect(page).to_have_url(f"{browser['url']}/mc/modules/notes")
        frame_element = page.get_by_test_id("module-extension-frame")
        expect(frame_element).to_be_visible()
        assert frame_element.get_attribute("sandbox") == "allow-scripts"
        frame = page.frame_locator("[data-testid=module-extension-frame]")
        expect(frame.locator("#ext")).to_have_text("Extension OK")
        expect(frame.locator("#probe")).to_have_text("parent-blocked,no-cookie")

        # Bytes no longer match the signed digest: only this view degrades.
        nav.get_by_role("link", name="Зламане").click()
        expect(page.get_by_test_id("module-extension-unavailable")).to_be_visible()
        expect(page.get_by_test_id("module-extension-frame")).to_have_count(0)
        nav.get_by_role("link", name="Вузли").click()
        expect(page).to_have_url(f"{browser['url']}/mc/workers")

        # Deactivation on the node (instance stopped) removes the entry and access.
        registry.report_node("app-node", [extension("broken", "Зламане", hashlib.sha256(UI_HTML).hexdigest())])
        page.goto(f"{browser['url']}/modules/notes")
        expect(page.get_by_test_id("module-extension-unavailable")).to_be_visible()
        expect(page).to_have_url(f"{browser['url']}/mc/modules/notes")
        expect(nav.get_by_role("link", name="Зламане")).to_be_visible()
        expect(nav.get_by_role("link", name="Нотатки")).to_have_count(0)
        expect(nav.get_by_role("link", name="Дашборд")).to_be_visible()
    finally:
        server.shutdown()
        # The digest-mismatch preflight is an expected 502 for the tampered extension only.
        browser["console_errors"][:] = [m for m in browser["console_errors"] if "502" not in m]
