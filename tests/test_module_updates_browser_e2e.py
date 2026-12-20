"""#515: the Updates panel in a real browser against a real CORE.

CORE runs on a socket with its module lifecycle, sources, Update Manager and the
production panel. Only the outside world is simulated: the https Module Registry
(fetch transport) and one node that behaves like the Worker supervisor — it takes
its packages from CORE's real ``node-assignments`` and reports what it runs.
The admin sees a recommendation, plans, approves and runs it through the Manager,
watches the progress, opens the linked UPDATE journal and rolls back to a point.
"""

import base64
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.test_media_browser_e2e import browser, core, expect  # noqa: F401  (fixtures)
from tests.test_module_trust_isolation import CONTAINER, pem, sign
from tests.media_harness import enroll_fixture_node, node_worker_headers, worker_probe
from core.protocol.task import PROTOCOL_VERSION
from core.version import WORKER_API, application_version

REGISTRY = "https://registry.example/vertep/index.json"


class Health(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()
        self.wfile.write(b"{}")


def test_recommend_approve_run_progress_journal_and_rollback_in_the_panel(core, browser, monkeypatch, tmp_path):  # noqa: F811
    import core.module.sources as sources

    # The disposable node reports every 0.3s; exercise a real unready
    # rollback without waiting out the production cold-pull window.
    monkeypatch.setattr("core.module.service.APPLICATION_ROLLOUT_WAIT_SECONDS", 8)
    key = Ed25519PrivateKey.generate()
    trust = tmp_path / "trust"
    trust.mkdir()
    (trust / "publishers.json").write_text(json.dumps({"acme": {"keys": {"acme-k1": pem(key).decode()},
                                                                 "repositories": ["github.com/acme/notes"]}}))
    for name, value in {"VERTEP_MODULE_TRUST_ROOT": str(trust), "VERTEP_MODULE_LIFECYCLE_ROOT": str(tmp_path / "lc"),
                        "VERTEP_MODULE_PLACEMENT_FILE": str(tmp_path / "placement.json"),
                        "WORKFLOW_STATE_ROOT": str(tmp_path / "wf"), "VERTEP_MODULE_AUDIT_FILE": str(tmp_path / "a.jsonl"),
                        "DATABASE_URL": "", "VERTEP_MODULE_DATABASE_URL": "", "VERTEP_MODULE_DRAIN_SECONDS": "1"}.items():
        monkeypatch.setenv(name, value)
    network = {}

    def publish(*versions):
        entries = []
        for version in versions:
            manifest = {"schema_version": "2.0", "name": "notes", "version": version, "capabilities": [],
                        "kind": "application", "publisher": "acme", "provenance": {"repository": "github.com/acme/notes"},
                        "container": CONTAINER, "core_compatibility": {"min": "0.0.4.0", "max": "0.0.9.99"},
                        "health": {"self_test": "health", "timeout_seconds": 4}, "migrations": [],
                        # The newer version asks for one more permission: shown and granted with the plan.
                        "permissions": [] if version == "0.0.0.1" else ["notes.read"]}
            data = json.dumps(sign(key, manifest, {})).encode()
            network[f"https://registry.example/vertep/notes-{version}.pkg"] = data
            entries.append({"version": version, "channel": "stable", "package_url": f"notes-{version}.pkg",
                            "sha256": hashlib.sha256(data).hexdigest()})
        network[REGISTRY] = json.dumps({"format_version": 1, "modules": {"notes": entries}}).encode()

    def fetch(url):
        if url not in network:
            raise sources.SourceError(f"404 {url}")
        return network[url]
    monkeypatch.setattr(sources.SourceResolver.__init__, "__defaults__", (fetch,))

    health = ThreadingHTTPServer(("127.0.0.1", 0), Health)
    threading.Thread(target=health.serve_forever, daemon=True).start()
    endpoint = f"http://127.0.0.1:{health.server_address[1]}"
    api, url = core["api"], core["url"]
    stop = threading.Event()
    node_name = "notes-worker"
    enroll_fixture_node(node_name)
    broken = set()  # versions the node reports as not ready (a restored version failing its check)

    def node():
        """The node, like the Worker supervisor: heartbeat, assignments from CORE, report."""
        from core.module.gateway import _modules_or_none
        with httpx.Client(base_url=url, headers=node_worker_headers(node_name), timeout=10) as worker:
            while not stop.is_set():
                try:
                    response = worker.post("/api/workers/heartbeat", json={
                        "node_name": node_name, "status": "READY", "worker_api": WORKER_API,
                        "protocol_version": PROTOCOL_VERSION, "version": application_version(),
                        "vram_mb": 0, "cpu_cores": 4, "ram_mb": 8192, "capabilities": [],
                        "detected_capabilities": [], "self_test": worker_probe(),
                    })
                    response.raise_for_status()
                    assignment = worker.post("/api/modules/node-assignments", json={"node_name": node_name})
                    assignment.raise_for_status()
                    registry = _modules_or_none()
                    if registry is not None:
                        registry.report_node(node_name, [{**item["package"]["manifest"], "endpoint": endpoint,
                                                          "ready": item["package"]["manifest"]["version"] not in broken}
                                                         for item in assignment.json().get("modules", [])])
                except (httpx.HTTPError, ValueError):
                    pass
                stop.wait(0.3)
    thread = threading.Thread(target=node, daemon=True)
    thread.start()
    try:
        publish("0.0.0.1")
        installed = api.post("/api/nodes/module-registry/sources/install",
                             json={"source": REGISTRY, "module_id": "notes", "approved_profile": "minimal"})
        assert installed.status_code == 200, installed.text
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            placed = api.put("/api/nodes/module-registry/placement/notes", json={"node_ids": [node_name]})
            if placed.status_code == 200:
                break
            time.sleep(0.3)
        assert placed.status_code == 200, placed.text
        assert api.put("/api/nodes/module-registry/approval/notes", json={"permissions": []}).status_code == 200
        activated = api.post("/api/nodes/module-registry/lifecycle/activate", json={"module_id": "notes"})
        assert activated.status_code == 200, activated.text
        page = browser["page"]
        page.goto(f"{url}/mc/settings?tab=module-updates")
        expect(page).to_have_url(f"{url}/mc/settings?tab=update")
        expect(page.get_by_test_id("update-check")).to_be_visible()
        expect(page.locator('.mc-nav-rail [href$="tab=module-updates"]')).to_have_count(0)
        row = page.get_by_test_id("update-recommendation-notes")
        expect(row).to_contain_text("0.0.0.1")
        expect(page.get_by_test_id("module-updates")).to_contain_text("Встановлено найновішу стабільну версію")
        expect(row).not_to_contain_text("0.0.0.2")
        # A newer release appears while the page is open: «Перевірити оновлення» finds it at once.
        # The CORE check itself needs the host update agent, which this contour does not run.
        page.route("**/api/system/update/check", lambda route: route.fulfill(json={}))
        publish("0.0.0.1", "0.0.0.2")
        page.get_by_test_id("update-check").click()
        expect(row).to_contain_text("0.0.0.2")
        # The new version adds a permission: its access profile changes, so the risk is medium.
        expect(page.get_by_test_id("update-risk-notes")).to_contain_text("medium")
        # Owner decision 19.12.2026: one click grants the new permission and runs the update.
        page.get_by_test_id("update-module-notes").click()
        expect(page.get_by_test_id("update-new-permissions-notes")).to_contain_text("notes.read")
        expect(page.get_by_test_id("update-plan-status").first).to_have_text("DONE", timeout=60_000)
        expect(page.get_by_test_id(f"update-node-notes-{node_name}")).to_contain_text("DONE")
        # No reload: observe the installed version and disappearance of the offer.
        expect(row.locator("td").nth(1)).to_have_text("0.0.0.2")
        expect(row.locator("td").nth(2)).to_have_text("—")
        expect(page.get_by_test_id("update-module-notes")).to_have_count(0)
        page.get_by_test_id("update-show-log").first.click()
        journal = page.get_by_test_id("update-log")
        # /api/logs reads the whole journal directory; under a parallel suite it can be slow.
        expect(journal).to_contain_text("UPDATE plan created", timeout=30_000)
        expect(journal).to_contain_text("UPDATE approved", timeout=30_000)
        expect(journal).to_contain_text("UPDATE module ready", timeout=30_000)
        plan_id = api.get("/api/nodes/module-registry/updates").json()["plans"][-1]["id"]
        records = api.get(f"/api/logs?category=UPDATE&operation_id={plan_id}").json()
        assert records and all(r["operation_id"] == plan_id and r["category"] == "UPDATE" for r in records)

        def is_rollback(request):
            return request.method == "POST" and request.url.endswith("/lifecycle/rollback_point")

        def submit_rollback(point):
            button = point.get_by_test_id("rollback-to-point")
            with page.expect_response(lambda response: is_rollback(response.request), timeout=60_000) as answer:
                with page.expect_request(is_rollback, timeout=20_000):
                    button.press("Enter")
            return answer.value

        page.get_by_test_id("rollback-points-notes").click()
        point = page.get_by_test_id("rollback-point-0.0.0.1")
        expect(point).to_be_visible()
        point.get_by_test_id("rollback-accept-loss").check()
        # The response follows module drain, restore and readiness checks.
        answer = submit_rollback(point)
        assert answer.ok, answer.text()
        catalog = api.get("/api/nodes/module-catalog").json()["modules"]
        assert next(m for m in catalog if m["module_id"] == "notes")["version"] == "0.0.0.1"
        # #515: the rollback is an Update Manager operation of its own, journalled under its id.
        rollback_id = answer.json()["operation_id"]
        assert rollback_id.startswith("rollback-") and rollback_id != plan_id
        expect(page.get_by_test_id("rollback-log")).to_contain_text("UPDATE rollback to point completed",
                                                                   timeout=30_000)
        records = api.get(f"/api/logs?category=UPDATE&operation_id={rollback_id}").json()
        messages = [r["message"] for r in records]
        assert "UPDATE rollback to point requested" in messages and "UPDATE rollback to point completed" in messages
        assert all(r["operation_id"] == rollback_id and r["category"] == "UPDATE" for r in records)
        assert any(r.get("component") == "notes" and r.get("version") == "0.0.0.1" for r in records)

        # #515 negative: the restored version fails its own check — a failed rollback, not "completed".
        plan = api.post("/api/nodes/module-registry/updates/plan", json={"targets": {"notes": "0.0.0.2"}}).json()
        assert api.post(f"/api/nodes/module-registry/updates/{plan['id']}/approve").status_code == 200
        executed = api.post(f"/api/nodes/module-registry/updates/{plan['id']}/execute")
        assert executed.is_success, executed.text

        def current_plan():
            plans = api.get("/api/nodes/module-registry/updates").json()["plans"]
            return next(item for item in plans if item["id"] == plan["id"])

        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and current_plan()["status"] != "DONE":
            time.sleep(0.5)
        assert current_plan()["status"] == "DONE"
        broken.add("0.0.0.1")
        page.reload()
        page.get_by_test_id("rollback-points-notes").click()
        expect(point).to_be_visible()
        point.get_by_test_id("rollback-accept-loss").check()
        failed = submit_rollback(point)
        assert failed.status == 409, failed.text()
        body = failed.json()
        assert body["ok"] is False and body["state"] == "FAILED" and body["operation_id"].startswith("rollback-")
        expect(page.get_by_test_id("module-updates-error")).to_contain_text("failed its check")
        expect(page.get_by_test_id("rollback-log")).to_contain_text("UPDATE rollback to point failed", timeout=30_000)
        failed_records = api.get(f"/api/logs?category=UPDATE&operation_id={body['operation_id']}").json()
        messages = [r["message"] for r in failed_records]
        assert "UPDATE rollback to point failed" in messages
        assert "UPDATE rollback to point completed" not in messages
        # Chromium logs the expected 409 of this refused rollback; anything else stays an error.
        expected = [e for e in browser["console_errors"] if "status of 409" in e]
        assert len(expected) == 1, browser["console_errors"]
        browser["console_errors"].remove(expected[0])
    finally:
        stop.set()
        thread.join(timeout=5)
        health.shutdown()
        health.server_close()
