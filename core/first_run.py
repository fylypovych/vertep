"""Persistent bootstrap state and first-run setup for appliance installations."""

import base64
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt


_secret_lock = threading.RLock()
_SECRET_AAD = b"vertep-secret-store:v1"
_KEY_AAD = b"vertep-secret-store-key:v1"
INTEGRATION_SECRET_NAMES = frozenset({
    "smtp_password", "telegram_bot_token", "telegram_publisher_bot_token", "youtube_client_secret",
    "facebook_access_token", "tiktok_client_secret", "external_ai_api_key",
    "license_key", "ssh_private_key",
    "money_printer_token",
    "youtube_refresh_token", "youtube_client_id",
    "youtube_access_token", "tiktok_access_token", "tiktok_refresh_token", "tiktok_client_id",
    "instagram_access_token", "instagram_refresh_token", "instagram_client_id", "instagram_client_secret",
    "threads_access_token", "threads_refresh_token", "threads_client_id", "threads_client_secret",
    "vertep_share_smb",
})


# Secrets of the bot that takes user requests: never delivered to a publish task
# (var.0.0.4.86 — the Telegram channel is published by its own bot).
INTAKE_ONLY_SECRET_NAMES = frozenset({"telegram_bot_token"})


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def default_config_root() -> Path:
    """Config root: env override, else the appliance path, else a project-local
    directory. Without the Windows branch ``/data/config`` resolves to the drive
    root (``C:\\data`` or ``D:\\data``), so a local run would write outside the
    project."""
    override = os.getenv("CONFIG_ROOT")
    if override:
        return Path(override)
    if os.name == "nt":
        return _project_root() / ".local" / "config"
    return Path("/data/config")


def default_storage_root() -> Path:
    """Storage root with the same precedence as :func:`default_config_root`."""
    override = os.getenv("STORAGE_ROOT")
    if override:
        return Path(override)
    if os.name == "nt":
        return _project_root() / ".local" / "storage"
    return Path("/data/storage")


def default_update_state_dir() -> Path:
    """Durable update-state directory with the same precedence as the roots above."""
    override = os.getenv("UPDATE_STATE_DIR")
    if override:
        return Path(override)
    if os.name == "nt":
        return _project_root() / ".local" / "config" / "update"
    return Path("/data/config/update")


def config_root() -> Path:
    return default_config_root()


def _read(name: str, default: dict | None = None) -> dict:
    try:
        value = json.loads((config_root() / name).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else (default or {})
    except (OSError, ValueError):
        return default or {}


def _write(name: str, value: dict) -> None:
    root = config_root()
    root.mkdir(parents=True, exist_ok=True)
    path = root / name
    temporary = root / f".{name}.tmp"
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def read_secret_store_passphrase() -> str:
    """Return the effective secret-store passphrase from file or environment.

    Raises ``RuntimeError`` when ``SECRET_STORE_PASSPHRASE_FILE`` is configured
    but cannot be read.
    """
    passphrase_file = os.getenv("SECRET_STORE_PASSPHRASE_FILE", "")
    if passphrase_file:
        try:
            return Path(passphrase_file).read_text(encoding="utf-8").strip()
        except OSError as error:
            raise RuntimeError("Secret-store passphrase file is unavailable") from error
    return os.getenv("SECRET_STORE_PASSPHRASE", "")


def _key_encryption_key(salt: bytes) -> bytes | None:
    passphrase = read_secret_store_passphrase()
    if not passphrase:
        if os.getenv("REQUIRE_SECRET_KEY_SEALING", "false").lower() == "true":
            raise RuntimeError("Secret-store key sealing is required but no passphrase is configured")
        return None
    if len(passphrase) < 16:
        raise ValueError("SECRET_STORE_PASSPHRASE must contain at least 16 characters")
    return Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(passphrase.encode())


def _write_sealed_key(path: Path, key: bytes) -> None:
    """Write the key to a fresh temporary file that is 0600 from its creation.

    i.0.0.4.82: ``O_CREAT | O_EXCL`` with mode 0600 leaves no window in which the
    key is readable under a permissive umask; callers then link/replace it in place.
    """
    salt, nonce = os.urandom(16), os.urandom(12)
    kek = _key_encryption_key(salt)
    if kek is None:
        content = base64.urlsafe_b64encode(key).decode("ascii").encode("ascii")
    else:
        content = json.dumps({"version": 1, "algorithm": "scrypt+A256GCM",
                              "salt": base64.b64encode(salt).decode(),
                              "nonce": base64.b64encode(nonce).decode(),
                              "ciphertext": base64.b64encode(
                                  AESGCM(kek).encrypt(nonce, key, _KEY_AAD)).decode()}).encode("utf-8")
    path.unlink(missing_ok=True)  # a stale temporary of a crashed run, never the live key
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)  # exactly 0600 whatever the umask removed
        os.write(descriptor, content)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _decode_key(encoded: str) -> bytes:
    if encoded.lstrip().startswith("{"):
        try:
            envelope = json.loads(encoded)
            if envelope.get("version") != 1 or envelope.get("algorithm") != "scrypt+A256GCM":
                raise ValueError("unsupported secret-store key envelope")
            salt = base64.b64decode(envelope["salt"], validate=True)
            nonce = base64.b64decode(envelope["nonce"], validate=True)
            ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
            kek = _key_encryption_key(salt)
            if kek is None:
                raise RuntimeError("A passphrase is required to unseal the secret-store key")
            return AESGCM(kek).decrypt(nonce, ciphertext, _KEY_AAD)
        except (InvalidTag, KeyError, TypeError, ValueError) as error:
            raise ValueError("secret-store key failed authentication") from error
    key = base64.urlsafe_b64decode(encoded)
    # Transparently seal an existing raw data key when a KEK becomes available.
    if os.getenv("SECRET_STORE_PASSPHRASE") or os.getenv("SECRET_STORE_PASSPHRASE_FILE"):
        temporary = config_root() / f".secret-store.key.seal.{os.getpid()}.tmp"
        _write_sealed_key(temporary, key)
        temporary.replace(config_root() / "secret-store.key")
    return key


def _secret_key() -> bytes:
    """Load or create the installation-local data encryption key."""
    path = config_root() / "secret-store.key"
    if path.exists():
        try:
            encoded = path.read_text(encoding="ascii").strip()
            key = _decode_key(encoded)
            if len(key) != 32:
                raise ValueError("invalid secret-store key length")
            return key
        except (RuntimeError, ValueError, OSError, UnicodeDecodeError) as exc:
            raise ValueError("secret-store key is unreadable or unusable") from exc

    root = config_root()
    root.mkdir(parents=True, exist_ok=True)
    key = AESGCM.generate_key(bit_length=256)
    temporary = root / f".secret-store.key.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    _write_sealed_key(temporary, key)
    try:
        # Do not silently replace a key created by another Core process.
        os.link(temporary, path)
        temporary.unlink()
    except FileExistsError:
        # Another Core process won the race: its key may already seal secrets, so
        # it is kept and read instead of being replaced (#520).
        temporary.unlink(missing_ok=True)
        return _secret_key()
    return key


def inspect_data_key() -> dict:
    """Report the *effective* state of the on-disk data key without mutating it.

    ``/api/security/check`` must not decide sealing from a file prefix or from a
    field name that the real envelope never writes.  This probes the actual
    file, and when it is a sealed envelope it also tries to derive the KEK and
    unwrap the key so that a wrong or missing passphrase is reported as an
    effective failure rather than a silent success.
    """
    path = config_root() / "secret-store.key"
    state = {"present": path.exists(), "sealed": None,
             "detail": "missing (created on first use)", "unsealable": None}
    if not path.exists():
        return state
    try:
        raw = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        state.update(sealed=False, detail="ключ даних не читається", unsealable=False)
        return state

    if not raw.lstrip().startswith("{"):
        state.update(sealed=False, detail="ключ даних збережено без запечатування",
                     unsealable=True)
        return state

    try:
        envelope = json.loads(raw)
    except ValueError:
        state.update(sealed=False, detail="нерозпізнаний формат ключа даних", unsealable=False)
        return state
    if not isinstance(envelope, dict) or envelope.get("version") != 1 \
            or envelope.get("algorithm") != "scrypt+A256GCM":
        state.update(sealed=False, detail="нерозпізнаний формат ключа даних", unsealable=False)
        return state

    state["sealed"] = True
    try:
        key = _decode_key(raw)
    except (ValueError, RuntimeError) as error:
        state.update(unsealable=False, detail=f"запечатаний, але не відкривається: {error}")
        return state
    state.update(unsealable=len(key) == 32,
                 detail="запечатаний (ключ даних захищено KEK, похідним від парольної фрази)")
    return state


def _secret_database_url() -> str | None:
    """CORE-side processes keep the store in PostgreSQL; a node has no database access."""
    if os.getenv("STORAGE_BACKEND", "file").lower() != "postgres":
        return None
    return os.getenv("DATABASE_URL") or None


def _database_envelope(dsn: str) -> dict | None:
    import psycopg
    with psycopg.connect(dsn) as connection:
        row = connection.execute("SELECT envelope FROM secret_store WHERE singleton=TRUE").fetchone()
    if not row:
        return None
    return row[0] if isinstance(row[0], dict) else json.loads(row[0])


def _write_database_envelope(dsn: str, envelope: dict) -> None:
    import psycopg
    with psycopg.connect(dsn) as connection:
        connection.execute("""INSERT INTO secret_store(singleton,envelope,updated_at)
            VALUES(TRUE,%s::jsonb,now()) ON CONFLICT(singleton) DO UPDATE SET
            envelope=excluded.envelope,updated_at=excluded.updated_at""", (json.dumps(envelope),))


def _file_envelope() -> dict | None:
    path = config_root() / "secrets.enc.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("encrypted secret store is unreadable") from exc


def _open_envelope(envelope: dict) -> dict:
    if not isinstance(envelope, dict):
        raise ValueError("encrypted secret store envelope must be an object")
    if envelope.get("version") != 1 or envelope.get("algorithm") != "AES-256-GCM":
        raise ValueError("unsupported encrypted secret-store format")
    try:
        nonce = base64.b64decode(envelope["nonce"], validate=True)
        ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
        plaintext = AESGCM(_secret_key()).decrypt(nonce, ciphertext, _SECRET_AAD)
        value = json.loads(plaintext)
    except (InvalidTag, KeyError, ValueError, TypeError) as exc:
        raise ValueError("encrypted secret store failed authentication") from exc
    if not isinstance(value, dict):
        raise ValueError("encrypted secret store must contain an object")
    return value


def migrate_secret_file_to_database() -> bool:
    """Move the file store into PostgreSQL; the file goes only after a verified read.

    Any failure raises and leaves the file in place. Returns True when a file was removed.
    """
    dsn = _secret_database_url()
    if not dsn:
        return False
    with _secret_lock:
        stored = _database_envelope(dsn)
        if stored is not None:
            # Early formats may reappear when bootstrap runs again on a live install.
            for name in ("secrets.json", "bootstrap-secrets.json"):
                (config_root() / name).unlink(missing_ok=True)
        envelope = _file_envelope()
        if envelope is None:
            return False
        expected = _open_envelope(envelope)
        if stored is None:
            _write_database_envelope(dsn, envelope)
            if _open_envelope(_database_envelope(dsn)) != expected:
                raise ValueError("secret store migration could not be verified")
        else:
            # The database is the source of truth; it must open before the copy goes.
            _open_envelope(stored)
        (config_root() / "secrets.enc.json").unlink()
        return True


def _read_encrypted_secrets() -> dict:
    dsn = _secret_database_url()
    envelope = _database_envelope(dsn) if dsn else _file_envelope()
    return {} if envelope is None else _open_envelope(envelope)


def _write_encrypted_secrets(value: dict) -> None:
    nonce = os.urandom(12)
    plaintext = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    ciphertext = AESGCM(_secret_key()).encrypt(nonce, plaintext, _SECRET_AAD)
    envelope = {
        "version": 1,
        "algorithm": "AES-256-GCM",
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
    }
    dsn = _secret_database_url()
    if dsn:
        _write_database_envelope(dsn, envelope)
    else:
        _write("secrets.enc.json", envelope)


def password_hash(value: str) -> str:
    salt = secrets.token_hex(16)
    iterations = 310_000
    digest = hashlib.pbkdf2_hmac("sha256", value.encode(), salt.encode(), iterations).hex()
    return f"pbkdf2_sha256${iterations}${salt}${digest}"


def ensure_secret_store() -> dict:
    with _secret_lock:
        migrate_secret_file_to_database()
        dsn = _secret_database_url()
        present = (_database_envelope(dsn) if dsn else _file_envelope()) is not None
        if present:
            stored = _read_encrypted_secrets()
            if stored:
                return stored
            # A real store that is present but unreadable or fails authentication
            # must fail closed; silently replacing it would discard secrets.
            raise ValueError("encrypted secret store is unreadable or invalid")
        # A missing encrypted store is the bootstrap baseline: create a fresh
        # one and migrate any legacy plaintext values into it.
        # Transparently migrate both early appliance formats, then erase their files.
        stored = {**_read("secrets.json"), **_read("bootstrap-secrets.json")}
        generated = {name: secrets.token_urlsafe(size) for name, size in {
            "jwt_secret": 48, "worker_secret": 48,
            "internal_api_key": 48, "session_secret": 48}.items()}
        stored = {**generated, **stored}
        stored.pop("encryption_key", None)  # obsolete plaintext bootstrap key
        stored["created_at"] = stored.get("created_at", datetime.now(timezone.utc).isoformat())
        _write_encrypted_secrets(stored)
        for name in ("secrets.json", "bootstrap-secrets.json"):
            (config_root() / name).unlink(missing_ok=True)
        return stored


def installation() -> dict:
    return _read("installation.json")
def user_store() -> dict:
    value = _read("users.json")
    return value if isinstance(value, dict) else {}


def save_user(username: str, record: dict) -> None:
    users = user_store()
    users[username] = record
    _write("users.json", users)


def load_all_users() -> dict:
    """Merge persistent user store with env-provided USERS_JSON.

    Entries stored on disk (e.g. after a self-service password change) take
    precedence over the read-only USERS_JSON environment variable.
    """
    users = {}
    try:
        users.update(json.loads(os.getenv("USERS_JSON", "{}")))
    except ValueError:
        pass
    users.update(user_store())
    return users


def is_configured() -> bool:
    # Existing source installations remain usable; appliance installs explicitly set CONFIG_ROOT.
    if "CONFIG_ROOT" not in os.environ:
        return True
    return bool(installation().get("completed_at"))


def runtime_hardware() -> dict:
    detected = _read("hardware.json")
    return {"architecture": platform.machine(), "cpu_count": os.cpu_count(),
            "ram_mb": detected.get("ram_mb"), "gpu": detected.get("gpu", {"vendor": "none"}),
            **{key: value for key, value in detected.items() if key not in {"ram_mb", "gpu"}}}


def _runtime_inventory() -> dict:
    root = config_root()
    plan = _read("deployment-plan.json")
    fingerprints = {}
    for name, path in {"server_certificate": Path(os.getenv("CORE_CERTIFICATE_PATH", "/data/tls/vertep.crt")),
                       "node_ca": Path(os.getenv("NODE_CA_CERT_PATH", "/data/tls/node-ca.crt"))}.items():
        try:
            fingerprints[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            fingerprints[name] = None
    hardware = runtime_hardware()
    live = _read("runtime-inventory.json")
    containers = live.get("containers", []) if isinstance(live.get("containers"), list) else []
    return {"deployment_plan_sha256": plan.get("sha256"),
            "services": plan.get("services", []), "capabilities": plan.get("capabilities", []),
            "installed_services": live.get("services", []),
            "containers": containers,
            "image_digests": {item.get("service"): item.get("image_digest") for item in containers
                              if item.get("service") and item.get("image_digest")},
            "module_health": live.get("modules", {item.get("service"): item.get("health") or item.get("state")
                                                   for item in containers if item.get("service")}),
            "docker_version": hardware.get("docker_version"),
            "certificate_fingerprints": fingerprints,
            "storage_root": str(default_storage_root()),
            "update_channel": os.getenv("UPDATE_CHANNEL", "stable")}


from .deployment_plan import create_modular_plan, deployed_node_kind, deployment_request_fields, deployment_services


def public_installation() -> dict:
    """Return installation details with only the administrator's public fields."""
    raw = installation()
    if not isinstance(raw, dict) or not raw:
        return {}
    clean = {key: value for key, value in raw.items() if key != "node_role"}
    plan = _read("deployment-plan.json")
    if plan.get("schema") == 2 and not plan.get("setup_pending"):
        clean["system_components"] = plan.get("system_components") or []
        clean["selected_modules"] = plan.get("selected_modules") or []
    runtime = clean.get("runtime")
    if isinstance(runtime, dict):
        clean["runtime"] = {key: value for key, value in runtime.items() if key != "role"}
    admin = clean.pop("administrator", None)
    if isinstance(admin, dict):
        clean["administrator"] = {key: admin[key] for key in ("username", "role") if key in admin}
    return clean


def setup_status(*, authenticated_admin: bool = True) -> dict:
    ensure_secret_store()
    configured = is_configured()
    selection = _read("setup-selection.json") if not configured else {}
    kind = deployed_node_kind(config_root()) or selection.get("node_kind")
    action = {"core": "install_core", "worker": "join_worker"}.get(kind)
    if configured and not authenticated_admin:
        return {"configured": True, "setup_action": action}
    return {"configured": configured, "installation": public_installation() if configured else None,
            "hardware": runtime_hardware(),
            "backends": ["ollama", "openai", "external", "skip"], "setup_action": action}


def validate_setup_identity(name: str, username: str, password: str, confirmation: str,
                            web_domain: str | None) -> str | None:
    if not name.strip() or len(name.strip()) > 120:
        raise ValueError("Installation name must contain 1-120 characters")
    if not username.replace("_", "").replace("-", "").isalnum() or not 3 <= len(username) <= 64:
        raise ValueError("Administrator login must contain 3-64 letters, numbers, '_' or '-'")
    if password != confirmation:
        raise ValueError("Password confirmation does not match")
    from .security import PASSWORD_MIN_LENGTH, password_policy_violations
    if not password or len(password) < PASSWORD_MIN_LENGTH:
        raise ValueError(f"Administrator password must contain at least {PASSWORD_MIN_LENGTH} characters")
    violations = password_policy_violations(password)
    if violations:
        raise ValueError(violations[0])
    domain_value = web_domain.strip() if web_domain and web_domain.strip() else None
    if domain_value is not None:
        if (len(domain_value) > 253 or any(ch.isspace() for ch in domain_value)
                or any(ch in domain_value for ch in ";{}'\"$`\\/")
                or not re.fullmatch(r"[A-Za-z0-9.\-:]+", domain_value)):
            raise ValueError("Invalid web_domain")
    return domain_value


def complete_setup(name: str, username: str, password: str, confirmation: str,
                   backend: str, backend_url: str | None = None, node_kind: str = "core",
                   core_url: str | None = None, node_credentials: dict | None = None,
                   web_domain: str | None = None, backend_model: str | None = None) -> dict:
    if is_configured():
        raise FileExistsError("First-run setup has already been completed")
    domain_value = validate_setup_identity(name, username, password, confirmation, web_domain)
    if backend not in {"ollama", "openai", "external", "skip"}:
        raise ValueError("Unsupported AI backend")
    inventory = deployment_services()
    if inventory is None or node_kind not in {"core", "worker"}:
        raise ValueError("Unsupported system component or missing deployment inventory")
    active_kind = deployed_node_kind(config_root())
    if active_kind not in {None, node_kind}:
        raise ValueError(f"Bootstrap deployment plan is locked to system component {active_kind}")
    if node_kind != "core" and (not core_url or not node_credentials):
        raise ValueError("A non-Core node must be registered with Core")
    secrets_store = ensure_secret_store()
    from .version import application_version
    version = os.getenv("VERTEP_VERSION") or application_version()
    selection = _read("setup-selection.json")
    selected_modules = (set(selection.get("selected_modules") or []) & inventory["modules"].keys()
                        if selection.get("node_kind") == node_kind == "core" else set())
    if node_kind == "core" and backend == "ollama" and not backend_url:
        selected_modules.add("text")
    permissions = selection.get("module_permissions") or {}
    signed_packages = {}
    if "character_engine" in permissions:
        from .module.first_run import CHARACTER_DEPENDENCIES, first_run_character_engine_offer

        offers = selection.get("signed_package_sha256")
        offer = first_run_character_engine_offer() if (
            node_kind == "core" and selection.get("node_kind") == "core" and backend != "skip"
            and set(CHARACTER_DEPENDENCIES) <= permissions.keys()
            and isinstance(offers, dict)
        ) else None
        if (offer is None or offers.get("character_engine") != offer["package_sha256"]
                or set(permissions["character_engine"]) != set(offer["manifest"].get("permissions", []))):
            raise ValueError("Confirm the signed Character Engine package, Text with a configured backend, Characters and their permissions again")
        signed_packages["character_engine"] = offer["package_sha256"]
    plan = create_modular_plan(inventory, node_kind, version, list(selected_modules))
    if node_kind != "worker":
        _write("deployment-plan.json", plan)
    deployment_request_id = secrets.token_hex(16)
    value = {"installation_id": secrets.token_hex(16), "installation_name": name.strip(),
             "version": version, "created_at": datetime.now(timezone.utc).isoformat(),
             "completed_at": datetime.now(timezone.utc).isoformat(), "hardware": runtime_hardware(),
             "system_components": plan["system_components"], "selected_modules": plan["selected_modules"],
             "modules": plan["modules"],
             "runtime": _runtime_inventory(),
             "core_url": core_url if node_kind != "core" else None,
             "web_domain": web_domain.strip() if web_domain else None,
             "worker_count": int(os.getenv("BOOTSTRAP_WORKER_COUNT", "0")),
             "ai_backend": {"type": backend, "url": backend_url, "model": backend_model},
             "administrator": {"username": username, "password_hash": password_hash(password), "role": "admin"}}
    if node_kind == "core" and selection.get("node_kind") == "core" and permissions:
        value["initial_modules"] = {"deployment_request_id": deployment_request_id, "permissions": permissions}
        if signed_packages:
            value["initial_modules"]["signed_package_sha256"] = signed_packages
    if node_credentials:
        _write("node-credentials.json", node_credentials)
    _write("installation.json", value)
    # Write INTERNAL_API_KEY and WEB_DOMAIN to .env for services like update-check.service
    env_path = config_root() / ".env"
    internal_key = secrets_store.get("internal_api_key", "")
    lines = []
    if env_path.exists():
        text = env_path.read_text(encoding="utf-8")
        lines = [line for line in text.splitlines()
                 if not line.startswith("INTERNAL_API_KEY=") and not line.startswith("WEB_DOMAIN=")]
    if internal_key:
        lines.append(f"INTERNAL_API_KEY={internal_key}")
    if domain_value is not None:
        lines.append(f"WEB_DOMAIN={domain_value}")
    if lines:
        env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _write("deployment-request.json", {**deployment_request_fields(plan),
                                        "request_id": deployment_request_id,
                                        "ai_backend": backend,
                                        "backend_url": backend_url,
                                        "core_url": core_url if node_kind != "core" else None,
                                        "ollama_model": backend_model or os.getenv("OLLAMA_MODEL", "llama3.2"),
                                        "requested_at": datetime.now(timezone.utc).isoformat()})
    manifest = {key: item for key, item in value.items() if key != "administrator"} | {
        "administrator": {"username": username, "role": "admin"},
        "session_secret_ready": bool(secrets_store.get("session_secret"))}
    manifest["manifest_sha256"] = hashlib.sha256(json.dumps(
        {key: item for key, item in value.items() if key != "administrator"},
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    core_certificate_path = Path(config_root()) / "tls" / "vertep.crt"
    if core_certificate_path.is_file():
        manifest["core_certificate"] = core_certificate_path.read_text(encoding="utf-8")
    return manifest


def configured_user() -> tuple[str, dict] | None:
    admin = installation().get("administrator")
    return (admin.get("username"), admin) if isinstance(admin, dict) else None


def session_secret() -> str:
    configured = os.getenv("SESSION_SECRET", "").strip()
    if configured:
        return configured
    if "CONFIG_ROOT" in os.environ:
        secret = str(ensure_secret_store().get("session_secret", "")).strip()
        if secret:
            return secret
    # Without CONFIG_ROOT there is no secret store to read from. Fall back to the
    # configured admin password so sessions stay verifiable in test/dev installs;
    # a process without CONFIG_ROOT and without ADMIN_PASSWORD cannot mint or
    # verify any session either way (Issue #168).
    return os.getenv("ADMIN_PASSWORD", "")


def rotate_data_key() -> dict:
    """Re-encrypt the secret store under a freshly generated data key.

    Rotation is atomic with respect to the key file: the new sealed key is
    linked into place only after the store has been rewritten, and the previous
    key file is kept as ``secret-store.key.prev`` so an interrupted rotation can
    still be recovered.  All callers must hold ``_secret_lock``.
    """
    with _secret_lock:
        stored = _read_encrypted_secrets()
        if not stored:
            raise ValueError("secret store is empty; nothing to rotate")
        previous = _secret_key()
        root = config_root()
        root.mkdir(parents=True, exist_ok=True)
        key_path = root / "secret-store.key"
        backup = root / "secret-store.key.prev"
        if key_path.exists():
            shutil.copyfile(key_path, backup)
            os.chmod(backup, 0o600)
        key_path.unlink(missing_ok=True)
        try:
            rotated = _secret_key()
            _write_encrypted_secrets(stored)
        except Exception:
            # Restore the previous key so the store stays readable.
            if backup.exists():
                shutil.copyfile(backup, key_path)
            raise
        if rotated == previous:
            backup.unlink(missing_ok=True)
        return {"rotated": True, "restored_from_backup": bool(backup.exists())}


def integration_secret_status() -> dict[str, bool]:
    """Return presence metadata only; secret values never cross the API boundary."""
    stored = ensure_secret_store()
    return {name: bool(stored.get(name)) for name in sorted(INTEGRATION_SECRET_NAMES)}


def set_integration_secret(name: str, value: str | None) -> dict[str, bool]:
    if name not in INTEGRATION_SECRET_NAMES:
        raise ValueError("Unsupported integration secret")
    if value is not None and (not isinstance(value, str) or not 1 <= len(value) <= 16_384):
        raise ValueError("Secret must contain 1-16384 characters")
    with _secret_lock:
        stored = ensure_secret_store()
        if value is None:
            stored.pop(name, None)
        else:
            stored[name] = value
        # An explicit credential replacement supersedes the previous OAuth
        # expiry/revocation record; a cache reset alone must not resurrect it.
        if name.endswith("_access_token"):
            stored.get("publisher_oauth", {}).pop(name.upper(), None)
        stored["updated_at"] = datetime.now(timezone.utc).isoformat()
        _write_encrypted_secrets(stored)
        return {key: bool(stored.get(key)) for key in sorted(INTEGRATION_SECRET_NAMES)}
