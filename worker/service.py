import os
import signal
import time
import hashlib
import subprocess
import json
import shutil
import tempfile
import platform
import re
import secrets
import uuid
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
import httpx
from adapters.comfyui import PromptCancelledError
from core.script_agent import ScriptStopped
from adapters import comfyui_runtime
from adapters.providers import providers
from adapters.providers.base import ComputeProvider
from core.gpu_profiles import gpu_profile
from core.logging_config import configure_logging
from worker.model_memory import (TASK_ENGINES, idle_comfyui_cleanup_applicable, local_text_provider,
                                 make_room, release_idle_comfyui, release_idle_ollama)
from worker.photo_posts import poll_photo_batch
from worker.role_executor import execute_role_task
from worker.node_role import (  # noqa: F401
    detect_hardware_capabilities,
    effective_modules,
    engine_runtimes,
    modular_plan,
    module_probe_names,
    node_capabilities,
    read_synced_allowed_capabilities,
    save_synced_node_config,
    supported_tasks,
)
from worker.model_commands import (  # noqa: F401
    _MODEL_CATALOG_CACHE,
    _MODEL_COMMANDS,
    _MODEL_COMMANDS_LOCK,
    _MODEL_COMMAND_LIMIT,
    _close_on_cancel,
    _report_model_progress,
    _run_model_command,
    handle_model_command,
    text_model_catalog,
)
from worker.enrollment import (  # noqa: F401
    _enrollment_id,
    _ensure_csr,
    _retry_enrollment,
    enroll,
    node_id_slug,
    refresh_node_token,
    renew_if_needed,
)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent

from core.version import USABLE_SELF_TEST, WORKER_API, application_version

logger = configure_logging("worker")
pending_logs: list[dict] = []

def verify_gpu_runtime_inventory() -> dict | None:
    """Check the GPU-capable Worker against its pinned ComfyUI runtime inventory.

    Fail-closed: a missing inventory, a component that drifted from its pin or a
    workflow/model whose checksum no longer matches must keep the node out of
    dispatch, because an unpinned GPU runtime silently changes what Vertep
    produces.  On a production GPU-capable Worker (``DEMO_MODE`` off) a missing inventory
    is itself a readiness failure (Issue #120); a bare development checkout in
    demo mode keeps working.
    """
    if comfyui_runtime.inventory_path() is None:
        if os.getenv("DEMO_MODE", "false").lower() == "true":
            return None
        raise comfyui_runtime.RuntimeInventoryError(
            "COMFYUI_RUNTIME_INVENTORY is required for production GPU readiness")
    return comfyui_runtime.verify_runtime(comfyui_runtime.installed_components())


class ImageModelMissing(RuntimeError):
    """ComfyUI has no image model for the GPU self-test yet (e.g. a clean install)."""


def require_image_model(adapter) -> None:
    """Fail with ImageModelMissing before generating when the backend lacks the checkpoint."""
    name = os.getenv("COMFYUI_CHECKPOINT", "model.safetensors")
    if getattr(adapter, "missing_model", lambda _name: False)(name):
        raise ImageModelMissing(f"Модель зображень {name} не встановлена в ComfyUI")


def _probe_module(module: str, metrics: dict, adapter: ComputeProvider | None, load_text: bool = True) -> dict:
    if module == "image":
        if os.getenv("DEMO_MODE", "false").lower() != "true" and not metrics.get("gpu_available"):
            raise RuntimeError("GPU/driver is unavailable")
        verify_gpu_runtime_inventory()
        adapter = adapter or providers.compute()
        require_image_model(adapter)
        make_room("image")
        workflow = os.getenv("SELF_TEST_WORKFLOW", "workflows/image/demo.json")
        probe = getattr(adapter, "generate_self_test", None)
        if callable(probe) and workflow == "workflows/image/demo.json":
            data, _, kind = probe(workflow)
        else:
            data, _, kind = adapter.generate_output(workflow, "Vertep worker self-test", "image")
        if kind != "image" or len(data) < 16:
            raise RuntimeError("Image workflow returned no image")
        return {"kind": kind, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    if module == "text":
        if not load_text and local_text_provider():
            # Ollama describes an installed model without loading it into memory.
            model = os.getenv("OLLAMA_MODEL") or "llama3.2"
            httpx.post(f"{os.getenv('OLLAMA_URL', 'http://ollama:11434').rstrip('/')}/api/show",
                       json={"model": model}, timeout=15).raise_for_status()
            return {"model": model, "loaded": False}
        make_room("text")
        text = providers.llm().complete(
            "Reply OK", purpose="self_test", timeout=60,
            post=lambda url, **kwargs: httpx.post(url, **kwargs),
        )
        if not text:
            raise RuntimeError("Configured text provider returned no text")
        return {"text_sha256": hashlib.sha256(text.encode()).hexdigest()}
    if module == "backup":
        root = Path(os.getenv("BACKUP_ROOT", str(_PROJECT_ROOT / "backups")))
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=root) as output:
            output.write(b"vertep-backup-self-test")
            output.flush()
            os.fsync(output.fileno())
            output.seek(0)
            data = output.read()
            if data != b"vertep-backup-self-test":
                raise RuntimeError("Backup storage read-after-write failed")
        return {"operation": "write-fsync-read", "sha256": hashlib.sha256(data).hexdigest()}
    urls = {"audio": ("TTS_HEALTH_URL", "http://tts:8090/health"),
            "publisher": ("PUBLISHER_HEALTH_URL", "http://publisher-worker:8091/health"),
            "monitoring": ("PROMETHEUS_URL", "http://monitoring:9090/-/healthy"),
            "moneyprinter": ("MONEY_PRINTER_HEALTH_URL", "http://moneyprinter:8098/health")}
    variable, default = urls[module]
    response = httpx.get(os.getenv(variable, default), timeout=15)
    response.raise_for_status()
    evidence = {"http_status": response.status_code}
    if module in {"monitoring", "moneyprinter"}:
        evidence["sha256"] = hashlib.sha256(response.content).hexdigest()
    return evidence


def worker_self_test(metrics: dict, adapter: ComputeProvider | None = None, load_text: bool = True,
                     *, plan: dict | None = None) -> dict:
    """Check the system Worker, with independent receipts for configured modules.

    ``load_text=False`` only confirms that the local text model is installed.
    """
    from core.logging_config import secret_redact
    started = time.monotonic()
    evidence = {"runtime": "worker"}
    module_results = {}
    plan = modular_plan() if plan is None else plan
    components = plan.get("system_components") if isinstance(plan, dict) else None
    status = ("PASSED" if plan and plan.get("schema") == 2 and isinstance(components, list)
              and "worker" in components else "FAILED")
    if status == "PASSED":
        available = effective_modules(plan, metrics)
        selected = plan.get("selected_modules")
        expected = {item for item in selected if isinstance(item, str)} if isinstance(selected, list) else set()
        if plan.get("setup_pending"):
            expected = set()
        for module in sorted(expected | engine_runtimes(plan)):
            if module == "audio" and os.getenv("TTS_PROVIDER", "").strip().lower() in {"none", "disabled", "off"}:
                module_results[module] = {"status": "SKIPPED", "reason": "tts_disabled"}
                continue
            if module == "image" and module not in available:
                module_results[module] = {"status": "NOT_READY", "reason": "gpu_unavailable"}
                continue
            try:
                module_results[module] = {"status": "PASSED", "evidence": _probe_module(module, metrics, adapter, load_text)}
            except ImageModelMissing as error:
                module_results[module] = {"status": "NOT_READY", "reason": "image_model_missing",
                                          "error": secret_redact(str(error))[:500]}
            except Exception as error:
                module_results[module] = {"status": "FAILED", "error": secret_redact(str(error))[:500]}
        optional_runtimes = {
            "speech_recognition": ("audio", "STT_URL", "http://stt:8099"),
            "lora_training": ("image", "LORA_TRAINER_URL", "http://lora-trainer:8101"),
            "avatar_lipsync": ("image", "MUSETALK_URL", "http://musetalk:8102"),
        }
        tested_media = []
        for capability in sorted(set(plan.get("capabilities") or ()) & optional_runtimes.keys()):
            module, variable, default = optional_runtimes[capability]
            if module_results.get(module, {}).get("status") != "PASSED":
                continue
            try:
                probe = httpx.get(os.getenv(variable, default).rstrip("/") + "/health", timeout=15)
                probe.raise_for_status()
                if probe.json().get("status") == "HEALTHY":
                    tested_media.append(capability)
            except (httpx.HTTPError, ValueError, AttributeError):
                continue
        if tested_media:
            evidence["media_capabilities"] = tested_media
    receipt = {"status": status, "checked_at": datetime.now(timezone.utc).isoformat(),
               "duration_ms": int((time.monotonic() - started) * 1000), "evidence": evidence,
               "module_results": module_results}
    if status == "FAILED":
        receipt["error"] = "The applied schema-2 plan does not contain a system Worker"
    else:
        failed = sorted(name for name, result in module_results.items() if result["status"] == "FAILED")
        if failed:
            receipt.update(status="DEGRADED", error=f"Required module self-test did not pass: {', '.join(failed)}")
    return receipt


def worker_rollout_self_test(metrics: dict | None = None) -> dict:
    """Required applied-module readiness for the CORE rollout coordinator."""
    plan = modular_plan()
    receipt = worker_self_test(gpu_info() if metrics is None else metrics, plan=plan)
    is_local_core = "core" in (plan or {}).get("system_components", [])
    for module, result in receipt["module_results"].items():
        status, reason = result["status"], result.get("reason")
        if status == "PASSED" or (module == "audio" and reason == "tts_disabled"):
            continue
        if is_local_core and module == "image" and reason == "image_model_missing":
            continue
        receipt.update(status="FAILED", error=f"Required module self-test did not pass: {module}")
    return receipt


def _no_work_running(future: Future | None, photo_claimed: Event | None) -> bool:
    """A finished photo poll that claimed nothing is not work: it is reaped later in the loop,
    and the next poll starts before this check comes round again."""
    return future is None or (photo_claimed is not None and not photo_claimed.is_set() and future.done())


def bind_self_test(test: dict, request: dict | None, version: str | None) -> dict:
    """Echo the active bound self-test request into a freshly produced result.

    Only a result carrying the nonce/operation/target of the request CORE is
    waiting for may approve the current rollout phase.
    """
    if isinstance(request, dict) and request.get("nonce"):
        test["nonce"] = request.get("nonce")
        test["operation_id"] = request.get("operation_id")
        test["target_version"] = version or request.get("target_version")
    return test


def voice_catalog() -> dict:
    """Advertise which voices/models this node can synthesize.
    Driven by ``TTS_VOICES`` / ``TTS_MODELS`` / ``TTS_LANGUAGES`` /
    ``TTS_PROVIDERS`` (comma-separated) or the live TTS runtime's ``/voices``
    catalog when available.  ``{}`` means the node could not prove any voice
    and CORE refuses to dispatch voice work to it (fail-closed); a non-empty
    ``voices`` / ``models`` list lets CORE pick ready nodes and refuse to
    dispatch a voice to a node that cannot honour the character's
    voice/provider/model/language/speed requirements (Issue i.0.0.1.5).
    """
    voices = [item.strip() for item in os.getenv("TTS_VOICES", "").split(",") if item.strip()]
    models = [item.strip() for item in os.getenv("TTS_MODELS", "").split(",") if item.strip()]
    languages = [item.strip().lower() for item in os.getenv("TTS_LANGUAGES", "").split(",") if item.strip()]
    providers = [item.strip().lower() for item in os.getenv("TTS_PROVIDERS", "").split(",") if item.strip()]
    speed_range: dict | None = None
    fetched_from_runtime = False
    if not voices and not models and not languages:
        url = os.getenv("TTS_URL", "http://tts:8090").rstrip("/")
        try:
            catalog = httpx.get(f"{url}/voices", timeout=10).json()
            if isinstance(catalog, dict):
                fetched_from_runtime = True
                voices = [str(item.get("id", item)) for item in catalog.get("voices", []) if item]
                fetched_models = catalog.get("models", [])
                if isinstance(fetched_models, list):
                    models = [str(item) for item in fetched_models if str(item).strip()]
                fetched_languages = catalog.get("languages", [])
                if isinstance(fetched_languages, list):
                    languages = [str(item).strip().lower() for item in fetched_languages if str(item).strip()]
                fetched_providers = catalog.get("providers", [])
                if isinstance(fetched_providers, list):
                    providers = [str(item).strip().lower() for item in fetched_providers if str(item).strip()]
                fetched_range = catalog.get("speed_range")
                if isinstance(fetched_range, dict):
                    speed_range = {"min": fetched_range.get("min", 80),
                                   "max": fetched_range.get("max", 450)}
        except (httpx.HTTPError, ValueError):
            voices = []
            models = []
            languages = []
            providers = []
            fetched_from_runtime = False
    if not languages and voices:
        seen: set[str] = set()
        for voice in voices:
            tag = str(voice).strip().lower().split("_")[0].split("-")[0]
            if tag:
                seen.add(tag)
        languages = sorted(seen)
    if not providers and voices and not fetched_from_runtime:
        providers = ["espeak-ng"]
    # Issue #197/#165.1: if the runtime advertises an empty voices catalog,
    # return {} so CORE refuses dispatch (fail-closed). Never fabricate
    # providers/voices when none were proven.
    if fetched_from_runtime and not voices and not models:
        return {}
    result: dict[str, object] = {}
    if voices:
        result["voices"] = sorted(set(voices))
    if models:
        result["models"] = sorted(set(models))
    if languages:
        result["languages"] = sorted(set(languages))
    if providers and result:  # only advertise providers if we have voices/models
        result["providers"] = sorted(set(providers))
    elif providers and not result and not fetched_from_runtime and voices:
        result["providers"] = sorted(set(providers))
    if speed_range:
        result["speed_range"] = speed_range
    if not result:
        return {}
    return result


def _executor_resolves(key: str, value: str) -> bool:
    """Whether the executors of this process really resolve the delivered backend.

    Issue #181.3: a Worker must not report a provider as applied when its own
    executors still resolve a different backend or cannot use it at all.  The
    slots that are resolved through a provider instance are verified against
    that instance; every other delivered value is plain configuration the
    executor reads.
    """
    expected = str(value).strip().lower()
    required = {
        "VERTEP_VIDEO_ENGINE": {"video_assembly", "video_generation"},
        "TTS_PROVIDER": {"speech_synthesis"},
    }.get(key)
    if required and required.isdisjoint(node_capabilities()):
        return True
    from adapters.providers import providers as registry

    if key == "VERTEP_LLM_PROVIDER":
        # i.0.0.4.79: a delivered backend counts as applied only when this
        # node's executor can run it (known backend, and openai has its key).
        from adapters.llm_clients import backend_readiness
        return backend_readiness(expected)[1]
    if key == "VERTEP_VIDEO_ENGINE":
        engine = providers.video_engine()
        if str(getattr(engine, "engine_id", "") or "").strip().lower() != expected:
            return False
        from core.engine_config import verify_effective_engine
        return verify_effective_engine(engine=engine, require_native_ffmpeg=True)["ready"] is True
    if key == "TTS_PROVIDER":
        if expected == "piper":
            # Voice tasks use the hybrid service, not a local Piper binary.
            url = os.getenv("TTS_URL", "http://tts:8090").rstrip("/")
            try:
                response = httpx.get(f"{url}/voices", timeout=3)
                response.raise_for_status()
                catalog = response.json()
            except (httpx.HTTPError, ValueError):
                return False
            advertised = catalog.get("providers") if isinstance(catalog, dict) else None
            return isinstance(advertised, list) and "piper" in advertised
        provider = registry.tts()
        if str(getattr(provider, "provider", "") or "").strip().lower() != expected:
            return False
        return bool(provider.configured())
    return True


def _effective_backend(key: str) -> str:
    """The backend this process effectively uses for a provider slot."""
    from adapters.providers import provider_matrix

    for entry in provider_matrix().values():
        if entry.get("env") == key:
            return str(entry.get("backend") or "").strip().lower()
    return ""


def _restore_provider_env(previous: dict[str, str | None]) -> None:
    """Put the previous effective provider environment back."""
    for key, value in previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    try:
        import importlib

        providers_module = importlib.import_module("adapters.providers")
        providers_module._providers = None
    except Exception:  # noqa: BLE001 - a stale cache must not break the loop
        pass


_PROVIDER_CONFIG_REVISION = ""
_PROVIDER_ACTIVATION_ERROR = False


def apply_provider_config(config: dict | None, revision: str = "") -> dict[str, str]:
    """Apply the non-secret provider selection delivered by CORE (Issue i.0.0.1.17).

    The stock heartbeat response carries the allowlisted subset of the persisted
    ``provider-overrides.json``.  This worker-side apply mirrors the CORE-side
    ``apply_provider_overrides()``: allowlisted keys are written into this
    process environment so the executors that actually run text/voice/compute
    tasks observe the switched backend, and the provider registry cache is
    dropped so factories re-read the environment.  Returns the applied mapping
    so heartbeats can report the effective executor configuration back.

    A delivery this node cannot resolve is a failed activation: the previous
    effective configuration is restored and the heartbeat reports what the node
    really observes, so CORE never records a success for a backend that never
    became effective on the node that runs the tasks (Issue #181.3).
    """
    global _PROVIDER_CONFIG_REVISION, _PROVIDER_ACTIVATION_ERROR
    _PROVIDER_CONFIG_REVISION = revision
    _PROVIDER_ACTIVATION_ERROR = False
    applied: dict[str, str] = {}
    if not isinstance(config, dict):
        return applied
    from core.provider_switch import _PROVIDER_EXECUTOR_ENV_ALLOWLIST

    previous: dict[str, str | None] = {}
    for key, value in config.items():
        if key not in _PROVIDER_EXECUTOR_ENV_ALLOWLIST or not isinstance(value, str):
            continue
        previous[key] = os.environ.get(key)
        if os.environ.get(key) != value:
            os.environ[key] = value
        applied[key] = value
    if applied:
        try:
            import importlib

            providers_module = importlib.import_module("adapters.providers")
            providers_module._providers = None
        except Exception:  # noqa: BLE001 - a stale cache must not break the loop
            pass
        try:
            failed = [key for key, value in applied.items() if not _executor_resolves(key, value)]
        except Exception:
            failed = list(applied)
        if failed:
            _PROVIDER_ACTIVATION_ERROR = True
            _restore_provider_env(previous)
            observed = executor_provider_config()
            for key in failed:
                if key not in observed:
                    observed[key] = _effective_backend(key)
            return observed
    return applied


def _provider_snapshot(path: Path) -> dict:
    from core.provider_switch import _PROVIDER_EXECUTOR_ENV_ALLOWLIST, provider_config_revision

    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(snapshot, dict):
        return {}
    config = snapshot.get("config")
    if (not isinstance(config, dict)
            or any(key not in _PROVIDER_EXECUTOR_ENV_ALLOWLIST or not isinstance(value, str)
                   for key, value in config.items())
            or snapshot.get("revision") != provider_config_revision(config)):
        return {}
    return snapshot


def _sync_provider_config(control: dict, snapshot_path: Path) -> None:
    from core.provider_switch import provider_config_revision
    from urllib.parse import urlsplit

    config = control.get("provider_config")
    revision = control.get("provider_config_revision", "")
    applied = apply_provider_config(config, revision)
    if _PROVIDER_ACTIVATION_ERROR or applied != config or provider_config_revision(applied) != revision:
        return
    try:
        for key, value in applied.items():
            if key.endswith("_URL"):
                endpoint = urlsplit(value)
                if endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
                    return
    except ValueError:
        return
    snapshot = {"config": applied, "revision": revision}
    if _provider_snapshot(snapshot_path) == snapshot:
        return
    temporary = None
    try:
        snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=snapshot_path.parent,
                                         prefix=".provider-config-", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(snapshot, handle)
        temporary.replace(snapshot_path)
    except OSError:
        logger.warning("Could not save confirmed provider configuration")
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove temporary provider configuration")


def _refresh_piper_audio_receipt(receipt: dict, control: dict) -> None:
    """The revision-bound Worker probe of /voices is positive audio evidence.

    A previous 'tts_disabled' receipt must not block preview until the next
    full (possibly GPU-heavy) self-test. Do not refresh the whole receipt's
    timestamp or upgrade unrelated failed modules.
    """
    config = control.get("provider_config")
    if (_PROVIDER_ACTIVATION_ERROR or not isinstance(config, dict)
            or config.get("TTS_PROVIDER") != "piper"
            or os.getenv("TTS_PROVIDER") != "piper"
            or control.get("provider_config_revision") != _PROVIDER_CONFIG_REVISION):
        return
    if "speech_synthesis" not in node_capabilities():
        return
    results = receipt.get("module_results", {})
    if results.get("audio", {}).get("reason") == "tts_disabled":
        results["audio"] = {"status": "PASSED", "evidence": {"provider": "piper", "source": "voices"}}


def executor_provider_config() -> dict[str, str]:
    """Effective non-secret provider selection of this executor (Issue i.0.0.1.17).

    Reports what the executors in this process actually observe, so CORE can
    confirm the switch reached the node that runs the task and a failed
    activation never reports success.
    """
    from core.provider_switch import _PROVIDER_EXECUTOR_ENV_ALLOWLIST

    return {key: os.environ[key] for key in sorted(_PROVIDER_EXECUTOR_ENV_ALLOWLIST)
            if os.environ.get(key)}


def executor_engine_revision() -> str:
    try:
        from core.engine_config import engine_config_revision
        return engine_config_revision()
    except Exception:
        return "unknown"


RESULT_DISOWNED = {404, 409}


def renew_active_task(client: httpx.Client, core: str, node_name: str, task: dict) -> list[dict]:
    """Renew the lease and return the cancellations; never blocks the heartbeat."""
    task_id = task["task_id"]
    try:
        if task.get("architecture_workflow"):
            renewed = client.post(f"{core}/api/tasks/renew/workflow", json={
                "node_name": node_name, "task_id": task_id, "lease_id": task["lease_id"],
                "protocol_version": "1.0.0"})
            renewed.raise_for_status()
            return [{"task_id": task_id}] if renewed.json().get("cancelled") else []
        client.post(f"{core}/api/tasks/renew", json={"node_name": node_name,
                                                     "task_id": task_id}).raise_for_status()
        cancellations = client.get(f"{core}/api/tasks/cancellations/{node_name}")
        cancellations.raise_for_status()
        return cancellations.json()
    except httpx.HTTPStatusError as error:
        if error.response.status_code in RESULT_DISOWNED:
            # The lease is gone: stop the work once and stop renewing. The slot
            # frees when the running attempt returns; its result is then discarded.
            task["lease_lost"] = True
            logger.warning("Task lease lost", extra={"node_name": node_name})
            return [{"task_id": task_id}]
        logger.warning("Task renew failed", extra={"node_name": node_name})
    except httpx.HTTPError:
        logger.warning("Task renew failed", extra={"node_name": node_name})
    return []


def submit_result(client: httpx.Client, core: str, result: dict) -> None:
    if result.get("architecture_workflow"):
        response = client.post(f"{core}/api/tasks/result/workflow", json={
            "node_name": result["node_name"], "task_id": result["task_id"],
            "lease_id": result["lease_id"], "protocol_version": "1.0.0",
            "result": result.get("artifacts"), "error": result.get("error") if not result.get("success") else None,
        }, timeout=90)
        if response.status_code not in RESULT_DISOWNED:
            response.raise_for_status()
        return
    response = client.post(f"{core}/api/tasks/result", json=result, timeout=90)
    if response.status_code in RESULT_DISOWNED:
        return
    if response.status_code in {400, 413, 422} and result.get("success"):
        rejection = {"job_id": result["job_id"], "task_id": result["task_id"],
                     "node_name": result["node_name"], "success": False,
                     "error": f"CORE rejected generated artifacts: {response.text[:500]}"}
        failed = client.post(f"{core}/api/tasks/result", json=rejection, timeout=90)
        if failed.status_code not in RESULT_DISOWNED:
            failed.raise_for_status()
        return
    response.raise_for_status()

def publisher_readiness() -> dict:
    """Which channels can really publish: nothing is uploaded and no secret is returned."""
    from publishers import LIVE_PUBLISHERS
    from publishers.base import publisher_mock_enabled
    from worker.role_executor import _core_base_url, _worker_auth_headers
    if publisher_mock_enabled():
        return {"mode": "mock", "ready_channels": sorted(LIVE_PUBLISHERS)}
    base = _core_base_url()
    node_name = os.getenv("NODE_NAME") or os.getenv("WORKER_NAME") or ""
    channels, targets, core_error = {}, {}, None
    if base and node_name:
        from worker.enrollment import core_client_tls_options
        tls_options = core_client_tls_options(base)
        try:
            if tls_options:
                with httpx.Client(timeout=15, **tls_options) as client:
                    response = client.get(f"{base}/api/tasks/publisher-readiness",
                                          headers=_worker_auth_headers(node_name))
            else:
                response = httpx.get(f"{base}/api/tasks/publisher-readiness",
                                     headers=_worker_auth_headers(node_name), timeout=15)
            response.raise_for_status()
            answer = response.json()
            channels, targets = answer["channels"], answer.get("targets") or {}
        except httpx.HTTPError as error:
            core_error = error
    # Only a credential held by this node is probed here; CORE judges the ones it stores.
    # A channel-bound publisher checks the exact target CORE configured: without it
    # (or without CORE) its own valid token does not make it ready.
    def own_state(name, publisher):
        if hasattr(publisher, "targets_readiness"):
            target = targets.get(name) or []
            # Brand channels arrive as a list (var.0.0.4.86); an older CORE sent one string.
            return publisher.targets_readiness([target] if isinstance(target, str) and target
                                               else list(target) if isinstance(target, list) else [])
        return publisher.readiness()
    states = {name: own_state(name, publisher)
              for name, publisher in LIVE_PUBLISHERS.items() if os.getenv(publisher.credential_env)}
    ready = {name for name, state in states.items() if state["ready"]}
    reasons = {name: state["reason"] for name, state in states.items() if not state["ready"]}
    ready |= {name for name, state in channels.items() if state["ready"]}
    reasons.update({name: state["reason"] for name, state in channels.items()
                    if not state["ready"] and state.get("reason") and name not in ready})
    if core_error is not None and not ready:
        # A credential on this node is enough; without one the outage must stay visible.
        raise core_error
    if not ready:
        detail = "; ".join(f"{name}: {reason}" for name, reason in sorted(reasons.items()))
        raise RuntimeError("Жоден канал публікації не налаштовано" + (f" ({detail})" if detail else ""))
    return {"mode": "live", "ready_channels": sorted(ready), "not_ready": {
        name: reason for name, reason in sorted(reasons.items()) if name not in ready}}


def _cuda_runtime_from_stats(system: dict) -> tuple[str | None, str | None]:
    """Report version with its source; a PyTorch CUDA build tag is not the
    nvidia-smi driver's maximum supported version."""
    explicit = str(system.get("cuda_version", ""))
    if re.fullmatch(r"\d+\.\d+(?:\.\d+)?", explicit):
        return explicit, "comfyui"
    torch_version = str(system.get("pytorch_version", ""))
    build = re.search(r"\+cu(\d{2,3})(?:[.\-]|$)", torch_version)
    if build:
        digits = build.group(1)
        return f"{int(digits[:-1])}.{int(digits[-1:])}", "comfyui_pytorch_build"
    return None, None


def _comfy_cuda_metrics(info: dict) -> None:
    """Use actual CUDA allocator telemetry only for an unambiguous local card.

    Under GPU-P/WDDM NVML reports host accounting, not necessarily CUDA's
    available allocation. Do not mix devices, sum VRAM, or trust a remote
    generator with coincidentally the same GPU model.
    """
    from urllib.parse import urlsplit

    origin = os.getenv("COMFYUI_URL", "http://localhost:8188").rstrip("/")
    if (info.get("gpu_count") != 1
            or os.getenv("VERTEP_COMPUTE_PROVIDER", "").strip().lower() == "comfyui-distributed"):
        return
    try:
        if urlsplit(origin).hostname not in {"localhost", "127.0.0.1", "::1", "comfyui", "host.docker.internal"}:
            return
        response = httpx.get(origin + "/system_stats", timeout=2, trust_env=False)
        response.raise_for_status()
        stats = response.json()
        devices = stats["devices"]
        if not isinstance(devices, list) or len(devices) != 1:
            return
        device = devices[0]
        if device.get("type") != "cuda":
            return
        name = re.sub(r"^cuda:\d+\s+", "", str(device.get("name", ""))).split(" : ", 1)[0].strip()
        if name != info["gpu_name"]:
            return
        total, free = device["vram_total"], device["vram_free"]
        if (type(total) is not int or type(free) is not int or not 0 <= free <= total
                or abs(total // 1048576 - info["vram_mb"]) > 64):
            return
        available = min(free // 1048576, info["vram_mb"])
        info["free_vram_mb"] = info["gpus"][0]["free_vram_mb"] = available
        system = stats.get("system", {})
        if isinstance(system, dict):
            version, source = _cuda_runtime_from_stats(system)
            if version:
                info.update(cuda_version=version, cuda_runtime_version=version,
                            cuda_version_source=source)
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        return


def gpu_info() -> dict:
    env_cuda = os.getenv("CUDA_VERSION", "").strip()
    env_cuda = env_cuda if re.fullmatch(r"\d+\.\d+(?:\.\d+)?", env_cuda) else None
    info = {"gpu_name": os.getenv("GPU_NAME", "unknown"),
            "gpu_count": int(os.getenv("GPU_COUNT", "0")),
            "vram_mb": int(os.getenv("VRAM_MB", "0")),
            "cuda_version": env_cuda or "unknown",
            "cuda_runtime_version": env_cuda,
            "cuda_version_source": "environment" if env_cuda else "unknown",
            "cuda_driver_max_version": None,
            "gpu_available": False}
    try:
        query = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.free,temperature.gpu,utilization.gpu,driver_version,compute_cap",
                                "--format=csv,noheader,nounits"], check=True, capture_output=True,
                               text=True, timeout=10).stdout.strip().splitlines()
        rows = [[part.strip() for part in line.split(",")] for line in query if line.strip()]
        if rows:
            profile = gpu_profile(rows[0][0], int(rows[0][1]), rows[0][6])
            info.update({"gpu_name": rows[0][0], "gpu_count": len(rows),
                         # One task runs on one GPU: capacity is the largest single card (#538).
                         "vram_mb": max(int(row[1]) for row in rows),
                         "free_vram_mb": max(int(row[2]) for row in rows),
                         "gpus": [{"index": index, "name": row[0], "vram_mb": int(row[1]),
                                   "free_vram_mb": int(row[2])} for index, row in enumerate(rows)],
                         "temperature": max(float(row[3]) for row in rows),
                         "gpu_load": max(float(row[4]) for row in rows), "driver_version": rows[0][5],
                         "compute_capability": rows[0][6], "gpu_architecture": profile["architecture"],
                         "gpu_profile": profile["profile_id"], "gpu_available": True})
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        logger.warning("nvidia-smi metrics unavailable")
    if info["gpu_available"]:
        _comfy_cuda_metrics(info)
        try:
            # nvidia-smi's banner describes the driver's compatibility ceiling,
            # even if a different CUDA runtime is executing the current model.
            output = subprocess.run(["nvidia-smi"], check=True, capture_output=True,
                                    text=True, timeout=2).stdout
            match = re.search(r"CUDA Version:\s*(\d+\.\d+)", output)
            if match:
                info["cuda_driver_max_version"] = match.group(1)
                if info["cuda_version"] == "unknown":
                    # Preserve the old display field for existing clients but
                    # never claim a driver-only observation is runtime evidence.
                    info["cuda_version"] = match.group(1)
                    info["cuda_version_source"] = "driver_max"
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return info


def host_metrics() -> dict:
    memory_mb = None
    try:
        values = Path("/proc/meminfo").read_text(encoding="utf-8").splitlines()
        memory_mb = int(next(line for line in values if line.startswith("MemAvailable:"))
                        .split()[1]) // 1024
    except (OSError, StopIteration, ValueError, IndexError):
        pass
    try:
        cpu_load = os.getloadavg()[0]
    except OSError:
        cpu_load = None
    return {"ram_mb": memory_mb, "disk_free_mb": shutil.disk_usage("/").free // 1024 // 1024,
            "cpu_load": cpu_load, "runtime_version": platform.python_version()}


def cancel_fence_path() -> Path | None:
    root = os.getenv("UPDATE_REQUEST_DIR", "")
    if not root:
        return None
    return Path(root).parent / "cancel-fence.json"


def sync_cancel_fence(control: dict) -> dict | None:
    """Persist CORE's cancel verdict on this node so host apply can be fenced.

    CORE stamps the token into the worker record during reconciliation and
    returns it here; storing it is this node's acknowledgement of the cancel,
    and it stays authoritative until CORE reports a rollout state other than
    ``CANCELLED``.  The returned mapping is the heartbeat ``cancel_fence_ack``
    CORE requires before this agent may mutate rollout state again.
    """
    path = cancel_fence_path()
    if control.get("rollout_state") != "CANCELLED":
        if path is not None:
            path.unlink(missing_ok=True)
        return None
    token = control.get("cancel_fence_token")
    if not token:
        return None
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps({
            "state": "CANCELLED",
            "operation_id": control.get("rollout_operation_id"),
            "cancel_fence_token": token,
            "observed_at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
        temporary.replace(path)
    return {"operation_id": control.get("rollout_operation_id"),
            "cancel_fence_token": token,
            "acknowledged_at": datetime.now(timezone.utc).isoformat()}


def request_local_update(target_version: str, action: str = "update",
                         request_id: str | None = None) -> None:
    request_root = os.getenv("UPDATE_REQUEST_DIR", "")
    if not request_root:
        raise RuntimeError("UPDATE_REQUEST_DIR is required for coordinated rolling updates")
    root = Path(request_root)
    root.mkdir(parents=True, exist_ok=True)
    fence_path = root.parent / "cancel-fence.json"
    if fence_path.exists():
        try:
            fence = json.loads(fence_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise RuntimeError("Mutation blocked: cancel fence state is unreadable") from error
        raise RuntimeError(
            "Mutation blocked: rollout operation "
            f"{fence.get('operation_id')} was cancelled and this agent must not "
            "queue another host apply")
    marker = root.parent / "worker-update-target"
    if request_id and not re.fullmatch(r"[0-9a-f]{32}", request_id):
        raise ValueError("request_id must be 32 lowercase hexadecimal characters")
    marker_value = target_version if action == "update" else f"{action}:{target_version}"
    if request_id:
        marker_value = f"{marker_value}:{request_id}"
    if marker.exists() and marker.read_text(encoding="utf-8").strip() == marker_value:
        return
    request_id = request_id or secrets.token_hex(16)
    temporary = root / f".{request_id}.tmp"
    temporary.write_text(json.dumps({"request_id": request_id, "action": action,
                                     "target_version": target_version}), encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(root / f"{request_id}.json")
    marker.write_text(marker_value, encoding="utf-8")

def worker_status(metrics: dict, require_gpu: bool, busy: bool = False) -> str:
    if require_gpu and not metrics.get("gpu_available", False):
        return "ERROR"
    return "BUSY" if busy else "READY"

def execute_task(adapter: ComputeProvider, task: dict, node_name: str) -> dict:
    if task.get("cancelled") or task.get("lease_lost"):
        return _fence_task_result({"node_name": node_name}, task)
    make_room(TASK_ENGINES.get(task.get("task")))
    if task.get("architecture_workflow") and task.get("private_character_text") is True:
        from worker.private_character_text import execute
        result = {"job_id": task["job_id"], "task_id": task["task_id"], "node_name": node_name}
        try:
            return {**result, "success": True, "artifacts": execute(task)}
        except Exception:
            # Provider failures can carry request/answer bodies. Do not log them.
            return {**result, "success": False, "error": "private Text failed"}
    try:
        if task.get("architecture_workflow"):
            from worker.workflow_inputs import prepare_workflow_task, require_published
            prepared = prepare_workflow_task(task)
            if task.get("task") in {"image", "video"}:
                # The default preparer copies the task; preserve the live
                # cancellation flags that the heartbeat updates in the executor.
                task.update({key: value for key, value in prepared.items()
                             if key not in {"cancelled", "lease_lost"}})
                prepared = task
            artifacts = execute_role_task(prepared)
            if task.get("cancelled") or task.get("lease_lost"):
                return _fence_task_result({"node_name": node_name}, task)
            require_published(task, artifacts)
            return {"job_id": task["job_id"], "task_id": task["task_id"], "node_name": node_name,
                    "success": True, "artifacts": artifacts}
        artifacts = execute_role_task(task)
        if task.get("cancelled") or task.get("lease_lost"):
            return _fence_task_result({"node_name": node_name}, task)
        images = [{"filename": item["filename"], "image_base64": item["data_base64"]}
                  for item in artifacts if item["kind"] == "image"]
        return {"job_id": task["job_id"], "task_id": task["task_id"], "node_name": node_name, "success": True,
                "filename": artifacts[0]["filename"],
                "image_base64": images[0]["image_base64"] if images else None,
                "images": images, "artifacts": artifacts}
    except (PromptCancelledError, ScriptStopped) as error:
        # CORE requested the cancellation: this is a terminal, expected outcome and
        # must not be reported as a failure (which would trigger a pointless retry
        # of a scene the operator already abandoned).
        logger.info("Task cancelled by CORE", extra={"job_id": task.get("job_id"), "node_name": node_name})
        pending_logs.append({"level": "INFO", "message": str(error), "job_id": task.get("job_id")})
        return {"job_id": task["job_id"], "task_id": task["task_id"], "node_name": node_name,
                "success": False, "cancelled": True, "error": str(error)}
    except Exception as error:
        logger.exception("Worker task failed", extra={"job_id": task.get("job_id"), "node_name": node_name})
        pending_logs.append({"level": "ERROR", "message": str(error), "job_id": task.get("job_id")})
        return {"job_id": task["job_id"], "task_id": task["task_id"], "node_name": node_name, "success": False, "error": str(error)}

def cancel_video_engine(submit_key: str | None = None, *, task_id: str | None = None) -> None:
    """Ask the effective engine runtime to stop an external assembly attempt.

    The attempt is addressed by its durable submit key, which is the identity CORE
    owns for the whole attempt and which survives a lost submit response; the
    transient CORE task id is only a fallback. A pinned runtime that is still
    processing answers with 409; that is reported as "still running" and the
    attempt stays cancelled logically while CORE discards any late result (Issue
    #122 §5, §9.8). Failure to reach the runtime must not raise here: the attempt
    is already fenced by CORE.
    """
    try:
        engine = providers.video_engine()
        if getattr(engine, "engine_id", "native") == "native":
            stopped = _stop_native_assembly(task_id)
            logger.info("Native assembly cancelled", extra={"task_id": task_id, "stopped": stopped})
            return
        stopped = engine.cancel(task_id, submit_key=submit_key) if hasattr(engine, "cancel") else False
        logger.info("Assembly cancellation forwarded to the engine runtime",
                    extra={"task_id": task_id, "submit_key": submit_key, "stopped": bool(stopped)})
    except Exception as error:  # noqa: BLE001 - cancellation is best effort
        logger.warning("Assembly cancellation could not be forwarded",
                       extra={"task_id": task_id, "error": str(error)})


def _stop_native_assembly(task_id: str | None, proc_root: Path = Path("/proc")) -> int:
    """Stop the FFmpeg process rendering this attempt; returns how many were signalled.

    The native engine renders in-process through a blocking FFmpeg call, so nothing else
    can interrupt it. Its output name carries the attempt's task id (``.<id8>.part``),
    which singles out exactly this attempt's process.
    """
    if not task_id:
        return 0
    marker = f".{task_id[:8]}.part".encode()
    stopped = 0
    for entry in proc_root.iterdir() if proc_root.is_dir() else ():
        if not entry.name.isdigit():
            continue
        try:
            command = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if b"ffmpeg" in command.split(b"\0", 1)[0] and marker in command:
            try:
                os.kill(int(entry.name), signal.SIGTERM)
                stopped += 1
            except OSError:
                continue
    return stopped


def claim_video_engine_state() -> dict:
    """Effective engine configuration and readiness of this node (Issue #122 P5/P7).

    CORE decides an assembly attempt against one exact engine configuration and hands
    it only to a node that reports the same one with a ready runtime. Reporting the
    non-secret snapshot fields plus the readiness verdict is what makes that check
    possible across processes: a CORE-side registry says nothing about what this node
    can actually run.
    """
    try:
        from core.engine_config import engine_snapshot_fields, verify_effective_engine

        engine = providers.video_engine()
        report = verify_effective_engine(probe=True, engine=engine, require_native_ffmpeg=True)
        return {
            **engine_snapshot_fields(engine),
            "ready": report["ready"],
            "reason": report["reason"],
        }
    except Exception as error:  # noqa: BLE001 - an unreadable state is reported, not hidden
        return {
            "engine_id": "unknown",
            "ready": False,
            "reason": f"engine_state_error:{type(error).__name__}",
        }


def _package_module_receipts(inventory: list[dict]) -> dict:
    """Map verified installed packages/services to their own readiness results."""
    return {
        module_id: {"status": "PASSED" if item.get("ready") is True else "NOT_READY",
                    "evidence": {"version": item.get("version")}}
        for item in inventory
        if item.get("origin") != "bundled"
        and isinstance((module_id := item.get("module_id") or item.get("name")), str)
    }


def _package_task_capabilities(inventory: list[dict]) -> set[str]:
    return {
        cap for item in inventory
        if item.get("origin") != "bundled" and item.get("kind") != "application"
        and item.get("ready") is True
        for cap in item.get("capabilities", ())
        if isinstance(cap, str)
    }


def _authorized_task(task: dict, claims: set[str], inventory: list[dict]) -> bool:
    """The authenticated CORE lease is additionally fenced by the local grant snapshot."""
    from core.dispatcher import TASK_REQUIRED_CAPABILITY
    task_type = task.get("task")
    if not isinstance(task_type, str):
        return False
    required = TASK_REQUIRED_CAPABILITY.get(task_type) or {
        "script": "text_generation", "storyboard": "text_generation",
        "knowledge_extract": "text_generation", "backup": "backup",
    }.get(task_type)
    if required:
        return required in claims
    module = task.get("module_name")
    return bool(isinstance(module, str) and any(
        item.get("ready") is True and item.get("kind") != "application"
        and item.get("origin") != "bundled"
        and (item.get("module_id") or item.get("name")) == module
        and task_type in set(item.get("capabilities", ())) & claims
        for item in inventory
    ))


def _has_node_configuration(control: dict) -> bool:
    configuration = control.get("configuration")
    return isinstance(configuration, dict) and isinstance(configuration.get("allowed_capabilities"), list)


def _sync_node_config(control: dict, synced_path: Path, payload: dict, detected: list[str]) -> bool:
    configuration = control.get("configuration")
    if not _has_node_configuration(control):
        return bool(payload.get("capabilities"))
    save_synced_node_config(configuration, synced_path)
    allowed = {str(item).strip() for item in configuration["allowed_capabilities"] if isinstance(item, str) and item.strip()}
    payload["capabilities"] = sorted(set(detected) & allowed)
    payload["supported_tasks"] = supported_tasks() if payload["capabilities"] else []
    return bool(payload["capabilities"])


def _renew_running_task(client, core: str, node_name: str, adapter, task: dict) -> None:
    if task.get("cancelled"):
        # Cancellation may arrive while the provider submits its prompt and
        # before it has a prompt_id. Retry the *scoped* cancel until it appears.
        if task.get("task") in {"image", "video"}:
            adapter.cancel()
        if task.get("lease_lost"):
            return
        renew_active_task(client, core, node_name, task)
        return
    if task.get("lease_lost"):
        return
    cancellations = renew_active_task(client, core, node_name, task)
    if any(item["task_id"] == task["task_id"] for item in cancellations):
        # The running executor sees this on its own task dict and
        # starts no further request (i.0.0.4.74).
        task["cancelled"] = True
        if task.get("private_character_text") is not True:
            from worker.gpu_routing import cancel as cancel_gpu_inference
            cancel_gpu_inference(task["task_id"])
            if task.get("task") == "assembly":
                # Issue #122 P6: the assembly attempt talks to an
                # external engine, so cancellation is forwarded to that
                # runtime instead of the local compute adapter.
                cancel_video_engine(task.get("submit_key"),
                                    task_id=task["task_id"])
            else:
                adapter.cancel()


def _cancelled_compute_drained(adapter, task: dict | None) -> bool:
    if (not task or not (task.get("cancelled") or task.get("lease_lost"))
            or task.get("task") not in {"image", "video"}):
        return True
    drained = getattr(adapter, "cancelled_work_finished", None)
    return not callable(drained) or drained()


def _fence_task_result(result: dict, task: dict | None) -> dict:
    """Drop even a completed output if CORE cancelled/disowned its attempt."""
    if task and (task.get("cancelled") or task.get("lease_lost")):
        return {"job_id": task["job_id"], "task_id": task["task_id"],
                "node_name": result["node_name"], "success": False,
                "cancelled": True, "error": "Task cancelled by CORE or lease lost"}
    return result


def _cleanup_comfyui_metrics(metrics: dict, expected_free_mb: int) -> tuple[dict, bool]:
    """An accepted /free is not proof of reclamation; keep retrying if needed."""
    if not idle_comfyui_cleanup_applicable():
        return metrics, True
    if not release_idle_comfyui():
        return metrics, False
    measured = gpu_info()
    if not measured.get("gpu_available"):
        measured.update(gpu_count=0, vram_mb=0, free_vram_mb=0, gpus=[])
    # Do not advertise capacity until the backend actually reports it. If /free
    # was queued but slow (or external work resumed), retry on a later idle tick.
    return measured, (measured.get("free_vram_mb") or 0) >= expected_free_mb


def main() -> None:
    core = os.getenv("CORE_ADDRESS", "http://localhost:8080")
    from worker.enrollment import local_core_connection
    core = local_core_connection(core)
    config_path = Path(os.getenv("NODE_CONFIG_PATH", "/data/config/node-credentials.json"))
    snapshot_path = config_path.with_name("worker-provider-config.json")
    synced_path = config_path.with_name("synced-node-config.json")
    snapshot = _provider_snapshot(snapshot_path)
    if snapshot:
        apply_provider_config(snapshot["config"], snapshot["revision"])
    task_types = supported_tasks()
    supported_workflows = [item.strip() for item in os.getenv("SUPPORTED_WORKFLOWS", "*").split(",") if item.strip()]
    metrics = gpu_info()
    detected_capabilities = detect_hardware_capabilities(metrics)
    synced_allowed = read_synced_allowed_capabilities(synced_path)
    capabilities = sorted(set(detected_capabilities) & set(synced_allowed or ()))
    workload_enabled = bool(capabilities)
    from worker.private_character_text import configured_origin
    payload = {"private_character_text": configured_origin() is not None,
               "photo_post_delivery_v1": True,
               "node_name": os.getenv("NODE_NAME", "worker"),
               "runtime_instance_id": uuid.uuid4().hex, **metrics, **host_metrics(),
               "status": worker_status(metrics, False),
               "supported_tasks": task_types if workload_enabled else [], "supported_workflows": supported_workflows,
               "capabilities": capabilities,
               "detected_capabilities": detected_capabilities,
               "scheduler_tags": [tag.strip() for tag in os.getenv("SCHEDULER_TAGS", "").split(",") if tag.strip()],
               "voice_catalog": {},
               "version": os.getenv("VERTEP_VERSION") or application_version(), "worker_api": WORKER_API}
    adapter = providers.compute()
    # Enrollment and heartbeat must not wait for a cold runtime probe.  A
    # PENDING receipt is not evidence authorizing production work.
    payload["self_test"] = {"status": "PENDING", "module_results": {}, "evidence": {}}
    payload["status"] = "SELF_TESTING"
    pool = ThreadPoolExecutor(max_workers=1)
    future = None
    active_task = None
    photo_claimed = None
    enrollment_verify = os.getenv("CORE_CA_PATH", "")
    if core.startswith("https://") and os.getenv("REGISTRATION_TOKEN") and not enrollment_verify:
        raise RuntimeError("CORE_CA_PATH is required to pin Core before sending a registration token")
    from worker.enrollment import core_tls
    with httpx.Client(timeout=5, **core_tls(enrollment_verify or True)) as enrollment_client:
        credential = enroll(enrollment_client, core, payload["node_name"], metrics, [])
    pki = config_path.parent / "pki"
    credential = renew_if_needed(core, payload["node_name"], credential, enrollment_verify or True,
                                 pki, config_path)
    client_options = {"timeout": 5, "headers": {"X-Vertep-Token": credential} if credential else {}}
    client_cert = None
    if core.startswith("https://") and (pki / "node.crt").is_file():
        client_cert = (str(pki / "node.crt"), str(pki / "node.key"))
    pin_path = (Path(enrollment_verify) if core.startswith("https://") and enrollment_verify
                and os.getenv("VERTEP_CORE_TLS_PINNED") == "1" else None)
    pinned_certificate = pin_path.read_bytes() if pin_path else None
    if core.startswith("https://"):
        client_options.update(core_tls(enrollment_verify or True, client_cert))
    gpu_seen = metrics["gpu_available"]
    with ExitStack() as connection:
        client = connection.enter_context(httpx.Client(**client_options))
        desired_state = None
        claim_control_seen = False
        voice_catalog_revision = None
        next_voice_catalog = 0.0
        workflow_execution_enabled = False
        active_self_test_request: dict | None = None
        self_test_future = None
        self_test_request = None
        next_self_test = 0.0
        self_test_retry = 0.0
        self_test_requested = False
        text_cleanup_pending = False
        comfyui_cleanup_pending = False
        comfyui_expected_free_mb = 0
        while True:
            try:
                if pin_path and (current_pin := pin_path.read_bytes()) != pinned_certificate:
                    options = {**client_options, **core_tls(enrollment_verify, client_cert),
                               "headers": dict(client.headers)}
                    replacement = httpx.Client(**options)
                    connection.close()
                    client = connection.enter_context(replacement)
                    client_options = options
                    pinned_certificate = current_pin
                    logger.info("Reloaded the local CORE certificate pin")
                fresh = refresh_node_token(client, core, payload["node_name"], credential, config_path)
                if fresh != credential:
                    credential = client.headers["X-Vertep-Token"] = fresh
                metrics = gpu_info()
                gpu_seen = gpu_seen or metrics["gpu_available"]
                if gpu_seen and not metrics["gpu_available"]:
                    metrics.update({"gpu_count": 0, "vram_mb": 0, "free_vram_mb": 0, "gpus": []})
                payload.update(metrics)
                payload.update(host_metrics())
                payload["model_catalog"] = text_model_catalog()
                from worker.module_runtime import inventory as module_inventory, merge_application_inventory
                payload["module_inventory"] = module_inventory()
                from worker import application_supervisor
                if application_supervisor.enabled():
                    try:
                        applications = application_supervisor.reconcile(client, core, payload["node_name"])
                        payload["module_inventory"] = merge_application_inventory(payload["module_inventory"], applications)
                    except (httpx.HTTPError, OSError, subprocess.SubprocessError) as error:
                        # Application containers never block the Worker's own heartbeat.
                        logger.warning("Application module reconcile failed", extra={"error": str(error)})
                detected_capabilities = sorted(set(detect_hardware_capabilities(metrics))
                                               | _package_task_capabilities(payload["module_inventory"]))
                payload["detected_capabilities"] = detected_capabilities
                payload["capabilities"] = sorted(set(detected_capabilities) & set(read_synced_allowed_capabilities(synced_path) or ()))
                payload["supported_tasks"] = supported_tasks() if payload["capabilities"] else []
                if claim_control_seen and "speech_synthesis" in payload["capabilities"]:
                    if voice_catalog_revision != _PROVIDER_CONFIG_REVISION or time.monotonic() >= next_voice_catalog:
                        payload["voice_catalog"] = voice_catalog()
                        voice_catalog_revision = _PROVIDER_CONFIG_REVISION
                        next_voice_catalog = time.monotonic() + 300
                else:
                    payload["voice_catalog"] = {}
                    next_voice_catalog = 0.0
                workload_enabled = bool(payload["capabilities"])
                payload["protocol_version"] = "1.0.0"
                payload["cpu_cores"] = os.cpu_count() or 1
                payload["provider_config"] = executor_provider_config()
                payload["provider_config_revision"] = _PROVIDER_CONFIG_REVISION
                payload["provider_activation_error"] = _PROVIDER_ACTIVATION_ERROR
                payload["provider_engine_revision"] = executor_engine_revision()
                if self_test_future is not None and self_test_future.done():
                    completed_probe, self_test_future = self_test_future, None
                    try:
                        receipt = completed_probe.result()
                    except Exception as error:
                        from core.logging_config import secret_redact
                        receipt = {"status": "FAILED", "checked_at": datetime.now(timezone.utc).isoformat(),
                                   "module_results": {}, "evidence": {},
                                   "error": secret_redact(str(error))[:500]}
                    payload["self_test"] = bind_self_test(receipt, self_test_request, payload.get("version"))
                    # Readiness workflows also load models before the first job.
                    comfyui_cleanup_pending |= ("image" in module_probe_names()
                                                and idle_comfyui_cleanup_applicable())
                    interval = float(os.getenv("SELF_TEST_INTERVAL_SECONDS", "300"))
                    # A runtime still starting next to the Worker fails its first probe: repeat soon,
                    # then back off so a broken module does not keep loading the others.
                    module_failed = any(result.get("status") == "FAILED"
                                        for result in receipt["module_results"].values())
                    self_test_retry = min(interval, max(15, self_test_retry * 2)) if module_failed else 0.0
                    next_self_test = time.monotonic() + (15 if payload["self_test"]["status"] not in USABLE_SELF_TEST
                                                         else self_test_retry or interval)
                if (self_test_future is None and _no_work_running(future, photo_claimed)
                        and time.monotonic() >= next_self_test):
                    self_test_request = active_self_test_request
                    # The last receipt stays valid until this probe finishes: dropping it would
                    # take a healthy node out of health checks and dispatch at every interval.
                    if "image" in module_probe_names() and idle_comfyui_cleanup_applicable():
                        comfyui_expected_free_mb = max(comfyui_expected_free_mb,
                                                       metrics.get("free_vram_mb") or 0)
                    # Startup and periodic probes leave the text model unloaded; a probe that
                    # an operator or a rollout asked for still runs real inference.
                    load_text = self_test_requested or self_test_request is not None
                    text_cleanup_pending |= load_text
                    self_test_future = pool.submit(worker_self_test, dict(metrics), adapter, load_text)
                # Package health is observed live, not inferred from a manifest
                # or a successful probe preceding replacement of the module.
                current_test = payload["self_test"]
                applied_module_ids = module_probe_names()
                current_test["module_results"] = {
                    **_package_module_receipts(payload["module_inventory"]),
                    **{name: result for name, result in current_test["module_results"].items()
                       if name in applied_module_ids},
                }
                probe_failed = payload.get("self_test", {}).get("status") not in USABLE_SELF_TEST
                probe_status = "SELF_TESTING" if payload["self_test"].get("status") == "PENDING" else "ERROR"
                if probe_failed:
                    # Fail closed for work, but still process authenticated CORE
                    # control, including restart/rollback to a known good runtime.
                    payload.update({"status": probe_status, "current_job": None, "current_task": None})
                elif future is None:
                    payload["status"] = worker_status(metrics, False, busy=self_test_future is not None)
                # Poll cancellation before the completion callback as well as
                # while a task runs; the last heartbeat can race its result.
                if future is not None and active_task:
                    _renew_running_task(client, core, payload["node_name"], adapter, active_task)
                if future and future.done() and _cancelled_compute_drained(adapter, active_task):
                    if photo_claimed is not None:
                        try:
                            future.result()
                        except Exception:
                            # Do not log the task body, credentials or signed URL.
                            logger.warning("Photo delivery did not finish cleanly", extra={"node_name": payload["node_name"]})
                    else:
                        result = _fence_task_result(future.result(), active_task)
                        if (active_task and active_task.get("task") in {"image", "video"}
                                and idle_comfyui_cleanup_applicable()):
                            comfyui_cleanup_pending = True
                        if active_task and active_task.get("architecture_workflow"):
                            result.update(architecture_workflow=True, lease_id=active_task["lease_id"])
                        text_cleanup_pending = True
                        submit_result(client, core, result)
                    payload.update({"current_job": None, "status": probe_status if probe_failed else
                                    worker_status(metrics, False, busy=self_test_future is not None)})
                    payload["current_task"] = None
                    future = None
                    active_task = None
                    photo_claimed = None
                if photo_claimed is not None and photo_claimed.is_set():
                    payload.update({"current_job": None, "current_task": None, "status": "BUSY"})
                # No GPU cleanup while our executor/self-test is running.
                # A nonempty shared queue defers /free; a failed request is
                # retried on a later idle tick, without inflating free_vram_mb.
                if comfyui_cleanup_pending and future is None and self_test_future is None:
                    metrics, complete = _cleanup_comfyui_metrics(metrics, comfyui_expected_free_mb)
                    payload.update(metrics)
                    if complete:
                        comfyui_cleanup_pending = False
                        comfyui_expected_free_mb = 0
                heartbeat_response = client.post(f"{core}/api/workers/heartbeat", json=payload)
                if heartbeat_response.status_code == 409:
                    detail = None
                    try:
                        detail = heartbeat_response.json().get("detail")
                    except ValueError:
                        detail = None
                    if isinstance(detail, dict) and detail.get("cancel_fence_token"):
                        payload["cancel_fence_ack"] = {
                            "operation_id": detail.get("rollout_operation_id"),
                            "cancel_fence_token": detail.get("cancel_fence_token"),
                            "acknowledged_at": datetime.now(timezone.utc).isoformat(),
                        }
                        heartbeat_response = client.post(f"{core}/api/workers/heartbeat", json=payload)
                    elif (self_test_future is not None and payload["status"] in {"BUSY", "SELF_TESTING"}
                            and str(detail).startswith("Illegal worker state transition")):
                        # CORE accepts BUSY only from READY/BUSY, and an older CORE refuses
                        # SELF_TESTING from READY. A background probe is not a task, so the
                        # node must still be heard.
                        payload["status"] = "READY"
                        heartbeat_response = client.post(f"{core}/api/workers/heartbeat", json=payload)
                heartbeat_response.raise_for_status()
                control = heartbeat_response.json()
                workload_enabled = _sync_node_config(control, synced_path, payload, detected_capabilities)
                # A rolled-forward Worker may still have the older cached permissions.
                # Wait for the first authenticated confirmation in this process.
                claim_control_seen = claim_control_seen or _has_node_configuration(control)
                workflow_execution_enabled = bool(control.get("workflow_execution_enabled"))
                fence_ack = sync_cancel_fence(control)
                if fence_ack:
                    payload["cancel_fence_ack"] = fence_ack
                else:
                    payload.pop("cancel_fence_ack", None)
                active_self_test_request = control.get("self_test_request")
                desired_state = control.get("desired_state")
                update_target = control.get("update_target_version")
                rollback_target = control.get("rollback_target_version")
                restart_operation_id = control.get("restart_operation_id")
                provider_config_pending = False
                if future is None and self_test_future is None and isinstance(control.get("provider_config"), dict):
                    # Issue i.0.0.1.17: the persisted switch reaches the executor
                    # that actually runs the task through the stock heartbeat
                    # channel — no new provider integration, no secret travels.
                    _sync_provider_config(control, snapshot_path)
                    _refresh_piper_audio_receipt(payload["self_test"], control)
                    adapter = providers.compute()
                    payload["provider_config"] = executor_provider_config()
                    # An updated selection is acknowledged by the *next*
                    # heartbeat before taking more work; otherwise a long
                    # task can consume the whole activation deadline.
                    provider_config_pending = (
                        _PROVIDER_CONFIG_REVISION != payload["provider_config_revision"]
                        or _PROVIDER_ACTIVATION_ERROR != payload["provider_activation_error"]
                    )
                if control.get("model_command"):
                    handle_model_command(control.get("model_command"), core,
                                         payload["node_name"], client_options)
                if desired_state == "ROLLBACK" and future is None and self_test_future is None:
                    request_local_update(rollback_target or "previous", action="rollback")
                    payload["status"] = "UPDATING"
                if desired_state == "RESTARTING" and future is None and self_test_future is None:
                    request_local_update(update_target or "current", action="restart",
                                         request_id=restart_operation_id)
                    payload["status"] = "UPDATING"
                if update_target and future is None and self_test_future is None:
                    request_local_update(update_target)
                    desired_state = "UPDATING"
                    payload["status"] = "UPDATING"
                self_test_requested = bool(control.get("self_test_requested_at"))
                if self_test_requested and future is None:
                    next_self_test = 0
                if pending_logs:
                    response = client.post(f"{core}/api/logs/ingest", json={"node_name": payload["node_name"],
                                                                            "entries": pending_logs[:]})
                    response.raise_for_status()
                    pending_logs.clear()
                # Heartbeat and its authenticated control must precede every new
                # claim: stale dynamic claims can return 409 after a switch to
                # static, and an empty photo poll must not occupy the executor
                # slot before a pending provider revision has been applied.
                if (claim_control_seen and workload_enabled and future is None and self_test_future is None
                        and not provider_config_pending
                        and desired_state not in {"DRAINING", "QUARANTINED", "UPDATING", "ROLLBACK", "DISABLED", "RESTARTING", "REVOKED", "SELF_TESTING"}):
                    # Also check node status to prevent claims on DISABLED/RESTARTING/REVOKED
                    if payload.get("status") in {"DISABLED", "RESTARTING", "REVOKED", "OFFLINE", "ERROR", "SELF_TESTING", "QUARANTINED"}:
                        # Don't claim tasks in these states
                        pass
                    else:
                        claim_response = client.post(f"{core}/api/tasks/claim", json={"node_name": payload["node_name"],
                                                                                    "gpu_name": payload["gpu_name"],
                                                                                    "vram_mb": payload["vram_mb"],
                                                                                    "free_vram_mb": payload.get("free_vram_mb"),
                                                                                    "supported_tasks": payload["supported_tasks"],
                                                                                    "publish_channel_id_contract": True,
                                                                                    "supported_workflows": supported_workflows,
                                                                                    "capabilities": payload["capabilities"],
                                                                                    "video_engine": (claim_video_engine_state()
                                                                                                     if "assembly" in payload["supported_tasks"]
                                                                                                     else None),
                                                                                     "voice_catalog": payload.get("voice_catalog")})
                        claim_response.raise_for_status()
                        task = claim_response.json().get("task")
                        if not task and workflow_execution_enabled:
                            workflow_response = client.post(f"{core}/api/tasks/claim/workflow", json={"node_name": payload["node_name"], "protocol_version": "1.0.0"})
                            workflow_response.raise_for_status()
                            task = workflow_response.json().get("task")
                        if not task and text_cleanup_pending:
                            text_cleanup_pending = not release_idle_ollama()
                        if task:
                            logger.info("Task claimed", extra={"job_id": task["job_id"], "node_name": payload["node_name"]})
                            payload.update({"current_job": task["job_id"], "current_task": task["task_id"], "status": "BUSY"})
                            active_task = task
                            if (task.get("task") in {"image", "video"}
                                    and idle_comfyui_cleanup_applicable()):
                                # Restore the capacity the scheduler actually used,
                                # not a hardcoded VRAM target for every workflow.
                                comfyui_expected_free_mb = max(
                                    comfyui_expected_free_mb, task.get("min_vram_mb") or 0,
                                    metrics.get("free_vram_mb") or 0)
                            if _authorized_task(task, set(payload["capabilities"]), payload["module_inventory"]):
                                future = pool.submit(execute_task, adapter, task, payload["node_name"])
                            else:
                                future = Future()
                                future.set_result({"job_id": task["job_id"], "task_id": task["task_id"],
                                                   "node_name": payload["node_name"], "success": False,
                                                   "error": "Task requires a current Worker capability grant"})
                            _renew_running_task(client, core, payload["node_name"], adapter, active_task)
                        elif "publishing" in payload["capabilities"] and "publish" in payload["supported_tasks"]:
                            photo_claimed = Event()
                            future = pool.submit(poll_photo_batch, client, core, payload["node_name"], photo_claimed)
            except httpx.HTTPError as error:
                response = getattr(error, "response", None)
                try:
                    route = error.request.url.path
                except (AttributeError, RuntimeError):
                    route = "unknown endpoint"
                reason = f"HTTP {response.status_code}" if response is not None else type(error).__name__
                logger.warning("CORE request failed: %s (%s)", route, reason,
                               extra={"node_name": payload["node_name"]})
                if (response is not None and response.status_code == 401
                        and local_core_connection(core) != core):
                    # CORE refused the local shared token and has meanwhile offered this node
                    # its own enrollment: restart (the container policy) to enroll with mTLS.
                    raise SystemExit("Restarting to enroll the local Worker with mTLS")
            except Exception as error:
                payload["status"] = "ERROR"
                pending_logs.append({"level": "ERROR", "message": str(error),
                                     "job_id": payload.get("current_job")})
                logger.exception("Worker loop failed", extra={"node_name": payload["node_name"]})
                try:
                    client.post(f"{core}/api/workers/heartbeat", json=payload)
                except httpx.HTTPError:
                    pass
            time.sleep(float(os.getenv("WORKER_POLL_INTERVAL_SECONDS", "15")))

if __name__ == "__main__":
    main()
