"""#633 acceptance across the real HTTP Dispatcher, CORE and module Gateway."""
import base64
from datetime import datetime, timezone
import json
import os
import shutil
import subprocess
import time
import uuid

import httpx
import pytest
import yaml

from tests.test_backup_process_acceptance import ROOT, backup_process, wait_for  # noqa: F401
from tests.test_characters_lifecycle_e2e import installed, _call, complete_profile, api  # noqa: F401
from tests.test_issue_618_database_reconnect import module_postgres, restartable_postgres  # noqa: F401


@pytest.fixture(params=["process", "container"])
def dispatcher_url(request, backup_process):
    """Same production application in both cases; only Docker proves read-only rootfs."""
    key = uuid.uuid4().hex
    if request.param == "process":
        _, client = backup_process["launch"](
            {"REQUIRE_WORKER_SELF_TEST": "true", "INTERNAL_API_KEY": key},
            app_name="services.dispatcher_service:app")
        yield str(client.base_url).rstrip("/"), key
        return

    image = os.environ.get("VERTEP_633_DISPATCHER_IMAGE")
    required = os.environ.get("VERTEP_REQUIRE_633_DOCKER") == "1"
    if not image or not shutil.which("docker"):
        if required:
            pytest.fail("Docker and VERTEP_633_DISPATCHER_IMAGE (built from the tested checkout) are required")
        pytest.skip("set VERTEP_633_DISPATCHER_IMAGE to run the read-only container acceptance")

    def docker(*args):
        return subprocess.check_output(["docker", *args], text=True, timeout=90).strip()

    spec = yaml.safe_load((ROOT / "deploy/docker-compose.yml").read_text())["services"]["dispatcher"]
    assert spec["read_only"]
    container = docker("run", "-d", "--rm", "--pull=never", "--read-only", "--tmpfs", spec["tmpfs"][0],
                       "--cap-drop=ALL", "--security-opt=no-new-privileges:true",
                       "-e", "REQUIRE_WORKER_SELF_TEST=true", "-e", f"INTERNAL_API_KEY={key}",
                       "-p", "127.0.0.1::8094", image, *spec["command"])
    try:
        assert docker("inspect", "-f", "{{.HostConfig.ReadonlyRootfs}}", container) == "true"
        port = docker("port", container, "8094/tcp").rsplit(":", 1)[1]
        url = f"http://127.0.0.1:{port}"

        def ready():
            try:
                return httpx.get(url + "/health", timeout=1, trust_env=False).status_code == 200
            except httpx.HTTPError:
                return False

        wait_for(ready, timeout=40)
        yield url, key
    finally:
        docker("rm", "-f", container)


def _json(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.mark.parametrize("succeeds", [True, False])
def test_module_only_character_script_routes_to_a_cpu_worker(
        dispatcher_url, installed, tmp_path, monkeypatch, caplog, succeeds):
    from modules.characters.characters_logic import migrate_existing_characters
    from tests.test_characters_lifecycle_e2e import PNG
    from worker.role_executor import execute_role_task

    client = installed["api"]
    url, key = dispatcher_url
    monkeypatch.setenv("INTERNAL_API_KEY", key)
    monkeypatch.setenv("DISPATCHER_URL", url)
    monkeypatch.setenv("REQUIRE_WORKER_SELF_TEST", "true")
    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "false")
    monkeypatch.setenv("NODE_API_TOKEN", key)
    monkeypatch.delenv("DEMO_MODE", raising=False)
    monkeypatch.delenv("VERTEP_DEMO", raising=False)

    character = "dispatcher-module-proof"
    profile = complete_profile(character, "Dispatcher module proof")
    legacy = tmp_path / "legacy"
    hero = legacy / character
    (hero / "references").mkdir(parents=True)
    (hero / "references/face.png").write_bytes(PNG)
    (hero / "character.json").write_text(json.dumps({k: profile[k] for k in ("id", "name", "language", "enabled")}))
    (hero / "system_prompt.txt").write_text(profile["system_prompt"])
    for name in ("voice", "visual", "generation", "publishing"):
        (hero / f"{name}.json").write_text(json.dumps(profile[name]))
    migration = migrate_existing_characters(installed["module"], legacy, "brand-b")
    assert migration["migrated"] == [character] and not migration["errors"]
    assert _call(installed, "POST", f"/characters/{character}/activate?brand_id=brand-b")[0] == 200
    empty = tmp_path / "empty-core-characters"
    empty.mkdir()
    monkeypatch.setenv("CHARACTERS_ROOT", str(empty))
    path = f"/api/characters/{character}"
    query = {"brand_id": "brand-b"}
    read = _json(client.get(path, params=query))
    assert read["id"] == character
    refs = _json(client.get(path + "/references", params=query))
    assert [r["filename"] for r in refs] == ["face.png"]
    status, source = _call(installed, "POST", f"/characters/{character}/knowledge/sources?brand_id=brand-b",
                           body={"title": "Synthetic migration paper", "source_type": "text",
                                 "origin": "synthetic://migration", "rights_status": "unverified",
                                 "data_base64": base64.b64encode(b"Disposable source bytes").decode("ascii")})
    assert status == 201, source
    sources = _json(client.get(path + "/knowledge/sources", params=query))
    assert [(entry["source_id"], entry["sha256"]) for entry in sources] == [(source["source_id"], source["sha256"])]

    from core.node_registry import create_node_csr
    from core.version import WORKER_API

    node = "cpu-633"
    config = tmp_path / "cpu-worker-config"
    config.mkdir()
    monkeypatch.setenv("NODE_CONFIG_PATH", str(config / "node-credentials.json"))
    (config / "deployment-plan.json").write_text(json.dumps({
        "schema": 2, "system_components": ["worker"], "selected_modules": ["text"],
        "capabilities": ["text_generation"],
    }))
    invitation = _json(client.post("/api/nodes/registration-tokens", json={}))
    enrollment = _json(client.post("/api/nodes/register", json={
        "node_id": node, "registration_token": invitation["token"],
        "version": "0.0.6.7", "csr": create_node_csr(node, config),
        "capabilities": ["text_generation"], "hardware": {},
    }))
    assert enrollment["configuration"]["capabilities"] == []
    headers = {"X-Vertep-Token": enrollment["jwt"]}
    _json(client.put(f"/api/nodes/{node}/capabilities", json={"allowed_capabilities": ["text_generation"]}))
    _json(client.post("/api/workers/heartbeat", headers=headers, json={
        "node_name": node, "worker_api": WORKER_API, "vram_mb": 0,
        "capabilities": ["text_generation"], "detected_capabilities": ["text_generation"],
        "supported_tasks": ["text", "script"],
        "self_test": {"status": "PASSED", "checked_at": datetime.now(timezone.utc).isoformat(),
                      "module_results": {"text": {"status": "PASSED"}}},
    }))
    result = _json(client.post("/api/jobs", json={"topic": "CPU-only verification", "brand_id": "brand-b",
                                                 "character_id": character, "max_retries": 1}))
    job = result["job_id"]

    def claim():
        return _json(client.post("/api/tasks/claim", headers=headers,
                                 json={"node_name": node, "vram_mb": 0}))["task"]

    def next_task():
        until = time.monotonic() + 10
        while time.monotonic() < until:
            task = claim()
            if task:
                assert task["task"] == "script" and task["job_id"] == job
                return task
            time.sleep(.025)
        pytest.fail("No script reached the self-tested zero-VRAM worker through Dispatcher")

    # Wrong internal credentials cause a genuine HTTP route failure. No worker
    # fallback may claim the task until the correct credentials are restored.
    monkeypatch.setenv("INTERNAL_API_KEY", uuid.uuid4().hex)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and "Dispatcher /select failed" not in caplog.text:
        assert claim() is None
        time.sleep(.025)
    assert "Dispatcher /select failed" in caplog.text
    monkeypatch.setenv("INTERNAL_API_KEY", key)

    def complete(task, artifacts=None):
        data = {"node_name": node, "job_id": job, "task_id": task["task_id"],
                "success": artifacts is not None, "artifacts": artifacts or []}
        if artifacts is None:
            data["error"] = "synthetic provider timeout"
        _json(client.post("/api/tasks/result", headers=headers, json=data))

    task = next_task()
    assert task["character"]["id"] == character and task["system_prompt"] == profile["system_prompt"]
    complete(task)
    retries = {task["task_id"]}
    for _ in range(result.get("max_retries", 1)):
        retry = next_task()
        assert retry["task_id"] not in retries and retry["character"]["id"] == character
        retries.add(retry["task_id"])
        if succeeds:
            # No external model is involved. CORE and Gateway are never in demo mode.
            monkeypatch.setenv("DEMO_MODE", "true")
            artifacts = execute_role_task(retry)
            monkeypatch.delenv("DEMO_MODE")
            complete(retry, artifacts)
            break
        complete(retry)
    observed = _json(client.get(f"/api/jobs/{job}"))
    assert observed["status"] == ("SCRIPT_PENDING_APPROVAL" if succeeds else "SCRIPT_FAILED"), observed
    if succeeds:
        assert observed["script"]["scenes"]
