"""Create and verify an immutable role-to-service deployment plan."""

import hashlib
import json
import os
from pathlib import Path


#: Optional engine runtimes that run beside the roles of a Core (#456). An external engine
#: is never executed inside CORE (Issue #122 P5): its assembly is a Worker task, so the
#: runtime brings the local Worker with the ``video_assembly`` capability and task.
ENGINE_RUNTIMES = {"moneyprinter": {"services": ("moneyprinter", "worker"),
                                    "capabilities": ("video_assembly",), "tasks": ("assembly",)}}
#: Services an engine runtime owns exclusively; ``worker`` is shared with the roles.
ENGINE_RUNTIME_SERVICES = frozenset({"moneyprinter"})

ROLE_MODULES = {"gpu": "image", "voice": "audio"}
MODULE_ROLES = {module: role for role, module in ROLE_MODULES.items()}


def plan_scope(plan: dict) -> tuple[str | None, list[str]]:
    """Translate a plan to the selection used by the remaining role-based callers."""
    if plan.get("schema") != 2:
        return plan.get("role"), plan.get("additional_roles") or []
    if plan.get("setup_pending"):
        return "unassigned", []
    systems = plan.get("system_components") or []
    modules = plan.get("selected_modules") or []
    if not isinstance(systems, list) or not isinstance(modules, list) or any(not isinstance(module, str) for module in modules):
        return None, []
    selected = [MODULE_ROLES.get(module, module) for module in modules]
    if "core" in systems:
        return "core", sorted(selected)
    if "worker" in systems:
        return (selected[0] if len(selected) == 1 else "worker"), []
    return None, []


def deployed_node_kind(config: Path) -> str | None:
    """Read the system component identity from an applied modular plan."""
    try:
        plan = json.loads((config / "deployment-plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(plan, dict) or plan.get("schema") != 2:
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
        elif os.getenv("NODE_ROLES_FILE"):
            path = Path(os.environ["NODE_ROLES_FILE"]).with_name("deployment-services.json")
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
    """Compatibility view for callers that still use role identifiers."""
    if inventory is None or "execution" not in inventory:
        return None
    profiles = {}
    for component, definition in inventory["execution"].items():
        role = MODULE_ROLES.get(component, component)
        services = inventory["core"] if component == "core" else list(dict.fromkeys(
            inventory["worker"][:1] + inventory["modules"][component] + inventory["worker"][1:]))
        profiles[role] = {**definition, "services": services}
    return profiles


def create_modular_plan(inventory: dict, node_kind: str, version: str,
                        selected_modules: list[str], engine_runtimes: list[str] | None = None) -> dict:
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
    plan["sha256"] = _plan_digest(plan)
    return plan


def create_plan(roles: dict, role: str, version: str,
                additional_roles: list[str] | None = None,
                engine_runtimes: list[str] | None = None, *,
                inventory: dict | None = None) -> dict:
    if inventory is not None and ("execution" in inventory or role == "worker"):
        if role == "worker" and (additional_roles or engine_runtimes):
            raise ValueError("An unassigned node cannot request runtime functions during enrollment")
        if role not in {"core", "worker"} and additional_roles:
            raise ValueError("Additional roles can only be activated on Core")
        selection = additional_roles or [] if role == "core" else ([] if role == "worker" else [role])
        return create_modular_plan(inventory, "core" if role == "core" else "worker", version,
                                   [ROLE_MODULES.get(m, m) for m in selection], engine_runtimes)
    if role not in roles:
        raise ValueError(f"Unsupported node role: {role}")
    definition = roles[role]
    if not isinstance(definition, dict) or "services" not in definition:
        raise ValueError(f"Invalid role definition: {role}")
    extras = sorted({MODULE_ROLES.get(item, item) for item in additional_roles or []})
    if extras and role != "core":
        raise ValueError("Additional roles can only be activated on Core")
    if role in extras or any(extra not in roles or extra == "core" for extra in extras):
        raise ValueError("Unsupported additional node role")
    definitions = [roles[role], *(roles[extra] for extra in extras)]
    services = definition["services"]
    if inventory is not None:
        # Keep the service order of single-node plans and the existing sorted
        # order of combined plans, so equivalent requests retain their digest.
        if role == "core":
            services = list(dict.fromkeys(inventory["core"] + inventory["worker"]))
        else:
            services = list(dict.fromkeys(inventory["worker"][:1] +
                            inventory["modules"][ROLE_MODULES.get(role, role)] + inventory["worker"][1:]))
        if extras:
            services = sorted({*services, *inventory["worker"],
                               *(service for extra in extras
                                 for service in inventory["modules"][ROLE_MODULES.get(extra, extra)])})
    elif extras:
        services = sorted({item for value in definitions for item in value["services"]})
    plan = {"version": version,
            "services": services,
            "modules": (definition["modules"] if not extras else
                        sorted({item for value in definitions for item in value["modules"]})),
            "capabilities": (definition["capabilities"] if not extras else
                             sorted({item for value in definitions for item in value["capabilities"]}))}
    if inventory is None:
        plan.update(schema=1, role=role)
        if extras:
            plan["additional_roles"] = extras
    else:
        selected = extras if role == "core" else [role]
        plan.update(
            schema=2,
            system_components=["core"] if role == "core" else ["worker"],
            selected_modules=sorted(ROLE_MODULES.get(item, item) for item in selected),
        )
    runtimes = sorted(set(engine_runtimes or []))
    if runtimes:
        if role != "core" or any(runtime not in ENGINE_RUNTIMES for runtime in runtimes):
            raise ValueError("Unsupported engine runtime")
        plan["engine_runtimes"] = runtimes
        plan["services"] = sorted(set(plan["services"]) | {service for runtime in runtimes
                                                            for service in ENGINE_RUNTIMES[runtime]["services"]})
        plan["capabilities"] = sorted(set(plan["capabilities"]) | {capability for runtime in runtimes
                                      for capability in ENGINE_RUNTIMES[runtime]["capabilities"]})
    if inventory is not None and "worker" in plan["services"] and role == "core":
        plan["system_components"].append("worker")
    plan["sha256"] = _plan_digest(plan)
    return plan


def deployment_request_fields(plan: dict) -> dict:
    """Project the plan identity and selection onto a host deployment request."""
    fields = {"schema": plan["schema"], "version": plan["version"], "plan_sha256": plan["sha256"]}
    if plan["schema"] == 2:
        fields.update(system_components=plan["system_components"], selected_modules=plan["selected_modules"])
    else:
        role, additional_roles = plan_scope(plan)
        fields.update(role=role, additional_roles=additional_roles)
    return fields


def _plan_digest(plan: dict) -> str:
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_plan(plan: dict) -> bool:
    supplied = plan.get("sha256", "")
    unsigned = {key: value for key, value in plan.items() if key != "sha256"}
    return bool(supplied) and supplied == _plan_digest(unsigned)
