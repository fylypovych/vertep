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
    selected = [MODULE_ROLES.get(module, module) for module in (plan.get("selected_modules") or [])]
    if "core" in systems:
        return "core", sorted(selected)
    if "worker" in systems:
        return (selected[0] if len(selected) == 1 else "worker"), []
    return None, []


def deployment_services(catalog_path: Path | None = None) -> dict | None:
    if catalog_path is None:
        catalog_path = Path(os.getenv("NODE_ROLES_FILE", "config/node_roles.json"))
    try:
        return json.loads(catalog_path.with_name("deployment-services.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def create_plan(roles: dict, role: str, version: str,
                additional_roles: list[str] | None = None,
                engine_runtimes: list[str] | None = None, *,
                inventory: dict | None = None) -> dict:
    if role == "worker" and inventory is not None:
        if additional_roles or engine_runtimes:
            raise ValueError("An unassigned node cannot request runtime functions during enrollment")
        plan = {"schema": 2, "version": version, "system_components": ["worker"],
                "selected_modules": [], "services": inventory["worker"], "modules": [], "capabilities": []}
        plan["sha256"] = _plan_digest(plan)
        return plan
    if role not in roles:
        raise ValueError(f"Unsupported node role: {role}")
    definition = roles[role]
    if not isinstance(definition, dict) or "services" not in definition:
        raise ValueError(f"Invalid role definition: {role}")
    extras = sorted(set(additional_roles or []))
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
            services = inventory["core"]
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


def _plan_digest(plan: dict) -> str:
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_plan(plan: dict) -> bool:
    supplied = plan.get("sha256", "")
    unsigned = {key: value for key, value in plan.items() if key != "sha256"}
    return bool(supplied) and supplied == _plan_digest(unsigned)
