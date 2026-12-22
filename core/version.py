import os
from pathlib import Path


def installation_root() -> Path:
    """Root of the Vertep installation that owns the running runtime."""
    override = os.getenv("VERTEP_ROOT")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[1]


def application_version() -> str:
    """Version of the active runtime instance.

    A signed update materialises an immutable release below ``releases/`` and
    switches the ``current`` pointer to it, so the version of the runtime that
    is actually active is read from ``current/VERSION``.  The mutable copy in
    the installation root stays a fallback for installations without a release
    layout.
    """
    root = installation_root()
    for candidate in (root / "current" / "VERSION", root / "VERSION"):
        try:
            value = candidate.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if value:
            return value
    return "0.0.0.0"


# This cutover removes deployment roles from the public and Worker contracts.
CORE_API = 2
WORKER_API = 2


def worker_incompatibility(worker: dict | None) -> str | None:
    """Why CORE refuses tasks to this worker. A node from before the field speaks version 1."""
    node_api = (worker or {}).get("worker_api") or 1
    if node_api == WORKER_API:
        return None
    return f"Несумісний контракт Worker: {node_api}, потрібен {WORKER_API}"


# DEGRADED: the Worker itself is sound, but a selected module failed its probe. Only that
# module's capabilities stop; the others keep taking tasks (owner decision 22.12.2026).
USABLE_SELF_TEST = frozenset({"PASSED", "DEGRADED"})
