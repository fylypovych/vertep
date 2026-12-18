"""Issue #553 Block B regression tests (B3, B4, B10, B11, B12, B13, B20, B21, B22, B23)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.util
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from core.app import app
from core.models import Job, JobStatus, StageName, StageStatus, utc_now


# ---------------------------------------------------------------------------
# B3: GET/PUT /api/tasks/{task_id}/secrets through AdminAuthMiddleware
# ---------------------------------------------------------------------------


def test_b3_task_secrets_routes_reach_worker_auth(monkeypatch, tmp_path):
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    (tmp_path / "installation.json").write_text(json.dumps({"completed_at": "2026-01-01"}))
    (tmp_path / "users.json").write_text("{}")
    monkeypatch.setenv("ADMIN_PASSWORD", "b3-admin-password")
    monkeypatch.setenv("NODE_API_TOKEN", "b3-worker-token")
    monkeypatch.delenv("NODE_MTLS_REQUIRED", raising=False)

    client = TestClient(app)
    headers = {"x-vertep-token": "b3-worker-token", "x-vertep-node": "pub-1"}
    for method, body in (("GET", None), ("PUT", {"secrets": {}, "oauth": {}})):
        resp = client.request(method, "/api/tasks/task-missing/secrets", json=body, headers=headers)
        assert resp.text != "Authentication required"
        assert resp.status_code == 409

        bad = client.request(
            method,
            "/api/tasks/task-missing/secrets",
            json=body,
            headers={"x-vertep-token": "wrong", "x-vertep-node": "pub-1"},
        )
        assert bad.status_code == 401
        assert bad.text != "Authentication required"

    for method in ("POST", "DELETE"):
        resp = client.request(method, "/api/tasks/task-missing/secrets", headers=headers)
        assert resp.status_code == 401
        assert resp.text == "Authentication required"


# ---------------------------------------------------------------------------
# B4: Shared mTLS (core_tls), local_core_connection, enrolled JWT on secondary calls
# ---------------------------------------------------------------------------


def test_b4_secondary_worker_requests_use_local_core_jwt_and_tls(monkeypatch, tmp_path):
    from publishers.task_secrets import TaskSecrets
    from worker import enrollment, role_executor, service

    pki = tmp_path / "pki"
    pki.mkdir()
    ca_crt = pki / "core-server.crt"
    node_crt = pki / "node.crt"
    node_key = pki / "node.key"
    ca_crt.write_text("-----BEGIN CERTIFICATE-----\nFAKECA\n-----END CERTIFICATE-----\n", encoding="utf-8")
    node_crt.write_text("NODE_CERT", encoding="utf-8")
    node_key.write_text("NODE_KEY", encoding="utf-8")
    creds = tmp_path / "node-credentials.json"
    creds.write_text(json.dumps({"jwt": "enrolled-jwt-token"}), encoding="utf-8")
    offer = tmp_path / enrollment.LOCAL_ENROLLMENT_FILE
    offer.write_text(
        json.dumps(
            {
                "node_id": "worker-b4",
                "core_url": "https://proxy:8443",
                "core_ca": ca_crt.read_text(encoding="utf-8"),
                "pin_certificate": True,
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("NODE_CONFIG_PATH", str(creds))
    monkeypatch.setenv("NODE_NAME", "worker-b4")
    monkeypatch.setenv("CORE_ADDRESS", "http://core:8080")
    monkeypatch.delenv("CORE_URL", raising=False)
    monkeypatch.delenv("CORE_CA_PATH", raising=False)
    monkeypatch.delenv("VERTEP_CORE_TLS_PINNED", raising=False)
    monkeypatch.delenv("WORKER_TOKEN", raising=False)
    monkeypatch.delenv("NODE_API_TOKEN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    assert role_executor._core_base_url() == "https://proxy:8443"
    assert role_executor._worker_auth_headers("worker-b4") == {
        "x-vertep-node": "worker-b4",
        "x-vertep-token": "enrolled-jwt-token",
    }

    captured_clients: list[dict] = []

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            captured_clients.append(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            if url.endswith("/secrets"):
                return httpx.Response(
                    200,
                    json={"secrets": {"youtube_access_token": "yt-secret"}, "oauth": {}},
                    request=httpx.Request("GET", url),
                )
            if "/character-references/" in url:
                return httpx.Response(200, content=b"ref-bytes", request=httpx.Request("GET", url))
            if "/inputs/" in url:
                return httpx.Response(200, content=b"input-bytes", request=httpx.Request("GET", url))
            if url.endswith("/api/tasks/publisher-readiness"):
                return httpx.Response(
                    200,
                    json={"channels": {"youtube": {"ready": True, "reason": ""}}, "targets": {}},
                    request=httpx.Request("GET", url),
                )
            raise AssertionError(f"Unexpected GET {url}")

        def put(self, url, headers=None, json=None):
            return httpx.Response(200, json={"saved": True}, request=httpx.Request("PUT", url))

    fake_ctx = object()
    monkeypatch.setattr(
        enrollment,
        "core_tls",
        lambda verify, cert=None: {"verify": fake_ctx, "cert": cert},
    )
    monkeypatch.setattr(httpx, "Client", FakeClient)

    secret_src = role_executor._task_secret_source({"task_id": "t-b4"})
    assert isinstance(secret_src, TaskSecrets)
    assert secret_src.get("youtube_access_token") == "yt-secret"
    secret_src.save({"youtube_access_token": "yt-new"}, {})

    ref_digest = hashlib.sha256(b"ref-bytes").hexdigest()
    refs = role_executor._fetch_character_references(
        {"task_id": "t-b4", "character_references": [{"filename": "face.png", "sha256": ref_digest}]}
    )
    assert refs == [("face.png", b"ref-bytes")]

    in_digest = hashlib.sha256(b"input-bytes").hexdigest()
    dest = tmp_path / "inputs" / "clip.mp4"
    role_executor._fetch_approved_input({"task_id": "t-b4"}, "clip.mp4", dest, in_digest)
    assert dest.read_bytes() == b"input-bytes"

    readiness = service.publisher_readiness()
    assert readiness["ready_channels"] == ["youtube"]

    # Every secondary call went through core_tls with pinned verify and mTLS node cert/key
    assert len(captured_clients) == 5
    for client_kw in captured_clients:
        assert client_kw["verify"] is fake_ctx
        assert client_kw["cert"] == (str(node_crt), str(node_key))


# ---------------------------------------------------------------------------
# B10: Ledger rollback on transient error & credential updates on 502 error
# ---------------------------------------------------------------------------


def test_b10_transient_failure_rolls_back_ledger_so_retry_succeeds(monkeypatch, tmp_path):
    from publishers.runner import run_publication
    from publishers.task_secrets import InMemoryTaskSecrets, task_secrets

    monkeypatch.delenv("PUBLISHER_MOCK", raising=False)
    monkeypatch.setenv("JOB_ROOT", str(tmp_path))

    attempts = {"count": 0}

    class TransientAdapter:
        credential_env = "YOUTUBE_ACCESS_TOKEN"

        def configured(self):
            return True

        def publish(self, path, metadata):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("503 upstream timeout")
            return {"channel": "youtube", "status": "PUBLISHED", "id": "vid-ok"}

    monkeypatch.setattr("publishers.LIVE_PUBLISHERS", {"youtube": TransientAdapter()})
    video = tmp_path / "final.mp4"
    video.write_bytes(b"video")
    sha = hashlib.sha256(b"video").hexdigest()
    task = {
        "job_id": "job-b10",
        "task_id": "task-b10",
        "channel": "youtube",
        "video_path": str(video),
        "publish_intent": {"job_id": "job-b10", "channel": "youtube", "video_version": 1, "video_sha256": sha},
        "delivery_contract": {"version": 1, "sha256": sha, "size": 5},
    }
    source = InMemoryTaskSecrets({"secrets": {"youtube_access_token": "tok"}})
    hooks = dict(
        artifact=lambda filename, kind, data: {"kind": kind, "data_base64": base64.b64encode(data).decode()},
        core_base_url=lambda: "",
        fetch_input=lambda *args: None,
        secret_source=lambda item: source,
        use_task_secrets=task_secrets,
    )

    with pytest.raises(RuntimeError, match="timeout"):
        run_publication(task, **hooks)

    ledger_files = list((tmp_path / "job-b10" / "publication-ledger").glob("*.json"))
    assert len(ledger_files) == 1
    assert json.loads(ledger_files[0].read_text(encoding="utf-8"))["state"] == "RETRYING"

    artifacts = run_publication(task, **hooks)
    receipt = json.loads(base64.b64decode(artifacts[0]["data_base64"]))
    assert receipt["status"] == "PUBLISHED"
    assert attempts["count"] == 2


def test_b10_publisher_container_returns_rotated_oauth_on_upload_error(monkeypatch, tmp_path):
    from publishers.task_secrets import TaskSecrets, current_task_secrets, task_secrets
    from worker import role_executor

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("publisher_app_b10", root / "modules/publisher/app/publisher_app.py")
    pub_app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pub_app)
    monkeypatch.setattr(pub_app, "TOKEN", "mod-token")
    monkeypatch.setattr(pub_app, "INPUTS", tmp_path / "container-inputs")
    server = ThreadingHTTPServer(("127.0.0.1", 0), pub_app.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    endpoint = f"http://127.0.0.1:{server.server_address[1]}"

    class RotatingFailingAdapter:
        credential_env = "YOUTUBE_ACCESS_TOKEN"

        def configured(self):
            return True

        def publish(self, path, metadata):
            current_task_secrets().save({"youtube_access_token": "new-tok"}, {"YOUTUBE_ACCESS_TOKEN": {"expires_at": 99.0}})
            raise RuntimeError("upload failed after token rotation")

    class RecordingSecrets(TaskSecrets):
        def __init__(self):
            super().__init__("https://core.invalid/api/tasks/t-b10/secrets", {})
            self._loaded = {"secrets": {"youtube_access_token": "old-tok"}, "oauth": {}}
            self.saved = []

        def save(self, secrets, oauth):
            self.saved.append((secrets, oauth))

    try:
        monkeypatch.setattr("publishers.LIVE_PUBLISHERS", {"youtube": RotatingFailingAdapter()})
        monkeypatch.setattr(
            "worker.application_supervisor.local_module",
            lambda module_id: (endpoint, "mod-token") if module_id == "publisher" else None,
        )
        video = tmp_path / "video.mp4"
        video.write_bytes(b"video-bytes")
        src = RecordingSecrets()
        with task_secrets(src):
            with pytest.raises(RuntimeError, match="token rotation"):
                role_executor._upload_publication(RotatingFailingAdapter(), "youtube", str(video), {"title": "x"})
        assert src.saved == [({"youtube_access_token": "new-tok"}, {"YOUTUBE_ACCESS_TOKEN": {"expires_at": 99.0}})]
    finally:
        server.shutdown()


# ---------------------------------------------------------------------------
# B11: references in ComputeProvider & implementations
# ---------------------------------------------------------------------------


def test_b11_compute_providers_and_execute_image_accept_references(monkeypatch, tmp_path):
    from adapters.providers import DefaultComputeProvider, providers
    from adapters.providers.compute_backends import ComfyUIDistributedProvider
    from tests.media_harness import make_png
    from worker import role_executor

    png = make_png()
    sha = hashlib.sha256(png).hexdigest()

    # DefaultComputeProvider passes references through to underlying adapter
    seen_default = []

    class FakeComfyAdapter:
        def generate_output(self, workflow, topic, task_type="image", references=None):
            seen_default.append((workflow, topic, task_type, references))
            return png, "out.png", "image"

        def cancel(self):
            return True

    default_provider = DefaultComputeProvider(FakeComfyAdapter())
    data, name, kind = default_provider.generate_output("wf.json", "hero", "image", references=[("ref.png", png)])
    assert kind == "image" and name == "out.png" and data == png
    assert seen_default == [("wf.json", "hero", "image", [("ref.png", png)])]

    # ComfyUIDistributedProvider uploads and applies references
    wf_dir = tmp_path / "workflows" / "image"
    wf_dir.mkdir(parents=True)
    wf_path = wf_dir / "ip-adapter.json"
    wf_path.write_text(
        json.dumps(
            {
                "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "{{PROMPT}}"}},
                "13": {"class_type": "LoadImage", "inputs": {"image": "{{REFERENCE_IMAGE}}"}},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("WORKFLOWS_ROOT", str(tmp_path / "workflows"))

    class FakeDistributedTransport:
        def __init__(self):
            self.calls = []

        def post(self, url, **kwargs):
            self.calls.append(("POST", url, kwargs))
            if url.endswith("/upload/image"):
                return httpx.Response(200, json={"name": "uploaded_ref.png"}, request=httpx.Request("POST", url))
            if url.endswith("/prompt"):
                return httpx.Response(200, json={"prompt_id": "p-1"}, request=httpx.Request("POST", url))
            raise AssertionError(url)

        def get(self, url, **kwargs):
            self.calls.append(("GET", url, kwargs))
            if url.endswith("/history/p-1"):
                return httpx.Response(
                    200,
                    json={"p-1": {"outputs": {"9": {"images": [{"filename": "dist.png"}]}}}},
                    request=httpx.Request("GET", url),
                )
            if url.endswith("/view"):
                return httpx.Response(200, content=png, request=httpx.Request("GET", url))
            raise AssertionError(url)

    transport = FakeDistributedTransport()
    dist = ComfyUIDistributedProvider(url="http://dist-proxy:8188", transport=transport, poll_interval=0.01)
    d_bytes, d_name, d_kind = dist.generate_output(
        "workflows/image/ip-adapter.json", "hero", "image", references=[("ref.png", png)]
    )
    assert d_bytes == png and d_name == "dist.png" and d_kind == "image"
    prompt_call = next(c for c in transport.calls if c[1].endswith("/prompt"))
    assert prompt_call[2]["json"]["prompt"]["13"]["inputs"]["image"] == "uploaded_ref.png"

    # End-to-end worker.role_executor.execute_image with character_references
    monkeypatch.setattr(role_executor, "providers", SimpleNamespace(compute=lambda: default_provider))
    monkeypatch.setattr(role_executor, "_fetch_character_references", lambda task: [("ref.png", png)])
    artifacts = role_executor.execute_image(
        {"task_id": "t-img", "topic": "hero", "character_references": [{"filename": "ref.png", "sha256": sha}]}
    )
    assert len(artifacts) == 1 and artifacts[0]["kind"] == "image"


# ---------------------------------------------------------------------------
# B12: the applied MoneyPrinter engine runtime authorizes Worker assembly
# ---------------------------------------------------------------------------


def test_b12_worker_allows_assembly_only_when_applied_runtime_enables_it(monkeypatch, tmp_path):
    from core.deployment_plan import create_modular_plan, deployment_services
    from core.version import application_version
    from worker import role_executor

    monkeypatch.setenv("NODE_CONFIG_PATH", str(tmp_path / "node-credentials.json"))
    plan = create_modular_plan(deployment_services(), "core", application_version(), [], ["moneyprinter"])
    (tmp_path / "deployment-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.setitem(
        role_executor.EXECUTORS,
        "assembly",
        lambda task: [{"filename": "v.mp4", "kind": "video", "data_base64": "QQ=="}],
    )

    out = role_executor.execute_role_task({"task": "assembly"})
    assert out == [{"filename": "v.mp4", "kind": "video", "data_base64": "QQ=="}]

    with pytest.raises(PermissionError):
        role_executor.execute_role_task({"task": "image"})


# ---------------------------------------------------------------------------
# B13: _enroll_postgres CRL update + concurrent write_node_crl safety
# ---------------------------------------------------------------------------


def test_b13_enroll_postgres_updates_crl_and_write_node_crl_is_threadsafe(monkeypatch, tmp_path):
    from core import node_registry

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    crl_calls = []
    monkeypatch.setattr(node_registry, "write_node_crl", lambda: crl_calls.append("called") or (tmp_path / "node-ca.crl"))

    class FakeResult:
        def __init__(self, row):
            self._row = row

        def fetchone(self):
            return self._row

    class FakeConn:
        def __init__(self, mode):
            self.mode = mode
            self.committed = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.committed = True
            return False

        def execute(self, sql, params=None):
            if "DELETE FROM node_registration_tokens" in sql:
                return FakeResult(("token-hash",) if self.mode == "new" else None)
            if "FROM registered_nodes" in sql and "enrollment_hash" in sql:
                return FakeResult(("node-1", ["image_generation"], datetime.now(timezone.utc)))
            if "SELECT certificate_serial FROM registered_nodes" in sql:
                return FakeResult(("ABCD1234",))
            if "RETURNING credential_generation" in sql:
                return FakeResult((2,))
            if "SELECT credential_generation FROM registered_nodes" in sql:
                return FakeResult((3,))
            return FakeResult(None)

    conns = []

    def make_conn(mode):
        c = FakeConn(mode)
        conns.append(c)
        return c

    monkeypatch.setattr(node_registry, "_issue_certificate", lambda node_id, csr: ("CERT", "CA", "EF99", "2027-01-01T00:00:00Z"))
    monkeypatch.setattr(node_registry, "_record_revoked_serial", lambda serial, ts, conn=None: None)
    monkeypatch.setattr(node_registry, "issue_node_token", lambda node_id, gen: "jwt-1")

    monkeypatch.setattr(node_registry, "_core_certificate_pem", lambda: "CA")

    # 1) Normal re-enrollment
    monkeypatch.setattr(node_registry, "_connect", lambda: make_conn("new"))
    node_registry._enroll_postgres("tok", "node-1", {}, "1.0", "CSR", "ehash")
    assert crl_calls == ["called"]
    assert conns[-1].committed is True

    # 2) Lost-response reissue
    monkeypatch.setattr(node_registry, "_connect", lambda: make_conn("reissue"))
    node_registry._enroll_postgres("tok", "node-1", {}, "1.0", "CSR", "ehash")
    assert crl_calls == ["called", "called"]
    assert conns[-1].committed is True


def test_b13_write_node_crl_concurrent_threads_no_collision(monkeypatch, tmp_path):
    from core import node_registry

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    pki = tmp_path / "pki"
    pki.mkdir(parents=True)
    ca_key = pki / "ca.key"
    ca_cert = pki / "ca.crt"
    node_registry._create_installation_ca(ca_key, ca_cert)
    monkeypatch.setenv("NODE_CA_KEY_PATH", str(ca_key))
    monkeypatch.setenv("NODE_CA_CERT_PATH", str(ca_cert))
    monkeypatch.setenv("NODE_CRL_PATH", str(tmp_path / "node-ca.crl"))
    monkeypatch.setattr(
        node_registry,
        "_revoked_certificates",
        lambda: [{"serial": "1A2B", "revoked_at": datetime.now(timezone.utc).isoformat()}],
    )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: node_registry.write_node_crl(), range(16)))
    assert all(p.is_file() for p in results)
    assert list(tmp_path.glob(".*.tmp")) == []


# ---------------------------------------------------------------------------
# B20: Non-blocking event loop in system_test, _watchdog, module_publish
# ---------------------------------------------------------------------------


def test_b20_async_routes_and_watchdog_offload_blocking_io(monkeypatch):
    from core.api import system as system_api
    from core.module import gateway as gateway_api
    from core import runtime as runtime_mod

    offloaded = []
    real_to_thread = asyncio.to_thread

    async def spy_to_thread(fn, *args, **kwargs):
        offloaded.append(getattr(fn, "__name__", repr(fn)))
        return await real_to_thread(fn, *args, **kwargs)

    def fake_run_checks(component="core"):
        return {"api": (True, "ok")}

    def fake_publish_job(jid, ch):
        return SimpleNamespace(
            job_id="j-b20", topic="t", brand_id="b1", status=JobStatus.PUBLISHED,
            active_video_version=1, publication_results={}, publish_task_ids={}, shared_source=None,
        )

    monkeypatch.setattr(asyncio, "to_thread", spy_to_thread)
    monkeypatch.setattr("core.health_checks.run_checks", fake_run_checks)
    monkeypatch.setattr("core.health_checks.health_status", lambda checks: "HEALTHY")

    async def _run_checks():
        res = await system_api.system_test({"scope": "quick"})
        assert res["result"] == "HEALTHY"

        # module_publish delegates publish_job via asyncio.to_thread
        monkeypatch.setattr(
            gateway_api,
            "_require_publishing_module",
            lambda req, perm: SimpleNamespace(module_id="publisher"),
        )
        monkeypatch.setattr(gateway_api, "verify_user_context", lambda hdr, mod: ("admin", "admin"))
        monkeypatch.setattr("core.security.user_brands", lambda u, r: None)
        monkeypatch.setattr(gateway_api, "audit", lambda *a, **kw: None)
        fake_job = fake_publish_job("j-b20", ["youtube"])
        monkeypatch.setattr("core.state.store.jobs", {"j-b20": fake_job})
        monkeypatch.setattr("core.api.jobs.publish_job", fake_publish_job)

        class FakeReq:
            headers = {"x-vertep-user-context": "signed"}

            async def json(self):
                return {"channels": ["youtube"]}

        out = await gateway_api.module_publish("j-b20", FakeReq())
        assert out["job_id"] == "j-b20"

    asyncio.run(_run_checks())
    assert "fake_run_checks" in offloaded
    assert "fake_publish_job" in offloaded

    # Verify _watchdog offloads _recover_stale_workers / advance_rollout / _process_expired_leases
    offloaded.clear()

    def fake_noop():
        return None

    def fake_process_expired_leases():
        return None

    def fake_run_maintenance_cleanup():
        return None

    monkeypatch.setattr(runtime_mod, "dispatch_allowed", lambda: True)
    monkeypatch.setattr(runtime_mod, "_enforce_module_advisories", fake_noop)
    monkeypatch.setattr(runtime_mod, "_offer_local_worker_enrollment", fake_noop)
    monkeypatch.setattr(runtime_mod.task_queue, "acquire_watchdog_lock", lambda ttl: True)
    monkeypatch.setattr(runtime_mod, "_recover_stale_workers", fake_noop)
    monkeypatch.setattr(runtime_mod, "advance_rollout", fake_noop)
    monkeypatch.setattr(runtime_mod, "_process_expired_leases", fake_process_expired_leases)
    monkeypatch.setattr(runtime_mod, "_run_maintenance_cleanup", fake_run_maintenance_cleanup)
    monkeypatch.setattr("core.workflow.runtime.workflow_runtime", lambda: None)

    async def _run_watchdog_once():
        calls = {"sleep": 0}

        async def fake_sleep(seconds):
            calls["sleep"] += 1
            if calls["sleep"] > 1:
                raise asyncio.CancelledError()

        monkeypatch.setattr(asyncio, "sleep", fake_sleep)
        with pytest.raises(asyncio.CancelledError):
            await runtime_mod._watchdog()

    asyncio.run(_run_watchdog_once())
    assert "fake_process_expired_leases" in offloaded
    assert "fake_run_maintenance_cleanup" in offloaded


# ---------------------------------------------------------------------------
# B21: Text/Storyboard/Voice through Provider Layer & adapter refresh
# ---------------------------------------------------------------------------


def test_b21_worker_executors_and_self_test_use_provider_layer(monkeypatch):
    from worker import role_executor, service

    llm_calls = []

    class FakeLLM:
        def complete(self, prompt, **kwargs):
            llm_calls.append((prompt, kwargs))
            if kwargs.get("purpose") == "storyboard":
                return json.dumps(
                    {
                        "title": "SB",
                        "scenes": [{"prompt": "p", "voiceover": "v", "duration": 60}],
                    }
                )
            return "OK generated"

    class FakeTTS:
        def synthesize_bytes(self, text, **kwargs):
            return b"RIFF....WAVEfmt ", {"mime_type": "audio/wav", "engine": "piper", "duration": 1.0}

    fake_providers = SimpleNamespace(
        llm=lambda: FakeLLM(),
        tts=lambda name=None, **kw: FakeTTS(),
    )
    monkeypatch.setattr(role_executor, "providers", fake_providers)
    monkeypatch.setattr(service, "providers", fake_providers)
    monkeypatch.setenv("TTS_PROVIDER", "piper")

    text_art = role_executor.execute_text({"topic": "hello"})
    assert base64.b64decode(text_art[0]["data_base64"]) == b"OK generated"

    sb_art = role_executor.execute_storyboard({"topic": "t", "prompt": "make sb", "storyboard_version": 1})
    assert sb_art[0]["kind"] == "storyboard"

    voice_art = role_executor.execute_voice({"topic": "say hi", "voice": "uk", "provider": "piper"})
    assert voice_art[0]["contract"]["engine"] == "piper"

    st = service.worker_self_test({}, plan={
        "schema": 2, "system_components": ["worker"], "selected_modules": ["text"],
        "capabilities": ["text_generation"],
    })
    assert st["status"] == "PASSED"
    assert st["module_results"]["text"]["status"] == "PASSED"
    assert [c[1].get("purpose") for c in llm_calls] == ["text", "storyboard", "self_test"]


def test_b21_apply_provider_config_refreshes_cached_compute_provider(monkeypatch):
    import importlib
    from worker import service

    providers_module = importlib.import_module("adapters.providers")
    monkeypatch.setenv("VERTEP_COMPUTE_PROVIDER", "vertep-worker")
    providers_module._providers = None
    first = providers_module.providers.compute()

    monkeypatch.setenv("COMFYUI_DISTRIBUTED_URL", "http://dist:8188")
    service.apply_provider_config({"VERTEP_COMPUTE_PROVIDER": "comfyui-distributed"}, "rev-2")
    second = providers_module.providers.compute()
    try:
        assert type(first) is not type(second)
        assert second.provider == "comfyui-distributed"
    finally:
        providers_module._providers = None


# ---------------------------------------------------------------------------
# B22: approved_narration reads voiceover with text fallback
# ---------------------------------------------------------------------------


def test_b22_approved_narration_reads_voiceover_and_text_fallback():
    from core.pipeline import approved_narration

    job = Job(
        job_id="j-b22",
        topic="t",
        character_id="c1",
        priority=1,
        status=JobStatus.ASSEMBLY,
        created_at=utc_now(),
        script={
            "title": "Test",
            "scenes": [
                {"voiceover": "Перша сцена", "prompt": "p1"},
                {"text": "Друга сцена", "prompt": "p2"},
                {"voiceover": "  ", "text": "Третя сцена"},
            ],
        },
    )
    assert approved_narration(job) == "Перша сцена\nДруга сцена\nТретя сцена"


# ---------------------------------------------------------------------------
# B23: turns status filtering, atomic transition, video_regenerating async release, dispatcher lock
# ---------------------------------------------------------------------------


def test_b23_turns_excludes_non_ready_statuses():
    from core import turns

    now = time.time()
    recent = datetime.fromtimestamp(now, tz=timezone.utc).isoformat()
    base = {"capabilities": ["image_generation"], "supported_tasks": ["image"],
            "last_seen": recent, "scheduler_last_claim_at": 1.0}
    workers = {
        "me": {**base, "status": "READY", "scheduler_last_claim_at": 10.0},
        "err": {**base, "status": "ERROR"},
        "quar": {**base, "status": "QUARANTINED"},
        "dis": {**base, "status": "DISABLED"},
        "rev": {**base, "status": "REVOKED"},
    }
    assert turns.may_claim_now("me", workers, now=now) is True


def test_b23_video_regenerating_claim_held_during_async_assembly_and_released_on_result(monkeypatch, tmp_path):
    from core.api import task_results
    from core.api.tasks import TaskResult
    from core.pipeline import (
        JobStore,
        _finalize_video_regenerate,
        claim_video_regeneration,
        finalize_job,
    )
    from core.repository import FileRepository
    from core.orchestration import finish_scene, initialize_plan, transition_stage
    from core.artifacts import register_artifact
    from core.state import task_queue

    root = tmp_path / "jobs"
    st = JobStore(root=str(root), repository=FileRepository(root))
    job = st.create(topic="B23", character_id="c1", priority=5)
    job.script = {"title": "B23", "scenes": [{"prompt": "p", "voiceover": "v", "duration": 2}]}
    initialize_plan(job)
    img = root / job.job_id / "images" / "scene-001.png"
    img.parent.mkdir(parents=True, exist_ok=True)
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    rec = register_artifact(job, root, img, "image", scene_id="scene-001")
    finish_scene(job.scenes[0], [rec.artifact_id])
    transition_stage(job, StageName.ASSEMBLY, StageStatus.RUNNING)
    transition_stage(job, StageName.ASSEMBLY, StageStatus.READY)
    st.update(job, JobStatus.VIDEO_PENDING_APPROVAL, "V1")
    job.video_versions = []
    job.active_video_version = None
    st._save(job)

    def fake_enqueue(j, task, new_attempt=False):
        task["task_id"] = "asm-b23-1"
        j.assembly_task_ids["asm-b23-1"] = 1
        j.assembly_task_id = "asm-b23-1"
        return task

    monkeypatch.setattr("core.state.store", st)
    monkeypatch.setattr(task_results, "store", st)
    monkeypatch.setattr("core.api.job_helpers._enqueue_assembly_task", fake_enqueue)
    monkeypatch.setattr("core.api.job_helpers.assembly._enqueue_assembly_task", fake_enqueue)
    monkeypatch.setattr("core.api.job_helpers._assembly_worker_owns", lambda j, tid, node: True)
    monkeypatch.setattr("core.api.job_helpers._release_worker", lambda w: None)
    monkeypatch.setattr("core.api.job_helpers._clear_assembly_staging", lambda r, jid: None)
    monkeypatch.setattr(task_queue, "ack", lambda tid: None)
    monkeypatch.setattr(task_queue, "dead_letter", lambda task, err: None)

    claim_video_regeneration(st, job, "test")
    _finalize_video_regenerate(job)
    # Async assembly task is still in flight -> claim must stay active!
    assert st.jobs[job.job_id].video_regenerating is True
    assert st.jobs[job.job_id].status == JobStatus.ASSEMBLY

    # Simulate terminal assembly failure -> claim must be released
    job.retries = job.max_retries
    job.assembly_attempt = job.max_retries
    task_results.assembly_result(
        job,
        TaskResult(job_id=job.job_id, task_id=job.assembly_task_id, node_name="w1", success=False, error="boom"),
    )
    assert st.jobs[job.job_id].video_regenerating is False


def test_b23_dispatcher_shadow_and_query_methods_acquire_lock():
    from core.dispatcher import Dispatcher

    dispatcher = Dispatcher()
    entered = []
    real_lock = dispatcher._lock

    class SpyLock:
        def __enter__(self):
            entered.append("enter")
            return real_lock.__enter__()

        def __exit__(self, *args):
            return real_lock.__exit__(*args)

    dispatcher._lock = SpyLock()
    dispatcher.record_shadow_result("t-1", "worker", {"kind": "image", "filename": "a.png"})
    dispatcher.get_shadow_parity("t-1")
    dispatcher.rollback_to_worker("t-1")
    dispatcher.query_worker_status("missing")
    assert len(entered) == 4
