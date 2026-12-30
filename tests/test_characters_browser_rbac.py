"""#499 AC7: owner / non-owner / administrator for the installed Characters module,
in the Browser, through the real CORE process and its module Gateway.

A real CORE (uvicorn, disposable PostgreSQL) installs and activates the bundled
Characters package; the module's own HTTP service gets its token from CORE like
a Worker-started container and its database credentials from CORE; signed-in
administrator and brand moderators work through ``/api/modules/characters/v1``
and open the module page in the panel.
"""

import base64
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse

import httpx
import pytest

from tests.test_install_join_modules_e2e import SETUP, module_runtime_env  # noqa: F401  (fixture)
from tests.test_node_process_acceptance import (  # noqa: F401  (fixtures)
    config_contour, module_postgres, node_dependencies, redis_url, requires_openssl)

SPRITE_GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
PROFILE = {"name": "Герой", "language": "uk", "enabled": True, "system_prompt": "Повний профіль",
           "voice": {"provider": "none"}, "visual": {"style": "doc"}, "generation": {"steps": 20},
           "publishing": {"enabled": False}}


@pytest.fixture
def knowledge_share(tmp_path, monkeypatch):
    root = tmp_path / "knowledge-share"
    root.mkdir()
    monkeypatch.setenv("VERTEP_SHARE_ROOT", str(root))
    return root


@requires_openssl
@pytest.mark.parametrize("config_contour", ["fresh"], indirect=True)
def test_owner_non_owner_and_admin_through_the_gateway_in_the_browser(knowledge_share, module_runtime_env, config_contour,
                                                                      tmp_path, monkeypatch, request):
    from tests.test_media_browser_e2e import sync_playwright, expect
    from tests.test_provider_process_acceptance import PASSWORD
    from tests.test_unified_ui_browser_e2e import _select
    c = config_contour
    url, api = c["url"], c["api"]
    done = httpx.post(url + "/api/setup/complete", headers=SETUP, timeout=60, json={
        "setup_action": "install_core", "installation_name": "CORE", "username": "admin", "password": PASSWORD,
        "password_confirmation": PASSWORD, "ai_backend": "skip"})
    assert done.status_code == 200, done.text
    # -- the node that runs the module container: enrollment and its own service ----
    from core.node_registry import create_node_csr
    from core.version import WORKER_API
    token = api.post("/api/nodes/registration-tokens", json={}).json()["token"]
    enrolled = httpx.post(url + "/api/nodes/register", timeout=30, json={
        "registration_token": token, "node_id": "cpu-node", "csr": create_node_csr("cpu-node", tmp_path / "pki"),
        "capabilities": ["text_generation"], "version": "test", "enrollment_id": "cpu-node-characters",
        "hardware": {"gpu_available": False, "vram_mb": 0, "cpu_cores": 4, "ram_mb": 8192}})
    assert enrolled.status_code == 200, enrolled.text
    node_auth = {"X-Vertep-Token": enrolled.json()["jwt"]}
    granted = api.put("/api/nodes/cpu-node/capabilities", json={"allowed_capabilities": ["text_generation"]})
    assert granted.status_code == 200, granted.text
    monkeypatch.setenv("VERTEP_CORE_URL", url)
    monkeypatch.setenv("VERTEP_MODULE_TOKEN", "pending")
    monkeypatch.setenv("CHARACTERS_ROOT", str(tmp_path / "module-data" / "characters"))
    from modules.characters import characters_logic, characters_module
    request.getfixturevalue("character_database_pool")
    from core.module.lifecycle import bundled_manifest
    for target in (characters_logic, characters_module):
        monkeypatch.setattr(target, "CORE", url)
    server = ThreadingHTTPServer(("127.0.0.1", 0), characters_module.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    inventory = [{**bundled_manifest("characters"), "ready": True, "endpoint": f"http://127.0.0.1:{server.server_address[1]}"}]
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "modules" / "brands"))
    import brands_module
    monkeypatch.setattr(brands_module, "CORE", url)
    monkeypatch.setattr(brands_module, "_state", {"connection": None, "store": None})
    brand_server = ThreadingHTTPServer(("127.0.0.1", 0), brands_module.Handler)
    threading.Thread(target=brand_server.serve_forever, daemon=True).start()
    inventory.append({**bundled_manifest("brands"), "ready": True,
                      "endpoint": f"http://127.0.0.1:{brand_server.server_port}"})
    stop = threading.Event()

    def heartbeat():
        return httpx.post(url + "/api/workers/heartbeat", headers=node_auth, timeout=30, json={
            "node_name": "cpu-node", "worker_api": WORKER_API, "status": "FREE", "runtime_instance_id": "cpu-node-1",
            "capabilities": ["text_generation"], "gpu_available": False, "vram_mb": 0, "cpu_cores": 4,
            "ram_mb": 8192, "module_inventory": inventory,
            "self_test": {"status": "PASSED", "checked_at": datetime.now(timezone.utc).isoformat(),
                          "module_results": {"text": {"status": "PASSED"}}}})

    def keep_reporting():
        while not stop.wait(1):
            heartbeat()

    assert heartbeat().status_code == 200
    reporter = threading.Thread(target=keep_reporting, daemon=True)
    reporter.start()
    try:
        # -- the administrator installs, places, approves and activates the module ---
        assert api.post("/api/nodes/module-registry/lifecycle/install", json={"bundled": "characters"}).status_code == 200
        assert api.put("/api/nodes/module-registry/placement/characters", json={"node_ids": ["cpu-node"]}).status_code == 200
        approval = api.put("/api/nodes/module-registry/approval/characters",
                           json={"permissions": ["characters.read", "characters.write", "characters.collaborate", "characters.files"]})
        assert approval.status_code == 200, approval.text
        # The container's token and database credentials come from CORE; activation already
        # calls the module (#651 file migration), so the token is there before it.
        issued = httpx.post(url + "/api/modules/token", headers=node_auth, timeout=30,
                            json={"node_name": "cpu-node", "module_id": "characters"})
        assert issued.status_code == 200, issued.text
        for target in (characters_logic, characters_module):
            monkeypatch.setattr(target, "TOKEN", issued.json()["token"])
        activated = api.post("/api/nodes/module-registry/lifecycle/activate", json={"module_id": "characters"})
        assert activated.status_code == 200 and activated.json()["state"] == "ACTIVE", activated.text
        characters_logic.CharactersModule()  # provisions its tables in its own schema via CORE credentials

        registry = "/api/nodes/module-registry"
        assert api.post(registry + "/lifecycle/install", json={"bundled": "brands"}).status_code == 200
        assert api.put(registry + "/placement/brands", json={"node_ids": ["cpu-node"]}).status_code == 200
        activated = api.post(registry + "/lifecycle/activate", json={"module_id": "brands"})
        assert activated.status_code == 200, activated.text
        issued = httpx.post(url + "/api/modules/token", headers=node_auth, timeout=30,
                            json={"node_name": "cpu-node", "module_id": "brands"})
        assert issued.status_code == 200, issued.text
        monkeypatch.setattr(brands_module, "TOKEN", issued.json()["token"])
        assert heartbeat().status_code == 200
        for brand in ("brand-a", "brand-b"):
            assert api.post("/api/brands", json={"id": brand, "name": brand}).status_code == 200
        for user, brand in (("mod-a", "brand-a"), ("mod-b", "brand-b")):
            created = api.post("/api/settings/users", json={"user": user, "role": "moderator", "brands": [brand],
                                                            "password": f"{user}-password-123"})
            assert created.status_code == 200, created.text

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**({"executable_path": executable} if (executable := os.getenv("VERTEP_TEST_CHROMIUM_PATH")) else {}))

            def session(user, password):
                context = browser.new_context()
                context.route("**/*", lambda route: route.continue_()
                              if urlparse(route.request.url).hostname in {"localhost", "127.0.0.1"} else route.abort())
                auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
                assert context.request.post(url + "/api/session", headers={"Authorization": auth}).status == 200
                csrf = next(cookie["value"] for cookie in context.cookies() if cookie["name"] == "vertep_csrf")
                return context, {"x-csrf-token": csrf}

            def module_api(context, headers, method, path, body=None):
                response = context.request.fetch(url + "/api/modules/characters/v1" + path, method=method,
                                                 headers=headers, data=json.dumps(body) if body is not None else None)
                return response.status

            admin, admin_h = session("admin", PASSWORD)
            mod_a, mod_a_h = session("mod-a", "mod-a-password-123")
            mod_b, mod_b_h = session("mod-b", "mod-b-password-123")
            try:
                headers_b = {**mod_b_h, "content-type": "application/json"}
                headers_a = {**mod_a_h, "content-type": "application/json"}
                headers_admin = {**admin_h, "content-type": "application/json"}
                assert module_api(mod_b, headers_b, "POST", "/characters?brand_id=brand-b", {"id": "hero", **PROFILE}) == 201
                assert module_api(mod_a, headers_a, "POST", "/characters?brand_id=brand-b", {"id": "spy", **PROFILE}) == 403
                assert module_api(mod_a, headers_a, "PUT", "/characters/hero?brand_id=brand-a", {"name": "Чужий"}) == 409
                assert module_api(mod_a, headers_a, "POST", "/characters/hero/activate?brand_id=brand-b") == 403
                assert module_api(mod_b, headers_b, "POST", "/characters/hero/activate?brand_id=brand-b") == 200
                assert module_api(admin, headers_admin, "POST", "/characters?brand_id=brand-a", {"id": "admin-made", **PROFILE}) == 201
                assert module_api(admin, headers_admin, "PUT", "/characters/hero?brand_id=brand-b", {"name": "Герой 2"}) == 200

                # #670: authenticated browser -> CORE Gateway -> Characters -> token-only CORE file API.
                sources = url + "/api/modules/characters/v1/characters/hero/knowledge/sources"
                brand_q = "?brand_id=brand-b"
                def book(name):
                    response = mod_b.request.post(sources + brand_q, headers=headers_b,
                                                  data=json.dumps({"title": name, "content": name, "rights_status": "owned"}))
                    assert response.status == 201, response.text()
                    source = response.json()
                    assert (knowledge_share / source["file_path"]).read_text() == name
                    location = sources + "/" + source["source_id"]
                    chunked = mod_b.request.post(location + "/chunks" + brand_q, headers=headers_b,
                                                data=json.dumps({"chunks": [{"content": name, "page_number": 1}]}))
                    assert chunked.ok, chunked.text()
                    return source, location
                source, location = book("unshared regression book")
                deleted = mod_b.request.delete(location + brand_q, headers=headers_b)
                assert deleted.ok, deleted.text()
                assert not (knowledge_share / source["file_path"]).exists()
                metadata = mod_b.request.get(location + brand_q).json()
                assert metadata["file_path"] is None and metadata["rights_status"] == "revoked"
                assert mod_b.request.get(location + "/chunks" + brand_q).json() == []
                assert mod_b.request.get(url + "/api/modules/characters/v1/characters/hero").ok
                late = mod_b.request.post(location + "/chunks" + brand_q, headers=headers_b,
                                          data=json.dumps({"chunks": [{"content": "late extraction"}]}))
                assert late.status == 409, late.text()
                shared, shared_location = book("shared regression book")
                # Seed the existing #651 metadata link without physically duplicating the book.
                characters_logic.execute("INSERT INTO character_knowledge_sources "
                                         "(source_id, character_id, title, source_type, language, version, sha256, "
                                         "rights_status, file_path, size_bytes, created_by, shared_file) "
                                         "SELECT %s, %s, title, source_type, language, version, sha256, rights_status, "
                                         "file_path, size_bytes, created_by, TRUE FROM character_knowledge_sources WHERE source_id = %s",
                                         ("shared-book-link", "admin-made", shared["source_id"]))
                for context, headers, query, expected in ((mod_a, headers_a, brand_q, 403),
                                                           (mod_a, headers_a, "?brand_id=brand-a", 403),
                                                           (mod_b, headers_b, brand_q, 409),
                                                           (admin, headers_admin, brand_q, 409)):
                    denied = context.request.delete(shared_location + query, headers=headers)
                    assert denied.status == expected, denied.text()
                    if expected == 409:
                        assert "linked" in denied.text()
                assert (knowledge_share / shared["file_path"]).read_text() == "shared regression book"
                assert mod_b.request.get(shared_location + brand_q).json()["file_path"] == shared["file_path"]
                assert mod_b.request.get(shared_location + "/chunks" + brand_q).json()
                assert admin.request.get(url + "/api/modules/characters/v1/characters/admin-made/knowledge/sources/shared-book-link").json()["file_path"] == shared["file_path"]
                # Deleting a character may not bypass the same shared-file guard.
                denied = admin.request.delete(url + "/api/modules/characters/v1/characters/admin-made?brand_id=brand-a", headers=headers_admin)
                assert denied.status == 409 and "linked" in denied.text(), denied.text()
                assert (knowledge_share / shared["file_path"]).exists()
                # A character cannot be given to a brand that does not exist, whichever way it is created.
                ghost = {"id": "ghost", **PROFILE}
                assert module_api(admin, headers_admin, "POST", "/characters?brand_id=vertep", ghost) == 422
                assert module_api(admin, headers_admin, "POST", "/characters?brand_id=vertep&brand_id=brand-a", ghost) == 422
                assert module_api(admin, headers_admin, "POST", "/migrate", {"owners": {"ghost": "vertep"}}) == 422
                assert module_api(admin, headers_admin, "POST", "/migrate", {"default_owner_brand": "vertep"}) == 422
                refused = admin.request.post(url + "/api/characters?brand_id=vertep", headers=headers_admin, data=json.dumps(ghost))
                assert refused.status == 422 and "не існує" in refused.json()["detail"]
                # A brand keeps existing while it owns characters, on both delete routes; an empty one can go.
                assert api.post("/api/brands", json={"id": "empty-brand", "name": "Empty"}).status_code == 200
                for route in ("/api/brands/", "/api/modules/brands/v1/brands/"):
                    refused = admin.request.delete(url + route + "brand-b", headers=headers_admin)
                    assert refused.status == 409 and "має персонажів" in refused.json()["detail"], refused.text()
                assert admin.request.delete(url + "/api/brands/empty-brand", headers=headers_admin).status == 200
                listed = mod_a.request.get(url + "/api/modules/characters/v1/characters?brand_id=brand-a").json()
                assert {item["id"] for item in listed} == {"hero", "admin-made"}  # active foreign + own brand
                assert next(item for item in listed if item["id"] == "hero")["is_owner"] is False
                catalog = url + "/api/modules/characters/v1/characters"
                scoped = mod_b.request.get(catalog)
                assert scoped.ok and {item["id"] for item in scoped.json()} == {"hero"}
                assert mod_b.request.get(catalog + "?brand_id=brand-a").status == 403
                assert {item["id"] for item in admin.request.get(catalog).json()} == {"hero", "admin-made"}

                # #654: unqualified details and nested routes follow the catalog.
                assert module_api(mod_b, headers_b, "GET", "/characters/admin-made") == 404
                assert module_api(mod_b, headers_b, "GET", "/characters/admin-made?brand_id=brand-a") == 403
                for nested in ("references", "collaborations", "can-generate"):
                    assert module_api(mod_b, headers_b, "GET", f"/characters/admin-made/{nested}") == 404
                assert module_api(mod_a, headers_a, "GET", "/characters/admin-made") == 200
                assert module_api(mod_a, headers_a, "GET", "/characters/hero") == 200
                assert module_api(mod_a, headers_a, "GET", "/characters/hero/versions") == 403
                assert module_api(mod_a, headers_a, "GET", "/characters/hero/usage") == 403
                assert module_api(mod_b, headers_b, "POST", "/characters/hero/deactivate?brand_id=brand-b") == 200
                assert module_api(mod_a, headers_a, "GET", "/characters/hero") == 404
                assert module_api(mod_a, headers_a, "GET", "/characters/hero?brand_id=brand-b") == 403
                assert module_api(mod_b, headers_b, "POST", "/characters/hero/activate?brand_id=brand-b") == 200
                assert module_api(admin, headers_admin, "GET", "/characters/admin-made") == 200

                # #659: reject invalid generation configuration before any profile change.
                old = admin.request.get(catalog + "/hero").json()
                assert module_api(admin, headers_admin, "PUT", "/characters/hero?brand_id=brand-b",
                                  {"name": "invalid", "generation": {"max_retries": -5}}) == 422
                assert admin.request.get(catalog + "/hero").json() == old
                prior_versions = mod_b.request.get(catalog + "/hero/versions")
                assert prior_versions.ok and any(row["action"] == "update" for row in prior_versions.json())
                # A roster link is a real reference owned by Brands, not a local fixture.
                brand = admin.request.get(url + "/api/brands").json()
                linked = next(item for item in brand if item["id"] == "brand-a")
                linked["metadata"] = {**(linked.get("metadata") or {}), "character_roster_ids": ["hero"]}
                linked_response = admin.request.put(url + "/api/brands/brand-a", headers=headers_admin, data=json.dumps(linked))
                assert linked_response.ok, linked_response.text()
                usage = mod_b.request.get(catalog + "/hero/usage")
                assert usage.ok and usage.json() == {"character_id": "hero", "total_jobs": 0, "total_brands": 1}
                refused = mod_b.request.delete(catalog + "/hero?brand_id=brand-b", headers=headers_b)
                assert refused.status == 409 and "brands: 1" in refused.text()
                assert mod_b.request.get(catalog + "/hero").ok
                assert mod_b.request.get(url + "/api/modules/self/characters/hero/usage").status == 403
                for context in (admin, mod_a, mod_b):
                    page = context.new_page()
                    page.goto(url + "/modules/characters")
                    expect(page.get_by_test_id("module-extension-frame")).to_be_visible(timeout=20000)
                    page.close()

                # The panel page "Персонажі" works only through the module (0.0.4.42): create with
                # the owner brand, reload, edit, and a duplicate ID keeps the editor open.
                page = admin.new_page()
                page.goto(url + "/characters")
                create = page.get_by_test_id("create-character-button")
                expect(create).to_be_enabled(timeout=20000)
                create.click()
                modal = page.get_by_test_id("character-modal")
                page.get_by_test_id("character-id-input").fill("panel-made")
                page.get_by_test_id("character-name-input").fill("З панелі")
                page.get_by_test_id("character-owner-brand").select_option("brand-a")
                page.get_by_role("button", name="Зберегти").click()
                expect(modal).to_be_hidden()
                made = admin.request.get(url + "/api/modules/characters/v1/characters/panel-made?brand_id=brand-a").json()
                assert made["name"] == "З панелі" and made["owner_brand_id"] == "brand-a"
                page.reload()
                page.get_by_test_id("characters-search").fill("panel-made")
                # «Редагувати» opens the character profile, which saves through the module.
                page.get_by_test_id("edit-character-button").first.click()
                expect(page).to_have_url(re.compile(r"/characters/panel-made$"))
                page.get_by_test_id("character-name").fill("З панелі 2")
                with page.expect_response(lambda r: r.request.method == "PUT" and "/characters/panel-made" in r.url) as edited:
                    page.get_by_test_id("character-save-btn").click()
                assert edited.value.ok
                assert admin.request.get(url + "/api/modules/characters/v1/characters/panel-made?brand_id=brand-a").json()["name"] == "З панелі 2"

                # Upload a sprite through the real Characters module, reopen the
                # profile, then check Studio reads the stored image.
                page.goto(url + "/mc/characters/panel-made")
                sprite = page.get_by_test_id("mc-character-sprite-dynamic")
                with page.expect_response(lambda r: r.request.method == "POST" and "purpose=sprite_dynamic" in r.url) as saved_sprite:
                    sprite.locator("input").set_input_files({"name": "walk.gif", "mimeType": "image/gif", "buffer": SPRITE_GIF})
                assert saved_sprite.value.ok, saved_sprite.value.text()
                page.goto(url + "/mc/characters")
                page.goto(url + "/mc/characters/panel-made")
                expect(sprite.locator("img")).to_have_js_property("naturalWidth", 1)
                page.get_by_test_id("character-tab-history").click()
                expect(page.get_by_test_id("character-history")).to_be_visible(timeout=20000)
                expect(page.get_by_test_id("character-revision").first).to_contain_text("Додавання референсу")
                expect(page.get_by_test_id("character-revision").nth(1)).to_contain_text("Редагування")
                expect(page.get_by_test_id("character-usage-jobs")).to_have_text("0")
                expect(page.get_by_test_id("character-usage-brands")).to_have_text("0")
                page.goto(url + "/mc/virtual-studio")
                actor = page.get_by_test_id("studio-actor-panel-made")
                expect(actor.locator("img")).to_have_attribute("src", re.compile(r"/panel-made/references/[0-9a-f-]+\.gif$"))
                other = mod_b.new_page()
                other.goto(url + "/mc/virtual-studio")
                expect(other.get_by_test_id("studio-actor-hero")).to_be_visible(timeout=20000)
                expect(other.get_by_test_id("studio-actor-panel-made")).to_have_count(0)
                # #673: brand scope is the same in every layout and palette.
                for viewer, sees_foreign in ((page, True), (other, False)):
                    for layout in ("mc", "glass"):
                        for palette in ("light", "void"):
                            _select(viewer, "mc-layout-" + layout)
                            _select(viewer, "mc-theme-" + palette)
                            viewer.goto(url + "/mc/characters")
                            root = viewer.locator("html")
                            expect(root).to_have_attribute("data-vertep-ui-layout", layout)
                            expect(root).to_have_attribute("data-vertep-mc-theme", palette)
                            expect(viewer.get_by_test_id("character-card-hero")).to_be_visible(timeout=20000)
                            expect(viewer.get_by_test_id("character-card-panel-made")).to_have_count(int(sees_foreign))
                            viewer.goto(url + "/mc/characters/panel-made")
                            if sees_foreign:
                                expect(viewer.get_by_test_id("character-name")).to_have_value("З панелі 2", timeout=20000)
                            else:
                                expect(viewer.locator("app-error-state")).to_be_visible(timeout=20000)
                                expect(viewer.get_by_text("З панелі 2")).to_have_count(0)
                other.close()
                page.goto(url + "/characters")
                page.get_by_test_id("create-character-button").click()
                page.get_by_test_id("character-id-input").fill("panel-made")
                page.get_by_test_id("character-name-input").fill("Дубль")
                page.get_by_role("button", name="Зберегти").click()
                expect(modal).to_be_visible()
                # Validation: the module refuses an unsafe ID (422) and the editor stays open.
                page.get_by_test_id("character-id-input").fill("bad id!")
                page.get_by_role("button", name="Зберегти").click()
                expect(modal).to_be_visible()
                listed = admin.request.get(url + "/api/modules/characters/v1/characters").json()
                assert [item["id"] for item in listed].count("panel-made") == 1
                assert "bad id!" not in {item["id"] for item in listed}
                page.close()

                # Free character deletion through actual MC UI and module -> CORE callback.
                page = admin.new_page()
                page.goto(url + "/mc/characters/panel-made")
                page.get_by_test_id("character-delete-btn").click()
                page.get_by_role("dialog", name="Видалити персонажа").get_by_role("button", name="Підтвердити").click()
                expect(page).to_have_url(re.compile(r"/mc/characters$"))
                assert admin.request.get(catalog + "/panel-made").status == 404
                page.close()
            finally:
                browser.close()
    finally:
        stop.set()
        reporter.join(timeout=5)
        server.shutdown()
        server.server_close()
        brand_server.shutdown()
        brand_server.server_close()
        if brands_module._state["connection"]:
            brands_module._state["connection"].close()
