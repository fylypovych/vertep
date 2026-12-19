"""Readiness for the opt-in Publisher photo queue, separate from video Jobs."""

from datetime import datetime, timezone
import os

from .dispatcher import current_tested_capabilities
from .module.navigation import module_ready
from .module.routing import binding
from .node_registry import _node_record
from .role_runtime import _heartbeat_fresh
from .state import store
from .system_state import dispatch_allowed


def photo_delivery_enabled() -> bool:
    from .channel_secrets import mock_publishing

    return (os.getenv("PHOTO_POST_DELIVERY_ENABLED", "").lower() == "true"
            and os.getenv("DEMO_MODE", "").lower() != "true"
            and not mock_publishing())


def photo_worker_eligible(worker: dict, *, idle: bool = False) -> bool:
    """Require a current production Publisher placement and the durable node grant."""
    now = datetime.now(timezone.utc)
    node_id = worker.get("node_name")
    if (not node_id or worker.get("photo_post_delivery_v1") is not True
            or worker.get("system_only") or worker.get("desired_state") not in (None, "", "READY")
            or "publish" not in (worker.get("supported_tasks") or ())
            or not _heartbeat_fresh(worker, now, int(os.getenv("HEARTBEAT_TIMEOUT", "45")))
            or "publishing" not in current_tested_capabilities(worker, now)):
        return False
    if idle and (worker.get("status") not in {"READY", "FREE", "ONLINE"} or worker.get("current_task")):
        return False
    record = _node_record(node_id)
    if (not record or record.get("revoked_at") or record.get("status") == "REVOKED"
            or "publishing" not in (record.get("capabilities") or ())):
        return False
    return isinstance(binding("publish", node_id), dict)


def photo_transport_ready() -> bool:
    if not photo_delivery_enabled() or not dispatch_allowed() or not module_ready("publisher"):
        return False
    from .photo_post_meta import meta_photo_verifier_configured

    return meta_photo_verifier_configured() and any(photo_worker_eligible(w) for w in store.load_workers())
