"""Enrollment of the Worker that runs on the CORE host itself (owner decision 20.11.2026).

Production CORE requires node mTLS (``NODE_MTLS_REQUIRED``): a node is accepted only
through the proxy with a client certificate signed by the installation node CA. The
Worker next to CORE used to call ``http://core:8080`` with the shared token and was
refused (401) on every heartbeat, so a single-server installation had no node at all.

CORE now hands its own Worker a single-use registration token through the shared
``config`` volume. The Worker enrolls like any node (its key never leaves it), then
talks to CORE through the proxy with its certificate. Nothing is weakened: the token
is single-use, short-lived, readable only by root (0600), and conveys no execution permission.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

ENROLLMENT_FILE = "local-worker-enrollment.json"
TOKEN_TTL_SECONDS = 3600


def sync_local_core_server_certificate() -> bool:
    """Keep local Worker's pinned core-server.crt in sync with renewed vertep.crt."""
    certificate = Path(os.getenv("CORE_CERTIFICATE_PATH", "/data/tls/vertep.crt"))
    pki_dir = Path(os.getenv("NODE_PKI_DIR", "/data/config/pki"))
    core_server_crt = pki_dir / "core-server.crt"
    if not core_server_crt.is_file() or not certificate.is_file():
        return False
    try:
        new_pem = certificate.read_text(encoding="utf-8")
        if core_server_crt.read_text(encoding="utf-8") == new_pem:
            return False
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=pki_dir, delete=False) as stream:
            tmp = Path(stream.name)
            try:
                stream.write(new_pem)
                stream.flush()
                os.fchmod(stream.fileno(), 0o644)
                tmp.replace(core_server_crt)
            finally:
                tmp.unlink(missing_ok=True)
        logger.info("Synchronized local Worker core-server.crt after certificate update")
        return True
    except OSError as exc:
        logger.warning("Failed to synchronize local Worker core-server.crt: %s", exc)
        return False


def _mtls_required() -> bool:
    return os.getenv("NODE_MTLS_REQUIRED", "false").lower() == "true"


def local_node_id() -> str | None:
    import re
    value = str(os.getenv("NODE_NAME", "")).strip().lower()
    return value if re.fullmatch(r"[a-z0-9][a-z0-9-]{2,63}", value) else None


def _plan_runs_worker(config: Path) -> bool:
    try:
        plan = json.loads((config / "deployment-plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    services = plan.get("services") or []
    return plan.get("schema") == 2 and "core" in services and "worker" in services


def is_core_local_node(node_id: str | None) -> bool:
    from .first_run import config_root
    return bool(node_id and node_id == local_node_id() and _plan_runs_worker(config_root()))


def ensure_local_worker_enrollment(now: float | None = None) -> dict:
    """Offer the local Worker an enrollment when it has no node identity yet.

    Idempotent: an enrolled (not revoked) node or a still valid offer means no change.
    Returns what happened, for the caller's log.
    """
    from .first_run import config_root
    from .node_registry import create_registration_token, registered_nodes
    config = config_root()
    node_id = local_node_id()
    if not _mtls_required() or not node_id or not _plan_runs_worker(config):
        return {"state": "not_applicable"}
    sync_local_core_server_certificate()
    if any(node.get("node_id") == node_id and not node.get("revoked_at") for node in registered_nodes()):
        return {"state": "enrolled", "node_id": node_id}
    path = config / ENROLLMENT_FILE
    now = time.time() if now is None else now
    try:
        offer = json.loads(path.read_text(encoding="utf-8"))
        current = (offer.get("format") == 2 and offer.get("pin_certificate") is True
                   and offer.get("core_url") == os.getenv("VERTEP_LOCAL_CORE_URL", "https://proxy:8443"))
        # An offer from 0.0.4.23 (public address, no pinning) is replaced at once.
        if current and offer.get("node_id") == node_id and datetime.fromisoformat(offer["expires_at"]).timestamp() > now + 60:
            return {"state": "offered", "node_id": node_id}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    certificate = Path(os.getenv("CORE_CERTIFICATE_PATH", "/data/tls/vertep.crt"))
    try:
        core_ca = certificate.read_text(encoding="utf-8")
    except OSError:
        return {"state": "no_core_certificate"}
    token = create_registration_token(TOKEN_TTL_SECONDS)
    offer = {"format": 2, "node_id": node_id, "token": token["token"], "expires_at": token["expires_at"],
             # The proxy is the only place that verifies node certificates. The Worker reaches it
             # inside the Docker network: the public address (WEB_DOMAIN, often the host name or a
             # VPN address) is not reachable from a container on every host (20.11.2026 stand).
             # The Worker pins this exact certificate instead of checking the host name.
             "core_url": os.getenv("VERTEP_LOCAL_CORE_URL", "https://proxy:8443"),
             "pin_certificate": True,
             "core_ca": core_ca}
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(offer, indent=2), encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)
    logger.info("Local Worker enrollment offered", extra={"node_id": node_id})
    return {"state": "offered", "node_id": node_id, "created": True}
