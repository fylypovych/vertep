"""Create and verify an immutable module-to-service deployment plan."""

import hashlib
import json
import os
from pathlib import Path


#: Optional engine runtimes that run beside the modules of a Core (#456). An external engine
#: is never executed inside CORE (Issue #122 P5): its assembly is a Worker task, so the
#: runtime brings the local Worker with the ``video_assembly`` capability and task.
ENGINE_RUNTIMES = {"moneyprinter": {"services": ("moneyprinter", "worker"),
                                    "capabilities": ("video_assembly",), "tasks": ("assembly",)}}
#: Services an engine runtime owns exclusively; ``worker`` is shared with modules.
ENGINE_RUNTIME_SERVICES = frozenset({"moneyprinter"})
#: Services removed in 0.0.6.20. An installation updated from an older release keeps them in its
#: saved plan (a rollback needs them), so nothing of this release may wait for or restart them.
RETIRED_SERVICES = frozenset({"dispatcher", "scheduler"})

def plan_scope(plan: dict) -> tuple[str | None, list[str]]:
    """Return the applied system component and native module selection."""
    if plan.get("schema") != 2 or plan.get("setup_pending"):
        return None, []
    systems = plan.get("system_components") or []
    modules = plan.get("selected_modules") or []
    if not isinstance(systems, list) or not isinstance(modules, list) or any(not isinstance(module, str) for module in modules):
        return None, []
    if "core" in systems:
        return "core", sorted(modules)
    if "worker" in systems:
        return "worker", sorted(modules)
    return None, []


def deployed_node_kind(config: Path, *, include_pending: bool = False) -> str | None:
    """Read the system component identity from an applied modular plan."""
    try:
        plan = json.loads((config / "deployment-plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(plan, dict) or plan.get("schema") != 2 or (plan.get("setup_pending") and not include_pending):
        return None
    components = plan.get("system_components")
    if not isinstance(components, list):
        return None
    if "core" in components:
        return "core"
    if "worker" in components:
        return "worker"
    return None


def is_core_system_worker(plan: dict) -> bool:
    """Whether CORE's applied plan runs a Worker with only system duties."""
    return (plan.get("schema") == 2 and not plan.get("setup_pending")
            and plan.get("system_components") == ["core", "worker"]
            and not plan.get("selected_modules") and not plan.get("engine_runtimes"))


def deployment_services(catalog_path: Path | None = None) -> dict | None:
    if catalog_path is None:
        configured = os.getenv("VERTEP_DEPLOYMENT_FILE")
        if configured:
            path = Path(configured)
        else:
            path = Path("config/deployment-services.json")
    elif catalog_path.name == "deployment-services.json":
        path = catalog_path
    else:
        path = catalog_path.with_name("deployment-services.json")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def execution_profiles(inventory: dict | None) -> dict | None:
    """Expose execution profiles by module id."""
    if inventory is None or "execution" not in inventory:
        return None
    profiles = {}
    for component, definition in inventory["execution"].items():
        services = inventory["core"] if component == "core" else list(dict.fromkeys(
            inventory["worker"][:1] + inventory["modules"][component] + inventory["worker"][1:]))
        profiles[component] = {**definition, "services": services}
    return profiles


def stt_selection(compose_profiles: str | None = None, stt_url: str | None = None) -> tuple[bool, bool]:
    """The host explicitly enables local STT with its Compose profile, or configures a provider URL."""
    host_env = os.getenv("VERTEP_STT_HOST_ENV")
    if compose_profiles is None and stt_url is None and host_env:
        return stt_selection_from_env_file(Path(host_env))
    profiles = os.getenv("COMPOSE_PROFILES", "") if compose_profiles is None else compose_profiles
    url = os.getenv("STT_URL", "") if stt_url is None else stt_url
    local = "stt" in {item.strip() for item in profiles.split(",")}
    return local or bool(url.strip()), local


def stt_selection_from_env_file(path: Path) -> tuple[bool, bool]:
    """Read only the two opt-in keys, without evaluating shell syntax or logging the file."""
    values = {"COMPOSE_PROFILES": "", "STT_URL": ""}
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                key, sep, value = line.strip().removeprefix("export ").partition("=")
                if sep and key.strip() in values:
                    values[key.strip()] = value.strip().strip("\"'")
    except FileNotFoundError:
        pass
    return stt_selection(values["COMPOSE_PROFILES"], values["STT_URL"])


def _apply_stt_selection(plan: dict, selection: tuple[bool, bool]) -> None:
    enabled, local = selection
    audio = "audio" in plan.get("selected_modules", ()) and not plan.get("setup_pending")
    capabilities = [cap for cap in plan.get("capabilities", ()) if cap != "speech_recognition"]
    services = [service for service in plan.get("services", ()) if service != "stt"]
    if audio and enabled:
        capabilities.append("speech_recognition")
        if local:
            services.append("stt")
    plan["capabilities"] = sorted(set(capabilities)) if audio and enabled else capabilities
    plan["services"] = sorted(set(services)) if audio and local else services


def create_modular_plan(inventory: dict, node_kind: str, version: str,
                        selected_modules: list[str], engine_runtimes: list[str] | None = None,
                        *, stt: tuple[bool, bool] | None = None) -> dict:
    """Derive schema-2 services and capabilities directly from signed module definitions."""
    selected = sorted(set(selected_modules))
    if node_kind not in {"core", "worker"} or any(m not in inventory["modules"] for m in selected):
        raise ValueError("Unsupported node kind or module")
    profiles = inventory.get("execution") or {}
    definitions = ([profiles["core"]] if node_kind == "core" else []) + [
        profiles[module] for module in selected
    ]
    worker = inventory["worker"]
    if node_kind == "core":
        services = list(dict.fromkeys(inventory["core"] + worker))
        if selected:
            services = sorted({*services, *(service for m in selected for service in inventory["modules"][m])})
    else:
        services = list(dict.fromkeys(worker[:1] + [
            service for m in selected for service in inventory["modules"][m]
        ] + worker[1:]))
    plan = {"schema": 2, "version": version,
            "system_components": ["core", "worker"] if node_kind == "core" else ["worker"],
            "selected_modules": selected, "services": services}
    for key in ("modules", "capabilities"):
        plan[key] = (definitions[0][key][:] if len(definitions) == 1 else
                     sorted({value for d in definitions for value in d[key]}))
    runtimes = sorted(set(engine_runtimes or []))
    if runtimes:
        if node_kind != "core" or any(runtime not in ENGINE_RUNTIMES for runtime in runtimes):
            raise ValueError("Unsupported engine runtime")
        plan["engine_runtimes"] = runtimes
        for key in ("services", "capabilities"):
            plan[key] = sorted({*plan[key], *(v for rt in runtimes for v in ENGINE_RUNTIMES[rt][key])})
    _apply_stt_selection(plan, stt if stt is not None else stt_selection())
    plan["sha256"] = _plan_digest(plan)
    return plan


def sync_plan_for_release(plan: dict, inventory: dict, version: str) -> dict:
    """Refresh metadata, keeping optional STT tied to explicit host configuration."""
    if not verify_plan(plan):
        raise ValueError("Invalid applied deployment plan")
    known = set(inventory["core"]) | set(inventory["worker"])
    retired = RETIRED_SERVICES - known
    updated = {**plan, "version": version,
               "services": [service for service in plan["services"] if service not in retired]}
    _apply_stt_selection(updated, stt_selection())
    updated.pop("sha256")
    updated["sha256"] = _plan_digest(updated)
    return updated


def deployment_request_fields(plan: dict) -> dict:
    """Project the plan identity and selection onto a host deployment request."""
    if plan.get("schema") != 2:
        raise ValueError("Unsupported deployment plan schema")
    return {"schema": 2, "version": plan["version"], "plan_sha256": plan["sha256"],
            "system_components": plan["system_components"], "selected_modules": plan["selected_modules"]}


def _plan_digest(plan: dict) -> str:
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_plan(plan: dict) -> bool:
    if plan.get("schema") != 2 or {"role", "additional_roles"} & plan.keys():
        return False
    components = plan.get("system_components")
    allowed_components = (["core"],) if plan.get("setup_pending") is True else (["core", "worker"], ["worker"])
    if components not in allowed_components or not isinstance(plan.get("selected_modules"), list):
        return False
    supplied = plan.get("sha256", "")
    unsigned = {key: value for key, value in plan.items() if key != "sha256"}
    return bool(supplied) and supplied == _plan_digest(unsigned)
