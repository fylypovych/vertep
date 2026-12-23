"""#617: built Wizard -> real CORE API -> scheduled first-run module reconciler.

Real PostgreSQL for migrations. Host deployment observations, Redis health and
the local Worker enrollment/inventory observations are controlled boundaries.
No container startup, browser response mocks, or manual lifecycle activation.
"""

import asyncio
import base64
import contextlib
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import threading

import httpx
import psycopg
import pytest
import uvicorn

from core import deployment_plan, health_checks, node_registry
from core.app import app
from core.first_run import _read, _write
from core.health_observation import write_observation
from core.module.first_run import provision_initial_modules
from core.module.lifecycle import bundled_manifest
from core.state import store
from core.workflow.runtime import module_runtime
from core.version import WORKER_API
from tests.media_harness import worker_probe
from tests.module_postgres import module_postgres  # noqa: F401
from tests.test_media_browser_e2e import _free_port, _wait_until, _web_dist, expect, sync_playwright


SETUP_TOKEN = "disposable-wizard-code"
PASSWORD = "Wizard-local-acceptance-2026"
NODE = "wizard-local-worker"
LABELS = {"brands": "Бренди", "characters": "Персонажі", "storyboard": "Сторіборд", "monitoring": "Моніторинг"}
PERMISSIONS = {
    "brands": [],
    "characters": ["characters.read", "characters.write", "characters.collaborate", "characters.files"],
    "storyboard": ["storyboard.read"],
    "monitoring": ["monitoring.read"],
}


@pytest.fixture
def wizard_core(monkeypatch, tmp_path, module_postgres):
    _web_dist()
    config = tmp_path / "config"
    observation = tmp_path / "host-health" / "observation.json"
    values = {
        "CONFIG_ROOT": config, "UPDATE_STATE_DIR": tmp_path / "update",
        "STORAGE_ROOT": tmp_path / "storage", "NODE_ROLE": "core", "NODE_NAME": NODE,
        "WORKFLOW_STATE_ROOT": tmp_path / "workflow-state",
        "VERTEP_MODULE_LIFECYCLE_ROOT": tmp_path / "lifecycle",
        "VERTEP_MODULE_PLACEMENT_FILE": tmp_path / "placement.json",
        "VERTEP_MODULE_AUDIT_FILE": tmp_path / "module-audit.jsonl",
        "VERTEP_MODULE_DATABASE_URL": module_postgres, "DATABASE_URL": module_postgres,
        "HOST_HEALTH_OBSERVATION": observation, "SYSTEM_STATE_BACKEND": "file",
        "SETUP_TOKEN_HASH": sha256(SETUP_TOKEN.encode()).hexdigest(),
        "SETUP_TOKEN_EXPIRES_AT": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
        "DEMO_MODE": "false", "NODE_MTLS_REQUIRED": "false",
        "PROMETHEUS_URL": "", "OLLAMA_URL": "http://127.0.0.1:1",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, str(value))
    for key in ("CORE_ADDRESS", "ADMIN_PASSWORD", "USERS_JSON", "NODE_ADDITIONAL_ROLES",
                "WORKFLOW_DEFINITIONS_ROOT", "VERTEP_DEPLOYMENT_FILE", "NODE_ROLES_FILE",
                "TELEGRAM_BOT_TOKEN", "TELEGRAM_PUBLISHER_BOT_TOKEN"):
        monkeypatch.delenv(key, raising=False)

    class MonitoringHealth(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/-/ready" else 404)
            self.end_headers()

        def log_message(self, *_):
            pass

    monitoring = ThreadingHTTPServer(("127.0.0.1", 0), MonitoringHealth)
    monitor_thread = threading.Thread(target=monitoring.serve_forever, daemon=True)
    monitor_thread.start()
    monkeypatch.setenv("PROMETHEUS_URL", f"http://127.0.0.1:{monitoring.server_port}/-/ready")
    write_observation(observation, {"docker": True, "gpu": False, "cuda": False})
    # Redis is outside the module test; DATABASE_URL points to real PostgreSQL.
    monkeypatch.setattr(health_checks, "check_redis", lambda: (True, "fixture"))
    nodes, heartbeats = [], []
    monkeypatch.setattr(node_registry, "registered_nodes", lambda: list(nodes))
    monkeypatch.setattr(store, "load_workers", lambda: list(heartbeats))

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        # Start the production background entry point, not reconcile/activate in
        # the test. Other startup loops (Telegram, on-host updater) stay off.
        task = asyncio.create_task(provision_initial_modules())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    monkeypatch.setattr(app.router, "lifespan_context", lifespan)
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    def ready():
        try:
            return httpx.get(url + "/", timeout=2).status_code == 307
        except httpx.HTTPError:
            return False

    try:
        _wait_until(ready, timeout=15, message="fresh Wizard setup gate")
        yield url, config, nodes, heartbeats, module_postgres
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        monitoring.shutdown()
        monitoring.server_close()
        monitor_thread.join(timeout=5)
        assert not thread.is_alive() and not monitor_thread.is_alive()


def _open_finish_step(page, url, chosen):
    page.goto(f"{url}/setup?token={SETUP_TOKEN}")
    page.locator("#setupAction").select_option("install_core")
    for module, grants in PERMISSIONS.items():
        checkbox = page.locator(f"#setup-module-{module}")
        expect(checkbox).to_be_checked()
        for grant in grants:
            expect(checkbox.locator("..")).to_contain_text(grant)
        if module not in chosen:
            checkbox.uncheck()
    next_step = page.locator("#next")
    next_step.click()
    page.locator("#name").fill("Локальний Wizard")
    next_step.click()
    page.locator("#username").fill("admin")
    page.locator("#password").fill(PASSWORD)
    page.locator("#confirmation").fill(PASSWORD)
    next_step.click()  # Administrator
    next_step.click()  # Secrets
    next_step.click()  # Hardware
    page.locator("#backend").select_option("skip")
    next_step.click()
    expect(page.locator("#telegramAdmins")).to_be_visible()
    next_step.click()
    expect(next_step).to_have_text("Завершити налаштування", timeout=15000)
    return next_step


def _deployed(request_id):
    return {"state": "SUCCEEDED", "phase": "SUCCEEDED", "request_id": request_id,
            "runtime_set_verified": True}


@pytest.mark.strict_module_pages
@pytest.mark.parametrize("outcome", ["ready", "module-failure", "empty"])
def test_wizard_persists_selection_and_reconciles_modules(wizard_core, monkeypatch, outcome):
    url, config, nodes, heartbeats, dsn = wizard_core
    chosen = set(PERMISSIONS) if outcome != "empty" else set()
    mutations = []
    with sync_playwright() as playwright:
        launch = {}
        if os.getenv("VERTEP_LOCAL_CHROMIUM"):
            launch["executable_path"] = os.environ["VERTEP_LOCAL_CHROMIUM"]
        browser = playwright.chromium.launch(**launch)
        try:
            context = browser.new_context()
            context.route("**/*", lambda route: route.continue_()
                          if route.request.url.startswith(url + "/") else route.abort())
            page = context.new_page()
            page.on("request", lambda r: mutations.append(r.url) if r.method == "POST" else None)
            finish = _open_finish_step(page, url, chosen)
            _wait_until(lambda: bool(_read("deployment-request.json")), message="Wizard deployment request")
            staged = _read("deployment-request.json")
            selection = _read("setup-selection.json")
            assert selection["module_permissions"] == {m: PERMISSIONS[m] for m in chosen}
            assert ("monitoring" in staged["selected_modules"]) == bool(chosen)
            assert not {"characters", "brands", "storyboard"} & set(staged["selected_modules"])
            inventory = deployment_plan.deployment_services()
            plan = deployment_plan.create_modular_plan(inventory, "core", staged["version"],
                                                       staged["selected_modules"])
            services = set(plan["services"])
            assert ({"monitoring", "log-store", "log-collector", "grafana"} <= services
                    if chosen else not {"monitoring", "log-store", "log-collector", "grafana"} & services)
            expect(finish).to_be_disabled()
            # Simulate the external host executor consuming the actual request.
            # The API/Wizard reads its normal status file; no response is mocked.
            _write("deployment-plan.json", plan)
            _write("runtime-inventory.json", {"test": "isolated boundary"})
            _write("deployment-status.json", _deployed(staged["request_id"]))
            (config / "deployment-request.json").unlink()
            expect(finish).to_be_enabled(timeout=20000)
            with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/setup/complete")) as completed:
                finish.click()
            assert completed.value.ok, completed.value.text()
            install = _read("installation.json")
            initial = install.get("initial_modules", {})
            assert initial.get("permissions", {}) == {m: PERMISSIONS[m] for m in chosen}
            request = _read("deployment-request.json")
            if chosen:
                assert request["request_id"] == initial["deployment_request_id"]
            _write("deployment-status.json", _deployed(request["request_id"]))
            (config / "deployment-request.json").unlink()
            expect(page.get_by_role("heading", name="Підсумок налаштувань")).to_be_visible()
            finish.click()
            expect(page.locator("#backupKeyDownload")).to_be_visible()
            # This contour has no bootstrap-generated backup key.
            expect(finish).to_be_enabled()
            finish.click()
            summary = page.locator("section").filter(has=page.get_by_role("heading", name="Підсумок першого запуску"))
            expect(summary).to_be_visible()

            runtime = module_runtime()
            lifecycle = runtime.lifecycle
            registry = runtime.modules
            if chosen:
                _wait_until(lambda: set(lifecycle.records()) == chosen, message="configured module installation")
                assert {r["state"] for r in lifecycle.records().values()} == {"INSTALLED"}
                assert not registry.placement.placement

                if outcome == "module-failure":
                    original_self_test = lifecycle.self_test
                    monkeypatch.setattr(lifecycle, "self_test", lambda manifest:
                                        manifest.module_id != "storyboard" and original_self_test(manifest))

                # No module runs behind these endpoints; the real file migration (#651) is covered by
                # tests/test_characters_module.py and tests/test_characters_browser_rbac.py.
                monkeypatch.setattr("core.module.gateway.migrate_character_files", lambda instance: None)
                nodes.append({"node_id": NODE})
                beat = {"node_name": NODE, "node_id": NODE, "status": "READY", "worker_api": WORKER_API,
                        "self_test": worker_probe()}
                heartbeats.append(beat)
                # Enrollment alone is not enough; the actual Worker readiness check needs freshness.
                assert not health_checks.check_local_worker()[0]
                beat["last_seen"] = datetime.now(timezone.utc).isoformat()
                def placed_and_approved():
                    return (
                        registry.placement.placement == {m: [NODE] for m in chosen}
                        and set(registry.placement.approvals) <= chosen
                        and all(set(registry.placement.approvals.get(m, [])) == set(PERMISSIONS[m])
                                for m in chosen)
                    )

                _wait_until(placed_and_approved, message="automatic CORE placement and grants after Worker readiness")
                reports = [{**bundled_manifest(m), "ready": True, "origin": "bundled", "enabled": False,
                            "endpoint": f"http://vertep-mod-{m}:8080"} for m in sorted(chosen)]
                registry.report_node(NODE, reports)
                for module, label in LABELS.items():
                    row = summary.get_by_role("listitem").filter(has_text=label)
                    if module == "storyboard" and outcome == "module-failure":
                        expect(row).to_contain_text("Module self-test failed", timeout=25000)
                        assert lifecycle.record(module)["state"] == "INSTALLED"
                    else:
                        expect(row).to_contain_text("Активовано", timeout=25000)
                        assert lifecycle.record(module)["state"] == "ACTIVE"
                        assert any(instance.state == "READY" for instance in registry.instances(module))
                active = chosen - ({"storyboard"} if outcome == "module-failure" else set())
                with psycopg.connect(dsn) as database:
                    schemas = {row[0] for row in database.execute("SELECT schema_name FROM information_schema.schemata")}
                assert {f"mod_{name}" for name in active} <= schemas
            else:
                expect(summary.get_by_role("listitem")).to_have_count(0)
                assert not lifecycle.records() and not registry.placement.placement

            # Authenticated return to /setup exits the Wizard, never reposts completion.
            baseline = lifecycle.records()
            progress = _read("first-run-modules.json")
            auth = base64.b64encode(f"admin:{PASSWORD}".encode()).decode()
            session = page.request.post(url + "/api/session", headers={"Authorization": "Basic " + auth})
            assert session.ok, session.text()
            page.goto(url + "/setup")
            expect(page).not_to_have_url(f"{url}/setup")
            assert _read("installation.json") == install
            assert lifecycle.records() == baseline
            assert _read("first-run-modules.json") == progress
            assert sum(path.endswith("/api/setup/complete") for path in mutations) == 1
        finally:
            browser.close()
