import importlib.util
import io
import json
import os
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core.security import _hash_secret
from core.app import app
from core.update_manager import request_update, update_status
from worker.service import request_local_update


def load_update_agent():
    path = Path("scripts/update-agent.py").resolve()
    spec = importlib.util.spec_from_file_location("vertep_update_agent", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_update_manifest_builder():
    path = Path("scripts/build-update-manifest.py").resolve()
    spec = importlib.util.spec_from_file_location("build_update_manifest", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_runtime_env_updater():
    path = Path("scripts/update-runtime-env.py").resolve()
    spec = importlib.util.spec_from_file_location("update_runtime_env", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_update_request_is_atomic_and_single_flight(monkeypatch, tmp_path):
    monkeypatch.setenv("WEB_UPDATE_ENABLED", "true")
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    queued = request_update("check")
    assert queued["state"] == "PENDING"
    request_path = tmp_path / "requests" / f"{queued['request_id']}.json"
    assert json.loads(request_path.read_text(encoding="utf-8"))["action"] == "check"
    assert update_status()["pending"] == 1
    with pytest.raises(FileExistsError):
        request_update("update")
    assert not list(tmp_path.rglob("*.tmp"))


def test_update_status_does_not_report_success_for_an_old_running_core(monkeypatch, tmp_path):
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    monkeypatch.setattr("core.update_manager.application_version", lambda: "0.0.5.28")
    (tmp_path / "status.json").write_text(json.dumps({
        "state": "SUCCEEDED", "action": "update", "progress": 100,
        "current_version": "0.0.5.34", "available_version": "0.0.5.34",
    }), encoding="utf-8")
    status = update_status()
    assert status["state"] == "FAILED"
    assert status["progress"] == 0
    assert status["current_version"] == "0.0.5.28"
    assert status["update_available"]


@pytest.mark.parametrize("running_after_apply", ["0.0.5.28", "0.0.5.34"])
def test_update_prefetches_then_resumes_an_activated_release(monkeypatch, tmp_path, running_after_apply):
    import core.update_protocol as protocol

    agent = load_update_agent()
    release = tmp_path / "releases" / "0.0.5.34"
    release.mkdir(parents=True)
    (release / "VERSION").write_text("0.0.5.34\n", encoding="utf-8")
    (release / "manifest.json").write_text("{}", encoding="utf-8")
    (tmp_path / "current").symlink_to(release)
    (tmp_path / ".env").touch()
    state = tmp_path / "state"
    state.mkdir()
    request = state / "request.json"
    request.write_text(json.dumps({"request_id": "c" * 32, "action": "update"}), encoding="utf-8")
    monkeypatch.setattr(protocol, "fetch_manifest", lambda channel: {"version": "0.0.5.34"})
    monkeypatch.setattr(protocol, "validate_manifest", lambda *args, **kwargs: None)
    monkeypatch.setattr(protocol, "validate_replay_state", lambda *args: None)
    monkeypatch.setattr(protocol, "download_package", lambda manifest, path: path)
    commands = []
    running_versions = iter(["0.0.5.28", running_after_apply, "0.0.5.28"])

    def run(command, root):
        if command[-1] == "runtime-version":
            return next(running_versions)
        return ""

    monkeypatch.setattr(agent, "run", run)
    monkeypatch.setattr(agent, "run_fenced", lambda command, *args, **kwargs: commands.append(command[2]) or "")
    monkeypatch.setattr(agent, "wait_for_drain", lambda *args: commands.append("drain"))
    monkeypatch.setattr(agent, "verify_restored_release", lambda: None)
    assert agent.process_request(tmp_path, state, request) is (running_after_apply == "0.0.5.34")
    assert commands[:3] == ["prefetch-update", "drain", "apply-update"]
    result = json.loads((state / "status.json").read_text(encoding="utf-8"))
    if running_after_apply == "0.0.5.34":
        assert result["state"] == "SUCCEEDED"
        assert result["current_version"] == running_after_apply
    else:
        assert commands[-1] == "rollback"
        assert result["state"] == "ROLLED_BACK"


def test_restart_request_has_explicit_progress(monkeypatch, tmp_path):
    monkeypatch.setenv("WEB_UPDATE_ENABLED", "true")
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    queued = request_update("restart")
    assert queued["action"] == "restart"
    assert queued["phase"] == "RESTARTING"
    assert queued["progress"] == 1


def test_update_agent_restart_uses_privileged_runtime_command(monkeypatch, tmp_path):
    agent = load_update_agent()
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    requests = state / "requests"
    requests.mkdir(parents=True)
    request_path = requests / ("b" * 32 + ".json")
    request_path.write_text(json.dumps({"request_id": "b" * 32, "action": "restart"}),
                            encoding="utf-8")
    calls = []
    monkeypatch.setattr(agent, "run_fenced", lambda command, root, state_dir, lease, extra_env=None:
                        calls.append((command, extra_env)) or "runtime healthy")
    assert agent.process_request(root, state, request_path) is True
    result = json.loads((state / "status.json").read_text(encoding="utf-8"))
    assert calls[0][0][-1] == "restart-runtime"
    assert calls[0][1]["VERTEP_UPDATE_STATUS_FILE"].endswith("status.json")
    assert result["state"] == "SUCCEEDED"
    assert result["progress"] == 100
    assert not request_path.exists()


@pytest.mark.skipif(os.name != "posix",
                    reason="host consumer is an executable shell script; Windows cannot run it")
def test_worker_restart_host_consumer_effect_and_retry(monkeypatch, tmp_path):
    """A correlated Worker restart reaches the host consumer and can retry after failure."""
    agent = load_update_agent()
    root, state = tmp_path / "repo", tmp_path / "state"
    scripts = root / "scripts"
    requests = state / "requests"
    scripts.mkdir(parents=True)
    requests.mkdir(parents=True)
    runtime_effect = tmp_path / "runtime-restarted"
    fail_once = tmp_path / "fail-once"
    fail_once.write_text("1", encoding="utf-8")
    (scripts / "vertep").write_text(
        "#!/bin/bash\n"
        "if [[ $1 == restart-runtime && -f $VERTEP_TEST_FAIL_ONCE ]]; then\n"
        "  rm -f $VERTEP_TEST_FAIL_ONCE\n"
        "  exit 7\n"
        "fi\n"
        "printf '%s' \"$1\" > \"$VERTEP_TEST_EFFECT\"\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("UPDATE_REQUEST_DIR", str(requests))
    monkeypatch.setenv("UPDATE_STATE_DIR", str(state))
    monkeypatch.setenv("VERTEP_TEST_EFFECT", str(runtime_effect))
    monkeypatch.setenv("VERTEP_TEST_FAIL_ONCE", str(fail_once))
    operation_id = "d" * 32

    request_local_update("current", action="restart", request_id=operation_id)
    request_path = requests / f"{operation_id}.json"
    assert agent.process_request(root, state, request_path) is False
    assert not (state / "worker-update-target").exists()

    request_local_update("current", action="restart", request_id=operation_id)
    assert agent.process_request(root, state, request_path) is True
    assert runtime_effect.read_text(encoding="utf-8") == "restart-runtime"
    status = json.loads((state / "status.json").read_text(encoding="utf-8"))
    assert status["request_id"] == operation_id
    assert status["state"] == "SUCCEEDED"
    assert (state / "worker-update-target").read_text(encoding="utf-8") == (
        f"restart:current:{operation_id}"
    )


@pytest.mark.skipif(os.name != "posix",
                    reason="host consumer is an executable shell script; Windows cannot run it")
def test_worker_update_request_changes_runtime_instance_and_acks(monkeypatch, tmp_path):
    """A correlated rolling-update request reaches the host consumer, mutates the
    runtime instance and returns a request-bound SUCCEEDED result."""
    agent = load_update_agent()
    root, state = tmp_path / "repo", tmp_path / "state"
    scripts = root / "scripts"
    requests = state / "requests"
    scripts.mkdir(parents=True)
    requests.mkdir(parents=True)
    runtime_version = tmp_path / "runtime-version"
    (scripts / "vertep").write_text(
        "#!/bin/bash\n"
        "case \"$1\" in\n"
        "  apply-update) printf '%s' \"$3\" > \"$VERTEP_TEST_EFFECT\" ;;\n"
        "  rollback) printf 'previous' > \"$VERTEP_TEST_EFFECT\" ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    (scripts / "release-layout.py").write_text("print('retained')\n", encoding="utf-8")
    monkeypatch.setenv("UPDATE_REQUEST_DIR", str(requests))
    monkeypatch.setenv("UPDATE_STATE_DIR", str(state))
    monkeypatch.setenv("VERTEP_TEST_EFFECT", str(runtime_version))
    import core.update_protocol as protocol
    import core.version as version
    monkeypatch.setattr(protocol, "fetch_manifest", lambda channel, version=None: {
        "version": "9.9.9", "channel": "stable", "required": False})
    monkeypatch.setattr(protocol, "validate_manifest", lambda *a, **kw: None)
    monkeypatch.setattr(protocol, "validate_replay_state", lambda *a, **kw: None)
    monkeypatch.setattr(protocol, "download_package",
                        lambda _manifest, path: (path.parent.mkdir(parents=True, exist_ok=True),
                                                 path.write_bytes(b"package"), path)[-1])
    monkeypatch.setattr(version, "application_version", lambda: "0.0.1.0")
    operation_id = "9" * 32

    request_local_update("9.9.9", action="update", request_id=operation_id)
    assert agent.process_request(root, state, requests / f"{operation_id}.json",
                                 skip_drain=True) is True
    assert runtime_version.read_text(encoding="utf-8") == "9.9.9"
    status = json.loads((state / "status.json").read_text(encoding="utf-8"))
    assert status["request_id"] == operation_id
    assert status["state"] == "SUCCEEDED" and status["progress"] == 100
    assert not (requests / f"{operation_id}.json").exists()

@pytest.mark.skipif(os.name != "posix",
                    reason="host consumer is an executable shell script; Windows cannot run it")
def test_worker_rollback_reaches_host_consumer(monkeypatch, tmp_path):
    agent = load_update_agent()
    root, state = tmp_path / "repo", tmp_path / "state"
    scripts = root / "scripts"
    requests = state / "requests"
    scripts.mkdir(parents=True)
    requests.mkdir(parents=True)
    runtime_effect = tmp_path / "runtime-action"
    (scripts / "vertep").write_text(
        "#!/bin/bash\nprintf '%s' \"$1\" > \"$VERTEP_TEST_EFFECT\"\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("UPDATE_REQUEST_DIR", str(requests))
    monkeypatch.setenv("UPDATE_STATE_DIR", str(state))
    monkeypatch.setenv("VERTEP_TEST_EFFECT", str(runtime_effect))
    monkeypatch.setattr(agent, "verify_restored_release", lambda: None)

    request_local_update("previous", action="rollback", request_id="e" * 32)
    assert agent.process_request(root, state, requests / f"{'e' * 32}.json") is True
    assert runtime_effect.read_text(encoding="utf-8") == "rollback"
    status = json.loads((state / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "ROLLED_BACK"


def test_web_update_is_disabled_by_default(monkeypatch, tmp_path):
    monkeypatch.setenv("WEB_UPDATE_ENABLED", "false")
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    with pytest.raises(RuntimeError, match="disabled"):
        request_update("check")


def test_update_agent_reports_failed_operation_to_systemd(monkeypatch, tmp_path):
    agent = load_update_agent()
    import core.update_protocol as protocol
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    request_path = state / "requests" / ("c" * 32 + ".json")
    request_path.parent.mkdir(parents=True)
    request_path.write_text(
        json.dumps({"request_id": "c" * 32, "action": "check"}), encoding="utf-8"
    )
    monkeypatch.setattr(
        protocol, "fetch_manifest", lambda _channel: (_ for _ in ()).throw(
            RuntimeError("update server unavailable")
        )
    )

    assert agent.process_request(root, state, request_path) is False
    status = json.loads((state / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "FAILED"
    assert status["message"] == "update server unavailable"


def test_successful_rollback_returns_to_normal_phase():
    source = Path("scripts/update-agent.py").read_text(encoding="utf-8")
    assert '"state": "ROLLED_BACK", "phase": "NORMAL", "progress": 100' in source
    assert "Попередню версію відновлено автоматично" in source


def test_update_server_must_be_a_credential_free_https_origin(monkeypatch):
    from core.update_protocol import update_server_url

    monkeypatch.setenv("VERTEP_UPDATE_SERVER", "https://update.vertep.ai")
    assert update_server_url() == "https://update.vertep.ai/"
    monkeypatch.setenv("VERTEP_UPDATE_SERVER", "https://token:secret@example.com")
    with pytest.raises(RuntimeError, match="without credentials"):
        update_server_url()
    monkeypatch.setenv("VERTEP_UPDATE_SERVER", "http://update.vertep.ai")
    with pytest.raises(RuntimeError, match="HTTPS"):
        update_server_url()


def test_github_release_provider_resolves_signed_update_manifest(monkeypatch):
    import core.update_protocol as protocol

    release = {"tag_name": "0.0.0.29", "assets": [{
        "name": "update-manifest-0.0.0.29.json",
        "url": "https://api.github.com/repos/fylypovych/vertep/releases/assets/42",
    }]}
    manifest = {"version": "0.0.0.29", "channel": "stable"}
    responses = [json.dumps(release).encode(), json.dumps(manifest).encode()]
    requests = []

    class Response:
        status = 200

        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def read(self, _):
            return self.body

    def urlopen(request, **_):
        requests.append(request)
        return Response(responses.pop(0))

    monkeypatch.setenv(
        "VERTEP_UPDATE_SERVER", "https://api.github.com/repos/fylypovych/vertep/releases")
    monkeypatch.setattr(protocol.urllib.request, "urlopen", urlopen)

    assert protocol.fetch_manifest() == manifest
    assert requests[0].full_url.endswith("/releases/latest")
    assert requests[1].headers["Accept"] == "application/octet-stream"


def test_update_package_github_allowlist_is_repository_scoped(monkeypatch, tmp_path):
    import core.update_protocol as protocol

    monkeypatch.setenv(
        "VERTEP_UPDATE_SERVER", "https://api.github.com/repos/fylypovych/vertep/releases")
    manifest = {
        "package": "https://github.com/attacker/vertep/releases/download/1.0.0/payload.tar.gz",
        "sha256": "0" * 64,
    }
    with pytest.raises(RuntimeError, match="outside"):
        protocol.download_package(manifest, tmp_path / "payload.tar.gz")


def test_update_package_from_another_origin_is_refused_before_download(monkeypatch, tmp_path):
    import core.update_protocol as protocol

    monkeypatch.setenv("VERTEP_UPDATE_SERVER", "https://update.vertep.ai")
    monkeypatch.setattr(protocol.urllib.request, "urlopen",
                        lambda *_, **__: pytest.fail("cross-origin package was requested"))
    destination = tmp_path / "payload.tar.gz"
    for package in ("https://evil.example/payload.tar.gz", "http://update.vertep.ai/payload.tar.gz",
                    "https://user:pw@update.vertep.ai/payload.tar.gz"):
        with pytest.raises(RuntimeError, match="outside"):
            protocol.download_package({"package": package, "sha256": "0" * 64}, destination)
    assert not destination.exists()


def test_manifest_read_retries_after_timeout(monkeypatch):
    import core.update_protocol as protocol

    attempts = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def read(self, _maximum):
            return b'{"version":"0.0.0.67"}'

    def urlopen(_request, **_options):
        attempts.append(True)
        if len(attempts) == 1:
            raise TimeoutError("temporary timeout")
        return Response()

    monkeypatch.setenv("VERTEP_UPDATE_SERVER", "https://updates.example.test")
    monkeypatch.setenv("UPDATE_HTTP_RETRY_DELAY_SECONDS", "0")
    monkeypatch.setattr(protocol.urllib.request, "urlopen", urlopen)

    assert protocol.fetch_manifest()["version"] == "0.0.0.67"
    assert len(attempts) == 2


def test_update_descriptor_is_derived_from_signed_runtime_contract(tmp_path):
    builder = load_update_manifest_builder()
    package = tmp_path / "vertep-runtime-0.0.0.29.tar.gz"
    contract = {
        "version": "0.0.0.29", "channel": "stable", "release_sequence": 29,
        "issued_at": "2026-08-31T00:00:00Z", "expires_at": "2027-08-31T00:00:00Z",
        "compatibility": {"minimum_version": "0.0.0.1", "database_schema": 8,
                          "database_strategy": "expand", "rollback_safe": True},
    }
    encoded = json.dumps(contract).encode()
    with tarfile.open(package, "w:gz") as archive:
        info = tarfile.TarInfo("./manifest.json")
        info.size = len(encoded)
        archive.addfile(info, io.BytesIO(encoded))

    result = builder.descriptor(package, "0.0.0.29", "fylypovych/vertep")

    assert result["release_sequence"] == 29
    assert result["database"] == {"schema": 8, "strategy": "expand", "rollback_safe": True}
    assert result["package"].endswith(
        "/fylypovych/vertep/releases/download/0.0.0.29/vertep-runtime-0.0.0.29.tar.gz")
    assert len(result["sha256"]) == 64


def test_runtime_update_switches_signed_images_without_rotating_secrets(tmp_path):
    updater = load_runtime_env_updater()
    env = tmp_path / ".env"
    env.write_text(
        "VERTEP_VERSION=0.0.0.27\n"
        "VERTEP_CORE_IMAGE=ghcr.io/fylypovych/vertep-core@sha256:" + "1" * 64 + "\n"
        "POSTGRES_PASSWORD=stable-database-secret\n"
        "LOCAL_OPERATOR_SETTING=preserved\n"
        "GPU_VENDOR=none\n",
        encoding="utf-8",
    )
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "version": "0.0.0.29",
        "images": {
            "core": {"reference": "ghcr.io/fylypovych/vertep-core:0.0.0.29",
                     "digest": "sha256:" + "2" * 64},
            "comfyui": {"reference": "ghcr.io/fylypovych/vertep-comfyui:0.0.0.29",
                        "digest": "sha256:" + "3" * 64},
        },
    }), encoding="utf-8")

    updater.update(env, manifest, "0.0.0.29")
    result = env.read_text(encoding="utf-8")

    assert "VERTEP_VERSION=0.0.0.29" in result
    assert "VERTEP_CORE_IMAGE=ghcr.io/fylypovych/vertep-core:0.0.0.29@sha256:" + "2" * 64 in result
    assert "POSTGRES_PASSWORD=stable-database-secret" in result
    assert "LOCAL_OPERATOR_SETTING=preserved" in result
    assert "VERTEP_UPDATE_SERVER=https://api.github.com/repos/fylypovych/vertep/releases" in result


@pytest.mark.parametrize("existing_state", [None, b'{"state":"MAINTENANCE","operation_id":"restore:active"}'])
def test_update_agent_persists_signed_check_result_and_removes_request(monkeypatch, tmp_path, existing_state):
    agent = load_update_agent()
    import core.update_protocol as protocol
    root = tmp_path / "repo"
    state = tmp_path / "state"
    root.mkdir()
    requests = state / "requests"
    requests.mkdir(parents=True)
    request_path = requests / ("a" * 32 + ".json")
    request_path.write_text(json.dumps({"request_id": "a" * 32, "action": "check"}), encoding="utf-8")
    operating_state = state / "system-state.json"
    if existing_state is not None:
        operating_state.write_bytes(existing_state)
    monkeypatch.setattr(protocol, "fetch_manifest", lambda channel, version=None: {
        "version": "99.0.0", "required": False, "package": "packages/vertep.tar.gz",
        "sha256": "1" * 64, "signature": "signed"})
    monkeypatch.setattr(protocol, "validate_manifest", lambda manifest, public_key, **kwargs: manifest)
    assert agent.process_request(root, state, request_path) is True
    if existing_state is None:
        assert not operating_state.exists(), "a read-only check must not own the operating mode"
    else:
        assert operating_state.read_bytes() == existing_state
    result = json.loads((state / "status.json").read_text(encoding="utf-8"))
    assert result["state"] == "SUCCEEDED"
    assert result["update_available"] is True
    assert result["available_version"] == "99.0.0"
    assert not request_path.exists()


def test_update_agent_uses_the_host_https_proxy_for_local_readiness(monkeypatch):
    agent = load_update_agent()
    observed = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def read(self):
            return b'{"ready":true}'

    def fake_urlopen(request, **options):
        observed.update({"url": request.full_url, **options})
        return Response()

    monkeypatch.delenv("VERTEP_CORE_URL", raising=False)
    monkeypatch.delenv("CORE_URL", raising=False)
    monkeypatch.setattr(agent, "urlopen", fake_urlopen)

    assert agent.core_json("/api/system/update/readiness") == {"ready": True}
    assert observed["url"] == "https://127.0.0.1:8443/api/system/update/readiness"
    assert observed["timeout"] == 10
    assert observed["context"].verify_mode == agent.ssl.CERT_NONE


def test_update_agent_keeps_tls_verification_for_remote_core(monkeypatch):
    agent = load_update_agent()
    observed = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def read(self):
            return b'{"ready":true}'

    def fake_urlopen(request, **options):
        observed.update({"url": request.full_url, **options})
        return Response()

    monkeypatch.setenv("VERTEP_CORE_URL", "https://core.example.test")
    monkeypatch.setattr(agent, "urlopen", fake_urlopen)

    assert agent.core_json("/api/system/update/readiness") == {"ready": True}
    assert observed["url"] == "https://core.example.test/api/system/update/readiness"
    assert "context" not in observed


def test_update_api_requires_admin_role(monkeypatch, tmp_path):
    password = "moderator-password-long"
    monkeypatch.setenv("ADMIN_PASSWORD", "fallback-admin-password")
    monkeypatch.setenv("USERS_JSON", json.dumps({"moderator": {
        "password_hash": _hash_secret(password), "role": "moderator"}}))
    monkeypatch.setenv("WEB_UPDATE_ENABLED", "true")
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    client = TestClient(app)
    assert client.get("/api/system/update", auth=("moderator", password)).status_code == 200
    assert client.post("/api/system/update/check", auth=("moderator", password)).status_code == 403
    queued = client.post("/api/system/update/check", auth=("admin", "fallback-admin-password"))
    assert queued.status_code == 200
    assert queued.json()["state"] == "PENDING"


def test_update_api_accepts_only_valid_internal_key(monkeypatch, tmp_path):
    monkeypatch.setenv("ADMIN_PASSWORD", "fallback-admin-password")
    monkeypatch.setenv("INTERNAL_API_KEY", "host-executor-secret")
    monkeypatch.setenv("WEB_UPDATE_ENABLED", "true")
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    client = TestClient(app)
    assert client.post("/api/system/update/check",
                       headers={"X-Vertep-Internal-Key": "wrong"}).status_code == 401
    queued = client.post("/api/system/update/check",
                         headers={"X-Vertep-Internal-Key": "host-executor-secret"})
    assert queued.status_code == 200
    assert queued.json()["state"] == "PENDING"
    # `vertep update` follows its request here: a refusal looked like an endless CORE restart.
    assert client.get("/api/system/update", headers={"X-Vertep-Internal-Key": "wrong"}).status_code == 401
    followed = client.get("/api/system/update", headers={"X-Vertep-Internal-Key": "host-executor-secret"})
    assert followed.json()["request_id"] == queued.json()["request_id"]


def test_an_approved_plan_target_is_fetched_by_tag_not_latest(monkeypatch):
    """#512: latest may already be newer than the version the plan approved."""
    import core.update_protocol as protocol
    release = {"tag_name": "0.0.4.27", "assets": [{
        "name": "update-manifest-0.0.4.27.json",
        "url": "https://api.github.com/repos/fylypovych/vertep/releases/assets/7"}]}
    responses = [json.dumps(release).encode(), json.dumps({"version": "0.0.4.27"}).encode()]
    requests = []

    class Response:
        status = 200

        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def read(self, _):
            return self.body

    def urlopen(request, **_):
        requests.append(request)
        return Response(responses.pop(0))

    monkeypatch.setenv("VERTEP_UPDATE_SERVER", "https://api.github.com/repos/fylypovych/vertep/releases")
    monkeypatch.setattr(protocol.urllib.request, "urlopen", urlopen)
    assert protocol.fetch_manifest("stable", "0.0.4.27")["version"] == "0.0.4.27"
    assert requests[0].full_url.endswith("/releases/tags/0.0.4.27")
    with pytest.raises(ValueError):
        protocol.fetch_manifest("stable", "latest")


def test_the_core_step_of_a_plan_queues_its_exact_version_for_the_agent(tmp_path, monkeypatch):
    from core import update_manager
    monkeypatch.setenv("WEB_UPDATE_ENABLED", "true")
    monkeypatch.setattr(update_manager, "state_root", lambda: tmp_path)
    update_manager.request_update("update", target_version="0.0.4.27")
    [request] = list((tmp_path / "requests").glob("*.json"))
    assert json.loads(request.read_text())["target_version"] == "0.0.4.27"
    with pytest.raises(ValueError):
        update_manager.request_update("check", target_version="0.0.4.27")
    # The Update Manager wiring passes the plan's version (not a bare "update").
    import inspect
    from core.api import nodes
    assert 'request_update("update", target_version=version)' in inspect.getsource(nodes)


def test_a_check_from_before_the_install_does_not_offer_an_older_version(monkeypatch, tmp_path):
    """After installing 0.0.4.31 the stored check still said 0.0.4.30; the page showed it."""
    import json
    from core import update_manager
    monkeypatch.setattr(update_manager, "state_root", lambda: tmp_path)
    monkeypatch.setattr(update_manager, "application_version", lambda: "0.0.4.31")
    (tmp_path / "status.json").write_text(json.dumps({"state": "SUCCEEDED", "available_version": "0.0.4.30"}))
    status = update_manager.update_status()
    assert status["available_version"] == "0.0.4.31" and status["update_available"] is False
    (tmp_path / "status.json").write_text(json.dumps({"state": "SUCCEEDED", "available_version": "0.0.4.32"}))
    status = update_manager.update_status()
    assert status["available_version"] == "0.0.4.32" and status["update_available"] is True


def test_update_keeps_the_database_image_reference_while_its_digest_is_unchanged(tmp_path):
    """A new tag of the same image would recreate PostgreSQL and drop the update lease."""
    spec = importlib.util.spec_from_file_location(
        "update_runtime_env_tags", Path(__file__).parents[1] / "scripts/update-runtime-env.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    same, changed = "sha256:" + "a" * 64, "sha256:" + "b" * 64
    images = {name: {"reference": f"registry/{name}:2", "digest": same} for name in ("postgres", "core", "comfyui")}
    images["redis"] = {"reference": "registry/redis:2", "digest": changed}
    (tmp_path / "manifest.json").write_text(json.dumps({"version": "2", "images": images}), encoding="utf-8")
    env = tmp_path / ".env"
    env.write_text("".join(f"VERTEP_{name}_IMAGE=registry/{name.lower()}:1@{same}\n"
                           for name in ("POSTGRES", "REDIS", "CORE")), encoding="utf-8")
    module.update(env, tmp_path / "manifest.json", "2")
    values = module.read_env(env)[1]
    assert values["VERTEP_POSTGRES_IMAGE"] == f"registry/postgres:1@{same}"
    assert values["VERTEP_REDIS_IMAGE"] == f"registry/redis:2@{changed}"
    assert values["VERTEP_CORE_IMAGE"] == f"registry/core:2@{same}"
