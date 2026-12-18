"""Applied Worker modules and locally available capabilities."""

import json
import os
from pathlib import Path

from core.deployment_plan import ENGINE_RUNTIMES, deployment_services


MODULE_TASKS = {
    "image": {"image", "video", "assembly", "lora_train", "lipsync"},
    "text": {"text", "script", "storyboard", "assembly", "knowledge_extract"},
    "audio": {"voice", "stt"},
    "publisher": {"publish"},
    "backup": {"backup"},
}


def _config_dir() -> Path:
    return Path(os.getenv("NODE_CONFIG_PATH", "/data/config/node-credentials.json")).parent


def modular_plan() -> dict | None:
    try:
        plan = json.loads((_config_dir() / "deployment-plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(plan, dict) or plan.get("schema") != 2:
        return None
    return plan


def effective_modules(plan: dict | None = None, metrics: dict | None = None) -> set[str]:
    plan = modular_plan() if plan is None else plan
    if not plan or plan.get("setup_pending"):
        return set()
    catalog = (deployment_services() or {}).get("modules", {})
    selected = plan.get("selected_modules")
    modules = {item for item in selected if isinstance(item, str) and item in catalog} if isinstance(selected, list) else set()
    if os.getenv("DEMO_MODE", "false").lower() != "true":
        if metrics is not None and metrics.get("gpu_available") is False:
            modules.discard("image")
        else:
            try:
                hardware = json.loads((_config_dir() / "hardware.json").read_text(encoding="utf-8"))
                if (hardware.get("gpu") or {}).get("vendor") == "none":
                    modules.discard("image")
            except (OSError, ValueError, AttributeError):
                pass
    return modules


def engine_runtimes(plan: dict | None = None) -> set[str]:
    plan = modular_plan() if plan is None else plan
    runtimes = plan.get("engine_runtimes") if plan and not plan.get("setup_pending") else None
    return {item for item in runtimes if isinstance(item, str) and item in ENGINE_RUNTIMES} if isinstance(runtimes, list) else set()


def system_worker_only() -> bool:
    return not effective_modules() and not engine_runtimes()


def module_probe_names() -> set[str]:
    plan = modular_plan()
    selected = plan.get("selected_modules") if plan and not plan.get("setup_pending") else None
    return ({item for item in selected if isinstance(item, str)} if isinstance(selected, list) else set()) | engine_runtimes(plan)


def node_capabilities(metrics: dict | None = None) -> list[str]:
    """Local facilities, not authority to run a task."""
    plan = modular_plan()
    if not plan or plan.get("setup_pending"):
        return []
    profiles = (deployment_services() or {}).get("execution", {})
    active = effective_modules(plan, metrics)
    declared_active = {
        cap for module in active for cap in profiles.get(module, {}).get("capabilities", ())
    }
    declared_active.update(cap for runtime in engine_runtimes(plan)
                           for cap in ENGINE_RUNTIMES[runtime]["capabilities"])
    # Preserve optional extensions in the applied plan, never the CORE-only or disabled module facilities.
    optional = {"speech_recognition": "audio", "lora_training": "image", "avatar_lipsync": "image"}
    declared_active.update(cap for cap, module in optional.items() if module in active)
    applied = plan.get("capabilities")
    return sorted({cap for cap in applied if isinstance(cap, str) and cap in declared_active}
                  if isinstance(applied, list) else set())


def supported_tasks() -> list[str]:
    tasks = {task for module in effective_modules() for task in MODULE_TASKS.get(module, ())}
    tasks.update(task for runtime in engine_runtimes() for task in ENGINE_RUNTIMES[runtime]["tasks"])
    return sorted(tasks)


def synced_config_path() -> Path:
    return Path(os.getenv("NODE_CONFIG_PATH", "/data/config/node-credentials.json")).with_name("synced-node-config.json")


def read_synced_allowed_capabilities(path: Path | None = None) -> list[str] | None:
    target = path or synced_config_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("allowed_capabilities"), list):
        return None
    return sorted({str(item).strip() for item in data["allowed_capabilities"] if isinstance(item, str) and item.strip()})


def save_synced_node_config(config: dict, path: Path | None = None) -> Path:
    target = path or synced_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    clean = {
        "allowed_capabilities": sorted({
            str(item).strip() for item in (config.get("allowed_capabilities") or [])
            if isinstance(item, str) and item.strip()
        }),
        "heartbeat_seconds": int(config.get("heartbeat_seconds") or 15),
    }
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def detect_hardware_capabilities(metrics: dict | None = None) -> list[str]:
    return node_capabilities(metrics)
