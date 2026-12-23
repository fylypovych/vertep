"""First-run / setup routes for the Vertep CORE web application."""
import asyncio
import os
import re
import secrets
import socket
import ssl
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request

from ..first_run import (_read, complete_setup, config_root, is_configured, set_integration_secret,
                        setup_status, validate_setup_identity)
from ..node_registry import create_node_csr, create_registration_token
from ..state import store, task_queue
from ..version import application_version

router = APIRouter()
_setup_completion_lock = asyncio.Lock()

# Readiness services that are mandatory for the selected components. A required service
# is ready only when its check reports exactly ``OK``; a ``None`` (not-applicable
# / not configured) or ``UNKNOWN`` readiness never substitutes readiness for a
# required service, so it blocks the wizard's ready gate (i.0.0.1.52).

# Status prefixes that block ready regardless of whether the service is
# required (an explicit failure must never read as ready).
_BLOCKING_PREFIXES = ("OFFLINE", "UNAVAILABLE", "FAIL", "DRIVER_REQUIRED", "UNKNOWN")


def _ensure_enrollment_id(pki: Path) -> str:
    """Return a stable local enrollment id used as the lost-response retry key."""
    path = pki / "enrollment.id"
    try:
        existing = path.read_text(encoding="utf-8").strip()
        if re.fullmatch(r"[a-z0-9][a-z0-9-]{7,63}", existing):
            return existing
    except OSError:
        pass
    pki.mkdir(parents=True, exist_ok=True)
    value = f"onboarding-{secrets.token_hex(8)}"
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(value, encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)
    return value


async def _enroll_with_retry(core_url: str, body: dict, verify, attempts: int = 3,
                             base_delay: float = 0.5) -> httpx.Response:
    """Register a non-Core node, retrying transport failures and lost responses.

    A single-use registration token must not be burned by a dropped connection
    that happened after Core already committed the enrollment, so the request
    carries a stable ``enrollment_id`` that makes the retry idempotent on the
    Core side.  Permanent 4xx answers are surfaced at once.
    """
    last_error: Exception | None = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            async with httpx.AsyncClient(timeout=30, verify=verify) as enrollment_client:
                return await enrollment_client.post(f"{core_url}/api/nodes/register", json=body)
        except (httpx.HTTPError, httpx.TimeoutException) as error:
            last_error = error
            if attempt >= max(1, attempts):
                raise
            await asyncio.sleep(base_delay * (2 ** (attempt - 1)))
    raise last_error if last_error else RuntimeError("enrollment produced no response")  # pragma: no cover


FIRST_RUN_APPLICATION_MODULES = frozenset({"brands", "characters", "storyboard", "monitoring"})
FIRST_RUN_CHARACTER_ENGINE = "character_engine"


def _character_engine_offer() -> dict | None:
    from ..module.first_run import first_run_character_engine_offer

    return first_run_character_engine_offer()


def _first_run_application_options(offer: dict | None) -> frozenset[str]:
    return FIRST_RUN_APPLICATION_MODULES | (frozenset({FIRST_RUN_CHARACTER_ENGINE}) if offer else frozenset())


SETUP_COMPONENTS = {"install_core": "core", "join_worker": "worker"}


@router.get("/api/setup")
def first_run_status(request: Request = None):
    from ..deployment_plan import deployment_services
    from ..module.catalog import BUNDLED_LABELS, SYSTEM_COMPONENTS
    from ..module.lifecycle import BUNDLED, bundled_manifest
    identity = getattr(getattr(request, "state", None), "vertep_identity", None)
    if is_configured() and (not identity or identity[1] != "admin"):
        return setup_status(authenticated_admin=False)
    result = setup_status(authenticated_admin=True)
    inventory = deployment_services()
    selection = _read("setup-selection.json")
    applied = _read("deployment-plan.json")
    result["setup_actions"] = ["install_core", "join_worker"]
    if not inventory:
        raise HTTPException(503, "Підписаний каталог компонентів недоступний")
    offer = _character_engine_offer() if "text" in inventory["modules"] else None
    applications = _first_run_application_options(offer)
    selectable = set(inventory["modules"]) | applications
    result["deployment_modules"] = sorted(selectable)
    selected = set(selection.get("selected_modules", applied.get("selected_modules") or []))
    if selection.get("node_kind") == "core" and "module_permissions" in selection:
        selected.update(applications & set(selection["module_permissions"]))
    elif not selection or selection.get("node_kind") == "core":
        selected.update(FIRST_RUN_APPLICATION_MODULES)
    if (not offer or (selection.get("signed_package_sha256") or {}).get(FIRST_RUN_CHARACTER_ENGINE)
            != offer["package_sha256"]):
        selected.discard(FIRST_RUN_CHARACTER_ENGINE)
    result["selected_modules"] = sorted(selected & selectable)
    result["deployment_module_permissions"] = {
        item: bundled_manifest(item).get("permissions", []) for item in selectable if item in BUNDLED
    }
    if offer:
        result["deployment_module_permissions"][FIRST_RUN_CHARACTER_ENGINE] = offer["manifest"].get("permissions", [])
        result["deployment_signed_package_sha256"] = {FIRST_RUN_CHARACTER_ENGINE: offer["package_sha256"]}
    result["other_official_modules"] = [
        {"id": item, "label": BUNDLED_LABELS[item],
         "availability": "system" if item in SYSTEM_COMPONENTS else "catalog"}
        for item in sorted(set(BUNDLED) - selectable)
    ]
    result["other_official_modules"].append({"id": "lab", "label": "Лабораторія Vertep (LAB)",
                                             "availability": "separate"})
    return result


def _selected_deployment_modules(modules: object, *, offer: dict | None = None) -> list[str]:
    from ..deployment_plan import deployment_services

    inventory = deployment_services()
    if inventory is None or not isinstance(modules, list):
        raise HTTPException(422, "Непідтримуваний набір модулів")
    if FIRST_RUN_CHARACTER_ENGINE in modules and offer is None and "text" in inventory["modules"]:
        offer = _character_engine_offer()
    selectable = set(inventory["modules"]) | _first_run_application_options(offer)
    if any(not isinstance(item, str) or item not in selectable for item in modules):
        raise HTTPException(422, "Непідтримуваний набір модулів")
    if FIRST_RUN_CHARACTER_ENGINE in modules and not {"characters", "text"}.issubset(modules):
        raise HTTPException(422, "Рушій персонажа потребує модулів «Персонажі» та «Текст і сценарії»")
    return [item for item in modules if item in inventory["modules"]]


@router.get("/api/setup/models/catalog")
def setup_model_catalog():
    from ..model_catalog import load_catalog
    try:
        return load_catalog()
    except (OSError, ValueError) as error:
        raise HTTPException(503, "Model catalog is unavailable") from error


@router.get("/api/setup/models/installed")
def setup_model_installed():
    from worker.role_executor import list_text_models
    try:
        models = list_text_models()
        names = [str(item.get("name") or item.get("model")) for item in models
                 if isinstance(item, dict) and (item.get("name") or item.get("model"))]
        return {"models": sorted(set(names)), "ollama_available": True}
    except httpx.HTTPError:
        return {"models": [], "ollama_available": False}


@router.post("/api/setup/models/pull")
async def setup_model_pull(request: Request):
    """Start an Ollama model pull during First Run setup.

    Uses the same pull_executor as the runtime model API; poll
    ``GET /api/setup/operations/{operation_id}`` for progress.  Idempotent per
    ``(node, model)``.  Free space in /vertep_share/ai/models/ollama is checked
    before the pull is admitted.
    """
    payload = await request.json()
    name = str(payload.get("name", ""))
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._:/+-]{0,127}", name):
        raise HTTPException(422, "Invalid model name")
    from ..pull_executor import PlacementError, start_pull
    from ..shared_storage import MODELS_OLLAMA, has_space
    from worker.role_executor import list_text_models
    try:
        # Estimate download size from the catalog if available.
        from ..model_catalog import load_catalog
        catalog = load_catalog()
        size_hint = next((m["download_bytes"] for m in catalog.get("models", [])
                          if m.get("name") == name), None)
        if size_hint and not has_space(size_hint, MODELS_OLLAMA):
            raise HTTPException(507, "Не вистачає вільного місця в /vertep_share/ai/models/ollama")
    except HTTPException:
        raise
    except Exception:
        pass
    try:
        await asyncio.to_thread(list_text_models)
    except httpx.HTTPError as error:
        raise HTTPException(503, "Ollama ще недоступна. Продовжте до підготовки служб.") from error
    try:
        return start_pull(name, requested_by="setup", node_name=None)
    except PlacementError as error:
        raise HTTPException(error.status_code, error.message) from error


@router.post("/api/setup/models/pull/{operation_id}/cancel")
async def setup_model_pull_cancel(operation_id: str):
    """Cancel a setup-time model pull."""
    from ..pull_executor import cancel_pull
    _setup_model_operation(operation_id)
    operation = cancel_pull(operation_id, reason="cancelled during setup")
    if operation is None:
        raise HTTPException(404, "Operation not found or already terminal")
    return operation


def _setup_model_operation(operation_id: str):
    from ..operations import get_operation
    operation = get_operation(operation_id)
    if not operation or operation.get("type") != "model_pull" or operation.get("requested_by") != "setup":
        raise HTTPException(404, "Operation not found")
    return operation


@router.get("/api/setup/operations/{operation_id}")
async def setup_operation_status(operation_id: str):
    """Return only model pulls started during First Run setup."""
    return _setup_model_operation(operation_id)


@router.get("/api/setup/health")
def first_run_health(setup_action: str | None = None, backend: str | None = None,
                     selected_modules: str | None = None):
    """Report required checks for the First Run Wizard selection."""
    from ..health_checks import run_checks

    if setup_action is not None and setup_action not in SETUP_COMPONENTS:
        raise HTTPException(422, "Оберіть встановлення CORE або приєднання Worker")
    component = SETUP_COMPONENTS.get(setup_action)
    if component == "worker" and selected_modules:
        raise HTTPException(422, "Модулі налаштовує адміністратор після приєднання Worker")
    modules = (_selected_deployment_modules(selected_modules.split(",") if selected_modules else [])
               if selected_modules is not None else None)
    try:
        raw = run_checks(component, backend=backend, selected_modules=modules)
    except ValueError as error:
        raise HTTPException(422, "Непідтримувана конфігурація перевірки") from error
    required = raw.get("required", ())
    checks: dict[str, str] = {}
    for name, value in raw.items():
        if name in {"component", "system_components", "selected_modules", "checked_at", "required"}:
            continue
        if isinstance(value, tuple):
            ok, message = value[0], value[1]
            if ok is True:
                checks[name] = "OK"
            elif ok is False:
                checks[name] = f"OFFLINE: {message}"
            elif name in required:
                # A required service that is absent/unconfigured/unknown must
                # not be downgraded to OPTIONAL — it fails the ready gate.
                checks[name] = f"UNKNOWN: {message}"
            else:
                checks[name] = "OPTIONAL"
        else:
            checks[name] = str(value)
    ready = bool(required) and all(checks.get(name) == "OK" for name in required)
    from ..first_run import _read
    status = _read("deployment-status.json")
    # The wizard shows why the selected services are not up yet (still starting or rolled back).
    deployment = {key: status.get(key) for key in ("state", "phase", "error")} if status.get("state") else None
    if (config_root() / "deployment-request.json").is_file() and (deployment or {}).get("state") != "APPLYING":
        deployment = {"state": "PENDING", "phase": "PENDING", "error": None}  # a new request awaits the host
    if deployment and deployment["state"] in {"PENDING", "APPLYING", "FAILED"}:
        ready = False
    return {"ready": ready, "checks": checks, "required": sorted(required), "deployment": deployment,
            "details": {name: {"required": name in required,
                               "code": value[1] if isinstance(value, tuple) else "health_probe_failed"}
                        for name, value in raw.items() if isinstance(value, tuple)},
            "status": "HEALTHY" if ready else "UNHEALTHY", "setup_action": setup_action}


def _persist_worker_certificate(credentials: dict) -> None:
    pki = config_root() / "pki"
    for filename, field in (("node.crt", "certificate"), ("node-ca.crt", "core_certificate")):
        certificate = credentials.get(field)
        if not isinstance(certificate, str) or "BEGIN CERTIFICATE" not in certificate:
            raise ValueError("CORE не повернув сертифікат вузла")
        path = pki / filename
        path.write_text(certificate, encoding="utf-8")
        path.chmod(0o600)


@router.get("/api/setup/module-progress")
def first_run_module_progress():
    from ..module.first_run import module_setup_progress

    return {"modules": module_setup_progress()}


@router.post("/api/setup/complete")
async def first_run_complete(request: Request):
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(422, "Непідтримувана конфігурація перевірки")
    # A concurrent retry must not rotate the certificate after the local
    # installation has committed credentials from the first request.
    async with _setup_completion_lock:
        return await _complete_setup_request(payload, request)


async def _complete_setup_request(payload: dict, request: Request):
    try:
        action = payload.get("setup_action")
        if not isinstance(action, str) or action not in SETUP_COMPONENTS:
            raise ValueError("Оберіть встановлення CORE або приєднання Worker")
        component = SETUP_COMPONENTS[action]
        core_url = str(payload.get("core_url") or "").rstrip("/")
        credentials = None
        name = str(payload.get("installation_name", ""))
        username = str(payload.get("username", ""))
        password = str(payload.get("password", ""))
        confirmation = str(payload.get("password_confirmation", ""))
        domain = str(payload.get("web_domain") or "").strip() or None
        from ..deployment_plan import deployed_node_kind, deployment_services
        if not deployment_services():
            raise HTTPException(503, "Підписаний каталог компонентів недоступний")
        locked = deployed_node_kind(config_root())
        if locked not in {None, "unassigned", component}:
            raise ValueError("Склад застосованого плану не відповідає вибраній дії")
        if component == "worker":
            if is_configured():
                raise FileExistsError("First-run setup has already been completed")
            validate_setup_identity(name, username, password, confirmation, domain)
            if payload.get("ai_backend", "skip") != "skip":
                raise ValueError("Непідтримувана конфігурація нового вузла")
            parsed = urlsplit(core_url)
            if (not re.fullmatch(r"https://(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?", core_url)
                    or not parsed.hostname or parsed.port == 0):
                raise ValueError("Вкажіть базову HTTPS-адресу CORE")
            core_certificate = str(payload.get("core_certificate") or "")
            if not core_certificate or not payload.get("registration_token"):
                raise ValueError("Для приєднання вузла потрібні сертифікат CORE та одноразовий токен")
            if len(core_certificate) > 32768 or "BEGIN CERTIFICATE" not in core_certificate:
                raise ValueError("Core certificate must be PEM encoded")
            try:
                verify = ssl.create_default_context(cadata=core_certificate)
            except ssl.SSLError as error:
                raise ValueError("Некоректний сертифікат CORE") from error
            pinned = config_root() / "core-onboarding.crt"

            def pin() -> None:
                pinned.write_text(core_certificate, encoding="utf-8")
                os.chmod(pinned, 0o600)

            await asyncio.to_thread(pin)
            enrollment_id = await asyncio.to_thread(_ensure_enrollment_id, config_root() / "pki")
            node_id = re.sub(r"[^a-z0-9-]", "-", name.lower()).strip("-")
            prefix = node_id[:43].rstrip("-") or "node"
            node_id = f"{prefix}-{enrollment_id[-16:]}"
            csr = await asyncio.to_thread(create_node_csr, node_id)
            response = await _enroll_with_retry(
                core_url, {"registration_token": payload.get("registration_token"), "node_id": node_id,
                           "enrollment_id": enrollment_id, "capabilities": [], "hardware": setup_status()["hardware"],
                           "version": application_version(), "csr": csr}, verify)
            if response.status_code != 200:
                raise ValueError(f"CORE відхилив реєстрацію вузла (HTTP {response.status_code})")
            credentials = response.json()
            if (not isinstance(credentials, dict) or credentials.get("worker_id") != node_id
                    or not credentials.get("jwt")):
                raise ValueError("CORE повернув невідповідні облікові дані вузла")
            await asyncio.to_thread(_persist_worker_certificate, credentials)
        backend = str(payload.get("ai_backend", "skip"))
        if component == "core":
            from ..first_run import _read

            expected = (_read("setup-selection.json").get("signed_package_sha256") or {}).get(FIRST_RUN_CHARACTER_ENGINE)
            if expected:
                supplied = payload.get("signed_package_sha256")
                offer = _character_engine_offer()
                if (not isinstance(supplied, dict) or supplied.get(FIRST_RUN_CHARACTER_ENGINE) != expected
                        or not offer or offer["package_sha256"] != expected):
                    raise HTTPException(409, "Пакет рушія персонажа змінився. Оновіть сторінку майстра.")
                if backend == "skip":
                    raise HTTPException(422, "Для рушія персонажа налаштуйте текстову модель або зніміть вибір рушія.")
        backend_url = str(payload.get("backend_url") or "").rstrip("/") or None
        backend_model = str(payload.get("backend_model") or "").strip() or None
        backend_key = str(payload.get("backend_api_key") or "")
        await _validate_ai_backend(backend, backend_url, backend_model, backend_key)
        registration_token = None
        if component == "core":
            registration_token = create_registration_token(ttl_seconds=900)
        if backend_key:
            set_integration_secret("external_ai_api_key", backend_key)
        completed = complete_setup(name, username, password, confirmation, backend, backend_url,
                                   component, core_url or None, credentials, domain, backend_model)
        if component == "core":
            completed["core_url"] = os.getenv("PUBLIC_URL") or os.getenv("WEB_DOMAIN") or str(request.base_url).rstrip("/")
            completed["core_certificate"] = (Path(os.getenv("CORE_CERTIFICATE_PATH", "/data/config/pki/ca.crt"))
                                               .read_text(encoding="utf-8")
                                               if Path(os.getenv("CORE_CERTIFICATE_PATH", "/data/config/pki/ca.crt")).is_file()
                                               else None)
            completed["registration_token"] = registration_token
            from ..post_setup import acknowledge_backup_key, read_backup_key
            from ..telegram_store import save_telegram_settings
            bot_token = str(payload.get("telegram_bot_token") or "").strip()
            if bot_token:
                set_integration_secret("telegram_bot_token", bot_token)
            admins = str(payload.get("telegram_admin_chat_ids") or "").strip()
            allowed = str(payload.get("telegram_allowed_chat_ids") or "").strip()
            if admins or allowed:
                save_telegram_settings(allowed_chat_ids=allowed, admin_chat_ids=admins)
            if bot_token:
                # Polling starts with CORE, before the wizard stored the token: start it now.
                from ..telegram_pump import restart_polling
                restart_polling()
            # The wizard shows the key once and will not continue until it is saved.
            completed["backup_key"] = read_backup_key()
            if completed["backup_key"]:
                acknowledge_backup_key()
        return completed
    except FileExistsError as error:
        raise HTTPException(409, str(error)) from error
    except httpx.HTTPError as error:
        raise HTTPException(502, f"Core registration is unavailable: {error}") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/api/setup/selection")
async def first_run_selection(request: Request):
    """Stage local services using the existing host deployment executor.

    This does not create an administrator, mark setup complete or store keys.
    The wizard can keep its entered values while deployment starts services.
    """
    from ..first_run import _read, _write
    from ..deployment_plan import create_modular_plan, deployed_node_kind, deployment_request_fields, deployment_services
    if is_configured():
        raise HTTPException(409, "First-run setup has already been completed")
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(422, "Непідтримувана конфігурація перевірки")
    action = payload.get("setup_action")
    backend = payload.get("ai_backend", "skip")
    inventory = deployment_services()
    if not inventory:
        raise HTTPException(503, "Підписаний каталог компонентів недоступний")
    if not isinstance(action, str) or action not in SETUP_COMPONENTS or not isinstance(backend, str) or backend not in {"ollama", "openai", "external", "skip"}:
        raise HTTPException(422, "Непідтримувана конфігурація перевірки")
    component = SETUP_COMPONENTS[action]
    backend_url = payload.get("backend_url")
    if backend_url:
        if not isinstance(backend_url, str) or len(backend_url) > 2048:
            raise HTTPException(422, "Invalid backend URL")
        try:
            parsed = urlsplit(backend_url)
        except ValueError as error:
            raise HTTPException(422, "Invalid backend URL") from error
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise HTTPException(422, "Invalid backend URL")
    locked = deployed_node_kind(config_root())
    if locked not in {None, "unassigned", component}:
        raise HTTPException(422, "Склад застосованого плану не відповідає вибраній дії")
    previous = _read("deployment-plan.json")
    previous_selection = _read("setup-selection.json")
    extras = set(previous.get("selected_modules") or []) if component == "core" else set()
    signed_offer = None
    requested = payload.get("selected_modules")
    if isinstance(requested, list) and FIRST_RUN_CHARACTER_ENGINE in requested:
        signed_offer = _character_engine_offer() if inventory is not None and "text" in inventory["modules"] else None
        digests = payload.get("signed_package_sha256")
        if (not signed_offer or not isinstance(digests, dict) or
                digests.get(FIRST_RUN_CHARACTER_ENGINE) != signed_offer["package_sha256"]):
            raise HTTPException(409, "Пакет рушія персонажа змінився або недоступний. Оновіть сторінку майстра.")
    if "selected_modules" in payload:
        chosen = _selected_deployment_modules(payload["selected_modules"], offer=signed_offer)
        if component == "worker" and payload["selected_modules"]:
            raise HTTPException(422, "Модулі налаштовує адміністратор після приєднання Worker")
        extras = set(chosen)
    elif previous_selection.get("managed_text"):
        extras.discard("text")
    if "image" in extras and (_read("hardware.json").get("gpu") or {}).get("vendor") == "none":
        raise HTTPException(422, "Модуль «Зображення та відео» потребує GPU, а на цьому сервері його не виявлено")
    managed = component == "core" and backend == "ollama" and not payload.get("backend_url")
    managed_text_added = managed and "text" not in extras
    if managed:
        extras.add("text")
    model = payload.get("backend_model") or "llama3.2"
    if not isinstance(model, str) or not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._:/+-]{0,127}", model):
        raise HTTPException(422, "Invalid Ollama model name")
    if component == "worker":
        # Keep the onboarding UI alive until completion has persisted credentials.
        return {"accepted": True}
    version = os.getenv("VERTEP_VERSION", application_version())
    plan = create_modular_plan(inventory, component, version, sorted(extras))
    # Provenance is separate from the signed plan hash.
    selection = {"node_kind": component, "setup_action": action, "selected_modules": sorted(extras), "ai_backend": backend,
                 "backend_url": payload.get("backend_url"), "managed_text": managed_text_added}
    if "selected_modules" in payload:
        from ..module.lifecycle import BUNDLED, bundled_manifest
        selection["module_permissions"] = {
            item: bundled_manifest(item).get("permissions", []) for item in sorted(set(payload["selected_modules"]))
            if item in BUNDLED
        }
    if signed_offer:
        selection["module_permissions"][FIRST_RUN_CHARACTER_ENGINE] = signed_offer["manifest"].get("permissions", [])
        selection["signed_package_sha256"] = {FIRST_RUN_CHARACTER_ENGINE: signed_offer["package_sha256"]}
    _write("setup-selection.json", selection)
    if previous.get("sha256") != plan["sha256"] or previous_selection.get("ai_backend") != backend or not (config_root() / "runtime-inventory.json").exists():
        intent = {**deployment_request_fields(plan), "ai_backend": backend,
                  "backend_url": payload.get("backend_url"), "ollama_model": model,
                  "core_url": payload.get("core_url")}
        pending = _read("deployment-request.json")
        if not pending or any(pending.get(key) != value for key, value in intent.items()):
            _write("deployment-request.json", {**intent, "request_id": secrets.token_hex(16)})
    return {"accepted": True}


async def _validate_ai_backend(backend: str, url: str | None, model: str | None,
                               api_key: str) -> None:
    if backend == "skip":
        return
    if backend not in {"ollama", "openai", "external"}:
        raise ValueError("Unsupported AI backend")
    if not model:
        raise ValueError("AI model is required")
    if backend == "ollama" and url is None:
        if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._:/+-]{0,127}", model):
            raise ValueError("Invalid Ollama model name")
        # The appliance-managed Ollama container is started only after the
        # wizard has committed the selected modules. Deployment validates
        # the container and pulls the model once that service is available.
        return
    if backend == "external" and not url:
        raise ValueError("External AI backend requires a URL")
    base_url = url or (os.getenv("OLLAMA_URL", "http://ollama:11434") if backend == "ollama"
                       else "https://api.openai.com/v1")
    if backend != "ollama" and not api_key:
        raise ValueError("AI backend API key is required")
    if backend != "ollama" and not base_url.startswith("https://"):
        raise ValueError("External AI backend must use HTTPS")
    endpoint = f"{base_url}/api/tags" if backend == "ollama" else f"{base_url}/models"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(endpoint, headers=headers)
            response.raise_for_status()
            body = response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise ValueError(f"AI backend validation failed: {error}") from error
    rows = body.get("models", body.get("data", [])) if isinstance(body, dict) else []
    names = {str(item.get("name") or item.get("model") or item.get("id")) for item in rows
             if isinstance(item, dict)}
    available = model in names or any(name.split(":", 1)[0] == model for name in names)
    if not available and backend == "ollama":
        try:
            async with httpx.AsyncClient(timeout=3600) as client:
                response = await client.post(f"{base_url}/api/pull",
                                             json={"name": model, "stream": False})
                response.raise_for_status()
            return
        except httpx.HTTPError as error:
            raise ValueError(f"AI model '{model}' could not be installed: {error}") from error
    if not available:
        raise ValueError(f"AI model '{model}' is not available from the selected backend")
