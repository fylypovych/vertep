"""Browser -> disposable CORE -> persisted media mutations (Issue #255).

The existing Job review Browser coverage drives mocked ``page.route`` handlers,
so it cannot prove that a Web mutation reaches CORE and is persisted.  These
scenarios serve the real FastAPI app and the production Angular build on a
loopback socket and drive the real review endpoints through the Browser.

External providers use ``tests/media_harness.py``. The Characters HTTP handler
reads the same disposable profiles as the media workers instead of PostgreSQL.
Jobs, the task queue, leases, review endpoints and artifact persistence stay
real.  The disposable backend is a test API, not a production installation.

Criteria: #184.2 (history selection, scene/all image revision/regenerate,
stale 409), #184.4 (Job creation, script review, video review, publication),
#184.5 (only provider transports substituted), #184.6 (pageerror/console
collectors; CI sets ``VERTEP_REQUIRE_MEDIA_BROWSER_E2E=1`` so a missing
requirement fails instead of skipping).
"""

from __future__ import annotations

import base64
import os
import re
import socket
import threading
import time
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import uvicorn

from core.app import app
from tests import media_harness as harness

ROOT = Path(__file__).resolve().parents[1]
WORKER_TOKEN = "media-browser-worker-token"
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "vertep-test-admin-secret")
REQUIRE = os.getenv("VERTEP_REQUIRE_MEDIA_BROWSER_E2E") == "1"

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover - dependency is required in CI
    if REQUIRE:
        pytest.fail("playwright is not installed; media Browser proof is required",
                    pytrace=False)
    pytest.skip("playwright is not installed", allow_module_level=True)


def _unsatisfied(message: str):
    if REQUIRE:
        pytest.fail(message, pytrace=False)
    pytest.skip(message)


def _web_dist() -> Path:
    for candidate in (ROOT / "web-v2/dist/vertep-admin-v2/browser",
                      ROOT / "web-v2/dist/vertep-admin-v2"):
        if (candidate / "index.html").is_file():
            return candidate
        if (candidate / "browser/index.html").is_file():
            return candidate / "browser"
    _unsatisfied("web-v2 production build is missing; run `npm run build` in web-v2")
    raise AssertionError("unreachable")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _wait_until(predicate, timeout=60, interval=0.2, message="condition", on_timeout=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    detail = f" ({on_timeout()})" if on_timeout else ""
    pytest.fail(f"Timed out waiting for {message}{detail}")


@contextmanager
def _character_catalog(base, monkeypatch):
    """Expose the harness profiles through the real Gateway and Characters HTTP API."""
    from core.configuration import read_import_profile
    from core.module import gateway
    from core.module.instances import ModuleInstance
    from core.module.lifecycle import bundled_manifest
    from core.module.manifest import ModuleManifest

    token = gateway.issue_token("characters", harness.TEXT_NODE)
    monkeypatch.setenv("VERTEP_CORE_URL", base)
    monkeypatch.setenv("VERTEP_MODULE_TOKEN", token)
    from modules.characters import characters_module

    class FixtureCatalog:
        characters_root = Path(os.environ["CHARACTERS_ROOT"])

        def list_characters(self, brand_id):
            assert brand_id is None
            return [self.get_character(path.parent.name, brand_id)
                    for path in self.characters_root.glob("*/character.json")]

        def get_character(self, character_id, brand_id):
            return read_import_profile(self.characters_root, character_id).model_dump()

        def check_generation_allowed(self, character_id, brand_id):
            self.last_owner = brand_id
            for profile in self.list_characters(None):
                if profile["id"] == character_id and profile["enabled"]:
                    return True, []
            return False, ["Missing or inactive fixture character"]

    class FixtureKnowledgeStore:
        """The harness profiles have no approved knowledge or saved snapshots."""

        def __init__(self, characters_root):
            assert characters_root == FixtureCatalog.characters_root

        def query_context(self, character_id, body, *, actor, actor_brand, actor_role):
            if not any(profile["id"] == character_id for profile in FixtureCatalog().list_characters(None)):
                raise characters_module.KnowledgeError("Unknown fixture character", 404)
            return {"items": [], "no_grounded_sources": True,
                    "profile": body["profile"], "timeline_id": body["timeline_id"]}

    monkeypatch.setattr(characters_module, "TOKEN", token)
    monkeypatch.setattr(characters_module, "CharactersModule", FixtureCatalog)
    monkeypatch.setattr(characters_module, "CharacterKnowledgeStore", FixtureKnowledgeStore)
    with ThreadingHTTPServer(("127.0.0.1", 0), characters_module.Handler) as server:
        manifest = ModuleManifest.from_dict(bundled_manifest("characters"))
        instance = ModuleInstance(harness.TEXT_NODE, manifest, True, state="READY",
                                  endpoint=f"http://127.0.0.1:{server.server_port}")
        registry = gateway._registry()
        instances = registry.instances
        monkeypatch.setattr(registry, "instances", lambda module_id=None: (
            instances(module_id) + ([instance] if module_id in (None, "characters") else [])))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def core(tmp_path, monkeypatch):
    """Disposable CORE on a loopback socket with controlled provider transports."""
    _web_dist()
    monkeypatch.setenv("NODE_API_TOKEN", WORKER_TOKEN)
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setenv("DEMO_MODE", "true")
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="warning"))
    failures: list[BaseException] = []

    def _serve() -> None:
        try:
            server.run()
        except BaseException as exc:  # pragma: no cover - surfaced as a failure
            failures.append(exc)

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    auth = "Basic " + base64.b64encode(
        f"admin:{ADMIN_PASSWORD}".encode("utf-8")).decode("ascii")

    seen: dict[str, str] = {}

    def _ready() -> bool:
        if failures:
            pytest.fail(f"CORE server failed to start: {failures[0]!r}")
        ok, detail = _health_probe(base)
        if not ok and seen.get("detail") != detail:
            seen["detail"] = detail
            print(f"CORE health not ready: {detail}")
        return ok

    try:
        _wait_until(_ready, timeout=60, message="CORE to become healthy")
        with httpx.Client(base_url=base, headers={
                    "Authorization": auth, "x-vertep-token": WORKER_TOKEN},
                          timeout=30) as api:
            harness.reset_counters()
            harness.register_fleet(
                api, characters_root=tmp_path / "characters",
                character_id="browserchar", monkeypatch=monkeypatch)
            with _character_catalog(base, monkeypatch):
                listed = api.get("/api/modules/characters/v1/characters")
                listed.raise_for_status()
                character_id = listed.json()[0]["id"]
                yield {"url": base, "api": api, "auth": auth, "characters": tmp_path,
                       "character_id": character_id, "monkeypatch": monkeypatch}
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def _health_probe(base: str) -> tuple[bool, str]:
    try:
        response = httpx.get(f"{base}/api/health", timeout=15)
        return response.status_code == 200, f"HTTP {response.status_code}: {response.text[:200]}"
    except httpx.HTTPError as exc:
        return False, repr(exc)


@pytest.fixture
def browser(core):
    """Authenticated Chromium context with pageerror/console collectors."""
    with sync_playwright() as playwright:
        instance = playwright.chromium.launch()
        context = instance.new_context(base_url=core["url"])
        context.set_default_timeout(20_000)
        response = context.request.post(
            f"{core['url']}/api/session",
            headers={"Authorization": core["auth"]})
        assert response.ok, response.text()
        page = context.new_page()
        page_errors: list[str] = []
        console_errors: list[str] = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.on("console", lambda message: console_errors.append(message.text)
                if message.type == "error" else None)
        yield {"page": page, "page_errors": page_errors,
               "console_errors": console_errors, "url": core["url"]}
        assert page_errors == [], f"uncaught page errors: {page_errors}"
        assert console_errors == [], f"console errors: {console_errors}"
        context.close()
        instance.close()


def _open_job(browser, job_id: str):
    page = browser["page"]
    page.goto(f"{browser['url']}/jobs/{job_id}")
    expect(page).to_have_url(f"{browser['url']}/mc/jobs/{job_id}")
    detail = page.get_by_test_id("mc-job-detail")
    expect(detail).to_be_visible()
    expect(detail).to_contain_text(f"ID: {job_id}")
    return page


def _approve_dialog(page):
    dialog = page.get_by_role("dialog").last
    expect(dialog).to_be_visible()
    dialog.get_by_role("button").last.click()


def _script_and_storyboard_ready(api, monkeypatch, character_id: str) -> str:
    job_id = harness.create_job(api, topic="Browser storyboard",
                                character_id=character_id)
    harness.approve_script_only(api, job_id, monkeypatch)
    harness.run_storyboard_task(api, job_id, monkeypatch)
    harness.wait_for_status(api, job_id, "STORYBOARD_PENDING_APPROVAL")
    harness.submit_storyboard_previews(api, job_id, count=2)
    harness.wait_for_status(api, job_id, "STORYBOARD_READY")
    return job_id


def test_browser_job_creation_and_script_review_are_persisted(core, browser):
    """#184.4: create and review the script through the Web UI, read it back from CORE."""
    page = browser["page"]
    api = core["api"]
    page.goto(f"{browser['url']}/jobs")
    expect(page.get_by_test_id("jobs-page")).to_be_visible()
    page.get_by_test_id("create-job-button").click()
    modal = page.get_by_test_id("create-job-modal")
    expect(modal).to_be_visible()
    modal.get_by_test_id("job-topic-input").fill("Browser created job")
    modal.get_by_test_id("job-character-select").select_option(core["character_id"])
    for _ in range(3):
        modal.get_by_test_id("job-create-next").click()
    with page.expect_response(
            lambda response: response.request.method == "POST"
            and response.url.endswith("/api/jobs")) as created:
        modal.get_by_test_id("job-create-submit").click()
    assert created.value.ok, created.value.text()
    job_id = created.value.json()["job_id"]
    expect(modal).to_be_hidden()

    job = harness.get_job(api, job_id)
    assert job["topic"] == "Browser created job"
    assert job["character_id"] == core["character_id"]

    harness.run_script_task(api, job_id)
    harness.wait_for_status(api, job_id, "SCRIPT_PENDING_APPROVAL")
    _open_job(browser, job_id)
    expect(page.get_by_test_id("job-script")).to_be_visible()

    revision = "Додай більше деталей у сценарій"
    page.once("dialog", lambda dialog: dialog.accept(revision))
    with page.expect_response(
            lambda response: response.request.method == "POST"
            and response.url.endswith("/script/revision")) as revised:
        page.get_by_test_id("revision-script-button").click()
    assert revised.value.ok, revised.value.text()
    assert harness.get_job(api, job_id)["revision"] == revision
    regenerated = api.post(f"/api/jobs/{job_id}/script/regenerate",
                           json={"revision": revision, "actor": "harness"})
    assert regenerated.status_code == 200, regenerated.text
    harness.wait_for_status(api, job_id, "SCRIPT_QUEUED")
    harness.run_script_task(api, job_id, expect_revision=revision)
    harness.wait_for_status(api, job_id, "SCRIPT_PENDING_APPROVAL")

    page.reload()
    with page.expect_response(
            lambda response: response.request.method == "POST"
            and response.url.endswith("/script/approve")) as approved:
        page.get_by_test_id("approve-script-button").click()
    assert approved.value.ok, approved.value.text()
    harness.wait_for_status(api, job_id, "STORYBOARD_QUEUED")

    harness.run_storyboard_task(api, job_id, core["monkeypatch"])
    harness.wait_for_status(api, job_id, "STORYBOARD_PENDING_APPROVAL")
    harness.submit_storyboard_previews(api, job_id, count=2)
    ready = harness.wait_for_status(api, job_id, "STORYBOARD_READY")
    assert ready["active_storyboard_version"] == 1


def test_browser_storyboard_history_revision_regenerate_and_stale_conflict(
        core, browser):
    """#184.2: scene/all image mutations, version history and a stale 409 in the UI."""
    page = browser["page"]
    api = core["api"]
    job_id = _script_and_storyboard_ready(api, core["monkeypatch"], core["character_id"])
    _open_job(browser, job_id)
    storyboard = page.get_by_test_id("job-storyboard")
    expect(storyboard).to_be_visible()
    assert storyboard.get_by_test_id("scene-preview-image").count() == 2
    expect(page.get_by_test_id("storyboard-version-select")).to_be_visible()

    with page.expect_response(
            lambda response: response.request.method == "POST"
            and response.url.endswith("/storyboards/images/revision")) as scene:
        storyboard.get_by_role("button", name="Перегенерувати сцену").first.click()
    assert scene.value.ok, scene.value.text()
    assert scene.value.request.post_data_json["scene_indexes"] == [1]
    board = harness.active_storyboard(api, job_id)
    assert board["image_version"] == 2
    harness.submit_storyboard_previews(api, job_id, count=1)
    _wait_until(lambda: harness.active_storyboard(api, job_id)["image_status"] == "ready",
                message="scene preview to become ready")

    page.reload()
    storyboard = page.get_by_test_id("job-storyboard")
    with page.expect_response(
            lambda response: response.request.method == "POST"
            and response.url.endswith("/storyboards/images/regenerate")) as all_images:
        storyboard.get_by_role("button", name=re.compile("Перегенерувати всі")).click()
    assert all_images.value.ok, all_images.value.text()
    board = harness.active_storyboard(api, job_id)
    assert board["image_version"] == 3
    harness.submit_storyboard_previews(api, job_id, count=2)
    _wait_until(lambda: harness.active_storyboard(api, job_id)["image_status"] == "ready",
                message="regenerated previews to become ready")

    page.reload()
    revision = "Переробити композицію кадрів"
    page.once("dialog", lambda dialog: dialog.accept(revision))
    with page.expect_response(
            lambda response: response.request.method == "POST"
            and response.url.endswith("/storyboards/regenerate")) as storyboard_revision:
        page.get_by_test_id("revision-job-button").click()
    assert storyboard_revision.value.ok, storyboard_revision.value.text()
    harness.run_storyboard_task(api, job_id, core["monkeypatch"], expect_revision=revision)
    harness.wait_for_status(api, job_id, "STORYBOARD_PENDING_APPROVAL")
    harness.submit_storyboard_previews(api, job_id, count=2)
    board = harness.wait_for_status(api, job_id, "STORYBOARD_READY")
    assert board["active_storyboard_version"] == 2

    page.reload()
    select = page.get_by_test_id("storyboard-version-select")
    select.select_option("1")
    expect(page.get_by_test_id("job-storyboard")).not_to_contain_text("[sb-rev:")
    select.select_option("2")
    expect(page.get_by_test_id("job-storyboard")).to_contain_text("[sb-rev:")

    current = harness.active_storyboard(api, job_id)
    api.post(f"/api/jobs/{job_id}/storyboards/images/revision", json={
        "version": current["version"], "actor": "harness",
        "image_version": current["image_version"]})
    with page.expect_response(
            lambda response: response.request.method == "POST"
            and response.url.endswith("/storyboards/images/approve")) as stale:
        page.get_by_test_id("job-storyboard").get_by_role(
            "button", name=re.compile("Затвердити прев")).click()
    assert stale.value.status == 409
    expect(page.get_by_test_id("job-conflict-banner")).to_be_visible()
    browser["console_errors"][:] = [
        message for message in browser["console_errors"] if "status of 409" not in message]

    harness.submit_storyboard_previews(api, job_id, count=2)
    _wait_until(lambda: harness.active_storyboard(api, job_id)["image_status"] == "ready",
                message="post-conflict previews to become ready")
    page.reload()
    with page.expect_response(
            lambda response: response.request.method == "POST"
            and response.url.endswith("/storyboards/images/approve")) as image_ok:
        page.get_by_test_id("job-storyboard").get_by_role(
            "button", name=re.compile("Затвердити прев")).click()
    assert image_ok.value.ok, image_ok.value.text()
    with page.expect_response(
            lambda response: response.request.method == "POST"
            and response.url.endswith("/storyboards/approve")) as final_ok:
        page.get_by_test_id("approve-final-button").click()
    assert final_ok.value.ok, final_ok.value.text()
    harness.wait_for_status(api, job_id, "ASSET_GENERATION")


def test_browser_video_review_and_publication_are_persisted(core, browser):
    """#184.4: video revision/regenerate/approve and publication through the UI."""
    page = browser["page"]
    api = core["api"]
    job_id = harness.create_job(api, topic="Browser video", character_id="browserchar")
    harness.approve_script(api, job_id, core["monkeypatch"])
    harness.generate_assets(api, job_id, core["monkeypatch"])
    harness.wait_for_video(api, job_id, min_version=1)

    _open_job(browser, job_id)
    expect(page.get_by_test_id("video-approval-section")).to_be_visible()
    page.once("dialog", lambda dialog: dialog.accept("regenerate"))
    with page.expect_response(
            lambda response: response.request.method == "POST"
            and response.url.endswith("/video/revision")) as revision:
        page.get_by_test_id("revision-video-button").first.click()
    assert revision.value.ok, revision.value.text()
    assert harness.get_job(api, job_id)["status"] == "VIDEO_REVISION_REQUESTED"

    with page.expect_response(
            lambda response: response.request.method == "POST"
            and response.url.endswith("/video/regenerate")) as regenerate:
        page.get_by_test_id("regenerate-video-button").first.click()
        _approve_dialog(page)
    assert regenerate.value.ok, regenerate.value.text()
    harness.wait_for_video(api, job_id, min_version=2)

    page.reload()
    with page.expect_response(
            lambda response: response.request.method == "POST"
            and response.url.endswith("/video/approve")) as approved:
        page.get_by_test_id("approve-video-button").first.click()
    assert approved.value.ok, approved.value.text()
    harness.wait_for_status(api, job_id, "READY")

    harness.register_publisher(api)
    page.reload()
    with page.expect_response(
            lambda response: response.request.method == "POST"
            and response.url.endswith("/publish")) as published:
        page.get_by_test_id("publish-confirm-button").click()
    assert published.value.ok, published.value.text()
    task = harness.claim_publish(api, job_id, channel="youtube")
    harness.submit_publish_receipt(
        api, job_id, task, harness.sandbox_receipt("youtube", task))
    harness.wait_for_status(api, job_id, "PUBLISHED")

    page.reload()
    results = page.get_by_test_id("publication-results")
    expect(results).to_be_visible()
    expect(results).to_contain_text("YouTube")
    job = harness.get_job(api, job_id)
    assert job["publication_results"]["youtube"]["status"] == "PUBLISHED"


def test_photo_post_import_uses_real_api_and_schedules_hundred(tmp_path, monkeypatch):
    """Issue #636: browser multipart -> real Publisher import -> durable CORE queue."""
    from io import BytesIO
    from types import SimpleNamespace

    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    from PIL import Image

    from core import photo_post_policy
    from core.api import photo_posts
    from core.models import Channel
    from core.module import navigation
    from core.photo_post_queue import Destination
    from tests.test_photo_post_import import archive, document

    dist = _web_dist()
    monkeypatch.setattr(photo_posts, "store", SimpleNamespace(root=tmp_path))
    brand_id = "photo-browser"
    brand = {"id": brand_id, "enabled": True, "name": "Photo browser",
             "publication_policy": "approval_required"}
    monkeypatch.setattr(photo_posts.brand_store, "get_brand", lambda key: brand if key == brand_id else None)
    monkeypatch.setattr(navigation, "module_ready", lambda module: True)
    targets = [Destination("fb", "facebook", "123"), Destination("ig", "instagram", "456")]
    channels = [Channel(channel_id=d.channel_id, channel_type=d.platform, brand_id=brand_id,
                        target=d.target) for d in targets]
    monkeypatch.setattr(photo_post_policy.brand_store, "list_channels", lambda key: channels)
    monkeypatch.setattr(photo_post_policy.brand_store, "module_active", lambda: False)
    monkeypatch.setattr(photo_post_policy, "ensure_secret_store", lambda: {
        "channel:fb:facebook_access_token": "fixture-fb", "channel:ig:instagram_access_token": "fixture-ig",
    })
    # External delivery readiness only: a future schedule must never contact Meta.
    monkeypatch.setattr(photo_posts, "_delivery_readiness",
                        lambda: photo_posts.DeliveryReadiness(frozenset(targets), True))

    app = FastAPI()

    @app.middleware("http")
    async def fixture_identity(request: Request, call_next):
        request.state.vertep_identity = ("photo-editor", "admin")
        request.state.vertep_brands = {brand_id}
        return await call_next(request)

    app.include_router(photo_posts.router)
    api = TestClient(app)
    base = "/api/publisher/photo-posts"
    rows = [(f"{i}.jpg", f"Browser caption {i}") for i in range(100)]
    jpeg = BytesIO()
    Image.new("RGB", (4, 4), "red").save(jpeg, "JPEG")
    docx = document(rows)
    photos = archive([(name, jpeg.getvalue()) for name, _ in rows])
    replies = {}

    def fulfill(route):
        req = route.request
        url = httpx.URL(req.url)
        path = url.path
        if path.startswith(base):
            result = api.request(req.method, url.raw_path.decode(), content=req.post_data_buffer,
                                 headers={k: v for k, v in req.headers.items() if k == "content-type"})
            content_type = result.headers["content-type"]
            if content_type.startswith("application/json"):  # the list also loads the photos themselves
                replies[path] = result.json()
            return route.fulfill(status=result.status_code, content_type=content_type, body=result.content)
        if path.startswith("/api/"):
            payload = {
                "/api/session": {"authenticated": True, "username": "admin", "user": "admin", "role": "admin"},
                "/api/status": {"system": {"state": "NORMAL"}},
                "/api/brands": [brand],
                f"/api/brands/{brand_id}/channels": [channel.model_dump(mode="json") for channel in channels],
                "/api/modules/navigation": {"items": [{
                    "module_id": "publishing", "id": "publishing", "label": "Опубліковане",
                    "path": "/published", "group": "content", "admin_only": False,
                }]},
                "/api/system/backups/available": {"available": False},
            }
            return route.fulfill(json=payload.get(path, []))
        file = dist / ("index.html" if path == "/published" else path.removeprefix("/"))
        if file.is_file():
            return route.fulfill(path=file)
        return route.fulfill(status=404, body="Not found")

    with sync_playwright() as playwright:
        launch_options = {}
        if executable := os.getenv("VERTEP_TEST_CHROMIUM_PATH"):
            launch_options["executable_path"] = executable
        with playwright.chromium.launch(**launch_options) as instance:
            page = instance.new_page(timezone_id="Europe/Warsaw")
            page.add_init_script("localStorage.setItem('vertep_ui_version', 'v2');")
            page.route("**/*", fulfill)
            page.goto("http://vertep.test/published")
            page.get_by_test_id("open-photo-posts").click()
            page.get_by_test_id("photo-brand").select_option(brand_id)
            page.get_by_test_id("photo-document").set_input_files({
                "name": "posts.docx", "mimeType": "application/octet-stream", "buffer": docx,
            })
            page.get_by_test_id("photo-zip").set_input_files({
                "name": "photos.zip", "mimeType": "application/zip", "buffer": photos,
            })
            page.get_by_test_id("photo-preview").click()
            expect(page.get_by_test_id("photo-preview-row")).to_have_count(100)
            preview_result = page.get_by_test_id("photo-preview-result")

            def expect_preview_counts(ready, duplicates, errors):
                # The redesigned preview shows separate label/value cards, not
                # one colon-delimited summary line.
                for label, count in (("Готові", ready), ("Дублікати", duplicates), ("Помилки", errors)):
                    card = preview_result.locator("section").filter(
                        has=page.get_by_text(label, exact=True))
                    expect(card).to_be_visible()
                    expect(card.locator("strong")).to_have_text(str(count))

            expect_preview_counts(100, 0, 0)
            assert replies[base + "/import/preview"]["ready_count"] == 100
            assert replies[base + "/import/preview"]["draft_ids"] == []
            assert photo_posts._posts().list(brand_id) == []
            expect(page.get_by_test_id("photo-commit")).to_be_enabled()
            page.get_by_test_id("photo-commit").click()
            expect(page.get_by_test_id("photo-post")).to_have_count(100)
            expect(page.get_by_test_id("photo-commit")).to_be_disabled()
            ids = replies[base + "/import/commit"]["draft_ids"]
            assert len(ids) == 100
            assert api.post(base + "/approve", json={"brand_id": brand_id, "ids": ids}).status_code == 200
            page.get_by_test_id("photo-time").fill("2035-02-01T11:00")
            page.get_by_label("facebook · 123").check()
            page.get_by_label("instagram · 456").check()
            page.get_by_test_id("photo-schedule").click()
            expect(page.get_by_text("План збережено")).to_be_visible()
            assert set(replies[base + "/schedule"]["scheduled_ids"]) == set(ids)
            persisted = photo_posts._posts().list(brand_id)
            assert len(persisted) == 100
            assert all(p["scheduled_at"] and len(p["channels"]) == 2 for p in persisted)

            page.get_by_test_id("photo-preview").click()
            expect_preview_counts(0, 100, 0)
            expect(preview_result.get_by_test_id("photo-preview-row")).to_have_count(100)
            result = replies[base + "/import/preview"]
            assert result["ready_count"] == 0
            assert result["duplicate_count"] == 100
            assert result["error_count"] == 0
            assert result["committed"] is False
            assert result["draft_ids"] == []
            assert len(result["rows"]) == 100
            assert all(row["status"] == "duplicate" for row in result["rows"])
            expect(page.get_by_test_id("photo-commit")).to_be_disabled()
            expect(page.get_by_test_id("photo-post")).to_have_count(100)
            assert photo_posts._posts().list(brand_id) == persisted
