"""One-time enrollment and durable credentials for self-registering nodes."""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509.oid import ExtendedKeyUsageOID

from .first_run import config_root, ensure_secret_store


_lock = threading.RLock()
NODE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{2,63}$")


def _postgres_enabled() -> bool:
    return os.getenv("NODE_REGISTRY_BACKEND", "file").lower() == "postgres"


def _connect():
    import psycopg
    return psycopg.connect(os.environ["DATABASE_URL"])


def _public_node(row: dict) -> dict:
    return {key: value for key, value in row.items() if key != "secret_hash"}


def _path() -> Path:
    return config_root() / "node-registry.json"


def _load() -> dict:
    try:
        value = json.loads(_path().read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {"tokens": {}, "nodes": {}, "revoked_serials": []}
    except (OSError, ValueError):
        return {"tokens": {}, "nodes": {}, "revoked_serials": []}


def _save(value: dict) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def _token_hash(token: str) -> str:
    key = ensure_secret_store()["internal_api_key"].encode()
    return hmac.new(key, token.encode(), hashlib.sha256).hexdigest()


def _enrollment_hash(enrollment_id: str) -> str:
    key = ensure_secret_store()["internal_api_key"].encode()
    return hmac.new(key, f"enrollment:{enrollment_id}".encode(), hashlib.sha256).hexdigest()


def _enrollment_id(value: object) -> str | None:
    """Normalise a client-supplied enrollment id, or ``None`` when absent/invalid."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    return text if re.fullmatch(r"[a-z0-9][a-z0-9-]{7,63}", text) else None


OPTIONAL_ROLE_CAPABILITIES = {
    "voice": {"speech_recognition"},
    "gpu": {"lora_training", "avatar_lipsync"},
}
OPTIONAL_MODULE_CAPABILITIES = {"image": {"lora_training", "avatar_lipsync"}, "audio": {"speech_recognition"}}
OPTIONAL_MEDIA_CAPABILITIES = set().union(*OPTIONAL_ROLE_CAPABILITIES.values())
UNASSIGNED_NODE_ROLE = "worker"


def registration_capabilities(role: str) -> set[str]:
    """Capabilities a node of this role may hold.

    The CORE host's own Worker runs the roles of its deployment plan next to CORE
    (heartbeat applies the same rule), so its registration allows those too.
    """
    if role == UNASSIGNED_NODE_ROLE:
        return set()
    allowed = set(node_roles().get(role, {}).get("capabilities", []))
    allowed.update(OPTIONAL_ROLE_CAPABILITIES.get(role, ()) or OPTIONAL_MODULE_CAPABILITIES.get(role, ()))
    if role == "core":
        from .first_run import config_root
        try:
            plan = json.loads((config_root() / "deployment-plan.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            plan = {}
        if plan.get("schema") == 2:
            modules = plan.get("selected_modules") or []
            return set(plan.get("capabilities") or []).union(
                *(OPTIONAL_MODULE_CAPABILITIES.get(module, ()) for module in modules))
        from .deployment_plan import plan_scope
        for additional in plan_scope(plan)[1]:
            allowed.update(node_roles().get(additional, {}).get("capabilities", []))
            allowed.update(OPTIONAL_ROLE_CAPABILITIES.get(additional, ()) or OPTIONAL_MODULE_CAPABILITIES.get(additional, ()))
        from .deployment_plan import ENGINE_RUNTIMES
        for runtime in plan.get("engine_runtimes", []):
            allowed.update(ENGINE_RUNTIMES.get(runtime, {}).get("capabilities", ()))
    return allowed


def create_registration_token(role: str, ttl_seconds: int = 900, push_token: bool = False,
                              *, local_core: bool = False) -> dict:
    # "core" is never offered through the API: only CORE itself issues it, for the
    # Worker on its own host (core.local_node).
    if (role != UNASSIGNED_NODE_ROLE and role not in node_roles()) or (role == "core" and not local_core):
        raise ValueError("Unsupported registration role")
    if not 60 <= ttl_seconds <= 3600:
        raise ValueError("Registration token lifetime must be between 60 and 3600 seconds")
    raw = "VT-" + "-".join(secrets.token_hex(2).upper() for _ in range(3))
    expires_at = time.time() + ttl_seconds
    if _postgres_enabled():
        with _connect() as connection:
            connection.execute("DELETE FROM node_registration_tokens WHERE expires_at <= now()")
            connection.execute("""INSERT INTO node_registration_tokens(token_hash,role,expires_at,push_token)
                                   VALUES(%s,%s,to_timestamp(%s),%s)""",
                               (_token_hash(raw), role, expires_at, push_token))
    else:
        with _lock:
            registry = _load()
            registry["tokens"][_token_hash(raw)] = {"role": role, "expires_at": expires_at,
                                                      "created_at": datetime.now(timezone.utc).isoformat(),
                                                      "push_token": push_token}
            _save(registry)
    return {"token": raw, "role": role, "expires_at": datetime.fromtimestamp(expires_at, timezone.utc).isoformat(),
            "push_token": push_token}


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def issue_node_token(node_id: str, role: str, generation: int = 1) -> str:
    now = int(time.time())
    header = _b64(b'{"alg":"HS256","typ":"JWT"}')
    payload = _b64(json.dumps({"sub": node_id, "role": role, "iat": now, "nbf": now - 5,
                               "exp": now + int(os.getenv("NODE_TOKEN_TTL_SECONDS", "86400")),
                               "iss": "vertep-core", "aud": "vertep-node-api",
                               "jti": secrets.token_hex(16), "generation": generation,
                               "type": "vertep-node"}, separators=(",", ":")).encode())
    signature = hmac.new(ensure_secret_store()["worker_secret"].encode(),
                         f"{header}.{payload}".encode(), hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64(signature)}"


def verify_node_token(token: str, node_id: str) -> bool:
    try:
        header, payload, supplied = token.split(".")
        expected = _b64(hmac.new(ensure_secret_store()["worker_secret"].encode(),
                                f"{header}.{payload}".encode(), hashlib.sha256).digest())
        decoded = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        record = _node_record(node_id)
        now = int(time.time())
        return (secrets.compare_digest(expected, supplied) and decoded.get("sub") == node_id
                and decoded.get("type") == "vertep-node" and decoded.get("iss") == "vertep-core"
                and decoded.get("aud") == "vertep-node-api" and int(decoded.get("nbf", now + 1)) <= now
                and int(decoded.get("exp", 0)) > now and record.get("status") != "REVOKED"
                and decoded.get("generation") == record.get("credential_generation"))
    except (ValueError, TypeError, json.JSONDecodeError):
        record = _node_record(node_id)
        secret_hash = record.get("secret_hash", "")
        return (record.get("status") != "REVOKED" and bool(secret_hash)
                and secrets.compare_digest(secret_hash, _token_hash(token)))


def verify_node_certificate(node_id: str, supplied_serial: str) -> bool:
    """Bind an authenticated TLS client to the currently issued registry certificate."""
    if not supplied_serial:
        return False
    record = _node_record(node_id)
    expected = str(record.get("certificate_serial", "")).upper().lstrip("0") or "0"
    actual = str(supplied_serial).strip().upper().removeprefix("0X").lstrip("0") or "0"
    return (record.get("status") != "REVOKED" and bool(record.get("certificate_serial"))
            and not _certificate_expired(record.get("certificate_expires_at"))
            and secrets.compare_digest(expected, actual))


def _certificate_expired(value) -> bool:
    """True when a stored certificate expiry is in the past or unparseable.

    Fail-closed: an unparseable expiry is treated as expired so a corrupted
    registry row can never keep a stale certificate trusted.
    """
    if not value:
        return True
    text = str(value).strip()
    for pattern in ("%b %d %H:%M:%S %Y %Z", "%b %d %H:%M:%S %Y"):
        try:
            expires = datetime.strptime(text, pattern).replace(tzinfo=timezone.utc)
            return expires <= datetime.now(timezone.utc)
        except ValueError:
            continue
    try:
        expires = datetime.fromisoformat(text)
    except ValueError:
        return True
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires <= datetime.now(timezone.utc)


def enroll_node(token: str, requested_id: str, capabilities: list[str], hardware: dict,
                version: str, csr: str, enrollment_id: str | None = None, *,
                unassigned_only: bool = False) -> dict:
    """Enroll a node with a disposable, single-use registration token.

    ``enrollment_id`` is an optional client-supplied idempotency key.  A node
    that committed its enrollment but lost the HTTP response retries with the
    same key: instead of deadlocking on its own burned token, Core re-issues a
    fresh secret/generation/certificate for the very same node id.  The key is
    stored only as an HMAC, so a leaked registry file cannot be replayed, and a
    key presented for a different node id never matches.
    """
    node_id = requested_id.strip().lower()
    if not NODE_ID.fullmatch(node_id):
        raise ValueError("Node ID must contain 3-64 lowercase letters, numbers or hyphens")
    if not isinstance(csr, str) or len(csr) > 16384 or "BEGIN CERTIFICATE REQUEST" not in csr:
        raise ValueError("A PEM certificate signing request is required")
    clean_capabilities = sorted({item for item in capabilities
                                 if isinstance(item, str) and re.fullmatch(r"[a-z][a-z0-9_]{1,63}", item)})
    enrollment_key = _enrollment_id(enrollment_id)
    enrollment_hash = _enrollment_hash(enrollment_key) if enrollment_key else None
    if _postgres_enabled():
        return _enroll_postgres(token, node_id, clean_capabilities, hardware, version, csr,
                                enrollment_hash, unassigned_only=unassigned_only)
    with _lock:
        registry = _load()
        token_key = _token_hash(token)
        token_record = registry["tokens"].get(token_key)
        if unassigned_only:
            identity = token_record or registry["nodes"].get(node_id, {})
            if identity.get("role") != UNASSIGNED_NODE_ROLE:
                raise PermissionError("Registration token is not valid for an unassigned node")
        if not token_record or token_record["expires_at"] < time.time():
            # Lost-response retry: the token was already burned by a committed
            # enrollment.  Re-issue only for the same node id and the same
            # enrollment key, so a stolen token still cannot enroll anybody else.
            if not enrollment_hash or not _reissue_for_lost_response(
                    registry, node_id, enrollment_hash, csr):
                raise PermissionError("Registration token is invalid, expired, or already used")
            result = _reissue_record(registry, node_id)
            _save(registry)
            write_node_crl()
            return result
        role = token_record["role"]
        allowed = registration_capabilities(role)
        effective = sorted(set(clean_capabilities) & allowed) if clean_capabilities else sorted(allowed)
        if not effective and role != UNASSIGNED_NODE_ROLE:
            raise ValueError("Node did not report any capability allowed for its registration role")
        node_secret = secrets.token_urlsafe(48)
        certificate, core_certificate, certificate_serial, certificate_expires_at = _issue_certificate(node_id, csr)
        registry["tokens"].pop(token_key)
        # Re-enrolling a known node must not leave its previous certificate trusted.
        previous_node = registry["nodes"].get(node_id) or {}
        if previous_node.get("certificate_serial"):
            registry.setdefault("revoked_serials", []).append(
                {"serial": previous_node["certificate_serial"],
                 "revoked_at": datetime.now(timezone.utc).isoformat()})
        registry["nodes"][node_id] = {"node_id": node_id, "role": role,
             "capabilities": effective, "hardware": hardware, "version": version,
             "secret_hash": _token_hash(node_secret),
             "status": "READY", "runtime_status": "PENDING_SELF_TEST",
             "self_test_capabilities": [], "last_self_test_at": None,
             "enrollment_hash": enrollment_hash,
             "credential_generation": 1,
             "certificate_serial": certificate_serial, "certificate_expires_at": certificate_expires_at,
             "registered_at": datetime.now(timezone.utc).isoformat()}
        _save(registry)
        if previous_node.get("certificate_serial"):
            write_node_crl()
    jwt = issue_node_token(node_id, role, 1)
    return {"worker_id": node_id, "role": role, "status": "READY",
            "runtime_status": "PENDING_SELF_TEST",
            "self_test_capabilities": [], "last_self_test_at": None,
            "jwt": jwt,
            "worker_secret": node_secret,
            "certificate": certificate, "core_certificate": core_certificate,
            "certificate_serial": certificate_serial, "certificate_expires_at": certificate_expires_at,
            "configuration": {"capabilities": effective, "heartbeat_seconds": 15}}


def _reissue_window_seconds() -> int:
    try:
        return max(0, int(os.getenv("NODE_ENROLLMENT_REISSUE_WINDOW_SECONDS", "900")))
    except ValueError:
        return 900


def _within_reissue_window(registered_at) -> bool:
    window = _reissue_window_seconds()
    if window <= 0 or not registered_at:
        return False
    try:
        if isinstance(registered_at, str):
            ts = datetime.fromisoformat(registered_at.replace("Z", "+00:00"))
        else:
            ts = registered_at
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - ts.astimezone(timezone.utc)).total_seconds() <= window
    except (TypeError, ValueError):
        return False


def _reissue_for_lost_response(registry: dict, node_id: str, enrollment_hash: str, csr: str) -> bool:
    """Prepare a fresh credential set for a retried enrollment of the same node."""
    node = registry.get("nodes", {}).get(node_id)
    if (not node or node.get("status") == "REVOKED" or node.get("enrollment_hash") != enrollment_hash
            or not _within_reissue_window(node.get("registered_at"))):
        return False
    node_secret = secrets.token_urlsafe(48)
    certificate, _core_certificate, serial, expires = _issue_certificate(node_id, csr)
    previous_serial = node.get("certificate_serial")
    if previous_serial:
        registry.setdefault("revoked_serials", []).append(
            {"serial": previous_serial, "revoked_at": datetime.now(timezone.utc).isoformat()})
    node["secret_hash"] = _token_hash(node_secret)
    node["credential_generation"] = int(node.get("credential_generation", 1)) + 1
    node["certificate_serial"] = serial
    node["certificate_expires_at"] = expires
    node["runtime_status"] = "PENDING_SELF_TEST"
    node["self_test_capabilities"] = []
    node["last_self_test_at"] = None
    node["reissued_at"] = datetime.now(timezone.utc).isoformat()
    node["_pending_secret"] = node_secret
    node["_pending_certificate"] = certificate
    return True


def _reissue_record(registry: dict, node_id: str) -> dict:
    node = registry["nodes"][node_id]
    node_secret = node.pop("_pending_secret")
    certificate = node.pop("_pending_certificate")
    result = {"worker_id": node_id, "role": node["role"], "status": "READY",
              "runtime_status": "PENDING_SELF_TEST",
              "self_test_capabilities": [], "last_self_test_at": None,
              "jwt": issue_node_token(node_id, node["role"], node["credential_generation"]),
              "worker_secret": node_secret,
              "certificate": certificate, "core_certificate": _core_certificate_pem(),
              "certificate_serial": node["certificate_serial"],
              "certificate_expires_at": node["certificate_expires_at"],
              "configuration": {"capabilities": node["capabilities"], "heartbeat_seconds": 15}}
    return result


def _core_certificate_pem() -> str:
    ca_cert = Path(os.getenv("NODE_CA_CERT_PATH", str(config_root() / "pki/ca.crt")))
    return ca_cert.read_text(encoding="utf-8") if ca_cert.is_file() else ""


def rotate_node_credentials(node_id: str) -> dict:
    """Admin-forced credential rotation: invalidate everything the node holds now.

    The operator does not own the node private key, so a rotation cannot be
    signed from the Core side.  Instead the currently issued secret, JWT
    generation and certificate are invalidated and the previous certificate
    serial is added to the CRL; the node must re-establish itself by calling
    ``POST /api/nodes/{node_id}/renew`` with a fresh CSR, which mints a brand
    new secret, generation and certificate.  Fail-closed: a missing or revoked
    node raises ``KeyError`` so an operator can never believe a rotation
    happened for an unknown node.
    """
    if _postgres_enabled():
        from psycopg.rows import dict_row
        with _connect() as connection:
            # The outgoing serial must be read before the rotation clears it, otherwise
            # the previously issued certificate would never reach the CRL.
            previous_row = connection.cursor(row_factory=dict_row).execute(
                """SELECT certificate_serial FROM registered_nodes
                   WHERE node_id=%s AND status<>'REVOKED'""", (node_id,)).fetchone()
            if not previous_row:
                raise KeyError(node_id)
            with connection.cursor(row_factory=dict_row) as cursor:
                row = cursor.execute("""UPDATE registered_nodes SET secret_hash='',
                    enrollment_hash=NULL,
                    credential_generation=credential_generation+1,status='READY',
                    runtime_status='PENDING_SELF_TEST',self_test_capabilities='[]'::jsonb,
                    last_self_test_at=NULL,certificate_serial=NULL,certificate_expires_at=NULL
                    WHERE node_id=%s AND status<>'REVOKED'
                    RETURNING node_id,role,capabilities,hardware,version,status,
                    credential_generation,certificate_serial,certificate_expires_at,
                    runtime_status,last_self_test_at,registered_at,revoked_at""",
                    (node_id,)).fetchone()
            if not row:
                raise KeyError(node_id)
            _record_revoked_serial(previous_row.get("certificate_serial"),
                                   datetime.now(timezone.utc), connection)
        result = dict(row)
    else:
        with _lock:
            registry = _load()
            node = registry.get("nodes", {}).get(node_id)
            if not node or node.get("status") == "REVOKED":
                raise KeyError(node_id)
            previous_serial = node.get("certificate_serial")
            node["secret_hash"] = ""
            node["enrollment_hash"] = None
            node["credential_generation"] = int(node.get("credential_generation", 1)) + 1
            node["status"] = "READY"
            node["runtime_status"] = "PENDING_SELF_TEST"
            node["self_test_capabilities"] = []
            node["last_self_test_at"] = None
            node["certificate_serial"] = None
            node["certificate_expires_at"] = None
            if previous_serial:
                registry.setdefault("revoked_serials", []).append(
                    {"serial": previous_serial,
                     "revoked_at": datetime.now(timezone.utc).isoformat()})
            _save(registry)
            result = {key: value for key, value in node.items() if key != "secret_hash"}
    write_node_crl()
    return result


def registered_nodes() -> list[dict]:
    if _postgres_enabled():
        from psycopg.rows import dict_row
        with _connect() as connection:
            with connection.cursor(row_factory=dict_row) as cursor:
                rows = cursor.execute("""SELECT node_id,role,capabilities,hardware,version,status,
                    credential_generation,certificate_serial,certificate_expires_at,
                    runtime_status,self_test_capabilities,last_self_test_at,
                    registered_at,revoked_at FROM registered_nodes ORDER BY registered_at""").fetchall()
        return [dict(row) for row in rows]
    return [{key: value for key, value in node.items() if key != "secret_hash"}
            for node in _load()["nodes"].values()]


def revoke_node(node_id: str) -> dict:
    if _postgres_enabled():
        from psycopg.rows import dict_row
        with _connect() as connection:
            with connection.cursor(row_factory=dict_row) as cursor:
                row = cursor.execute("""UPDATE registered_nodes SET status='REVOKED',
                    credential_generation=credential_generation+1,revoked_at=now() WHERE node_id=%s
                    RETURNING node_id,role,capabilities,hardware,version,status,credential_generation,
                    certificate_serial,certificate_expires_at,registered_at,revoked_at""",
                    (node_id,)).fetchone()
                if row:
                    _record_revoked_serial(row.get("certificate_serial"), row.get("revoked_at"), connection)
        if not row:
            raise KeyError(node_id)
        value = dict(row)
        write_node_crl()
        return value
    with _lock:
        registry = _load()
        node = registry.get("nodes", {}).get(node_id)
        if not node:
            raise KeyError(node_id)
        node["status"] = "REVOKED"
        node["credential_generation"] = int(node.get("credential_generation", 1)) + 1
        node["revoked_at"] = datetime.now(timezone.utc).isoformat()
        registry.setdefault("revoked_serials", []).append({"serial": node.get("certificate_serial"),
                                                            "revoked_at": node["revoked_at"]})
        _save(registry)
        result = {key: value for key, value in node.items() if key != "secret_hash"}
    write_node_crl()
    return result


def renew_node(node_id: str, csr: str) -> dict:
    if not isinstance(csr, str) or len(csr) > 16384 or "BEGIN CERTIFICATE REQUEST" not in csr:
        raise ValueError("A PEM certificate signing request is required")
    certificate, ca_certificate, serial, expires = _issue_certificate(node_id, csr)
    node_secret = secrets.token_urlsafe(48)
    if _postgres_enabled():
        with _connect() as connection:
            previous = connection.execute("SELECT certificate_serial FROM registered_nodes WHERE node_id=%s",
                                           (node_id,)).fetchone()
            row = connection.execute("""UPDATE registered_nodes SET secret_hash=%s,
                credential_generation=credential_generation+1,certificate_serial=%s,
                certificate_expires_at=%s,runtime_status='PENDING_SELF_TEST',
                self_test_capabilities='[]'::jsonb,last_self_test_at=NULL
                WHERE node_id=%s AND status<>'REVOKED'
                RETURNING role,credential_generation,capabilities""",
                (_token_hash(node_secret), serial, expires, node_id)).fetchone()
            if row and previous and previous[0]:
                _record_revoked_serial(previous[0], datetime.now(timezone.utc), connection)
        if not row:
            raise KeyError(node_id)
        role, generation, capabilities = row[0], row[1], row[2]
    else:
        with _lock:
            registry = _load()
            node = registry.get("nodes", {}).get(node_id)
            if not node or node.get("status") == "REVOKED":
                raise KeyError(node_id)
            previous_serial = node.get("certificate_serial")
            node["secret_hash"] = _token_hash(node_secret)
            node["credential_generation"] = int(node.get("credential_generation", 1)) + 1
            node["certificate_serial"] = serial
            node["certificate_expires_at"] = expires
            node["runtime_status"] = "PENDING_SELF_TEST"
            node["last_self_test_at"] = None
            node["self_test_capabilities"] = []
            if previous_serial:
                registry.setdefault("revoked_serials", []).append({
                    "serial": previous_serial, "revoked_at": datetime.now(timezone.utc).isoformat()})
            _save(registry)
            role, generation, capabilities = node["role"], node["credential_generation"], node["capabilities"]
    write_node_crl()
    jwt = issue_node_token(node_id, role, generation)
    return {"worker_id": node_id, "role": role, "status": "READY",
            "runtime_status": "PENDING_SELF_TEST",
            "self_test_capabilities": [], "last_self_test_at": None,
            "jwt": jwt, "worker_secret": node_secret,
            "certificate": certificate, "core_certificate": ca_certificate,
            "certificate_serial": serial, "certificate_expires_at": expires,
            "configuration": {"capabilities": capabilities, "heartbeat_seconds": 15}}


def record_self_test(node_id: str, status: str, capabilities: list[str] | None = None) -> dict:
    """Record a worker self-test result, separating enrollment from runtime readiness."""
    clean = sorted({item for item in (capabilities or [])
                    if isinstance(item, str) and re.fullmatch(r"[a-z][a-z0-9_]{1,63}", item)})
    if status not in {"passed", "failed"}:
        raise ValueError("Self-test status must be 'passed' or 'failed'")
    now = datetime.now(timezone.utc).isoformat()
    if _postgres_enabled():
        import json as json_module
        with _connect() as connection:
            if status == "passed":
                row = connection.execute("""UPDATE registered_nodes
                    SET runtime_status=%s, self_test_capabilities=%s, last_self_test_at=now(),
                    enrollment_hash=NULL
                    WHERE node_id=%s AND status<>'REVOKED'
                    RETURNING node_id, runtime_status""",
                    ("ONLINE", json_module.dumps(clean), node_id)).fetchone()
            else:
                row = connection.execute("""UPDATE registered_nodes
                    SET runtime_status=%s, self_test_capabilities=%s, last_self_test_at=now()
                    WHERE node_id=%s AND status<>'REVOKED'
                    RETURNING node_id, runtime_status""",
                    ("OFFLINE", json_module.dumps(clean), node_id)).fetchone()
        if not row:
            raise KeyError(node_id)
        record = {"node_id": node_id, "runtime_status": row[1], "self_test_capabilities": clean,
                  "last_self_test_at": now}
    else:
        with _lock:
            registry = _load()
            node = registry.get("nodes", {}).get(node_id)
            if not node or node.get("status") == "REVOKED":
                raise KeyError(node_id)
            node["runtime_status"] = "ONLINE" if status == "passed" else "OFFLINE"
            node["self_test_capabilities"] = clean
            node["last_self_test_at"] = now
            if status == "passed":
                node["enrollment_hash"] = None
            _save(registry)
            record = {"node_id": node_id, "runtime_status": node["runtime_status"],
                      "self_test_capabilities": clean, "last_self_test_at": now}
    return record


def gpu_only_capabilities() -> set[str]:
    """GPU capabilities of the CORE host's Worker that no other planned local role provides."""
    from .first_run import config_root
    try:
        plan = json.loads((config_root() / "deployment-plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        plan = {}
    if plan.get("schema") == 2:
        from .deployment_plan import deployment_services
        definitions = (deployment_services() or {}).get("execution", {})
        others = {cap for item in plan.get("selected_modules", []) if item != "image"
                  for cap in definitions.get(item, {}).get("capabilities", [])}
        if plan.get("engine_runtimes"):
            others.add("video_assembly")
        return set(definitions.get("image", {}).get("capabilities", [])) - others
    roles = node_roles()
    from .deployment_plan import plan_scope
    others = {capability for role in plan_scope(plan)[1] if role != "gpu"
              for capability in roles.get(role, {}).get("capabilities", [])}
    return set(roles.get("gpu", {}).get("capabilities", [])) - others


def node_roles() -> dict:
    from .deployment_plan import deployment_services, execution_profiles

    explicit = os.getenv("NODE_ROLES_FILE")
    if explicit and not os.getenv("VERTEP_DEPLOYMENT_FILE"):
        try:
            value = json.loads(Path(explicit).read_text(encoding="utf-8"))
            return {name: definition for name, definition in value.items()
                    if name not in {"version", "catalog_sha256"}} if isinstance(value, dict) else {}
        except (OSError, ValueError):
            pass
    profiles = execution_profiles(deployment_services())
    if profiles is not None:
        return profiles
    fallback = Path(explicit or "config/node_roles.json")
    try:
        value = json.loads(fallback.read_text(encoding="utf-8"))
        return {name: definition for name, definition in value.items()
                if name not in {"version", "catalog_sha256"}} if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _node_record(node_id: str) -> dict:
    if not _postgres_enabled():
        return _load().get("nodes", {}).get(node_id, {})
    from psycopg.rows import dict_row
    with _connect() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            row = cursor.execute("""SELECT node_id,role,capabilities,status,credential_generation,secret_hash,
                certificate_serial,certificate_expires_at
                FROM registered_nodes WHERE node_id=%s""", (node_id,)).fetchone()
    return dict(row) if row else {}


def known_capabilities() -> set[str]:
    from .deployment_plan import ENGINE_RUNTIMES
    from .dispatcher import TASK_REQUIRED_CAPABILITY

    known = set(OPTIONAL_MEDIA_CAPABILITIES) | set(TASK_REQUIRED_CAPABILITY.values())
    for definition in node_roles().values():
        if isinstance(definition, dict):
            known.update(definition.get("capabilities") or [])
    for runtime in ENGINE_RUNTIMES.values():
        known.update(runtime.get("capabilities") or [])
    return known


def set_node_capabilities(node_id: str, allowed_capabilities: list[str]) -> dict:
    """Persist administrator-approved capabilities for a registered node."""
    import json as json_module

    if not isinstance(allowed_capabilities, list) or any(not isinstance(item, str) for item in allowed_capabilities):
        raise ValueError("allowed_capabilities must be a list of strings")
    clean = sorted({item.strip() for item in allowed_capabilities if item.strip()})
    unknown = sorted(set(clean) - known_capabilities())
    if unknown:
        raise ValueError("Unsupported capabilities: " + ", ".join(unknown))
    if _postgres_enabled():
        with _connect() as connection:
            row = connection.execute("""UPDATE registered_nodes SET capabilities=%s::jsonb
                WHERE node_id=%s AND revoked_at IS NULL AND status<>'REVOKED'
                RETURNING node_id,role,capabilities,hardware,version,status,
                    runtime_status,self_test_capabilities,last_self_test_at,
                    credential_generation,certificate_serial,certificate_expires_at,registered_at,revoked_at""",
                (json_module.dumps(clean), node_id)).fetchone()
        if not row:
            raise KeyError("Node is missing or revoked")
        columns = ("node_id", "role", "capabilities", "hardware", "version", "status",
                   "runtime_status", "self_test_capabilities", "last_self_test_at",
                   "credential_generation", "certificate_serial", "certificate_expires_at", "registered_at", "revoked_at")
        record = dict(zip(columns, row))
        record["capabilities_managed"] = True
        return record
    with _lock:
        registry = _load()
        node = registry["nodes"].get(node_id)
        if not node or node.get("revoked_at") or node.get("status") == "REVOKED":
            raise KeyError("Node is missing or revoked")
        node["capabilities"] = clean
        node["capabilities_managed"] = True
        _save(registry)
        return {key: value for key, value in node.items() if key != "secret_hash"}


def _enroll_postgres(token: str, node_id: str, clean_capabilities: list[str], hardware: dict,
                     version: str, csr: str, enrollment_hash: str | None = None, *,
                     unassigned_only: bool = False) -> dict:
    import json as json_module
    reissued_response = None
    revoked_previous = False
    with _connect() as connection:
        token_record = connection.execute("""DELETE FROM node_registration_tokens
            WHERE token_hash=%s AND expires_at>now() AND (NOT %s OR role=%s) RETURNING role""",
            (_token_hash(token), unassigned_only, UNASSIGNED_NODE_ROLE)).fetchone()
        if not token_record:
            # Lost-response retry: token already burned by a committed enrollment.
            row = None
            if enrollment_hash:
                row = connection.execute("""SELECT node_id,role,capabilities,registered_at FROM registered_nodes
                    WHERE node_id=%s AND enrollment_hash=%s AND status<>'REVOKED'""",
                    (node_id, enrollment_hash)).fetchone()
            if (not row or not _within_reissue_window(row[3])
                    or (unassigned_only and row[1] != UNASSIGNED_NODE_ROLE)):
                raise PermissionError("Registration token is invalid, expired, or already used")
            previous = connection.execute(
                "SELECT certificate_serial FROM registered_nodes WHERE node_id=%s", (node_id,)).fetchone()
            role, capabilities = row[1], row[2]
            node_secret = secrets.token_urlsafe(48)
            certificate, _core_certificate, serial, expires = _issue_certificate(node_id, csr)
            row = connection.execute("""UPDATE registered_nodes SET secret_hash=%s,
                credential_generation=credential_generation+1,certificate_serial=%s,
                certificate_expires_at=%s,runtime_status='PENDING_SELF_TEST',
                self_test_capabilities='[]'::jsonb,last_self_test_at=NULL
                WHERE node_id=%s AND enrollment_hash=%s AND status<>'REVOKED'
                RETURNING credential_generation""",
                (_token_hash(node_secret), serial, expires, node_id, enrollment_hash)).fetchone()
            if not row:
                raise PermissionError("Registration token is invalid, expired, or already used")
            if previous and previous[0]:
                _record_revoked_serial(previous[0], datetime.now(timezone.utc), connection)
                revoked_previous = True
            generation = row[0]
            reissued_response = {"worker_id": node_id, "role": role, "status": "READY",
                    "runtime_status": "PENDING_SELF_TEST",
                    "self_test_capabilities": [], "last_self_test_at": None,
                    "jwt": issue_node_token(node_id, role, generation),
                    "worker_secret": node_secret,
                    "certificate": certificate, "core_certificate": _core_certificate_pem(),
                    "certificate_serial": serial, "certificate_expires_at": expires,
                    "configuration": {"capabilities": capabilities, "heartbeat_seconds": 15}}
        else:
            role = token_record[0]
            allowed = registration_capabilities(role)
            effective = sorted(set(clean_capabilities) & allowed) if clean_capabilities else sorted(allowed)
            if not effective and role != UNASSIGNED_NODE_ROLE:
                raise ValueError("Node did not report any capability allowed for its registration role")
            node_secret = secrets.token_urlsafe(48)
            certificate, core_certificate, serial, expires = _issue_certificate(node_id, csr)
            # Read the outgoing serial before it is replaced, so re-enrolling a known
            # node cannot leave its previous certificate trusted.
            previous = connection.execute("SELECT certificate_serial FROM registered_nodes WHERE node_id=%s",
                                          (node_id,)).fetchone()
            connection.execute("""INSERT INTO registered_nodes(node_id,role,capabilities,hardware,version,
                 secret_hash,status,runtime_status,self_test_capabilities,last_self_test_at,
                 enrollment_hash,credential_generation,certificate_serial,certificate_expires_at)
                 VALUES(%s,%s,%s::jsonb,%s::jsonb,%s,%s,'READY','PENDING_SELF_TEST','[]'::jsonb,NULL,
                 %s,1,%s,%s)
                 ON CONFLICT(node_id) DO UPDATE SET role=excluded.role,capabilities=excluded.capabilities,
                 hardware=excluded.hardware,version=excluded.version,secret_hash=excluded.secret_hash,status='READY',
                 runtime_status='PENDING_SELF_TEST',self_test_capabilities='[]'::jsonb,
                 last_self_test_at=NULL,enrollment_hash=excluded.enrollment_hash,
                 credential_generation=registered_nodes.credential_generation+1,
                 certificate_serial=excluded.certificate_serial,certificate_expires_at=excluded.certificate_expires_at,
                 registered_at=now(),revoked_at=NULL""",
                  (node_id, role, json_module.dumps(effective), json_module.dumps(hardware), version,
                   _token_hash(node_secret), enrollment_hash, serial, expires))
            generation = connection.execute("SELECT credential_generation FROM registered_nodes WHERE node_id=%s",
                                            (node_id,)).fetchone()[0]
            if previous and previous[0]:
                _record_revoked_serial(previous[0], datetime.now(timezone.utc), connection)
                revoked_previous = True
    if revoked_previous:
        write_node_crl()
    if reissued_response is not None:
        return reissued_response
    return {"worker_id": node_id, "role": role, "status": "READY",
            "runtime_status": "PENDING_SELF_TEST",
            "self_test_capabilities": [], "last_self_test_at": None,
            "jwt": issue_node_token(node_id, role, generation), "worker_secret": node_secret,
            "certificate": certificate, "core_certificate": core_certificate,
            "certificate_serial": serial, "certificate_expires_at": expires,
            "configuration": {"capabilities": effective, "heartbeat_seconds": 15}}


def create_node_csr(node_id: str, directory: Path | None = None) -> str:
    """Generate the node key locally and return only its CSR for Core signing."""
    if not NODE_ID.fullmatch(node_id):
        raise ValueError("Invalid node ID")
    directory = directory or config_root() / "pki"
    directory.mkdir(parents=True, exist_ok=True)
    key = directory / "node.key"
    csr = directory / "node.csr"
    if not key.exists():
        subprocess.run(["openssl", "req", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={node_id}",
                        "-keyout", str(key), "-out", str(csr)], check=True, capture_output=True)
        os.chmod(key, 0o600)
    elif not csr.exists():
        subprocess.run(["openssl", "req", "-new", "-key", str(key), "-subj", f"/CN={node_id}",
                        "-out", str(csr)], check=True, capture_output=True)
    return csr.read_text(encoding="utf-8")


def _issue_certificate(node_id: str, csr_pem: str) -> tuple[str, str, str, str]:
    """Create the installation CA once and issue a short-lived node TLS certificate.

    The whole path is implemented with ``cryptography`` so the module stays
    importable and usable on hosts without the ``openssl`` CLI (Windows dev
    boxes, minimal containers).  On a real host the resulting certificate is
    still a standard X.509 client cert signed by the installation CA, so the
    TLS proxy and the CRL flow are unaffected.
    """
    with _lock:
        tls = config_root() / "pki"
        tls.mkdir(parents=True, exist_ok=True)
        ca_key = Path(os.getenv("NODE_CA_KEY_PATH", str(tls / "ca.key")))
        ca_cert = Path(os.getenv("NODE_CA_CERT_PATH", str(tls / "ca.crt")))
        if not ca_key.exists() or not ca_cert.exists():
            _create_installation_ca(ca_key, ca_cert)
        return _issue_certificate_cryptography(node_id, csr_pem, ca_key, ca_cert)


def _create_installation_ca(ca_key: Path, ca_cert: Path) -> None:
    """Mint the installation CA with whichever signer is available."""
    if shutil.which("openssl"):
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:3072", "-nodes", "-days", "3650",
                        "-subj", "/CN=Vertep Installation CA", "-keyout", str(ca_key), "-out", str(ca_cert)],
                       check=True, capture_output=True)
        os.chmod(ca_key, 0o600)
        return
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Vertep Installation CA")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(subject).issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(secrets.randbits(159) or 1)
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    ca_key.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    os.chmod(ca_key, 0o600)
    ca_cert.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def _issue_certificate_cryptography(node_id: str, csr_pem: str, ca_key: Path, ca_cert: Path) -> tuple[str, str, str, str]:
    """Pure-python issuer that mirrors the openssl contract exactly."""
    csr = x509.load_pem_x509_csr(csr_pem.encode("utf-8"))
    if not csr.is_signature_valid:
        raise ValueError("Certificate signing request signature is invalid")
    ca_private_key = serialization.load_pem_private_key(ca_key.read_bytes(), password=None)
    ca_certificate = x509.load_pem_x509_certificate(ca_cert.read_bytes())
    now = datetime.now(timezone.utc)
    serial = secrets.randbits(159) or 1
    cert = (x509.CertificateBuilder()
            .subject_name(csr.subject)
            .issuer_name(ca_certificate.subject)
            .public_key(csr.public_key())
            .serial_number(serial)
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=397))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=True,
                                         content_commitment=False, data_encipherment=False,
                                         key_agreement=False, key_cert_sign=False,
                                         crl_sign=False, encipher_only=False, decipher_only=False),
                           critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .add_extension(x509.SubjectAlternativeName([
                x509.UniformResourceIdentifier(f"spiffe://vertep/node/{node_id}")]), critical=False)
            .sign(ca_private_key, hashes.SHA256()))
    certificate_pem = cert.public_bytes(serialization.Encoding.PEM).decode("utf-8")
    core_certificate_pem = ca_cert.read_text(encoding="utf-8")
    return (certificate_pem, core_certificate_pem, format(serial, "x").upper(),
            cert.not_valid_after_utc.astimezone(timezone.utc).isoformat())


def _record_revoked_serial(serial: str | None, revoked_at, connection=None) -> None:
    if not serial:
        return
    if connection is not None:
        connection.execute("""INSERT INTO node_revoked_certificates(serial,revoked_at)
                            VALUES(%s,%s) ON CONFLICT(serial) DO NOTHING""", (serial, revoked_at))
        return
    with _connect() as local:
        local.execute("""INSERT INTO node_revoked_certificates(serial,revoked_at)
                       VALUES(%s,%s) ON CONFLICT(serial) DO NOTHING""", (serial, revoked_at))


def _revoked_certificates() -> list[dict]:
    if _postgres_enabled():
        with _connect() as connection:
            rows = connection.execute("SELECT serial,revoked_at FROM node_revoked_certificates").fetchall()
        return [{"serial": row[0], "revoked_at": row[1]} for row in rows]
    return _load().get("revoked_serials", [])


def write_node_crl() -> Path:
    """Atomically publish a CA-signed CRL consumed by the TLS proxy."""
    with _lock:
        ca_key_path = Path(os.getenv("NODE_CA_KEY_PATH", str(config_root() / "pki/ca.key")))
        ca_cert_path = Path(os.getenv("NODE_CA_CERT_PATH", str(config_root() / "pki/ca.crt")))
        output_path = Path(os.getenv("NODE_CRL_PATH", str(config_root() / "node-ca.crl")))
        certificate = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
        private_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)
        now = datetime.now(timezone.utc)
        builder = x509.CertificateRevocationListBuilder().issuer_name(certificate.subject)
        builder = builder.last_update(now).next_update(now + timedelta(days=1))
        for item in _revoked_certificates():
            try:
                revoked_at = item["revoked_at"]
                if isinstance(revoked_at, str):
                    revoked_at = datetime.fromisoformat(revoked_at.replace("Z", "+00:00"))
                revoked = x509.RevokedCertificateBuilder().serial_number(
                    int(str(item["serial"]), 16)).revocation_date(revoked_at).build()
                builder = builder.add_revoked_certificate(revoked)
            except (KeyError, TypeError, ValueError):
                continue
        encoded = builder.sign(private_key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = output_path.with_name(f".{output_path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
        try:
            temporary.write_bytes(encoded)
            os.chmod(temporary, 0o644)
            os.replace(temporary, output_path)
        finally:
            temporary.unlink(missing_ok=True)
        return output_path
