"""Read deployment intent separately from the executor's applied result."""
from datetime import datetime, timezone
from pathlib import Path

from .deployment_plan import MODULE_ROLES, ROLE_MODULES, plan_scope


def _strings(value: object) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def selection_fields(plan: dict) -> dict:
    """Persist modular intent as modules; legacy requests keep their old shape."""
    if plan.get("schema") == 2:
        return {"system_components": _strings(plan.get("system_components")),
                "selected_modules": _strings(plan.get("selected_modules"))}
    return {"role": plan.get("role"), "additional_roles": plan_scope(plan)[1]}


def previous_selection_fields(plan: dict, modular: bool) -> dict:
    if modular:
        modules = (_strings(plan.get("selected_modules")) if plan.get("schema") == 2 else [
            ROLE_MODULES.get(role, role) for role in _strings(plan_scope(plan)[1])
        ])
        return {"previous_selected_modules": sorted(set(modules))}
    return {"previous_roles": plan_scope(plan)[1]}


def legacy_status_view(status: dict) -> dict:
    """Project role labels only at the API boundary for existing UI clients."""
    if "selected_modules" not in status:
        return status
    value = dict(status)
    core = "core" in _strings(status.get("system_components"))
    value["role"] = "core" if core else "worker"
    value["additional_roles"] = (
        sorted(MODULE_ROLES.get(name, name) for name in _strings(status.get("selected_modules"))) if core else [])
    if "previous_selected_modules" in status:
        value["previous_roles"] = (
            sorted(MODULE_ROLES.get(name, name) for name in _strings(status.get("previous_selected_modules"))) if core else [])
    return value


def operation_state(request: dict, status: dict, path: Path) -> dict:
    correlated = bool(request) and status.get("request_id") == request.get("request_id")
    # Legacy requests had no id: their plan/role set is the correlation key.
    if request and not request.get("request_id"):
        if request.get("schema") == 2:
            correlated = bool(request.get("plan_sha256") and status.get("plan_sha256") == request["plan_sha256"])
        else:
            correlated = (status.get("role") == request.get("role") and
                          status.get("additional_roles") == request.get("additional_roles"))
    value = dict(status) if not request or correlated else {
        "state": "QUEUED", "phase": "QUEUED", "request_id": request.get("request_id"),
        **selection_fields(request),
        "updated_at": request.get("requested_at"),
    }
    if value.get("state") in {"QUEUED", "APPLYING"}:
        try:
            stamp = datetime.fromisoformat(str(value.get("updated_at")).replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - stamp).total_seconds()
        except (ValueError, TypeError):
            age = datetime.now(timezone.utc).timestamp() - path.stat().st_mtime if path.exists() else float("inf")
        # A pull/start/model pull can take hours; a queue should be consumed promptly.
        if age > (120 if value["state"] == "QUEUED" else 14400):
            value["stalled"] = True
            value["message"] = ("Системний виконавець не прийняв запит. Перевірте службу розгортання."
                                if value["state"] == "QUEUED" else
                                "Немає завершення розгортання. Перевірте системний виконавець і його журнал.")
    return value


VERSION_MISMATCH = "Запит на розгортання створено для іншої версії Vertep"


def stale_failure(status: dict, current_version: str | None = None) -> bool:
    """A FAILED deployment of an older Vertep version is history after an update.

    It stayed shown as "Застосування не вдалося" with an active alert forever, although the
    request was already moved to deployment-failed/ and the running version is newer.
    Status files written before the version field: only the version-mismatch failure is
    by definition about another version.
    """
    if status.get("state") != "FAILED":
        return False
    if current_version is None:
        from .version import application_version
        current_version = application_version()
    version = status.get("version")
    if version:
        return version != current_version
    return status.get("error") == VERSION_MISMATCH
