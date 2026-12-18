"""Read deployment intent separately from the executor's applied result."""
from datetime import datetime, timezone
from pathlib import Path


def _strings(value: object) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def selection_fields(plan: dict) -> dict:
    """Persist native module selection without interpreting legacy records."""
    if plan.get("schema") != 2:
        return {}
    return {"system_components": _strings(plan.get("system_components")),
            "selected_modules": _strings(plan.get("selected_modules"))}


def previous_selection_fields(plan: dict) -> dict:
    return {"previous_selected_modules": sorted(set(selection_fields(plan).get("selected_modules", [])))}


def operation_state(request: dict, status: dict, path: Path) -> dict:
    correlated = False
    if request.get("schema") == 2:
        request_id = request.get("request_id")
        correlated = (status.get("request_id") == request_id if request_id else
                      bool(request.get("plan_sha256") and status.get("plan_sha256") == request["plan_sha256"]))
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
