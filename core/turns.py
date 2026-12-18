"""Turns between identical idle workers (#432).

A worker pulls its own task, so CORE spreads work by asking a worker to skip a claim while an
identical idle worker has waited longer. The order is kept in the worker record: a CORE that
lost it starts a new round, and the first claim of that round goes to whoever asks first.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone

from .first_run import config_root

_SETTINGS = "dispatch-settings.json"
DEFAULT_TURN_TIMEOUT = 45


def _default_require_self_test() -> bool:
    return os.getenv("REQUIRE_WORKER_SELF_TEST", "false").lower() == "true"


def dispatch_policy() -> dict:
    """Administrative dispatch policy persisted in dispatch-settings.json (#567)."""
    defaults = {
        "worker_turn_timeout_seconds": DEFAULT_TURN_TIMEOUT,
        "require_self_test": _default_require_self_test(),
        "allow_core_worker_execution": True,
        "capability_nodes": {},
    }
    try:
        raw = json.loads((config_root() / _SETTINGS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaults
    if not isinstance(raw, dict):
        return defaults
    timeout = raw.get("worker_turn_timeout_seconds")
    if isinstance(timeout, int) and not isinstance(timeout, bool) and 0 <= timeout <= 600:
        defaults["worker_turn_timeout_seconds"] = timeout
    if isinstance(raw.get("require_self_test"), bool):
        defaults["require_self_test"] = raw["require_self_test"]
    if isinstance(raw.get("allow_core_worker_execution"), bool):
        defaults["allow_core_worker_execution"] = raw["allow_core_worker_execution"]
    cap_nodes = raw.get("capability_nodes")
    if isinstance(cap_nodes, dict):
        defaults["capability_nodes"] = {
            str(cap): [str(node) for node in nodes if isinstance(node, str) and node.strip()]
            for cap, nodes in cap_nodes.items()
            if isinstance(cap, str) and cap.strip() and isinstance(nodes, list)
        }
    return defaults


def save_dispatch_policy(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Політика розподілу задач має бути JSON-об'єктом")
    policy = dispatch_policy()
    if "worker_turn_timeout_seconds" in payload:
        value = payload["worker_turn_timeout_seconds"]
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 600:
            raise ValueError("Час очікування має бути цілим числом від 0 до 600 секунд")
        policy["worker_turn_timeout_seconds"] = value
    if "require_self_test" in payload:
        if not isinstance(payload["require_self_test"], bool):
            raise ValueError("require_self_test має бути булевим значенням")
        policy["require_self_test"] = payload["require_self_test"]
    if "allow_core_worker_execution" in payload:
        if not isinstance(payload["allow_core_worker_execution"], bool):
            raise ValueError("allow_core_worker_execution має бути булевим значенням")
        policy["allow_core_worker_execution"] = payload["allow_core_worker_execution"]
    if "capability_nodes" in payload:
        raw_nodes = payload["capability_nodes"]
        if not isinstance(raw_nodes, dict) or any(
            not isinstance(cap, str) or not cap.strip() or not isinstance(nodes, list)
            or any(not isinstance(node, str) or not node.strip() for node in nodes)
            for cap, nodes in raw_nodes.items()
        ):
            raise ValueError("capability_nodes має відображати capability у список ідентифікаторів вузлів")
        policy["capability_nodes"] = {
            cap.strip(): sorted({node.strip() for node in nodes})
            for cap, nodes in raw_nodes.items()
            if nodes
        }
    path = config_root() / _SETTINGS
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{_SETTINGS}.tmp")
    temporary.write_text(json.dumps(policy, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)
    return policy


# ponytail: one process per CORE, as the worker registry itself; shared store if CORE ever scales out.
_yielding_since: dict[str, float] = {}


def turn_timeout_seconds() -> int:
    """Set in Settings -> System."""
    return dispatch_policy()["worker_turn_timeout_seconds"]


def save_turn_timeout_seconds(value: object) -> int:
    return save_dispatch_policy({"worker_turn_timeout_seconds": value})["worker_turn_timeout_seconds"]


def _identity(worker: dict) -> tuple:
    """What makes two workers interchangeable for any task."""
    return (tuple(sorted(worker.get("capabilities") or [])),
            tuple(sorted(worker.get("supported_tasks") or [])),
            tuple(sorted(worker.get("supported_workflows") or [])),
            tuple(sorted(worker.get("scheduler_tags") or [])),
            worker.get("gpu_name"), worker.get("vram_mb"))


_UNAVAILABLE_STATUSES = {
    "BUSY", "OFFLINE", "ERROR", "QUARANTINED", "DISABLED",
    "REVOKED", "RESTARTING", "UPDATING", "DRAINING",
}


def _idle_and_alive(worker: dict, now: float) -> bool:
    if worker.get("current_task") or worker.get("desired_state") or worker.get("status") in _UNAVAILABLE_STATUSES:
        return False
    try:
        seen = datetime.fromisoformat(str(worker["last_seen"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return False
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    return now - seen.timestamp() <= int(os.getenv("HEARTBEAT_TIMEOUT", "45"))


def may_claim_now(node_name: str, workers: dict, now: float | None = None) -> bool:
    """False only while an identical idle worker is next, and only for a bounded time."""
    now = time.time() if now is None else now
    me = workers.get(node_name)
    if not me:
        return True
    allow_core = dispatch_policy().get("allow_core_worker_execution", True)
    mine = me.get("scheduler_last_claim_at") or 0
    waiting_longer = mine and any(
        name != node_name and _identity(other) == _identity(me) and _idle_and_alive(other, now)
        and (allow_core or other.get("is_core_local") is not True)
        and (other.get("scheduler_last_claim_at") or 0) < mine
        for name, other in workers.items())
    if not waiting_longer:
        _yielding_since.pop(node_name, None)
        return True
    # The other worker may have hung while its heartbeat lives on: work must not wait for it.
    since = _yielding_since.setdefault(node_name, now)
    if now - since >= turn_timeout_seconds():
        _yielding_since.pop(node_name, None)
        return True
    return False


def record_claim(node_name: str, workers: dict) -> None:
    _yielding_since.pop(node_name, None)
    workers[node_name]["scheduler_last_claim_at"] = time.time()
